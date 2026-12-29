"""정답셋 측정 실행기. 인자만 처리한다.

사용: uv run --frozen python eval/run.py --predictions <예측.jsonl> --run-log <실행기록.jsonl>
      [--split dev|test]
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from bareum_ai.harness.evaluation.errors import EvalError
from bareum_ai.harness.evaluation.report import RESULTS_DIR, format_tables, git_state
from bareum_ai.harness.evaluation.runner import run
from bareum_ai.harness.evaluation.split_guard import SELECTABLE_SPLITS

ROOT = Path(__file__).resolve().parents[1]


def _feature(text: str) -> tuple[str, str]:
    name, separator, value = text.partition("=")
    if not name or not separator:
        raise argparse.ArgumentTypeError(f"이름=값 형식이어야 합니다: {text}")
    return name, value


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="정답셋 측정")
    parser.add_argument("--predictions", type=Path, required=True, help="예측 JSONL")
    parser.add_argument("--run-log", type=Path, required=True, help="문서별 실행 기록 JSONL")
    parser.add_argument("--split", choices=SELECTABLE_SPLITS, default="dev")
    parser.add_argument("--answers-dir", type=Path, default=ROOT / "eval" / "answers")
    parser.add_argument("--manifest", type=Path, default=ROOT / "datasets" / "splits" / "manifest.json")
    parser.add_argument("--feature", type=_feature, action="append", default=[], metavar="이름=값")
    parser.add_argument("--out-dir", type=Path, default=ROOT / RESULTS_DIR)
    args = parser.parse_args(argv)
    if len(dict(args.feature)) != len(args.feature):
        parser.error("--feature 이름이 중복됩니다")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        result, path = run(
            answers_dir=args.answers_dir,
            predictions_path=args.predictions,
            run_log_path=args.run_log,
            manifest_path=args.manifest,
            out_dir=args.out_dir,
            split=args.split,
            features=dict(args.feature),
            git=git_state(ROOT),
            now=datetime.now(timezone.utc),
        )
    except EvalError as error:
        print(f"측정 중단: {error}", file=sys.stderr)
        return 1
    print(format_tables(result))
    print(f"\n결과 파일: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
