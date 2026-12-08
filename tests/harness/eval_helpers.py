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


def sentence(n: int) -> dict:
    return {"sentence_id": f"s{n}"}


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
    category = over.get("group_id", DEV_GROUP).split("/", 1)[0]
    return {
        "label_id": label_id,
        "rule_id": rule_id,
        **_document(over),
        "doc_type": category,
        "anchor": sentence(1) if anchor is None else anchor,
        "expected": "violation",
        "provenance": "synthetic",
        "synth": {"tier": "A", "corrupt_fn": "date_format", "variant": "slash"},
        "answers_version": "synthetic-1",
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


def write_answer_set(directory: Path, name: str, answers: list[dict], covered: list[dict]) -> Path:
    path = write_jsonl(directory / f"{name}.jsonl", answers)
    (directory / f"{name}.coverage.json").write_text(
        json.dumps(covered, ensure_ascii=False), encoding="utf-8"
    )
    return path


def load_answers(directory: Path, catalog, rows: list[dict], covered: list[dict] | None = None):
    path = write_answer_set(directory, "answers", rows, covered or [])
    return read_answer_set(path, catalog)


def load_predictions(directory: Path, catalog, rows: list[dict]) -> tuple:
    return read_predictions(write_jsonl(directory / "predictions.jsonl", rows), catalog).rows
