import pytest

from bareum_ai.harness.evaluation.catalog import load_catalog
from bareum_ai.harness.evaluation.errors import AmbiguousTieError
from bareum_ai.harness.evaluation.matching import match
from eval_helpers import (
    CLEAN_GROUP,
    answer,
    load_answers,
    load_predictions,
    prediction,
    sentence,
    span,
)


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture
def run(tmp_path, catalog):
    def run(answers, predictions):
        found = load_answers(tmp_path, catalog, answers)
        return match(found.answers, load_predictions(tmp_path, catalog, predictions), catalog)

    return run


def pairs(result) -> list[tuple[str, str]]:
    return sorted((a.label_id, p.source.split(":")[1]) for a, p in result.pairs)


def leftovers(result) -> tuple[list[str], list[str]]:
    return (
        sorted(a.label_id for a in result.unmatched_answers),
        sorted(p.source.split(":")[1] for p in result.unmatched_predictions),
    )


def fmt04(label_id, start, end, **over):
    return answer(label_id, "FMT-04", span(start, end), **over)


def predicted_span(start, end, outcome="violation", **over):
    return prediction("FMT-04", span(start, end), outcome, **over)


@pytest.mark.parametrize(
    ("rule_id", "anchor", "other"),
    [
        ("STR-01", {"block_id": "b1"}, {"block_id": "b2"}),
        ("STR-07", {"section_id": "c1"}, {"section_id": "c2"}),
    ],
)
def test_unit_scopes_match_only_the_same_id(run, rule_id, anchor, other):
    result = run(
        [answer("i1", rule_id, anchor)],
        [prediction(rule_id, other), prediction(rule_id, anchor)],
    )
    assert pairs(result) == [("i1", "2")]
    assert leftovers(result) == ([], ["1"])


def test_sentence_scope_matches_any_overlap_in_the_same_block(run):
    # 라벨은 위반 표현만, 예측은 문장 전체를 잡는다. IoU가 0.5보다 작아도 겹치면 맞는다.
    result = run(
        [answer("i1", "FMT-01", {"spans": [span(10, 15)]})],
        [
            prediction("FMT-01", {"spans": [span(10, 15, "blk2")]}),
            prediction("FMT-01", {"spans": [span(15, 60)]}),
            prediction("FMT-01", {"spans": [span(0, 50)]}),
        ],
    )
    assert pairs(result) == [("i1", "3")]
    assert leftovers(result) == ([], ["1", "2"])


def test_document_scope_matches_by_rule_and_document(run):
    result = run([answer("i1", "STR-03", {})], [prediction("STR-03", {})])
    assert pairs(result) == [("i1", "1")]


@pytest.mark.parametrize(
    "over",
    [{"rule_id": "FMT-03"}, {"group_id": CLEAN_GROUP}, {"instance_id": "inj:1"}],
)
def test_matching_stays_inside_rule_and_document(run, over):
    result = run([answer("i1")], [prediction(**over)])
    assert pairs(result) == []
    assert leftovers(result) == (["i1"], ["1"])


def test_original_and_injected_copy_are_matched_separately(run):
    result = run(
        [answer("original"), answer("copy", instance_id="inj:1")],
        [prediction(instance_id="inj:1")],
    )
    assert pairs(result) == [("copy", "1")]
    assert leftovers(result) == (["original"], [])


def test_every_outcome_takes_part_in_matching(run):
    answers = [answer(f"i{n}", anchor=sentence(n)) for n in range(4)]
    outcomes = ["violation", "hold", "discard", "not_executable"]
    result = run(answers, [prediction(anchor=sentence(n), outcome=o) for n, o in enumerate(outcomes)])
    assert len(result.pairs) == 4


@pytest.mark.parametrize(
    ("start", "end", "matched"),
    [
        (0, 10, True),  # IoU 1
        (0, 5, True),  # IoU 5/10 = 기준값
        (0, 4, False),  # IoU 4/10
        (5, 15, False),  # IoU 5/15
        (10, 20, False),  # 겹치지 않음
    ],
)
def test_char_overlap_needs_min_iou(run, start, end, matched):
    result = run([fmt04("i1", 0, 10)], [predicted_span(start, end)])
    assert bool(result.pairs) is matched


def test_char_overlap_stays_inside_one_block(run):
    result = run([fmt04("i1", 0, 10)], [prediction("FMT-04", span(0, 10, "blk2"))])
    assert result.pairs == ()


def test_span_matching_is_one_to_one_by_highest_iou(run):
    result = run(
        [fmt04("i1", 0, 10)],
        [predicted_span(0, 8), predicted_span(0, 10), predicted_span(0, 9)],
    )
    assert pairs(result) == [("i1", "2")]
    assert leftovers(result) == ([], ["1", "3"])


def test_best_pair_is_assigned_first_even_if_it_leaves_another_unmatched(run):
    # (i2, 1)이 IoU 1이라 먼저 배정된다. 남은 2번 예측은 i1과 겹치지 않는다.
    result = run(
        [fmt04("i1", 0, 10), fmt04("i2", 4, 14)],
        [predicted_span(4, 14), predicted_span(8, 14)],
    )
    assert pairs(result) == [("i2", "1")]
    assert leftovers(result) == (["i1"], ["2"])


def test_identical_predictions_are_interchangeable(run):
    result = run([fmt04("i1", 0, 10)], [predicted_span(0, 10), predicted_span(0, 10)])
    assert len(result.pairs) == 1
    assert len(result.unmatched_predictions) == 1


@pytest.mark.parametrize(
    "predictions",
    [
        # 같은 구간, 다른 결과
        [predicted_span(0, 10), predicted_span(0, 10, "discard")],
        # 다른 구간, 같은 IoU
        [predicted_span(0, 8), predicted_span(2, 10)],
    ],
)
def test_tie_between_different_predictions_is_refused(run, predictions):
    with pytest.raises(AmbiguousTieError, match="IoU"):
        run([fmt04("i1", 0, 10)], predictions)


def test_tie_between_different_answers_is_refused(run):
    with pytest.raises(AmbiguousTieError, match="IoU"):
        run([fmt04("i1", 0, 10), fmt04("i2", 0, 10, expected="compliant")], [predicted_span(0, 10)])


def test_tie_between_answers_that_give_the_same_result_is_allowed(run):
    # 어느 쪽에 배정해도 맞춘 정답 하나, 놓친 정답 하나다.
    result = run([fmt04("i1", 0, 8), fmt04("i2", 2, 10)], [predicted_span(0, 10)])
    assert len(result.pairs) == 1
    assert len(result.unmatched_answers) == 1


@pytest.mark.parametrize("over", [{"expected": "compliant"}, {"provenance": "injection"}])
def test_tie_between_answers_with_different_values_is_refused(run, over):
    with pytest.raises(AmbiguousTieError, match="IoU"):
        run([fmt04("i1", 0, 8), fmt04("i2", 2, 10, **over)], [predicted_span(0, 10)])


def test_tie_that_changes_a_later_match_is_refused(run):
    # 예측 [0,10)을 i1에 주면 [4,12)가 i2와 맞고, i2에 주면 i1과는 기준에 못 미쳐 남는다.
    with pytest.raises(AmbiguousTieError, match="IoU"):
        run(
            [fmt04("i1", 0, 8), fmt04("i2", 2, 10)], [predicted_span(0, 10), predicted_span(4, 12)]
        )


def test_tie_between_answers_that_can_be_suppressed_is_refused(run):
    # FMT-01은 남은 정답의 위치에 따라 억제 여부가 달라질 수 있다.
    answers = [
        answer("i1", "FMT-01", {"spans": [span(0, 5)]}),
        answer("i2", "FMT-01", {"spans": [span(5, 10)]}),
    ]
    with pytest.raises(AmbiguousTieError, match="IoU"):
        run(answers, [prediction("FMT-01", {"spans": [span(0, 10)]})])


def test_tie_that_no_longer_matters_is_ignored(run):
    # i1은 IoU 1 쌍에 먼저 배정되므로, 낮은 IoU의 동점은 배정에 영향이 없다.
    result = run(
        [fmt04("i1", 0, 10)],
        [predicted_span(0, 10), predicted_span(0, 8), predicted_span(2, 10)],
    )
    assert pairs(result) == [("i1", "1")]


def span_set(*spans):
    return {"spans": list(spans)}


def con01(run, expected_spans, *predicted):
    return run(
        [answer("i1", "CON-01", span_set(*expected_spans))],
        [prediction("CON-01", span_set(*spans)) for spans in predicted],
    )


@pytest.mark.parametrize(
    ("predicted", "matched"),
    [
        ([span(0, 2), span(0, 10, "blk2")], True),  # 같은 묶음
        ([span(0, 10, "blk2")], True),  # 글자 10/12
        ([span(0, 2)], False),  # 글자 2/12. 구간 수로 세면 1/2이지만 글자 단위로 잰다
        ([span(0, 6, "blk2")], True),  # 글자 6/12 = 기준값
        ([span(0, 5, "blk2")], False),  # 글자 5/12
        ([span(0, 10, "blk3")], False),  # 다른 블록
    ],
)
def test_span_set_overlap_is_measured_over_characters(run, predicted, matched):
    result = con01(run, [span(0, 2), span(0, 10, "blk2")], predicted)
    assert bool(result.pairs) is matched


def test_overlapping_spans_count_each_character_once(run):
    # 겹친 구간을 두 번 세면 8/10, 합집합으로 세면 4/10이다.
    result = con01(run, [span(0, 10)], [span(0, 4), span(0, 4)])
    assert result.pairs == ()


def test_split_and_whole_spans_cover_the_same_characters(run):
    result = con01(run, [span(0, 10)], [span(0, 6), span(4, 10)])
    assert len(result.pairs) == 1


def test_span_sets_are_matched_one_to_one_by_highest_iou(run):
    result = con01(run, [span(0, 10)], [span(0, 8)], [span(0, 10)])
    assert pairs(result) == [("i1", "2")]
    assert leftovers(result) == ([], ["1"])


def test_tie_between_different_span_sets_is_refused(run):
    with pytest.raises(AmbiguousTieError, match="IoU"):
        con01(run, [span(0, 10)], [span(0, 8)], [span(2, 10)])


def test_span_set_rules_do_not_match_each_other(run):
    spans = span_set(span(0, 5), span(7, 9))
    result = run([answer("i1", "CON-01", spans)], [prediction("CON-02", spans)])
    assert leftovers(result) == (["i1"], ["1"])
