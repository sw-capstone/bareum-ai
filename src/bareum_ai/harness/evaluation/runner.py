"""파일을 읽어 검사하고, 채점해 결과 파일을 쓴다. 검사에 걸리면 아무것도 쓰지 않는다."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .aggregate import aggregate
from .catalog import load_catalog
from .errors import InputError
from .inputs import read_answer_set, read_predictions, read_run_log
from .matching import MATCHING_POLICY_VERSION
from .report import write_result
from .scoring import Labels, score
from .split_guard import (
    categories,
    check_consistency,
    check_rows_split,
    completed_runs,
    select_split,
)


def run(
    *,
    answers_dir: Path,
    predictions_path: Path,
    run_log_path: Path,
    manifest_path: Path,
    out_dir: Path,
    split: str,
    features: dict[str, str],
    git: tuple[str, bool],
    now: datetime,
) -> tuple[dict, Path]:
    catalog = load_catalog()
    manifest, manifest_sha256 = _read_manifest(manifest_path)
    paths = sorted(answers_dir.glob("*.jsonl"))
    if not paths:
        raise InputError(f"정답 파일이 없습니다: {answers_dir}")
    selected = select_split([read_answer_set(p, catalog) for p in paths], manifest, split)

    predictions = read_predictions(predictions_path, catalog)
    check_rows_split(predictions.rows, manifest, split)
    run_log = read_run_log(run_log_path)
    check_rows_split(run_log.rows, manifest, split)
    doc_types = categories(manifest)
    check_consistency(selected, predictions.rows, run_log.rows, catalog)
    scored_runs = completed_runs(selected, predictions.rows, run_log.rows)

    answers = [a for s in selected for a in s.answers]
    labels = Labels(
        answers=answers,
        holds=[h for s in selected for h in s.holds],
        coverage=[c for s in selected for c in s.coverage],
        excluded=[e for s in selected for e in s.excluded],
    )
    tables = aggregate(score(labels, predictions.rows, catalog, doc_types))

    sha, dirty = git
    meta = {
        "git_sha": {"bareum-ai": sha},
        "dirty": dirty,
        "answers_sha256": {name: d for s in selected for name, d in s.sha256.items()},
        "predictions_sha256": predictions.sha256,
        "run_log_sha256": run_log.sha256,
        "manifest_sha256": manifest_sha256,
        "rules_version": catalog.version,
        "features": features,
        "split": split,
        "created_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "run_id": now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"),
        "matching_policy_version": MATCHING_POLICY_VERSION,
    }
    result = {
        "meta": meta,
        **tables,
        "elapsed_ms": summarize_elapsed([r.elapsed_ms for r in scored_runs]),
        "counts": {"instances": len(answers), "predictions": len(predictions.rows)},
    }
    return result, write_result(result, out_dir)


def _read_manifest(path: Path) -> tuple[object, str]:
    try:
        data = path.read_bytes()
        return json.loads(data), hashlib.sha256(data).hexdigest()
    except (OSError, ValueError) as error:
        raise InputError(f"manifest를 읽을 수 없습니다: {path}: {error}") from None


def summarize_elapsed(values: list[float]) -> dict:
    """문서별 처리 시간의 합계와 p50·p95. 분위수는 nearest-rank(보간 없음)다."""
    ordered = sorted(values)

    def nearest_rank(percent: int) -> float | None:
        if not ordered:
            return None
        rank = (percent * len(ordered) + 99) // 100  # ceil(percent/100 * n)
        return ordered[rank - 1]

    return {
        "documents": len(ordered),
        "total": sum(ordered),
        "p50": nearest_rank(50),
        "p95": nearest_rank(95),
    }
