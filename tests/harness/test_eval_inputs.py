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
    answer,
    coverage,
    instance_of,
    prediction,
    run_record,
    sentence,
    span,
    write_answer_set,
    write_jsonl,
)


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


def read_one_answer(tmp_path, catalog, row):
    path = write_answer_set(tmp_path, "set", [row], [coverage(["FMT-01"])])
    return read_answer_set(path, catalog).answers[0]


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


def test_answer_fields_are_read(tmp_path, catalog):
    a = read_one_answer(tmp_path, catalog, answer("i1"))
    assert (a.label_id, a.instance_id, a.rule_id, a.expected, a.provenance) == (
        "i1", instance_of(), "FMT-01", "violation", "synthetic",
    )
    assert a.doc == (DEV_GROUP, "A")
    assert a.anchor == Anchor(unit_id="s1")
    assert a.parsed_sha256 == SHA


def test_group_id_and_doc_type_are_compared_as_nfc(tmp_path, catalog):
    row = answer("i1", group_id=unicodedata.normalize("NFD", DEV_GROUP))
    found = read_one_answer(tmp_path, catalog, row)
    assert (found.doc, found.doc_type) == ((DEV_GROUP, "A"), "결과보고서")


def test_answer_set_hashes_both_files(tmp_path, catalog):
    path = write_answer_set(tmp_path, "set", [answer("i1")], [coverage(["FMT-01"])])
    found = read_answer_set(path, catalog)
    assert found.sha256 == {
        name: hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
        for name in ("set.jsonl", "set.coverage.json")
    }
    assert found.coverage[0].rules == frozenset({"FMT-01"})


def test_missing_coverage_file_is_rejected(tmp_path, catalog):
    path = write_jsonl(tmp_path / "set.jsonl", [answer("i1")])
    with pytest.raises(InputError, match="coverage"):
        read_answer_set(path, catalog)


@pytest.mark.parametrize(
    "broken",
    [
        {"rules": ["FMT-99"]},
        {"rules": "FMT-01"},
        {"parsed_sha256": ""},
        {"variant": None},
        {"instance_id": ""},
    ],
)
def test_broken_coverage_is_rejected(tmp_path, catalog, broken):
    path = write_answer_set(tmp_path, "set", [answer("i1")], [{**coverage(["FMT-01"]), **broken}])
    with pytest.raises(InputError):
        read_answer_set(path, catalog)


@pytest.mark.parametrize(
    "key",
    [
        "label_id", "instance_id", "rule_id", "group_id", "variant", "parsed_sha256",
        "doc_type", "anchor", "expected", "provenance", "answers_version",
    ],
)
def test_answer_without_required_field_is_rejected_with_line(tmp_path, catalog, key):
    row = answer("i1")
    del row[key]
    with pytest.raises(InputError, match=r"set\.jsonl:1.*" + key):
        read_one_answer(tmp_path, catalog, row)


@pytest.mark.parametrize(
    "broken",
    [
        {"rule_id": "FMT-99"},
        {"expected": "hold"},
        {"provenance": "machine"},
        {"instance_id": 3},
        {"label_id": ""},
        {"anchor": {}},
        {"anchor": {"block_id": "blk1"}},
    ],
)
def test_answer_with_bad_value_is_rejected(tmp_path, catalog, broken):
    with pytest.raises(InputError):
        read_one_answer(tmp_path, catalog, {**answer("i1"), **broken})


@pytest.mark.parametrize(
    ("rule_id", "raw", "expected"),
    [
        ("FMT-01", sentence(3), Anchor(unit_id="s3")),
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
        ("FMT-01", {"sentence_id": ""}),
        ("FMT-01", {"sentence_id": "s1", "block_id": "blk1"}),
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
