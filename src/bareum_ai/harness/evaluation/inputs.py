"""정답·전수 라벨링 범위·예측·실행 기록 파일을 읽고 형식을 확인한다.

정답 파일 형식은 팀 합의 전 잠정안이다. 파일의 필드 이름은 이 모듈만 알고, 다른 모듈은
여기서 만드는 객체만 쓴다. 정의에 없는 필드는 무시한다.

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

EXPECTED = ("violation", "compliant", "should_hold")
PROVENANCE = ("human", "synthetic")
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

_UNIT_KEYS = {"sentence": "sentence_id", "block": "block_id", "section": "section_id"}

DocKey = tuple[str, str]  # (NFC group_id, variant)


@dataclass(frozen=True, order=True)
class Span:
    block_id: str
    start: int
    end: int


@dataclass(frozen=True)
class Anchor:
    """문장·블록·섹션은 unit_id, 구간은 spans를 쓴다. 문서 범위는 둘 다 비어 있다."""

    unit_id: str | None = None
    spans: tuple[Span, ...] = ()


@dataclass(frozen=True)
class Answer:
    label_id: str
    instance_id: str
    rule_id: str
    doc: DocKey
    parsed_sha256: str
    doc_type: str
    anchor: Anchor
    expected: str
    provenance: str
    source: str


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
    answers: tuple[Answer, ...]
    coverage: tuple[Coverage, ...]
    sha256: dict[str, str]  # 파일 이름 -> 읽은 바이트의 해시


@dataclass(frozen=True)
class Rows:
    rows: tuple
    sha256: str


def read_answer_set(path: Path, catalog: Catalog) -> AnswerSet:
    """<이름>.jsonl과 <이름>.coverage.json을 함께 읽는다."""
    coverage_path = path.with_name(f"{path.stem}.coverage.json")
    if not coverage_path.is_file():
        raise InputError(f"전수 라벨링 범위(coverage) 파일이 없습니다: {coverage_path.name}")
    text, digest = _read(path)
    coverage_text, coverage_digest = _read(coverage_path)
    answers = tuple(_answer(row, where, catalog) for row, where in _lines(text, path.name))
    if not answers:
        raise InputError(f"{path.name}: 정답이 한 건도 없습니다")
    return AnswerSet(
        path.stem,
        answers,
        tuple(_coverage_entries(coverage_text, coverage_path.name, catalog)),
        {path.name: digest, coverage_path.name: coverage_digest},
    )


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
    if scope == "multi_span" and set(raw) == {"spans"} and isinstance(raw["spans"], list):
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


def _answer(row: dict, where: str, catalog: Catalog) -> Answer:
    rule_id = _rule_id(_text(row, "rule_id", where), catalog, where)
    _text(row, "answers_version", where)
    return Answer(
        label_id=_text(row, "label_id", where),
        instance_id=_text(row, "instance_id", where),
        rule_id=rule_id,
        doc=_doc(row, where),
        parsed_sha256=_text(row, "parsed_sha256", where),
        doc_type=unicodedata.normalize("NFC", _text(row, "doc_type", where)),
        anchor=_anchor(row, rule_id, catalog, where),
        expected=_choice(row, "expected", EXPECTED, where),
        provenance=_choice(row, "provenance", PROVENANCE, where),
        source=where,
    )


def _coverage_entries(text: str, name: str, catalog: Catalog) -> Iterator[Coverage]:
    parsed = _parse(text, name)
    entries = [parsed] if isinstance(parsed, dict) else parsed
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise InputError(f"{name}: 객체 하나 또는 객체 목록이어야 합니다")
    for number, row in enumerate(entries, start=1):
        where = f"{name}[{number}]"
        rules = row.get("rules")
        if not isinstance(rules, list):
            raise InputError(f"{where}: rules는 목록이어야 합니다")
        yield Coverage(
            instance_id=_text(row, "instance_id", where),
            doc=_doc(row, where),
            parsed_sha256=_text(row, "parsed_sha256", where),
            rules=frozenset(_rule_id(r, catalog, where) for r in rules),
            source=where,
        )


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
