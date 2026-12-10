"""평가 실행기 테스트용 합성 데이터. 문서·문장·법령 이름은 모두 지어낸 것이다."""

import json
import unicodedata
from pathlib import Path

from bareum_ai.harness.evaluation.inputs import read_answer_set, read_predictions

DEV_GROUP = "결과보고서/합성 개발 사업"
CLEAN_GROUP = "계획보고서/합성 깨끗한 사업"
TEST_GROUP = "계획보고서/합성 평가 사업"
CBR_GROUP = "결과보고서/합성 사례 사업"
SHA = "a" * 64
OTHER_SHA = "b" * 64


def _group(group_id: str, split: str, seed: int) -> dict:
    return {
        "group_id": group_id,
        "category": group_id.split("/", 1)[0],
        "files": [
            {"variant": v, "path": f"보고서/{group_id}_{v}.pdf", "sha256": f"{seed + i:064x}"}
            for i, v in enumerate("AB")
        ],
        "split": split,
    }


def manifest() -> dict:
    return {
        "source": "보고서",
        "test_excluded_groups": {},
        "groups": [
            _group(DEV_GROUP, "dev", 10),
            _group(CLEAN_GROUP, "dev", 20),
            _group(TEST_GROUP, "test", 30),
            _group(CBR_GROUP, "cbr", 40),
        ],
    }


def sentence(n: int, block_id: str = "blk1") -> dict:
    """문장 n의 합성 위치. 문장마다 겹치지 않는 구간 하나다."""
    return {"spans": [{"block_id": block_id, "start": n * 100, "end": n * 100 + 50}]}


def span(start: int, end: int, block_id: str = "blk1") -> dict:
    return {"block_id": block_id, "start": start, "end": end}


def instance_of(group_id: str = DEV_GROUP, variant: str = "A") -> str:
    """원본 문서 하나의 합성 instance_id. 주입 사본은 instance_id를 따로 넘긴다."""
    return f"orig:{unicodedata.normalize('NFC', group_id)}:{variant}"


def _document(over: dict) -> dict:
    group_id, variant = over.get("group_id", DEV_GROUP), over.get("variant", "A")
    return {
        "instance_id": instance_of(str(group_id), str(variant)),
        "group_id": group_id,
        "variant": variant,
        "parsed_sha256": SHA,
    }


def answer(label_id: str, rule_id: str = "FMT-01", anchor: dict | None = None, **over) -> dict:
    """라벨 하나. write_answer_set이 문서별 한 줄(items[])로 묶는다.

    anchor는 예측과 같은 모양으로 받는다. expected는 kind로, provenance는 라벨 origin으로 쓴다.
    """
    return {
        "label_id": label_id,
        "rule_id": rule_id,
        **_document(over),
        "anchor": sentence(1) if anchor is None else anchor,
        "expected": "violation",
        "provenance": "auto",
        **over,
    }


def prediction(
    rule_id: str = "FMT-01", anchor: dict | None = None, outcome: str = "violation", **over
) -> dict:
    row = {
        "rule_id": rule_id,
        **_document(over),
        "anchor": sentence(1) if anchor is None else anchor,
        "outcome": outcome,
        **over,
    }
    if outcome == "hold":
        row.setdefault("hold_reason", "low_confidence")
    return row


def coverage(rules: list[str], group_id: str = DEV_GROUP, **over) -> dict:
    return {**_document({"group_id": group_id, **over}), "rules": rules, **over}


def run_record(group_id: str = DEV_GROUP, **over) -> dict:
    return {
        **_document({"group_id": group_id, **over}),
        "status": "completed",
        "elapsed_ms": 10,
        **over,
    }


def write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


_DOC_KEYS = ("instance_id", "group_id", "variant", "parsed_sha256")
_KIND = {"violation": "violation", "compliant": "boundary_normal"}


def _item(row: dict) -> dict:
    anchor = row["anchor"]
    if "start" in anchor:
        location = {"spans": [anchor]}
    else:
        location = dict(anchor)
    item = {
        "label_id": row["label_id"],
        "rule_id": row["rule_id"],
        "kind": _KIND.get(row["expected"], row["expected"]),
        **location,
    }
    if row["provenance"] is not None:
        item["origin"] = row["provenance"]
    return item


def document_line(row: dict, checked_rules: list[str], items: list[dict], excluded=()) -> dict:
    """팀 데이터셋 형식의 정답 한 줄."""
    return {
        "instance_id": row["instance_id"],
        "base_document_id": "doc_합성",
        "origin": "original",
        "group_id": row["group_id"],
        "variant": row["variant"],
        "snapshot": {"parsed_content_sha256": row["parsed_sha256"], "pdf_sha256": OTHER_SHA},
        "input_sha256": OTHER_SHA,
        "span_basis": "block.text",
        "checked_rules": checked_rules,
        "excluded": list(excluded),
        "items": items,
    }


def write_answer_set(directory: Path, name: str, answers: list[dict], covered: list[dict]) -> Path:
    """라벨과 전수 라벨링 범위를 문서(입력 문서의 group_id·variant·해시)별 한 줄로 묶는다."""
    lines = {}
    for row in (*covered, *answers):
        key = tuple(row[k] for k in _DOC_KEYS)
        lines.setdefault(key, document_line(row, [], []))
    for row in covered:
        line = lines[tuple(row[k] for k in _DOC_KEYS)]
        line["checked_rules"].extend(row["rules"])
        line["excluded"].extend(row.get("excluded", []))
    for row in answers:
        lines[tuple(row[k] for k in _DOC_KEYS)]["items"].append(_item(row))
    return write_jsonl(directory / f"{name}.jsonl", list(lines.values()))


def load_answers(directory: Path, catalog, rows: list[dict], covered: list[dict] | None = None):
    path = write_answer_set(directory, "answers", rows, covered or [])
    return read_answer_set(path, catalog)


def load_predictions(directory: Path, catalog, rows: list[dict]) -> tuple:
    return read_predictions(write_jsonl(directory / "predictions.jsonl", rows), catalog).rows
