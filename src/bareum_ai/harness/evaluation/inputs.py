"""정답·예측·실행 기록 파일을 읽고 형식을 확인한다.

정답 파일은 팀 데이터셋 형식이다. 한 줄이 입력 문서 하나이고 라벨은 items[]에 있다.
파일의 필드 이름은 이 모듈만 알고, 다른 모듈은 여기서 만드는 객체만 쓴다. 정의에 없는 필드는 무시한다.

위치는 규칙 범위를 따른다. 문장·구간 규칙은 spans, 블록은 block_id(없으면 한 블록 안의 spans),
섹션은 section_id, 문서 범위는 위치 없음이다.
출처는 라벨 origin으로 나눈다. 원문 위반 경로는 natural, 주입은 injection:{method}, 값이 없으면 unknown이다.

instance_id는 입력 문서 하나(원본 또는 주입 사본)를 가리킨다. 원본과 주입 사본은 group_id와
variant가 같으므로 매칭은 instance_id로 하고, group_id·variant는 분할 판정과 묶음 평균에 쓴다.
"""

import hashlib
import json
import math
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .catalog import Catalog
from .errors import InputError

# 라벨 kind -> 채점 정답. hold는 정답이 아니라 그 규칙·위치의 예측을 채점에서 빼는 라벨이다.
KINDS = {"violation": "violation", "boundary_normal": "compliant", "hold": "hold"}
SPAN_BASIS = "block.text"
UNKNOWN_PROVENANCE = "unknown"
# 라벨을 만든 경로만 다르고 모두 원문 위반이다
NATURAL_ORIGINS = ("auto", "agent", "structure", "v8", "reviewer")
NATURAL_PROVENANCE = "natural"
RUN_STATUSES = ("completed", "failed")
OUTCOMES = ("violation", "hold", "discard", "not_executable")
# 하네스 재설계의 hold_reason 목록
HOLD_REASONS = (
    "no_evidence",
    "unlabeled_move",
    "low_confidence",
    "schema_fail",
    "verification_downgrade",
    "limit",
)

_UNIT_KEYS = {"block": "block_id", "section": "section_id"}

DocKey = tuple[str, str]  # (NFC group_id, variant)


@dataclass(frozen=True, order=True)
class Span:
    block_id: str
    start: int
    end: int


@dataclass(frozen=True)
class Anchor:
    """블록·섹션은 unit_id, 문장·구간은 spans를 쓴다. 문서 범위는 둘 다 비어 있다."""

    unit_id: str | None = None
    spans: tuple[Span, ...] = ()


@dataclass(frozen=True)
class Answer:
    label_id: str
    instance_id: str
    rule_id: str
    doc: DocKey
    parsed_sha256: str
    anchor: Anchor
    expected: str  # violation, compliant, hold(채점 제외 라벨)
    provenance: str  # 라벨 origin, 주입이면 origin:method, 없으면 unknown
    source: str


@dataclass(frozen=True)
class Exclusion:
    """채점 제외 영역. rules가 None이면 그 블록의 모든 규칙이다."""

    instance_id: str
    block_id: str
    rules: frozenset[str] | None
    source: str

    def covers(self, rule_id: str) -> bool:
        return self.rules is None or rule_id in self.rules


@dataclass(frozen=True)
class Coverage:
    instance_id: str
    doc: DocKey
    parsed_sha256: str
    rules: frozenset[str]
    source: str


@dataclass(frozen=True)
class Prediction:
    instance_id: str
    rule_id: str
    doc: DocKey
    parsed_sha256: str
    anchor: Anchor
    outcome: str
    hold_reason: str | None
    article_ids: tuple[str | None, ...]
    candidates: frozenset[str]
    score: float | None
    source: str


@dataclass(frozen=True)
class RunRecord:
    """문서 하나의 실행 기록. 완료 기록이 있어야 '예측 없음'을 compliant로 본다."""

    instance_id: str
    doc: DocKey
    parsed_sha256: str
    status: str
    elapsed_ms: float
    source: str


@dataclass(frozen=True)
class AnswerSet:
    name: str
    answers: tuple[Answer, ...]  # kind hold 라벨은 holds에 따로 둔다
    holds: tuple[Answer, ...]
    coverage: tuple[Coverage, ...]  # 문서마다 하나(checked_rules)
    excluded: tuple[Exclusion, ...]
    sha256: dict[str, str]  # 파일 이름 -> 읽은 바이트의 해시


@dataclass(frozen=True)
class Rows:
    rows: tuple
    sha256: str


def read_answer_set(path: Path, catalog: Catalog) -> AnswerSet:
    text, digest = _read(path)
    labels, coverage, excluded = [], [], []
    for row, where in _lines(text, path.name):
        document = _document(row, where, catalog)
        if any(c.instance_id == document.instance_id for c in coverage):
            raise InputError(f"{where}: 같은 instance_id의 문서가 두 번 있습니다")
        coverage.append(document)
        excluded.extend(_exclusions(row, document, where, catalog))
        labels.extend(_items(row, document, where, catalog))
    if not coverage:
        raise InputError(f"{path.name}: 문서가 한 건도 없습니다")
    return AnswerSet(
        path.stem,
        tuple(a for a in labels if a.expected != "hold"),
        tuple(a for a in labels if a.expected == "hold"),
        tuple(coverage),
        tuple(excluded),
        {path.name: digest},
    )


def _document(row: dict, where: str, catalog: Catalog) -> Coverage:
    snapshot = row.get("snapshot")
    if not isinstance(snapshot, dict):
        raise InputError(f"{where}: snapshot은 객체여야 합니다")
    if row.get("span_basis", SPAN_BASIS) != SPAN_BASIS:
        raise InputError(f"{where}: span_basis는 {SPAN_BASIS}여야 합니다: {row['span_basis']!r}")
    rules = row.get("checked_rules")
    if not isinstance(rules, list):
        raise InputError(f"{where}: checked_rules는 목록이어야 합니다")
    return Coverage(
        instance_id=_text(row, "instance_id", where),
        doc=_doc(row, where),
        parsed_sha256=_text(snapshot, "parsed_content_sha256", f"{where} snapshot"),
        rules=frozenset(_rule_id(r, catalog, where) for r in rules),
        source=where,
    )


def _exclusions(row: dict, document: Coverage, where: str, catalog: Catalog) -> Iterator[Exclusion]:
    entries = row.get("excluded", [])
    if not isinstance(entries, list):
        raise InputError(f"{where}: excluded는 목록이어야 합니다")
    for number, entry in enumerate(entries, start=1):
        at = f"{where} excluded[{number}]"
        if not isinstance(entry, dict):
            raise InputError(f"{at}: 객체여야 합니다")
        rules = entry.get("rules")
        if not isinstance(rules, list) or not rules:
            raise InputError(f"{at}: rules는 비어 있지 않은 목록이어야 합니다")
        yield Exclusion(
            instance_id=document.instance_id,
            block_id=_text(entry, "block_id", at),
            rules=None if "*" in rules else frozenset(_rule_id(r, catalog, at) for r in rules),
            source=at,
        )


def _items(row: dict, document: Coverage, where: str, catalog: Catalog) -> Iterator[Answer]:
    items = row.get("items")
    if not isinstance(items, list):
        raise InputError(f"{where}: items는 목록이어야 합니다")
    method = _injection_method(row, where)
    for number, item in enumerate(items, start=1):
        at = f"{where} items[{number}]"
        if not isinstance(item, dict):
            raise InputError(f"{at}: 객체여야 합니다")
        rule_id = _rule_id(_text(item, "rule_id", at), catalog, at)
        yield Answer(
            label_id=_text(item, "label_id", at),
            instance_id=document.instance_id,
            rule_id=rule_id,
            doc=document.doc,
            parsed_sha256=document.parsed_sha256,
            anchor=_item_anchor(item, rule_id, catalog, at),
            expected=KINDS[_choice(item, "kind", tuple(KINDS), at)],
            provenance=_provenance(item, method, at),
            source=at,
        )


def _injection_method(row: dict, where: str) -> str | None:
    injection = row.get("injection")
    if injection is None:
        return None
    if not isinstance(injection, dict):
        raise InputError(f"{where}: injection은 객체여야 합니다")
    method = injection.get("method")
    if method is not None and (not isinstance(method, str) or not method):
        raise InputError(f"{where}: injection.method는 빈 값이 아닌 문자열이어야 합니다")
    return method


def _provenance(item: dict, document_method: str | None, where: str) -> str:
    """라벨 origin으로 나눈다. 없는 값을 다른 출처로 채우지 않고, 모르는 값은 멈춘다."""
    origin = item.get("origin")
    if origin is None:
        return UNKNOWN_PROVENANCE
    if not isinstance(origin, str) or not origin:
        raise InputError(f"{where}: origin은 빈 값이 아닌 문자열이어야 합니다")
    if origin in NATURAL_ORIGINS:
        return NATURAL_PROVENANCE
    if origin != "injection":
        raise InputError(f"{where}: 알 수 없는 origin입니다: {origin!r}")
    method = _injection_method(item, where) or document_method
    return f"injection:{method}" if method else f"injection:{UNKNOWN_PROVENANCE}"


def _item_anchor(item: dict, rule_id: str, catalog: Catalog, where: str) -> Anchor:
    """라벨 위치를 규칙 범위의 앵커로 바꾼다. 구간은 spans[], 단위 ID는 라벨의 필드다."""
    scope = catalog.rules[rule_id].scope
    spans = _item_spans(item, where)
    if scope == "document":
        return Anchor()
    if scope == "section":
        value = item.get("section_id")
        if not isinstance(value, str) or not value:
            raise InputError(f"{where}: section 범위 규칙 {rule_id}의 라벨에 section_id가 없습니다")
        return Anchor(unit_id=value)
    if scope == "block":
        value = item.get("block_id")
        if value is None and len({s.block_id for s in spans}) == 1:
            value = spans[0].block_id
        if not isinstance(value, str) or not value:
            raise InputError(f"{where}: block 범위 규칙 {rule_id}의 라벨에서 블록을 정할 수 없습니다")
        return Anchor(unit_id=value)
    if scope == "span_level" and len(spans) == 1:
        return Anchor(spans=spans)
    if scope in ("sentence", "multi_span") and spans:
        return Anchor(spans=tuple(sorted(spans)))
    raise InputError(f"{where}: spans가 {scope} 범위 형식이 아닙니다")


def _item_spans(item: dict, where: str) -> tuple[Span, ...]:
    raw = item.get("spans", [])
    if not isinstance(raw, list):
        raise InputError(f"{where}: spans는 목록이어야 합니다")
    spans = []
    for entry in raw:
        located = {k: v for k, v in entry.items() if k != "quote"} if isinstance(entry, dict) else entry
        span = _span(located)
        if span is None:
            raise InputError(f"{where}: spans 항목은 block_id와 0 <= start < end 정수여야 합니다: {entry!r}")
        spans.append(span)
    return tuple(spans)


def read_predictions(path: Path, catalog: Catalog) -> Rows:
    text, digest = _read(path)
    rows = tuple(_prediction(row, where, catalog) for row, where in _lines(text, path.name))
    return Rows(rows, digest)


def read_run_log(path: Path) -> Rows:
    text, digest = _read(path)
    rows = {}
    for row, where in _lines(text, path.name):
        record = _run_record(row, where)
        if record.instance_id in rows:
            raise InputError(f"{where}: 같은 instance_id의 실행 기록이 두 번 있습니다")
        rows[record.instance_id] = record
    return Rows(tuple(rows.values()), digest)


def _run_record(row: dict, where: str) -> RunRecord:
    elapsed = row.get("elapsed_ms")
    if not _is_number(elapsed) or elapsed < 0:
        raise InputError(f"{where}: elapsed_ms는 0 이상의 숫자여야 합니다")
    return RunRecord(
        instance_id=_text(row, "instance_id", where),
        doc=_doc(row, where),
        parsed_sha256=_text(row, "parsed_sha256", where),
        status=_choice(row, "status", RUN_STATUSES, where),
        elapsed_ms=elapsed,
        source=where,
    )


def _read(path: Path) -> tuple[str, str]:
    try:
        data = path.read_bytes()
        return data.decode("utf-8"), hashlib.sha256(data).hexdigest()
    except FileNotFoundError:
        raise InputError(f"파일이 없습니다: {path}") from None
    except UnicodeDecodeError:
        raise InputError(f"{path.name}: UTF-8이 아닙니다") from None


def _parse(text: str, where: str) -> object:
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise InputError(f"{where}: JSON이 아닙니다: {error}") from None


def _lines(text: str, name: str) -> Iterator[tuple[dict, str]]:
    # JSON 문자열 안의 U+2028 등을 줄 경계로 보지 않도록 "\n"으로만 나눈다.
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        where = f"{name}:{number}"
        row = _parse(line, where)
        if not isinstance(row, dict):
            raise InputError(f"{where}: 한 줄은 JSON 객체여야 합니다")
        yield row, where


def _text(row: dict, key: str, where: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise InputError(f"{where}: {key}는 빈 값이 아닌 문자열이어야 합니다")
    return value


def _choice(row: dict, key: str, allowed: tuple[str, ...], where: str) -> str:
    value = _text(row, key, where)
    if value not in allowed:
        raise InputError(f"{where}: {key} 값이 {allowed} 중 하나가 아닙니다: {value!r}")
    return value


def _is_number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    return math.isfinite(value)  # json 모듈은 NaN, Infinity도 읽는다


def _doc(row: dict, where: str) -> DocKey:
    group_id = unicodedata.normalize("NFC", _text(row, "group_id", where))
    return group_id, _text(row, "variant", where)


def _rule_id(value: object, catalog: Catalog, where: str) -> str:
    if not isinstance(value, str) or value not in catalog.rules:
        raise InputError(f"{where}: rules.yaml에 없는 rule_id입니다: {value!r}")
    return value


def _anchor(row: dict, rule_id: str, catalog: Catalog, where: str) -> Anchor:
    if "anchor" not in row:
        raise InputError(f"{where}: anchor가 없습니다")
    raw, scope = row["anchor"], catalog.rules[rule_id].scope
    bad = InputError(f"{where}: anchor가 {scope} 범위 형식이 아닙니다: {raw!r}")
    if not isinstance(raw, dict):
        raise bad
    if scope == "document" and raw == {}:
        return Anchor()
    if scope in _UNIT_KEYS:
        key = _UNIT_KEYS[scope]
        if set(raw) == {key} and isinstance(raw[key], str) and raw[key]:
            return Anchor(unit_id=raw[key])
    if scope == "span_level" and (span := _span(raw)):
        return Anchor(spans=(span,))
    if scope in ("sentence", "multi_span") and set(raw) == {"spans"} and isinstance(raw["spans"], list):
        spans = [_span(item) for item in raw["spans"]]
        if spans and all(spans):
            return Anchor(spans=tuple(sorted(spans)))
    raise bad


def _span(raw: object) -> Span | None:
    if not isinstance(raw, dict) or set(raw) != {"block_id", "start", "end"}:
        return None
    block_id, start, end = raw["block_id"], raw["start"], raw["end"]
    if not isinstance(block_id, str) or not block_id:
        return None
    if type(start) is not int or type(end) is not int or not 0 <= start < end:
        return None
    return Span(block_id, start, end)


def _prediction(row: dict, where: str, catalog: Catalog) -> Prediction:
    rule_id = _rule_id(_text(row, "rule_id", where), catalog, where)
    outcome = _choice(row, "outcome", OUTCOMES, where)
    if outcome == "hold":
        hold_reason = _choice(row, "hold_reason", HOLD_REASONS, where)
    elif row.get("hold_reason") is not None:
        raise InputError(f"{where}: hold_reason은 outcome이 hold일 때만 씁니다")
    else:
        hold_reason = None
    score = row.get("score")
    if score is not None and not _is_number(score):
        raise InputError(f"{where}: score는 숫자여야 합니다")
    return Prediction(
        instance_id=_text(row, "instance_id", where),
        rule_id=rule_id,
        doc=_doc(row, where),
        parsed_sha256=_text(row, "parsed_sha256", where),
        anchor=_anchor(row, rule_id, catalog, where),
        outcome=outcome,
        hold_reason=hold_reason,
        article_ids=_article_ids(row, where),
        candidates=_candidates(row, where),
        score=score,
        source=where,
    )


def _article_ids(row: dict, where: str) -> tuple[str | None, ...]:
    evidence = row.get("evidence", [])
    bad = InputError(f"{where}: evidence는 article_id(문자열 또는 null)를 가진 객체 목록이어야 합니다")
    if not isinstance(evidence, list):
        raise bad
    if not all(
        isinstance(e, dict)
        and "article_id" in e
        and (e["article_id"] is None or isinstance(e["article_id"], str))
        for e in evidence
    ):
        raise bad
    return tuple(e["article_id"] for e in evidence)


def _candidates(row: dict, where: str) -> frozenset[str]:
    candidates = row.get("candidates", [])
    if not isinstance(candidates, list) or not all(isinstance(c, str) for c in candidates):
        raise InputError(f"{where}: candidates는 조문 id 문자열 목록이어야 합니다")
    return frozenset(candidates)
