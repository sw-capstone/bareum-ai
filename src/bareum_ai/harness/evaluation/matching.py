"""정답과 예측을 scope_policy에 따라 1:1로 맞춘다."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, groupby

from .catalog import Catalog
from .errors import AmbiguousTieError
from .inputs import Answer, Prediction, Span

# 매칭, Case 변환, 억제 처리(설계 3절)가 바뀌어 같은 입력의 숫자가 달라질 수 있으면 올린다.
# 결과의 meta에 남기며, 버전이 같은 결과끼리만 비교한다.
MATCHING_POLICY_VERSION = "3"  # 2: 팀 데이터셋 형식, 3: 문장 규칙 구간 겹침 매칭


@dataclass(frozen=True)
class Matching:
    pairs: tuple[tuple[Answer, Prediction], ...]
    unmatched_answers: tuple[Answer, ...]
    unmatched_predictions: tuple[Prediction, ...]


def match(
    answers: Sequence[Answer], predictions: Sequence[Prediction], catalog: Catalog
) -> Matching:
    """같은 rule_id·instance_id(입력 문서) 안에서 맞춘다. 위치가 같아야 하는 범위의 중복은 미리 걸러져 있어야 한다."""
    groups = defaultdict(lambda: ([], []))
    for a in answers:
        groups[a.rule_id, a.instance_id][0].append(a)
    for p in predictions:
        groups[p.rule_id, p.instance_id][1].append(p)

    pairs, unmatched_answers, unmatched_predictions = [], [], []
    for (rule_id, _), (found_answers, found_predictions) in groups.items():
        assigned = _assign(rule_id, found_answers, found_predictions, catalog)
        pairs.extend((found_answers[i], found_predictions[j]) for i, j in assigned)
        used_answers = {i for i, _ in assigned}
        used_predictions = {j for _, j in assigned}
        unmatched_answers.extend(a for i, a in enumerate(found_answers) if i not in used_answers)
        unmatched_predictions.extend(
            p for j, p in enumerate(found_predictions) if j not in used_predictions
        )
    return Matching(tuple(pairs), tuple(unmatched_answers), tuple(unmatched_predictions))


def _assign(rule_id: str, answers: list, predictions: list, catalog: Catalog) -> list:
    """맞춘 (정답 위치, 예측 위치) 목록."""
    if not answers or not predictions:
        return []
    if catalog.is_exact(rule_id):
        by_anchor = {p.anchor: j for j, p in enumerate(predictions)}
        return [(i, by_anchor[a.anchor]) for i, a in enumerate(answers) if a.anchor in by_anchor]
    policy = catalog.scope_policy[catalog.rules[rule_id].scope]
    return _greedy_by_iou(answers, predictions, Fraction(str(policy.get("min_iou", 0))))


def _iou(a: tuple[Span, ...], b: tuple[Span, ...]) -> Fraction:
    """두 구간 묶음이 덮는 (블록, 글자 위치)의 교집합 / 합집합. 구간 하나는 크기 1인 묶음이다."""
    left, right = _merged(a), _merged(b)
    shared = sum(
        max(0, min(x.end, y.end) - max(x.start, y.start))
        for x in left
        for y in right
        if x.block_id == y.block_id
    )
    return Fraction(shared, _length(left) + _length(right) - shared)


def _merged(spans: tuple[Span, ...]) -> list[Span]:
    """겹치거나 맞닿은 구간을 합쳐 글자를 한 번씩만 센다."""
    merged = []
    for span in sorted(spans):
        last = merged[-1] if merged else None
        if last and last.block_id == span.block_id and span.start <= last.end:
            merged[-1] = Span(last.block_id, last.start, max(last.end, span.end))
        else:
            merged.append(span)
    return merged


def _length(spans: list[Span]) -> int:
    return sum(s.end - s.start for s in spans)


def _greedy_by_iou(answers: list, predictions: list, min_iou: Fraction) -> list:
    """IoU가 높은 쌍부터 배정한다. 동점 선택에 따라 결과가 달라질 수 있으면 중단한다."""
    candidates = []
    for i, a in enumerate(answers):
        for j, p in enumerate(predictions):
            iou = _iou(a.anchor.spans, p.anchor.spans)
            if iou > 0 and iou >= min_iou:
                candidates.append((iou, i, j))
    candidates.sort(key=lambda c: -c[0])

    assigned, used_answers, used_predictions = [], set(), set()
    for _, level in groupby(candidates, key=lambda c: c[0]):
        open_pairs = [
            (i, j) for _, i, j in level if i not in used_answers and j not in used_predictions
        ]
        _refuse_ambiguous_tie(open_pairs, answers, predictions)
        for i, j in open_pairs:
            if i not in used_answers and j not in used_predictions:
                assigned.append((i, j))
                used_answers.add(i)
                used_predictions.add(j)
    return assigned


def _refuse_ambiguous_tie(open_pairs: list, answers: list, predictions: list) -> None:
    for (i, j), (k, m) in combinations(open_pairs, 2):
        if i == k and _traits(predictions[j]) != _traits(predictions[m]):
            first, second = predictions[j], predictions[m]
        elif j == m and _traits(answers[i]) != _traits(answers[k]):
            first, second = answers[i], answers[k]
        else:
            continue
        raise AmbiguousTieError(
            f"IoU가 같은 후보 중 어느 쪽을 배정하느냐에 따라 결과가 달라집니다: "
            f"{first.source}, {second.source}"
        )


def _traits(item: Answer | Prediction) -> tuple:
    """결과 숫자에 영향을 주는 값. 모두 같으면 어느 쪽을 골라도 결과가 같다."""
    if isinstance(item, Answer):
        return item.anchor, item.expected, item.provenance
    return item.anchor, item.outcome, item.hold_reason
