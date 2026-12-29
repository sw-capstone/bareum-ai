"""정답과 예측을 scope_policy에 따라 1:1로 맞춘다."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, groupby

from .catalog import Catalog
from .errors import AmbiguousTieError
from .inputs import Anchor, Answer, Prediction, Span

# 매칭, Case 변환, 억제 처리(설계 3절)가 바뀌어 같은 입력의 숫자가 달라질 수 있으면 올린다.
# 결과의 meta에 남기며, 버전이 같은 결과끼리만 비교한다.
# 2: 팀 데이터셋 형식, 3: 문장 규칙 구간 겹침 매칭, 4: 억제·hold 위치를 매칭 기준으로 판단하고 동점 허용 확대
MATCHING_POLICY_VERSION = "4"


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


def same_place(rule_id: str, a: Anchor, b: Anchor, catalog: Catalog) -> bool:
    """두 위치가 rule_id의 scope_policy 매칭 기준을 만족하는지. 문서가 같은지는 보지 않는다."""
    if catalog.is_exact(rule_id):
        return a == b
    return _close_enough(_iou(a.spans, b.spans), _min_iou(rule_id, catalog))


def _min_iou(rule_id: str, catalog: Catalog) -> Fraction:
    policy = catalog.scope_policy[catalog.rules[rule_id].scope]
    return Fraction(str(policy.get("min_iou", 0)))


def _close_enough(iou: Fraction, min_iou: Fraction) -> bool:
    return iou > 0 and iou >= min_iou


def _assign(rule_id: str, answers: list, predictions: list, catalog: Catalog) -> list:
    """맞춘 (정답 위치, 예측 위치) 목록."""
    if not answers or not predictions:
        return []
    if catalog.is_exact(rule_id):
        by_anchor = {p.anchor: j for j, p in enumerate(predictions)}
        return [(i, by_anchor[a.anchor]) for i, a in enumerate(answers) if a.anchor in by_anchor]
    # 억제될 수 있는 규칙은 남는 정답의 위치에 따라 채점 여부가 달라진다
    suppressible = any(rule_id in rule.suppresses for rule in catalog.rules.values())
    return _greedy_by_iou(answers, predictions, _min_iou(rule_id, catalog), suppressible)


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


def _greedy_by_iou(
    answers: list, predictions: list, min_iou: Fraction, suppressible: bool
) -> list:
    """IoU가 높은 쌍부터 배정한다. 동점 선택에 따라 결과가 달라질 수 있으면 중단한다."""
    candidates = []
    for i, a in enumerate(answers):
        for j, p in enumerate(predictions):
            iou = _iou(a.anchor.spans, p.anchor.spans)
            if _close_enough(iou, min_iou):
                candidates.append((iou, i, j))
    candidates.sort(key=lambda c: -c[0])

    assigned, used_answers, used_predictions = [], set(), set()
    for _, level in groupby(candidates, key=lambda c: c[0]):
        open_pairs = [
            (i, j) for _, i, j in level if i not in used_answers and j not in used_predictions
        ]
        reachable = defaultdict(set)  # 정답 -> 아직 맞출 수 있는 (예측, IoU)
        for iou, i, j in candidates:
            if i not in used_answers and j not in used_predictions:
                reachable[i].add((j, iou))
        _refuse_ambiguous_tie(open_pairs, answers, predictions, reachable, suppressible)
        for i, j in open_pairs:
            if i not in used_answers and j not in used_predictions:
                assigned.append((i, j))
                used_answers.add(i)
                used_predictions.add(j)
    return assigned


def _refuse_ambiguous_tie(
    open_pairs: list, answers: list, predictions: list, reachable: dict, suppressible: bool
) -> None:
    def interchangeable(i: int, k: int) -> bool:
        """두 정답을 맞바꿔도 최종 집계가 같은지. 위치가 달라도 남은 예측과의 IoU가 모두 같으면
        이후 배정이 똑같이 이어지고, 억제 대상이 아니면 남은 쪽의 위치도 결과에 영향이 없다.
        """
        a, b = answers[i], answers[k]
        if (a.expected, a.provenance) != (b.expected, b.provenance):
            return False
        return a.anchor == b.anchor or (not suppressible and reachable[i] == reachable[k])

    for (i, j), (k, m) in combinations(open_pairs, 2):
        if i == k and _traits(predictions[j]) != _traits(predictions[m]):
            first, second = predictions[j], predictions[m]
        elif j == m and not interchangeable(i, k):
            first, second = answers[i], answers[k]
        else:
            continue
        raise AmbiguousTieError(
            f"IoU가 같은 후보 중 어느 쪽을 배정하느냐에 따라 결과가 달라집니다: "
            f"{first.source}, {second.source}"
        )


def _traits(item: Prediction) -> tuple:
    """결과 숫자에 영향을 주는 값. 모두 같으면 어느 쪽을 골라도 결과가 같다.

    남는 예측의 위치는 hold 라벨과 억제 판단에 쓰이므로 위치까지 같아야 한다.
    """
    return item.anchor, item.outcome, item.hold_reason
