"""매칭 결과를 metrics.Case와 건수로 바꾼다."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from bareum_ai.harness.metrics import COMPLIANT, HOLD, VIOLATION, Case

from .catalog import Catalog, Rule
from .errors import InputError
from .inputs import Answer, Coverage, Exclusion, Prediction
from .matching import Matching, match, same_place

# 매칭된 예측의 outcome -> Case.predicted. not_executable은 Case를 만들지 않는다.
_PREDICTED = {"violation": VIOLATION, "hold": HOLD, "discard": COMPLIANT}


@dataclass(frozen=True)
class Scored:
    case: Case
    rule: Rule
    doc_type: str  # manifest category
    provenance: str | None  # None: 정답 없는 예측에서 추가한 Case
    hold_reason: str | None
    from_answer: bool
    group_id: str


@dataclass(frozen=True)
class Labels:
    answers: Sequence[Answer]
    holds: Sequence[Answer]  # kind hold: 맞는 예측을 채점에서 뺀다
    coverage: Sequence[Coverage]
    excluded: Sequence[Exclusion]


@dataclass
class Score:
    cases: list[Scored] = field(default_factory=list)
    groups: set[str] = field(default_factory=set)  # 채점 대상 보고서 쌍(group_id)
    not_executable: int = 0
    not_executable_with_answer: int = 0
    suppressed: int = 0
    out_of_coverage: int = 0
    discard: int = 0
    exposed_unlisted_citation: int = 0
    exposed_name_only_citation: int = 0
    hold_label: int = 0
    excluded_answers: int = 0
    excluded_predictions: int = 0


def score(
    labels: Labels, predictions: Sequence[Prediction], catalog: Catalog, doc_types: Mapping[str, str]
) -> Score:
    """doc_types는 group_id -> manifest category."""
    coverage = labels.coverage
    result = Score(groups={item.doc[0] for item in (*labels.answers, *coverage)})
    _count_predictions(predictions, result)
    _check_suppression_applied(predictions, catalog)
    excluded = {
        id(item)
        for item in _excluded(labels.excluded, (*labels.answers, *labels.holds, *predictions), catalog)
    }
    answers = [a for a in labels.answers if id(a) not in excluded]
    holds = [h for h in labels.holds if id(h) not in excluded]
    kept = [p for p in predictions if id(p) not in excluded]
    result.excluded_answers = len(labels.answers) - len(answers)
    result.excluded_predictions = len(predictions) - len(kept)
    matching = match(answers, kept, catalog)

    for a, p in matching.pairs:
        if p.outcome == "not_executable":
            result.not_executable_with_answer += 1
        else:
            _add_answered(result, a, catalog, doc_types, _PREDICTED[p.outcome], p.hold_reason)
    suppressors = _correct_violations(matching)
    for a in matching.unmatched_answers:
        if any(_suppresses(p, a, catalog) for p in suppressors.get(a.instance_id, ())):
            result.suppressed += 1
        else:
            _add_answered(result, a, catalog, doc_types, COMPLIANT, None)

    # 정답과 맞지 않은 위반·보류 예측 중 hold 라벨과 맞는 것은 채점하지 않는다.
    # hold 라벨은 개수를 세지 않으므로 1:1로 맞추지 않고 겹치는 예측을 모두 뺀다.
    leftover = [p for p in matching.unmatched_predictions if p.outcome in ("violation", "hold")]
    held = _held(holds, leftover, catalog)
    result.hold_label = len(held)

    covered = defaultdict(set)
    for c in coverage:
        covered[c.instance_id].update(c.rules)
    for p in leftover:  # discard, not_executable은 건수에만 포함한다
        if id(p) in held:
            continue
        if p.rule_id not in covered.get(p.instance_id, ()):
            result.out_of_coverage += 1
            continue
        result.cases.append(
            Scored(
                Case(COMPLIANT, _PREDICTED[p.outcome]),
                catalog.rules[p.rule_id],
                doc_types[p.doc[0]],
                None,
                p.hold_reason,
                from_answer=False,
                group_id=p.doc[0],
            )
        )
    return result


def _add_answered(
    result: Score,
    answer: Answer,
    catalog: Catalog,
    doc_types: Mapping[str, str],
    predicted: str,
    hold_reason: str | None,
) -> None:
    result.cases.append(
        Scored(
            Case(answer.expected, predicted),
            catalog.rules[answer.rule_id],
            doc_types[answer.doc[0]],
            answer.provenance,
            hold_reason,
            from_answer=True,
            group_id=answer.doc[0],
        )
    )


def _count_predictions(predictions: Sequence[Prediction], result: Score) -> None:
    """정답·라벨링 범위와 무관한 건수."""
    for p in predictions:
        result.discard += p.outcome == "discard"
        result.not_executable += p.outcome == "not_executable"
        if p.outcome != "violation":
            continue  # 노출된 판정만 조문 인용을 센다
        result.exposed_unlisted_citation += any(
            i is not None and i not in p.candidates for i in p.article_ids
        )
        result.exposed_name_only_citation += None in p.article_ids


def _held(holds: Sequence[Answer], predictions: Sequence[Prediction], catalog: Catalog) -> set:
    """hold 라벨 중 하나라도 매칭 기준을 만족하는 예측의 id."""
    by_rule = defaultdict(list)
    for h in holds:
        by_rule[h.instance_id, h.rule_id].append(h)
    return {
        id(p)
        for p in predictions
        if any(
            same_place(p.rule_id, h.anchor, p.anchor, catalog)
            for h in by_rule.get((p.instance_id, p.rule_id), ())
        )
    }


def _suppresses(source: Prediction, target: Answer | Prediction, catalog: Catalog) -> bool:
    """source가 보고한 위반이 target을 억제하는지. 위치는 매칭과 같은 기준으로 본다."""
    rule = catalog.rules[source.rule_id]
    return (
        target.rule_id in rule.suppresses
        and source.instance_id == target.instance_id
        and rule.scope == catalog.rules[target.rule_id].scope
        and same_place(target.rule_id, source.anchor, target.anchor, catalog)
    )


def _check_suppression_applied(predictions: Sequence[Prediction], catalog: Catalog) -> None:
    """억제(suppresses)는 검사기 몫이다(rules.yaml R10). 보고한 위반이 같은 위치에서 억제하는
    규칙의 예측이 남아 있으면 입력 오류다. 정답과 맞는지는 보지 않는다.
    """
    violations = defaultdict(list)
    for p in predictions:
        if p.outcome == "violation":
            violations[p.instance_id].append(p)
    for p in predictions:
        if any(_suppresses(source, p, catalog) for source in violations.get(p.instance_id, ())):
            raise InputError(f"{p.source}: suppresses로 억제됐어야 할 {p.rule_id} 예측이 남아 있습니다")


def _correct_violations(matching: Matching) -> dict:
    """문서 -> 위반 정답과 맞은 위반 예측. 이 예측의 억제만 인정한다.

    억제하는 쪽이 오탐이면(또는 라벨이 없어 확인할 수 없으면) 억제된 규칙의 정답은 그대로 채점한다.
    그렇지 않으면 잘못된 지적이 진짜 위반의 놓침을 가린다.
    """
    found = defaultdict(list)
    for a, p in matching.pairs:
        if a.expected == VIOLATION and p.outcome == "violation":
            found[p.instance_id].append(p)
    return found


def _excluded(exclusions: Sequence[Exclusion], items: Sequence, catalog: Catalog) -> list:
    """excluded 블록에 걸리는 라벨·예측. 블록 위치가 없는 섹션·문서 범위는 빼지 않는다."""
    by_instance = defaultdict(list)
    for e in exclusions:
        by_instance[e.instance_id].append(e)
    found = []
    for item in items:
        rules = [e for e in by_instance.get(item.instance_id, ()) if e.covers(item.rule_id)]
        if not rules:
            continue
        scope = catalog.rules[item.rule_id].scope
        if scope in ("section", "document"):
            continue
        blocks = {item.anchor.unit_id} if scope == "block" else {s.block_id for s in item.anchor.spans}
        if blocks & {e.block_id for e in rules}:
            found.append(item)
    return found
