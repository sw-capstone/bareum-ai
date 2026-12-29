import pytest

from bareum_ai.harness.evaluation.catalog import load_catalog
from bareum_ai.harness.evaluation.errors import InputError
from bareum_ai.harness.evaluation.scoring import Labels, score
from bareum_ai.harness.evaluation.split_guard import categories
from bareum_ai.harness.metrics import COMPLIANT, HOLD, VIOLATION, Case
from eval_helpers import (
    CLEAN_GROUP,
    DEV_GROUP,
    answer,
    coverage,
    load_answers,
    load_predictions,
    manifest,
    prediction,
    sentence,
    span,
)

CATEGORIES = categories(manifest())


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture
def run(tmp_path, catalog):
    def run(answers, predictions, covered=("FMT-01",)):
        covered_rows = [coverage(list(covered))] if covered else []
        found = load_answers(tmp_path, catalog, answers, covered_rows)
        return score(
            labels(found), load_predictions(tmp_path, catalog, predictions), catalog, CATEGORIES
        )

    return run


def labels(found) -> Labels:
    return Labels(found.answers, found.holds, found.coverage, found.excluded)


def within(start, end) -> dict:
    """문장 규칙의 위치. 구간 하나다."""
    return {"spans": [span(start, end)]}


def cases(result) -> list[Case]:
    return [s.case for s in result.cases]


# 설계 3절의 표


@pytest.mark.parametrize(
    ("outcome", "predicted"),
    [("violation", VIOLATION), ("hold", HOLD), ("discard", COMPLIANT)],
)
@pytest.mark.parametrize("expected", [VIOLATION, COMPLIANT])
def test_matched_prediction(run, expected, outcome, predicted):
    result = run([answer("i1", expected=expected)], [prediction(outcome=outcome)])
    assert cases(result) == [Case(expected, predicted)]


@pytest.mark.parametrize("expected", [VIOLATION, COMPLIANT])
def test_answer_without_prediction_is_scored_as_compliant(run, expected):
    assert cases(run([answer("i1", expected=expected)], [])) == [Case(expected, COMPLIANT)]


@pytest.mark.parametrize(("outcome", "predicted"), [("violation", VIOLATION), ("hold", HOLD)])
def test_unmatched_prediction_inside_coverage_is_added_as_compliant(run, outcome, predicted):
    result = run([answer("i1")], [prediction(anchor=sentence(9), outcome=outcome)])
    assert cases(result) == [Case(VIOLATION, COMPLIANT), Case(COMPLIANT, predicted)]
    assert result.out_of_coverage == 0


def test_unmatched_discard_is_only_counted_as_discard(run):
    result = run([answer("i1")], [prediction(anchor=sentence(9), outcome="discard")], covered=())
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]
    assert (result.discard, result.out_of_coverage) == (1, 0)


@pytest.mark.parametrize("outcome", ["violation", "hold"])
def test_unmatched_prediction_outside_coverage_is_only_counted(run, outcome):
    result = run(
        [answer("i1")], [prediction("FMT-03", sentence(9), outcome)], covered=("FMT-01",)
    )
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]
    assert result.out_of_coverage == 1


def test_coverage_is_per_document(run):
    result = run([answer("i1")], [prediction(group_id=CLEAN_GROUP, anchor=sentence(9))])
    assert result.out_of_coverage == 1


def test_matched_prediction_counts_even_without_coverage(run):
    result = run([answer("i1")], [prediction()], covered=())
    assert cases(result) == [Case(VIOLATION, VIOLATION)]


def test_not_executable_makes_no_case_and_is_counted_with_and_without_answer(run):
    result = run(
        [answer("i1")],
        [
            prediction(outcome="not_executable"),
            prediction(anchor=sentence(9), outcome="not_executable"),
            prediction("FMT-03", sentence(9), "not_executable"),
        ],
    )
    assert cases(result) == []
    assert (result.not_executable, result.not_executable_with_answer) == (3, 1)
    assert result.out_of_coverage == 0


# suppresses


@pytest.mark.parametrize("expected", [VIOLATION, COMPLIANT])
def test_correct_suppressor_leaves_out_the_suppressed_answers(run, expected):
    result = run(
        [answer("i1", "FMT-07"), answer("i2", "FMT-01", expected=expected)],
        [prediction("FMT-07")],
    )
    assert cases(result) == [Case(VIOLATION, VIOLATION)]
    assert result.suppressed == 1


@pytest.mark.parametrize("covered", [("FMT-01", "FMT-07"), ("FMT-01",)])
def test_wrong_suppressor_does_not_hide_the_miss(run, covered):
    # FMT-07 정답이 없다. 라벨링 범위 밖이면 FMT-07은 오탐으로도 안 잡히지만 놓침은 남는다.
    result = run([answer("i2", "FMT-01")], [prediction("FMT-07")], covered=covered)
    assert Case(VIOLATION, COMPLIANT) in cases(result)
    assert result.suppressed == 0


@pytest.mark.parametrize("expected", [VIOLATION, COMPLIANT])
def test_suppressor_matched_to_a_non_violation_answer_hides_nothing(run, expected):
    result = run(
        [answer("i1", "FMT-07", expected=COMPLIANT), answer("i2", expected=expected)],
        [prediction("FMT-07")],
    )
    assert cases(result) == [Case(COMPLIANT, VIOLATION), Case(expected, COMPLIANT)]
    assert result.suppressed == 0


@pytest.mark.parametrize(
    "elsewhere", [{"anchor": sentence(2)}, {"instance_id": "inj:1"}]
)
def test_suppression_needs_the_same_anchor_in_the_same_document(run, elsewhere):
    result = run(
        [answer("i1", "FMT-07"), answer("i2", "FMT-01", **elsewhere)], [prediction("FMT-07")]
    )
    assert cases(result) == [Case(VIOLATION, VIOLATION), Case(VIOLATION, COMPLIANT)]
    assert result.suppressed == 0


def test_suppression_follows_overlap_like_sentence_matching(run):
    result = run(
        [answer("i1", "FMT-07", within(10, 15)), answer("i2", "FMT-01", within(10, 15))],
        [prediction("FMT-07", within(0, 50))],
    )
    assert cases(result) == [Case(VIOLATION, VIOLATION)]
    assert result.suppressed == 1


def test_suppression_does_not_reach_a_position_that_only_touches(run):
    result = run(
        [answer("i1", "FMT-07", within(10, 15)), answer("i2", "FMT-01", within(15, 20))],
        [prediction("FMT-07", within(10, 15))],
    )
    assert cases(result) == [Case(VIOLATION, VIOLATION), Case(VIOLATION, COMPLIANT)]
    assert result.suppressed == 0


def test_overlapping_prediction_that_should_have_been_suppressed_is_an_input_error(run):
    with pytest.raises(InputError, match="suppresses"):
        run(
            [answer("i1", "FMT-07", within(10, 15))],
            [prediction("FMT-07", within(0, 50)), prediction("FMT-01", within(10, 15))],
        )


def test_suppression_does_not_pass_through_an_unreported_rule(run):
    # FMT-07 -> FMT-01 -> FMT-02. FMT-01은 보고되지 않았으므로 FMT-02 정답은 놓침이다.
    result = run([answer("i0", "FMT-07"), answer("i1", "FMT-02")], [prediction("FMT-07")])
    assert Case(VIOLATION, COMPLIANT) in cases(result)
    assert result.suppressed == 0


@pytest.mark.parametrize("outcome", ["hold", "discard", "not_executable"])
def test_only_a_violation_suppresses(run, outcome):
    result = run(
        [answer("i1", "FMT-07"), answer("i2", "FMT-01")], [prediction("FMT-07", outcome=outcome)]
    )
    assert Case(VIOLATION, COMPLIANT) in cases(result)
    assert result.suppressed == 0


def test_prediction_next_to_a_held_suppressor_is_scored(run):
    result = run([answer("i1", "FMT-01")], [prediction("FMT-07", outcome="hold"), prediction()])
    assert cases(result) == [Case(VIOLATION, VIOLATION)]


@pytest.mark.parametrize("suppressor_answers", [[], [answer("i1", "FMT-07")]])
@pytest.mark.parametrize("outcome", ["violation", "hold", "discard", "not_executable"])
def test_prediction_that_should_have_been_suppressed_is_an_input_error(
    run, outcome, suppressor_answers
):
    # 검사기는 정답과 무관하게 자기가 보고한 위반으로 억제한다.
    with pytest.raises(InputError, match="suppresses"):
        run(
            [*suppressor_answers, answer("i2", "FMT-03", sentence(2))],
            [prediction("FMT-07"), prediction("FMT-01", outcome=outcome)],
        )


# 보고서 쌍(group_id)


def test_original_copies_and_both_variants_belong_to_one_group(tmp_path, catalog):
    found = load_answers(
        tmp_path,
        catalog,
        [answer("a"), answer("injected", instance_id="inj:1"), answer("b", variant="B")],
        [coverage(["FMT-01"], CLEAN_GROUP)],
    )
    result = score(labels(found), (), catalog, CATEGORIES)
    # 정답 없이 범위만 있는 쌍도 센다
    assert result.groups == {DEV_GROUP, CLEAN_GROUP}
    assert [s.group_id for s in result.cases] == [DEV_GROUP] * 3


def test_added_case_belongs_to_the_predicted_group(run):
    result = run([answer("i1")], [prediction(anchor=sentence(9))])
    assert result.cases[-1].group_id == DEV_GROUP


# 조문 실재


def law(outcome="violation", cited=(), candidates=("합성법:1",), n=1):
    return prediction(
        "LAW-04",
        sentence(n),
        outcome,
        evidence=[{"article_id": c} for c in cited],
        candidates=list(candidates),
    )


def test_exposed_judgments_citing_unlisted_articles_are_counted_once_each(run):
    result = run(
        [answer("i1")],
        [
            law(cited=("합성법:1",), n=1),
            law(cited=("합성법:9", "합성법:8"), n=2),
            law(cited=(None,), n=3),
            law("hold", cited=("합성법:9",), n=4),
            law("discard", cited=("합성법:9",), n=5),
        ],
        covered=(),
    )
    assert result.exposed_unlisted_citation == 1
    assert result.exposed_name_only_citation == 1
    assert result.discard == 1


# Case에 붙는 속성


def test_case_keeps_answer_attributes_and_prediction_hold_reason(run):
    result = run(
        [answer("i1", provenance="reviewer")],
        [prediction(outcome="hold", hold_reason="limit")],
    )
    [scored] = result.cases
    assert (scored.rule.rule_id, scored.doc_type, scored.provenance, scored.hold_reason) == (
        "FMT-01", "결과보고서", "natural", "limit",
    )


@pytest.mark.parametrize(
    ("group_id", "doc_type"), [(DEV_GROUP, "결과보고서"), (CLEAN_GROUP, "계획보고서")]
)
def test_added_case_takes_manifest_category_and_has_no_provenance(tmp_path, catalog, group_id, doc_type):
    # CLEAN_GROUP은 정답 없이 전수 라벨링 범위만 있는 문서다.
    found = load_answers(tmp_path, catalog, [answer("i1")], [coverage(["FMT-01"], group_id)])
    predicted = load_predictions(
        tmp_path, catalog, [prediction(group_id=group_id, anchor=sentence(9))]
    )
    added = score(labels(found), predicted, catalog, CATEGORIES).cases[-1]
    assert (added.from_answer, added.doc_type, added.provenance) == (False, doc_type, None)


# 팀 데이터셋 형식의 hold 라벨과 excluded


def test_hold_label_takes_out_the_matching_prediction(run):
    result = run(
        [answer("i1", anchor=sentence(2), expected="hold")],
        [prediction(anchor=sentence(2)), prediction(anchor=sentence(3), outcome="hold")],
    )
    assert cases(result) == [Case(COMPLIANT, HOLD)]
    assert result.hold_label == 1


def test_hold_label_takes_out_every_overlapping_prediction(run):
    result = run(
        [answer("i1", anchor=within(0, 50), expected="hold")],
        [prediction(anchor=within(0, 10)), prediction(anchor=within(20, 30))],
    )
    assert (cases(result), result.hold_label) == ([], 2)


def test_prediction_over_two_hold_labels_is_taken_out_once(run):
    result = run(
        [
            answer("i1", anchor=within(0, 5), expected="hold"),
            answer("i2", anchor=within(5, 10), expected="hold"),
        ],
        [prediction(anchor=within(0, 10))],
    )
    assert (cases(result), result.hold_label) == ([], 1)


def test_hold_label_keeps_the_min_iou_of_the_scope(run):
    result = run(
        [answer("i1", "FMT-04", span(0, 10), expected="hold")],
        [prediction("FMT-04", span(0, 4))],
        covered=("FMT-04",),
    )
    assert cases(result) == [Case(COMPLIANT, VIOLATION)]
    assert result.hold_label == 0


def test_hold_label_does_not_take_a_prediction_from_a_real_answer(run, catalog):
    result = run(
        [answer("i1", "FMT-04", span(0, 10)), answer("i2", "FMT-04", span(0, 9), expected="hold")],
        [prediction("FMT-04", span(0, 10))],
        covered=("FMT-04",),
    )
    assert cases(result) == [Case(VIOLATION, VIOLATION)]
    assert result.hold_label == 0


def test_unmatched_hold_label_is_not_scored(run):
    result = run([answer("i1", expected="hold")], [])
    assert (cases(result), result.hold_label) == ([], 0)


@pytest.fixture
def run_excluded(tmp_path, catalog):
    def run(answers, predictions, excluded, covered=("FMT-04", "CON-01", "STR-03")):
        rows = [coverage(list(covered), excluded=excluded)]
        found = load_answers(tmp_path, catalog, answers, rows)
        return score(labels(found), load_predictions(tmp_path, catalog, predictions), catalog, CATEGORIES)

    return run


@pytest.mark.parametrize("rules", [["*"], ["FMT-04"]])
def test_excluded_block_takes_out_answers_and_predictions(run_excluded, rules):
    result = run_excluded(
        [answer("i1", "FMT-04", span(0, 5, "blk9"))],
        [prediction("FMT-04", span(0, 5, "blk9")), prediction("FMT-04", span(0, 5))],
        [{"block_id": "blk9", "rules": rules}],
    )
    assert cases(result) == [Case(COMPLIANT, VIOLATION)]
    assert (result.excluded_answers, result.excluded_predictions) == (1, 1)


def test_excluded_rule_list_leaves_other_rules(run_excluded):
    result = run_excluded(
        [answer("i1", "FMT-04", span(0, 5, "blk9"))], [], [{"block_id": "blk9", "rules": ["CON-01"]}]
    )
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]
    assert result.excluded_answers == 0


def test_span_set_touching_an_excluded_block_is_taken_out(run_excluded):
    anchor = {"spans": [span(0, 5), span(0, 5, "blk9")]}
    result = run_excluded([answer("i1", "CON-01", anchor)], [], [{"block_id": "blk9", "rules": ["*"]}])
    assert (cases(result), result.excluded_answers) == ([], 1)


def test_excluded_block_takes_out_block_scope_labels(run_excluded):
    result = run_excluded(
        [answer("i1", "STR-01", {"block_id": "blk9"}), answer("i2", "STR-01", {"block_id": "blk1"})],
        [prediction("STR-01", {"block_id": "blk9"})],
        [{"block_id": "blk9", "rules": ["*"]}],
        covered=("STR-01",),
    )
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]
    assert (result.excluded_answers, result.excluded_predictions) == (1, 1)


def test_document_scope_is_not_inside_an_excluded_block(run_excluded):
    result = run_excluded([answer("i1", "STR-03", {})], [], [{"block_id": "blk9", "rules": ["*"]}])
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]


def test_excluded_block_takes_out_sentence_positions(run_excluded):
    result = run_excluded(
        [answer("i1", "FMT-01", sentence(1, "blk9"))],
        [prediction("FMT-01", sentence(1, "blk9")), prediction("FMT-01", sentence(2))],
        [{"block_id": "blk9", "rules": ["*"]}],
        covered=("FMT-01",),
    )
    assert cases(result) == [Case(COMPLIANT, VIOLATION)]
    assert (result.excluded_answers, result.excluded_predictions) == (1, 1)


def test_section_position_is_not_inside_an_excluded_block(run_excluded):
    section = {"section_id": "sec1"}
    result = run_excluded(
        [answer("i1", "STR-07", section)], [], [{"block_id": "blk9", "rules": ["*"]}], covered=("STR-07",)
    )
    assert cases(result) == [Case(VIOLATION, COMPLIANT)]
