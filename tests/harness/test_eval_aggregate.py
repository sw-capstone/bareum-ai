import pytest

from bareum_ai.harness.evaluation.aggregate import aggregate
from bareum_ai.harness.evaluation.catalog import load_catalog
from bareum_ai.harness.evaluation.scoring import Score, Scored
from bareum_ai.harness.metrics import COMPLIANT, HOLD, SHOULD_HOLD, VIOLATION, Case


@pytest.fixture(scope="module")
def catalog():
    return load_catalog()


@pytest.fixture
def make(catalog):
    def make(rule_id, expected, predicted, *, doc_type="결과보고서", provenance="synthetic",
             hold_reason=None, from_answer=True, group="결과보고서/가"):
        return Scored(
            Case(expected, predicted),
            catalog.rules[rule_id],
            doc_type,
            provenance if from_answer else None,
            hold_reason,
            from_answer,
            group,
        )

    return make


def ratio(n, d):
    return {"numerator": n, "denominator": d}


@pytest.fixture
def answered(make):
    """FMT-01(rule): TP 1, FN 1. LAW-04(model): TP 1, 적중 보류 1, 과잉 보류 1."""
    return [
        make("FMT-01", VIOLATION, VIOLATION),
        make("FMT-01", VIOLATION, HOLD, hold_reason="limit", doc_type="계획보고서",
             provenance="human"),
        make("LAW-04", VIOLATION, VIOLATION),
        make("LAW-04", SHOULD_HOLD, HOLD, hold_reason="low_confidence"),
        make("LAW-04", COMPLIANT, HOLD, hold_reason="low_confidence", provenance="human"),
    ]


def test_overall_uses_all_rules_but_hold_rates_use_model_rules_only(answered):
    overall = aggregate(Score(cases=answered))["overall"]
    assert overall == {
        "precision": ratio(2, 2),
        "recall": ratio(2, 3),
        "f1": ratio(4, 5),
        "false_positive_rate": ratio(0, 2),
        "hold_hit_rate": ratio(1, 1),
        # FMT-01의 보류는 분모에도 분자에도 넣지 않는다
        "over_hold_rate": ratio(1, 2),
    }


def test_zero_denominator_is_null(answered):
    found = aggregate(Score(cases=answered))
    assert found["by_rule"]["FMT-01"]["hold_hit_rate"] is None
    assert found["by_rule"]["FMT-01"]["over_hold_rate"] is None


def test_detail_tables(answered):
    found = aggregate(Score(cases=answered))
    assert sorted(found["by_rule"]) == ["FMT-01", "LAW-04"]
    assert found["by_rule"]["FMT-01"]["recall"] == ratio(1, 2)
    assert sorted(found["by_axis"]) == ["FMT", "LAW"]
    assert sorted(found["by_judgment"]) == ["model", "rule"]
    assert found["by_judgment"]["model"]["over_hold_rate"] == ratio(1, 2)
    assert found["by_doc_type"]["계획보고서"]["recall"] == ratio(0, 1)
    assert found["by_provenance"]["human"]["recall"] == ratio(0, 1)
    assert found["by_provenance"]["synthetic"]["recall"] == ratio(2, 2)


def test_hold_reasons_are_counted_by_expected_label(answered):
    assert aggregate(Score(cases=answered))["by_hold_reason"] == {
        "limit": {"count": 1, "expected": {"violation": 1, "compliant": 0, "should_hold": 0}},
        "low_confidence": {
            "count": 2,
            "expected": {"violation": 0, "compliant": 1, "should_hold": 1},
        },
    }


def test_provenance_table_reports_recall_only(answered, make):
    added = make("FMT-01", COMPLIANT, VIOLATION, from_answer=False)
    found = aggregate(Score(cases=[*answered, added]))
    assert found["by_provenance"] == {
        "human": {"recall": ratio(0, 1)},
        "synthetic": {"recall": ratio(2, 2)},
    }
    # 추가한 Case는 다른 표에는 들어간다
    assert found["by_doc_type"]["결과보고서"]["precision"] == ratio(2, 3)


def test_provenance_without_violation_answers_has_no_recall(make):
    found = aggregate(Score(cases=[make("FMT-01", COMPLIANT, VIOLATION, provenance="human")]))
    assert found["by_provenance"] == {"human": {"recall": None}}


def test_group_average_weighs_each_report_pair_equally(make):
    # 가: TP 1, FN 1. 나: 사본이 많아 FP 3. 다: Case가 없다.
    cases = [
        make("FMT-01", VIOLATION, VIOLATION, group="가"),
        make("FMT-01", VIOLATION, COMPLIANT, group="가"),
        *[make("FMT-01", COMPLIANT, VIOLATION, group="나") for _ in range(3)],
    ]
    found = aggregate(Score(cases=cases, groups={"가", "나", "다"}))
    assert found["overall"]["precision"] == ratio(1, 4)
    # null인 쌍은 지표마다 따로 빼고 수를 적는다
    assert found["group_average"] == {
        "precision": {"mean": 0.5, "groups": 2, "null_groups": 1},
        "recall": {"mean": 0.5, "groups": 1, "null_groups": 2},
    }
    assert found["by_group"] == {
        "가": {"precision": ratio(1, 1), "recall": ratio(1, 2)},
        "나": {"precision": ratio(0, 3), "recall": None},
        "다": {"precision": None, "recall": None},
    }


def test_group_average_without_any_value_is_null():
    found = aggregate(Score(groups={"가"}))
    assert found["group_average"]["precision"] == {"mean": None, "groups": 0, "null_groups": 1}


def test_counts_are_reported(answered):
    found = aggregate(
        Score(
            cases=answered,
            not_executable=3,
            not_executable_with_answer=1,
            suppressed=2,
            out_of_coverage=4,
            discard=5,
            exposed_unlisted_citation=6,
            exposed_name_only_citation=7,
            hold_label=8,
            excluded_answers=9,
            excluded_predictions=10,
        )
    )
    assert found["hold_label"] == {"count": 8}
    assert found["excluded"] == {"answers": 9, "predictions": 10}
    assert found["not_executable"] == {"count": 3, "with_answer": 1}
    assert found["suppressed"] == {"count": 2}
    assert found["out_of_coverage"] == {"count": 4}
    assert found["article_check"] == {
        "discard": 5,
        "exposed_unlisted_citation": 6,
        "exposed_name_only_citation": 7,
    }
