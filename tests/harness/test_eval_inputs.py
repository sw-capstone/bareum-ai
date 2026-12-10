import hashlib
import json
import unicodedata

import pytest

from bareum_ai import specs
from bareum_ai.harness.evaluation.catalog import load_catalog
from bareum_ai.harness.evaluation.errors import InputError
from bareum_ai.harness.evaluation.inputs import (
    Anchor,
    Span,
    read_answer_set,
    read_predictions,
    read_run_log,
)
from eval_helpers import (
    DEV_GROUP,
    SHA,
    document_line,
    instance_of,
    prediction,
    run_record,
    sentence,
    span,
    write_jsonl,
)


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


def item(label_id="i1", rule_id="FMT-01", kind="violation", **over) -> dict:
    return {"label_id": label_id, "rule_id": rule_id, "kind": kind, **sentence(1), "origin": "agent", **over}


def line(items=None, **over) -> dict:
    row = document_line(
        {"instance_id": instance_of(), "group_id": DEV_GROUP, "variant": "A", "parsed_sha256": SHA},
        ["FMT-01"],
        [item()] if items is None else items,
    )
    return {**row, **over}


def read_lines(tmp_path, catalog, *rows):
    return read_answer_set(write_jsonl(tmp_path / "set.jsonl", list(rows)), catalog)


def read_one_answer(tmp_path, catalog, labeled):
    return read_lines(tmp_path, catalog, line([labeled])).answers[0]


def read_one_prediction(tmp_path, catalog, row):
    return read_predictions(write_jsonl(tmp_path / "pred.jsonl", [row]), catalog).rows[0]


def test_catalog_takes_scope_and_suppresses_from_rules_spec(catalog):
    assert catalog.rules["FMT-04"].scope == "span_level"
    assert catalog.rules["LAW-04"].judgment == "model"
    assert catalog.rules["FMT-07"].suppresses == ("FMT-01", "FMT-08")
    assert catalog.scope_policy["span_level"]["min_iou"] == 0.5
    assert catalog.version


def test_unknown_match_method_in_rules_spec_stops(monkeypatch):
    spec = specs.load("rules")
    spec["scope_policy"]["sentence"] = {"match": "sentence_overlap"}
    monkeypatch.setattr(specs, "load", lambda name: spec)
    with pytest.raises(InputError, match="sentence_overlap"):
        load_catalog()


def test_document_line_is_read(tmp_path, catalog):
    found = read_lines(tmp_path, catalog, line())
    [a] = found.answers
    assert (a.label_id, a.instance_id, a.rule_id, a.expected, a.provenance) == (
        "i1", instance_of(), "FMT-01", "violation", "natural",
    )
    assert (a.doc, a.parsed_sha256, a.anchor) == ((DEV_GROUP, "A"), SHA, Anchor(spans=(Span("blk1", 100, 150),)))
    [c] = found.coverage
    assert (c.instance_id, c.rules, c.parsed_sha256) == (instance_of(), frozenset({"FMT-01"}), SHA)
    assert (found.holds, found.excluded) == ((), ())
    assert found.sha256 == {"set.jsonl": hashlib.sha256((tmp_path / "set.jsonl").read_bytes()).hexdigest()}


def test_group_id_is_compared_as_nfc(tmp_path, catalog):
    row = line(group_id=unicodedata.normalize("NFD", DEV_GROUP))
    assert read_lines(tmp_path, catalog, row).coverage[0].doc == (DEV_GROUP, "A")


def test_document_without_items_is_a_checked_clean_document(tmp_path, catalog):
    found = read_lines(tmp_path, catalog, line([]))
    assert found.answers == ()
    assert found.coverage[0].rules == frozenset({"FMT-01"})


@pytest.mark.parametrize(("kind", "expected"), [("violation", "violation"), ("boundary_normal", "compliant")])
def test_kind_becomes_the_expected_label(tmp_path, catalog, kind, expected):
    assert read_one_answer(tmp_path, catalog, item(kind=kind)).expected == expected


def test_hold_label_is_kept_apart_and_not_turned_into_should_hold(tmp_path, catalog):
    found = read_lines(tmp_path, catalog, line([item(), item("i2", kind="hold", **sentence(2))]))
    assert [a.label_id for a in found.answers] == ["i1"]
    assert [(h.label_id, h.expected) for h in found.holds] == [("i2", "hold")]


def test_excluded_blocks_are_read(tmp_path, catalog):
    row = line(excluded=[{"block_id": "blk1", "rules": ["*"]}, {"block_id": "blk2", "rules": ["FMT-04"]}])
    first, second = read_lines(tmp_path, catalog, row).excluded
    assert (first.block_id, first.rules, first.covers("FMT-01")) == ("blk1", None, True)
    assert (second.rules, second.covers("FMT-01"), second.covers("FMT-04")) == (
        frozenset({"FMT-04"}), False, True,
    )


@pytest.mark.parametrize(
    ("over", "document", "provenance"),
    [
        *[({"origin": origin}, {}, "natural") for origin in ("auto", "agent", "structure", "v8", "reviewer")],
        ({"origin": "injection", "injection": {"method": "llm"}}, {}, "injection:llm"),
        ({"origin": "injection"}, {"injection": {"method": "code"}}, "injection:code"),
        ({"origin": "injection"}, {}, "injection:unknown"),
        ({"origin": None}, {}, "unknown"),
    ],
)
def test_provenance_groups_label_origin(tmp_path, catalog, over, document, provenance):
    labeled = {k: v for k, v in {**item(), **over}.items() if v is not None}
    found = read_lines(tmp_path, catalog, line([labeled], **document))
    assert found.answers[0].provenance == provenance


def test_unknown_origin_stops(tmp_path, catalog):
    with pytest.raises(InputError, match="origin"):
        read_one_answer(tmp_path, catalog, item(origin="human"))


def test_same_instance_twice_in_one_file_is_rejected(tmp_path, catalog):
    with pytest.raises(InputError, match="두 번"):
        read_lines(tmp_path, catalog, line(), line([]))


def test_empty_answer_file_is_rejected(tmp_path, catalog):
    with pytest.raises(InputError, match="한 건도"):
        read_lines(tmp_path, catalog)


@pytest.mark.parametrize("key", ["instance_id", "group_id", "variant", "snapshot", "checked_rules", "items"])
def test_document_without_required_field_is_rejected_with_line(tmp_path, catalog, key):
    row = line()
    del row[key]
    with pytest.raises(InputError, match=r"set\.jsonl:1.*" + key):
        read_lines(tmp_path, catalog, row)


@pytest.mark.parametrize(
    "broken",
    [
        {"snapshot": {"pdf_sha256": SHA}},
        {"span_basis": "page.text"},
        {"checked_rules": ["FMT-99"]},
        {"checked_rules": "FMT-01"},
        {"excluded": [{"block_id": "blk1"}]},
        {"excluded": [{"block_id": "blk1", "rules": ["FMT-99"]}]},
        {"excluded": [{"rules": ["*"]}]},
        {"injection": "code"},
    ],
)
def test_broken_document_is_rejected(tmp_path, catalog, broken):
    with pytest.raises(InputError):
        read_lines(tmp_path, catalog, line(**broken))


@pytest.mark.parametrize("key", ["label_id", "rule_id", "kind"])
def test_item_without_required_field_is_rejected_with_position(tmp_path, catalog, key):
    labeled = item()
    del labeled[key]
    with pytest.raises(InputError, match=r"items\[1\].*" + key):
        read_one_answer(tmp_path, catalog, labeled)


@pytest.mark.parametrize(
    "broken",
    [
        {"rule_id": "FMT-99"},
        {"kind": "should_hold"},
        {"origin": ""},
        {"label_id": ""},
        {"spans": [{"block_id": "blk1", "start": 3, "end": 3}]},
        {"spans": "blk1"},
    ],
)
def test_item_with_bad_value_is_rejected(tmp_path, catalog, broken):
    with pytest.raises(InputError):
        read_one_answer(tmp_path, catalog, item(**broken))


@pytest.mark.parametrize(
    ("rule_id", "location", "expected"),
    [
        ("FMT-01", sentence(3), Anchor(spans=(Span("blk1", 300, 350),))),
        ("STR-01", {"block_id": "blk1"}, Anchor(unit_id="blk1")),
        ("STR-01", {"spans": [span(0, 3, "blk2"), span(5, 9, "blk2")]}, Anchor(unit_id="blk2")),
        ("STR-07", {"section_id": "sec1"}, Anchor(unit_id="sec1")),
        ("STR-03", {}, Anchor()),
        ("STR-03", {"spans": [span(0, 3)]}, Anchor()),
        ("FMT-04", {"spans": [{**span(0, 10), "quote": "합성"}]}, Anchor(spans=(Span("blk1", 0, 10),))),
        (
            "CON-01",
            {"spans": [span(5, 9, "blk2"), span(0, 3)]},
            Anchor(spans=(Span("blk1", 0, 3), Span("blk2", 5, 9))),
        ),
    ],
)
def test_item_location_follows_rule_scope(tmp_path, catalog, rule_id, location, expected):
    labeled = {"label_id": "i1", "rule_id": rule_id, "kind": "violation", **location}
    assert read_one_answer(tmp_path, catalog, labeled).anchor == expected


@pytest.mark.parametrize(
    ("rule_id", "location", "message"),
    [
        ("FMT-01", {"sentence_id": "s1"}, "sentence"),
        ("STR-07", {"spans": [span(0, 3)]}, "section_id"),
        ("STR-01", {"spans": [span(0, 3), span(0, 3, "blk2")]}, "블록"),
        ("FMT-04", {"spans": [span(0, 3), span(5, 9)]}, "span_level"),
        ("CON-01", {}, "multi_span"),
    ],
)
def test_item_location_that_cannot_be_decided_stops(tmp_path, catalog, rule_id, location, message):
    labeled = {"label_id": "i1", "rule_id": rule_id, "kind": "violation", **location}
    with pytest.raises(InputError, match=message):
        read_one_answer(tmp_path, catalog, labeled)


@pytest.mark.parametrize(
    ("rule_id", "raw", "expected"),
    [
        ("FMT-01", sentence(3), Anchor(spans=(Span("blk1", 300, 350),))),
        ("STR-01", {"block_id": "blk1"}, Anchor(unit_id="blk1")),
        ("STR-07", {"section_id": "sec1"}, Anchor(unit_id="sec1")),
        ("STR-03", {}, Anchor()),
        ("FMT-04", span(0, 10), Anchor(spans=(Span("blk1", 0, 10),))),
        (
            "CON-01",
            {"spans": [span(5, 9, "blk2"), span(0, 3)]},
            Anchor(spans=(Span("blk1", 0, 3), Span("blk2", 5, 9))),
        ),
    ],
)
def test_anchor_follows_rule_scope(tmp_path, catalog, rule_id, raw, expected):
    row = prediction(rule_id, raw)
    assert read_one_prediction(tmp_path, catalog, row).anchor == expected


@pytest.mark.parametrize(
    ("rule_id", "raw"),
    [
        ("STR-03", {"section_id": "sec1"}),
        ("FMT-01", {"sentence_id": "s1"}),
        ("FMT-01", {"spans": []}),
        ("FMT-04", span(3, 3)),
        ("FMT-04", span(-1, 3)),
        ("FMT-04", {"block_id": "blk1", "start": "0", "end": 3}),
        ("CON-01", {"spans": []}),
        ("CON-01", span(0, 3)),
    ],
)
def test_malformed_anchor_is_rejected(tmp_path, catalog, rule_id, raw):
    with pytest.raises(InputError, match="anchor"):
        read_one_prediction(tmp_path, catalog, prediction(rule_id, raw))


def test_prediction_citations_and_candidates_are_read(tmp_path, catalog):
    row = prediction(
        "LAW-04",
        evidence=[{"article_id": "합성법:1"}, {"article_id": None}],
        candidates=["합성법:1"],
        score=0.82,
    )
    p = read_one_prediction(tmp_path, catalog, row)
    assert p.article_ids == ("합성법:1", None)
    assert p.candidates == frozenset({"합성법:1"})


def test_prediction_without_citations_has_empty_lists(tmp_path, catalog):
    p = read_one_prediction(tmp_path, catalog, prediction())
    assert (p.article_ids, p.candidates, p.hold_reason) == ((), frozenset(), None)


@pytest.mark.parametrize(
    "row",
    [
        prediction(outcome="compliant"),
        {**prediction(outcome="hold"), "hold_reason": None},
        prediction(outcome="hold", hold_reason="unsure"),
        prediction(outcome="violation", hold_reason="limit"),
        prediction(evidence=[{}]),
        prediction(evidence={"article_id": "x"}),
        prediction(candidates="합성법:1"),
        prediction(score="0.8"),
    ],
)
def test_broken_prediction_is_rejected(tmp_path, catalog, row):
    with pytest.raises(InputError):
        read_one_prediction(tmp_path, catalog, row)


@pytest.mark.parametrize("text", ["{not json}\n", "[1, 2]\n"])
def test_line_that_is_not_a_json_object_is_rejected(tmp_path, catalog, text):
    path = tmp_path / "pred.jsonl"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(InputError, match=r"pred\.jsonl:1"):
        read_predictions(path, catalog)


def test_blank_lines_are_skipped_and_empty_file_is_allowed(tmp_path, catalog):
    path = tmp_path / "pred.jsonl"
    path.write_text("\n" + json.dumps(prediction()) + "\n\n", encoding="utf-8")
    assert len(read_predictions(path, catalog).rows) == 1
    path.write_text("", encoding="utf-8")
    assert read_predictions(path, catalog).rows == ()


def test_missing_prediction_file_is_an_input_error(tmp_path, catalog):
    with pytest.raises(InputError, match="없습니다"):
        read_predictions(tmp_path / "none.jsonl", catalog)


@pytest.mark.parametrize("key", ["instance_id", "group_id", "variant", "parsed_sha256"])
def test_prediction_names_its_input_document(tmp_path, catalog, key):
    row = prediction()
    del row[key]
    with pytest.raises(InputError, match=key):
        read_one_prediction(tmp_path, catalog, row)


def test_run_log_is_one_line_per_instance(tmp_path):
    row = run_record(elapsed_ms=120)
    [found] = read_run_log(write_jsonl(tmp_path / "r.jsonl", [row])).rows
    assert (found.instance_id, found.doc, found.status, found.elapsed_ms) == (
        instance_of(), (DEV_GROUP, "A"), "completed", 120,
    )
    with pytest.raises(InputError, match="두 번"):
        read_run_log(write_jsonl(tmp_path / "r.jsonl", [row, row]))


@pytest.mark.parametrize("key", ["instance_id", "status", "elapsed_ms", "parsed_sha256"])
def test_run_record_without_required_field_is_rejected(tmp_path, key):
    row = run_record()
    del row[key]
    with pytest.raises(InputError, match=key):
        read_run_log(write_jsonl(tmp_path / "r.jsonl", [row]))


@pytest.mark.parametrize(
    ("key", "value"),
    [("status", "ok"), ("elapsed_ms", -1), ("elapsed_ms", "120"), ("elapsed_ms", True)],
)
def test_run_record_with_bad_value_is_rejected(tmp_path, key, value):
    with pytest.raises(InputError, match=key):
        read_run_log(write_jsonl(tmp_path / "r.jsonl", [run_record(**{key: value})]))


@pytest.mark.parametrize("literal", ["NaN", "Infinity"])
def test_non_finite_numbers_are_rejected(tmp_path, catalog, literal):
    path = tmp_path / "r.jsonl"
    row = json.dumps(run_record(elapsed_ms=0.5), ensure_ascii=False).replace("0.5", literal)
    path.write_text(row + "\n", encoding="utf-8")
    with pytest.raises(InputError, match="elapsed_ms"):
        read_run_log(path)
    row = json.dumps(prediction(score=0.5), ensure_ascii=False).replace("0.5", literal)
    path.write_text(row + "\n", encoding="utf-8")
    with pytest.raises(InputError, match="score"):
        read_predictions(path, catalog)
