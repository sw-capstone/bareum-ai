"""결과 파일, 재현 기록에 쓰는 Git 상태, 화면 표."""

import json
import subprocess
from pathlib import Path

from .errors import EvalError

RESULTS_DIR = "eval/results"

_TABLES = ("by_rule", "by_axis", "by_doc_type", "by_provenance", "by_judgment")
_COUNTS = (
    "counts",
    "article_check",
    "not_executable",
    "suppressed",
    "out_of_coverage",
    "hold_label",
    "excluded",
    "elapsed_ms",
)


def git_state(root: Path) -> tuple[str, bool]:
    """(HEAD 커밋, 커밋하지 않은 변경이 있는가). 결과 파일은 변경으로 보지 않는다."""

    def git(*args: str) -> str:
        try:
            done = subprocess.run(
                ["git", "-C", str(root), *args], capture_output=True, text=True, check=True
            )
        except (OSError, subprocess.CalledProcessError) as error:
            raise EvalError(f"Git 상태를 읽을 수 없습니다: {error}") from None
        return done.stdout.strip()

    sha = git("rev-parse", "HEAD")
    changes = git(
        "status", "--porcelain", "--untracked-files=all", "--", ".", f":(exclude){RESULTS_DIR}"
    )
    return sha, bool(changes)


def write_result(result: dict, out_dir: Path) -> Path:
    """실행마다 새 파일을 만든다. 같은 이름이 있으면 덮어쓰지 않고 중단한다."""
    meta = result["meta"]
    name = f"{meta['git_sha']['bareum-ai']}.{meta['split']}.{meta['run_id']}.json"
    path = out_dir / name
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
    except FileExistsError:
        raise EvalError(f"결과 파일이 이미 있습니다: {path}") from None
    return path


def format_tables(result: dict) -> str:
    sections = [
        _metric_table("overall", {"전체": result["overall"]}),
        _average_table(result["group_average"]),
        _metric_table("by_group", result["by_group"]),
    ]
    sections.extend(_metric_table(name, result[name]) for name in _TABLES)
    sections.append(_hold_reason_table(result["by_hold_reason"]))
    sections.append(
        "\n".join(f"{name}: {json.dumps(result[name])}" for name in _COUNTS)
    )
    return "\n\n".join(sections)


def _metric_table(title: str, rows: dict) -> str:
    if not rows:
        return f"## {title}\n(없음)"
    names = list(next(iter(rows.values())))
    lines = [f"## {title}", _row(["구분", *names]), _row(["---"] * (len(names) + 1))]
    lines.extend(
        _row([key, *(_cell(metrics[name]) for name in names)]) for key, metrics in rows.items()
    )
    return "\n".join(lines)


def _average_table(rows: dict) -> str:
    lines = ["## group_average", _row(["지표", "평균", "포함한 쌍", "뺀 쌍"]), _row(["---"] * 4)]
    lines.extend(
        _row([
            name,
            "N/A" if entry["mean"] is None else f"{entry['mean']:.1%}",
            str(entry["groups"]),
            str(entry["null_groups"]),
        ])
        for name, entry in rows.items()
    )
    return "\n".join(lines)


def _hold_reason_table(rows: dict) -> str:
    if not rows:
        return "## by_hold_reason\n(없음)"
    labels = list(next(iter(rows.values()))["expected"])
    lines = ["## by_hold_reason", _row(["hold_reason", "count", *labels])]
    lines.append(_row(["---"] * (len(labels) + 2)))
    lines.extend(
        _row([reason, str(entry["count"]), *(str(entry["expected"][label]) for label in labels)])
        for reason, entry in rows.items()
    )
    return "\n".join(lines)


def _row(cells: list[str]) -> str:
    return f"| {' | '.join(cells)} |"


def _cell(ratio: dict | None) -> str:
    if ratio is None:
        return "N/A"
    numerator, denominator = ratio["numerator"], ratio["denominator"]
    return f"{numerator}/{denominator} ({numerator / denominator:.1%})"
