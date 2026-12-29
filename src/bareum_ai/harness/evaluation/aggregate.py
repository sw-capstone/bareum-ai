"""전체 지표와 세부 표."""

from collections.abc import Callable, Sequence
from fractions import Fraction

from bareum_ai.harness.metrics import HOLD, Metrics, Ratio, compute_metrics

from .scoring import Score, Scored

_HOLD_RATES = ("hold_hit_rate", "over_hold_rate")
_METRICS = ("precision", "recall", "f1", "false_positive_rate", *_HOLD_RATES)
_EXPECTED_LABELS = ("violation", "compliant", "should_hold")  # 지금 정답 형식에는 should_hold가 없다
_GROUP_METRICS = ("precision", "recall")


def aggregate(score: Score) -> dict:
    cases = score.cases
    by_group = _group_table(cases, score.groups)
    return {
        "overall": _metrics(cases),
        "group_average": _group_average(by_group),
        "by_group": by_group,
        "by_rule": _table(cases, lambda s: s.rule.rule_id),
        "by_axis": _table(cases, lambda s: s.rule.axis),
        "by_doc_type": _table(cases, lambda s: s.doc_type),
        "by_provenance": _provenance_table(cases),
        "by_judgment": _table(cases, lambda s: s.rule.judgment),
        "by_hold_reason": _hold_reasons(cases),
        "article_check": {
            "discard": score.discard,
            "exposed_unlisted_citation": score.exposed_unlisted_citation,
            "exposed_name_only_citation": score.exposed_name_only_citation,
        },
        "not_executable": {
            "count": score.not_executable,
            "with_answer": score.not_executable_with_answer,
        },
        "suppressed": {"count": score.suppressed},
        "out_of_coverage": {"count": score.out_of_coverage},
        "hold_label": {"count": score.hold_label},
        "excluded": {"answers": score.excluded_answers, "predictions": score.excluded_predictions},
    }


def _metrics(cases: Sequence[Scored]) -> dict:
    everything = compute_metrics(s.case for s in cases)
    # 판단보류율 두 방향은 judgment: model 규칙만 분모에 넣는다
    model_only = compute_metrics(s.case for s in cases if s.rule.judgment == "model")
    return {name: _ratio(_pick(name, everything, model_only)) for name in _METRICS}


def _pick(name: str, everything: Metrics, model_only: Metrics) -> Ratio:
    return getattr(model_only if name in _HOLD_RATES else everything, name)


def _ratio(ratio: Ratio) -> dict | None:
    if ratio.denominator == 0:
        return None
    return {"numerator": ratio.numerator, "denominator": ratio.denominator}


def _table(cases: Sequence[Scored], key: Callable[[Scored], str]) -> dict:
    return {
        value: _metrics([s for s in cases if key(s) == value])
        for value in sorted({key(s) for s in cases})
    }


def _group_table(cases: Sequence[Scored], groups: set[str]) -> dict:
    """보고서 쌍(A/B 원본과 주입 사본을 합친 group_id)별 지표. Case가 없는 쌍도 넣는다."""
    table = {}
    for group_id in sorted(groups):
        metrics = _metrics([s for s in cases if s.group_id == group_id])
        table[group_id] = {name: metrics[name] for name in _GROUP_METRICS}
    return table


def _group_average(by_group: dict) -> dict:
    """쌍마다 같은 비중의 평균. 사본이 많은 보고서가 합산 지표를 좌우하는지 보기 위한 값이다.

    값이 없는(분모 0) 쌍은 지표마다 따로 빼고, 포함한 수와 뺀 수를 함께 적는다.
    """
    average = {}
    for name in _GROUP_METRICS:
        values = [
            Fraction(row[name]["numerator"], row[name]["denominator"])
            for row in by_group.values()
            if row[name] is not None
        ]
        average[name] = {
            "mean": float(sum(values) / len(values)) if values else None,
            "groups": len(values),
            "null_groups": len(by_group) - len(values),
        }
    return average


def _provenance_table(cases: Sequence[Scored]) -> dict:
    """위반 정답을 찾았는지(재현율)만 낸다. 정답 없이 추가한 Case에는 provenance가 없어
    정밀도처럼 그 Case가 들어가는 비율은 provenance별로 나눌 수 없다.
    """
    answered = [s for s in cases if s.provenance is not None]
    return {
        value: {"recall": metrics["recall"]}
        for value, metrics in _table(answered, lambda s: s.provenance).items()
    }


def _hold_reasons(cases: Sequence[Scored]) -> dict:
    found = {}
    for s in cases:
        if s.case.predicted != HOLD:
            continue
        entry = found.setdefault(
            s.hold_reason, {"count": 0, "expected": dict.fromkeys(_EXPECTED_LABELS, 0)}
        )
        entry["count"] += 1
        entry["expected"][s.case.expected] += 1
    return dict(sorted(found.items()))
