import unicodedata

import pytest

from bareum_ai.harness.evaluation.catalog import load_catalog
from bareum_ai.harness.evaluation.errors import InputError, SplitError
from bareum_ai.harness.evaluation.inputs import read_answer_set, read_predictions, read_run_log
from bareum_ai.harness.evaluation.split_guard import (
    categories,
    check_consistency,
    check_rows_split,
    completed_runs,
    select_split,
)
from eval_helpers import (
    CBR_GROUP,
    CLEAN_GROUP,
    DEV_GROUP,
    OTHER_SHA,
    TEST_GROUP,
    answer,
    coverage,
    instance_of,
    manifest,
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


@pytest.fixture
def make_set(tmp_path, catalog):
    def make(name, answers, covered=()):
        path = write_answer_set(tmp_path, name, answers, list(covered))
        return read_answer_set(path, catalog)

    return make


@pytest.fixture
def rows(tmp_path, catalog):
    def make(items):
        return read_predictions(write_jsonl(tmp_path / "pred.jsonl", items), catalog).rows

    return make


def test_only_answer_sets_of_the_requested_split_are_selected(make_set):
    dev = make_set("dev", [answer("i1")])
    test = make_set("test", [answer("i2", group_id=TEST_GROUP)])
    assert [s.name for s in select_split([dev, test], manifest(), "dev")] == ["dev"]
    assert [s.name for s in select_split([dev, test], manifest(), "test")] == ["test"]


def test_group_is_found_when_manifest_is_nfd(make_set):
    found = manifest()
    found["groups"][0]["group_id"] = unicodedata.normalize("NFD", DEV_GROUP)
    found["groups"][0]["files"] = [
        {**f, "path": unicodedata.normalize("NFD", f["path"])} for f in found["groups"][0]["files"]
    ]
    assert select_split([make_set("dev", [answer("i1")])], found, "dev")


def test_manifest_violation_stops_before_anything_else(make_set):
    broken = manifest()
    broken["groups"].append(broken["groups"][0])
    with pytest.raises(SplitError, match="SP-03"):
        select_split([make_set("dev", [answer("i1")])], broken, "dev")


@pytest.mark.parametrize("split", ["cbr", "all"])
def test_only_dev_and_test_can_be_requested(make_set, split):
    with pytest.raises(SplitError):
        select_split([make_set("dev", [answer("i1")])], manifest(), split)


def test_unknown_group_stops(make_set):
    found = make_set("dev", [answer("i1", group_id="결과보고서/없는 사업")])
    with pytest.raises(SplitError, match="manifest에 없는"):
        select_split([found], manifest(), "dev")


def test_unknown_variant_stops(make_set):
    with pytest.raises(SplitError, match="variant"):
        select_split([make_set("dev", [answer("i1", variant="C")])], manifest(), "dev")


def test_cbr_answers_are_refused_even_when_another_split_is_requested(make_set):
    dev = make_set("dev", [answer("i1")])
    cbr = make_set("cases", [answer("i2", group_id=CBR_GROUP)])
    with pytest.raises(SplitError, match="cbr"):
        select_split([dev, cbr], manifest(), "dev")


def test_one_answer_file_cannot_mix_splits(make_set):
    mixed = make_set("mixed", [answer("i1"), answer("i2", group_id=TEST_GROUP)])
    with pytest.raises(SplitError, match="여러 분할"):
        select_split([mixed], manifest(), "dev")


def test_coverage_counts_toward_the_split_of_a_file(make_set):
    mixed = make_set("mixed", [answer("i1")], [coverage(["FMT-01"], TEST_GROUP)])
    with pytest.raises(SplitError, match="여러 분할"):
        select_split([mixed], manifest(), "dev")


def test_nothing_to_score_stops(make_set):
    with pytest.raises(SplitError, match="test"):
        select_split([make_set("dev", [answer("i1")])], manifest(), "test")


@pytest.mark.parametrize("group_id", [TEST_GROUP, CBR_GROUP, "결과보고서/없는 사업"])
def test_prediction_outside_the_split_stops(rows, group_id):
    with pytest.raises(SplitError):
        check_rows_split(rows([prediction(group_id=group_id)]), manifest(), "dev")


def test_run_record_outside_the_split_stops(tmp_path):
    found = read_run_log(write_jsonl(tmp_path / "r.jsonl", [run_record(TEST_GROUP)]))
    with pytest.raises(SplitError):
        check_rows_split(found.rows, manifest(), "dev")


def test_matching_inputs_pass_consistency(make_set, rows, catalog):
    found = make_set("dev", [answer("i1")], [coverage(["FMT-01"]), coverage(["FMT-02"], CLEAN_GROUP)])
    check_consistency([found], rows([prediction()]), (), catalog)


def test_prediction_from_another_parse_stops(make_set, rows, catalog):
    found = make_set("dev", [answer("i1")])
    with pytest.raises(InputError, match="instance_id"):
        check_consistency([found], rows([prediction(parsed_sha256=OTHER_SHA)]), (), catalog)


def test_same_document_in_two_answer_files_stops(make_set, catalog):
    sets = [make_set("a", [answer("i1")]), make_set("b", [], [coverage(["FMT-01"])])]
    with pytest.raises(InputError, match="instance_id의 문서가 두 번"):
        check_consistency(sets, (), (), catalog)


def test_same_document_from_another_parse_stops(make_set, catalog):
    sets = [
        make_set("a", [answer("i1")]),
        make_set("b", [], [coverage(["FMT-01"], parsed_sha256=OTHER_SHA)]),
    ]
    with pytest.raises(InputError, match="parsed_sha256"):
        check_consistency(sets, (), (), catalog)


def test_label_id_is_unique_across_files(make_set, catalog):
    sets = [make_set("a", [answer("i1")]), make_set("b", [answer("i1", instance_id="inj:1", parsed_sha256=OTHER_SHA)])]
    with pytest.raises(InputError, match="label_id"):
        check_consistency(sets, (), (), catalog)


def test_hold_label_shares_the_label_id_check(make_set, catalog):
    found = make_set("dev", [answer("i1"), answer("i1", "FMT-02", expected="hold")])
    with pytest.raises(InputError, match="label_id"):
        check_consistency([found], (), (), catalog)


def test_injected_copy_is_its_own_document(make_set, rows, catalog):
    # 원본과 주입 사본은 group_id·variant가 같고 instance_id와 파싱 해시가 다르다.
    copy = {"instance_id": "inj:1", "parsed_sha256": OTHER_SHA}
    found = make_set("dev", [answer("i1"), answer("i2", **copy)])
    check_consistency([found], rows([prediction(), prediction(**copy)]), (), catalog)


@pytest.mark.parametrize(
    "over", [{"group_id": CLEAN_GROUP}, {"variant": "B"}, {"parsed_sha256": OTHER_SHA}]
)
def test_one_instance_is_one_document(make_set, rows, catalog, over):
    found = make_set("dev", [answer("i1")])
    moved = prediction(**{**over, "instance_id": instance_of()})
    with pytest.raises(InputError, match="instance_id"):
        check_consistency([found], rows([moved]), (), catalog)


@pytest.fixture
def runs(tmp_path):
    def make(items):
        return read_run_log(write_jsonl(tmp_path / "runs.jsonl", items)).rows

    return make


def test_every_scored_document_needs_a_completed_run(make_set, runs):
    found = make_set("dev", [answer("i1")], [coverage(["FMT-01"], CLEAN_GROUP)])
    records = runs([run_record(), run_record(CLEAN_GROUP), run_record(variant="B")])
    required = completed_runs([found], (), records)
    # 정답·범위·예측에 없는 문서의 기록은 쓰지 않는다
    assert sorted(r.instance_id for r in required) == sorted(
        [instance_of(), instance_of(CLEAN_GROUP)]
    )


@pytest.mark.parametrize(
    "records",
    [
        [run_record()],  # 범위만 있는 문서의 기록이 없다
        [run_record(), run_record(CLEAN_GROUP, status="failed")],
        [],
    ],
)
def test_missing_or_failed_run_stops(make_set, runs, records):
    found = make_set("dev", [answer("i1")], [coverage(["FMT-01"], CLEAN_GROUP)])
    with pytest.raises(InputError, match="완료 기록"):
        completed_runs([found], (), runs(records))


def test_prediction_without_a_completed_run_stops(make_set, rows, runs):
    found = make_set("dev", [answer("i1")])
    with pytest.raises(InputError, match="완료 기록"):
        completed_runs([found], rows([prediction(group_id=CLEAN_GROUP)]), runs([run_record()]))


def test_run_record_from_another_parse_stops(make_set, runs, catalog):
    found = make_set("dev", [answer("i1")])
    with pytest.raises(InputError, match="instance_id"):
        check_consistency(
            [found], (), runs([run_record(parsed_sha256=OTHER_SHA)]), catalog
        )


def test_categories_come_from_manifest_as_nfc():
    found = manifest()
    found["groups"][0]["category"] = unicodedata.normalize("NFD", "결과보고서")
    assert categories(found)[DEV_GROUP] == "결과보고서"


SECTION = {"section_id": "sec1"}


def test_two_answers_on_one_exact_anchor_stop(make_set, catalog):
    found = make_set("dev", [answer("i1", "STR-07", SECTION), answer("i2", "STR-07", SECTION, expected="compliant")])
    with pytest.raises(InputError, match="같은 위치"):
        check_consistency([found], (), (), catalog)


@pytest.mark.parametrize("second", ["violation", "hold", "discard", "not_executable"])
def test_two_predictions_on_one_exact_anchor_stop(make_set, rows, catalog, second):
    found = make_set("dev", [answer("i1", "STR-07", SECTION)])
    twice = rows([prediction("STR-07", SECTION), prediction("STR-07", SECTION, outcome=second)])
    with pytest.raises(InputError, match="같은 위치"):
        check_consistency([found], twice, (), catalog)


def test_answer_and_hold_label_on_one_exact_anchor_stop(make_set, catalog):
    found = make_set("dev", [answer("i1", "STR-07", SECTION), answer("h1", "STR-07", SECTION, expected="hold")])
    with pytest.raises(InputError, match="같은 위치"):
        check_consistency([found], (), (), catalog)


@pytest.mark.parametrize(("rule_id", "anchor"), [("FMT-04", span(0, 5)), ("FMT-01", sentence(1))])
def test_span_scopes_may_repeat_an_anchor(make_set, rows, catalog, rule_id, anchor):
    found = make_set("dev", [answer("i1", rule_id, anchor)])
    twice = rows([prediction(rule_id, anchor), prediction(rule_id, anchor)])
    check_consistency([found], twice, (), catalog)
