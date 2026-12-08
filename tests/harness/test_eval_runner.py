"""합성 정답 + 고정 예측으로 실행기 전체를 확인한다. 기대값은 손으로 계산했다."""

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bareum_ai.harness.evaluation.errors import EvalError, InputError, SplitError
from bareum_ai.harness.evaluation.matching import MATCHING_POLICY_VERSION
from bareum_ai.harness.evaluation.report import format_tables, git_state
from bareum_ai.harness.evaluation.runner import run, summarize_elapsed
from eval_helpers import (
    CLEAN_GROUP,
    DEV_GROUP,
    TEST_GROUP,
    answer,
    coverage,
    manifest,
    prediction,
    run_record,
    sentence,
    span,
    write_answer_set,
    write_jsonl,
)

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "eval" / "run.py"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
RUN_ID = "20260102T030405000000Z"


def ratio(n, d):
    return {"numerator": n, "denominator": d}


@pytest.fixture
def files(tmp_path):
    answers_dir = tmp_path / "answers"
    write_answer_set(
        answers_dir,
        "format",
        [
            answer("fmt-1", anchor=sentence(1)),  # 맞게 지적 -> TP
            answer("fmt-2", anchor=sentence(2)),  # 예측 없음 -> FN
            answer("fmt-3", anchor=sentence(3), expected="compliant", provenance="human"),  # FP
            answer("span-1", "FMT-04", span(0, 10)),  # IoU 0.8 -> TP
        ],
        [coverage(["FMT-01", "FMT-04"]), coverage(["FMT-01"], CLEAN_GROUP)],
    )
    write_answer_set(
        answers_dir,
        "held-out",
        [answer("test-1", group_id=TEST_GROUP)],
        [coverage(["FMT-01"], TEST_GROUP)],
    )
    predictions = write_jsonl(
        tmp_path / "predictions.jsonl",
        [
            prediction(anchor=sentence(1)),
            prediction(anchor=sentence(3)),
            prediction("FMT-04", span(0, 8)),
            prediction(group_id=CLEAN_GROUP, anchor=sentence(7), outcome="hold"),  # 범위 안
            prediction("FMT-03", sentence(8)),  # 범위 밖
        ],
    )
    run_log = write_jsonl(
        tmp_path / "runs.jsonl",
        [run_record(elapsed_ms=120), run_record(CLEAN_GROUP, elapsed_ms=30)],
    )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest(), ensure_ascii=False), encoding="utf-8")
    return {
        "answers_dir": answers_dir,
        "predictions_path": predictions,
        "run_log_path": run_log,
        "manifest_path": manifest_path,
        "out_dir": tmp_path / "results",
    }


def evaluate(files, **over):
    options = {
        **files,
        "split": "dev",
        "features": {},
        "git": ("c" * 40, False),
        "now": NOW,
        **over,
    }
    return run(**options)


def test_fixed_inputs_give_hand_computed_numbers(files):
    result, _ = evaluate(files)
    assert result["overall"] == {
        "precision": ratio(2, 3),  # TP fmt-1, span-1 / FP fmt-3
        "recall": ratio(2, 3),  # FN fmt-2
        "f1": ratio(4, 6),
        "false_positive_rate": ratio(1, 3),
        "hold_hit_rate": None,  # model 규칙 Case가 없다
        "over_hold_rate": None,
    }
    assert result["by_rule"]["FMT-04"]["recall"] == ratio(1, 1)
    assert result["by_hold_reason"]["low_confidence"]["expected"]["compliant"] == 1
    assert result["out_of_coverage"] == {"count": 1}
    assert result["counts"] == {"instances": 4, "predictions": 5}
    # 범위 안 보류가 추가된 문서에는 정답이 없어 manifest category를 쓴다
    assert result["by_doc_type"]["결과보고서"] == result["overall"]
    assert result["by_doc_type"]["계획보고서"]["precision"] is None
    assert result["by_provenance"] == {
        "human": {"recall": None},
        "synthetic": {"recall": ratio(2, 3)},
    }
    assert "pending" not in result


def test_group_average_is_in_the_result_and_the_tables(files):
    result, _ = evaluate(files)
    assert result["group_average"] == {
        "precision": {"mean": pytest.approx(2 / 3), "groups": 1, "null_groups": 1},
        "recall": {"mean": pytest.approx(2 / 3), "groups": 1, "null_groups": 1},
    }
    assert sorted(result["by_group"]) == sorted([DEV_GROUP, CLEAN_GROUP])
    text = format_tables(result)
    assert "## group_average" in text
    assert "| precision | 66.7% | 1 | 1 |" in text
    assert f"| {CLEAN_GROUP} | N/A | N/A |" in text


def test_result_file_is_named_after_commit_split_and_run(files):
    result, path = evaluate(files)
    assert path == files["out_dir"] / f"{'c' * 40}.dev.{RUN_ID}.json"
    assert result["meta"]["run_id"] == RUN_ID
    assert json.loads(path.read_text(encoding="utf-8")) == result


def test_run_id_is_utc(files):
    local = NOW.astimezone(timezone(timedelta(hours=9)))
    assert evaluate(files, now=local)[0]["meta"]["run_id"] == RUN_ID


def test_repeated_runs_of_one_commit_are_all_kept(files):
    _, first = evaluate(files, features={"cbr": "off"})
    _, second = evaluate(files, features={"cbr": "on"}, now=NOW + timedelta(microseconds=1))
    assert sorted(files["out_dir"].iterdir()) == sorted([first, second])
    assert json.loads(first.read_text(encoding="utf-8"))["meta"]["features"] == {"cbr": "off"}


def test_existing_result_is_never_overwritten(files):
    _, path = evaluate(files, features={"cbr": "off"})
    before = path.read_bytes()
    with pytest.raises(EvalError, match="이미"):
        evaluate(files, features={"cbr": "on"})
    assert path.read_bytes() == before


def test_meta_records_what_is_needed_to_reproduce(files):
    result, _ = evaluate(files, features={"cbr": "off"})
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    assert result["meta"] == {
        "git_sha": {"bareum-ai": "c" * 40},
        "dirty": False,
        "answers_sha256": {
            name: digest(files["answers_dir"] / name)
            for name in ("format.jsonl", "format.coverage.json")
        },
        "predictions_sha256": digest(files["predictions_path"]),
        "run_log_sha256": digest(files["run_log_path"]),
        "manifest_sha256": digest(files["manifest_path"]),
        "rules_version": result["meta"]["rules_version"],
        "features": {"cbr": "off"},
        "split": "dev",
        "created_at": "2026-01-02T03:04:05+00:00",
        "run_id": RUN_ID,
        "matching_policy_version": MATCHING_POLICY_VERSION,
    }
    assert result["meta"]["rules_version"]


def test_same_inputs_give_the_same_result(files, tmp_path):
    first = evaluate(files)[0]
    assert evaluate(files, out_dir=tmp_path / "again")[0] == first


def test_elapsed_time_comes_from_the_run_log(files):
    result, _ = evaluate(files)
    assert result["elapsed_ms"] == {"documents": 2, "total": 150, "p50": 30, "p95": 120}


def test_empty_predictions_count_as_misses_only_when_runs_completed(files):
    files["predictions_path"].write_text("", encoding="utf-8")
    result, _ = evaluate(files)
    assert result["overall"]["recall"] == ratio(0, 3)


def test_missing_run_record_stops(files):
    files["run_log_path"].write_text(
        json.dumps(run_record(), ensure_ascii=False) + "\n", encoding="utf-8"
    )
    with pytest.raises(InputError, match="완료 기록"):
        evaluate(files)
    assert not files["out_dir"].exists()


@pytest.mark.parametrize(
    ("values", "p50", "p95"),
    [
        ([], None, None),
        ([7], 7, 7),
        ([40, 10, 30, 20], 20, 40),  # 보간하지 않는다
        (list(range(20, 0, -1)), 10, 19),
        (list(range(1, 22)), 11, 20),
        (list(range(1, 101)), 50, 95),
    ],
)
def test_quantiles_use_nearest_rank(values, p50, p95):
    found = summarize_elapsed(values)
    assert (found["p50"], found["p95"]) == (p50, p95)


def test_test_split_runs_only_when_asked_for(files):
    files["predictions_path"].write_text("", encoding="utf-8")
    write_jsonl(files["run_log_path"], [run_record(TEST_GROUP)])
    result, path = evaluate(files, split="test")
    assert result["counts"]["instances"] == 1
    assert ".test." in path.name


def test_nothing_is_written_when_a_check_fails(files):
    with pytest.raises(SplitError):
        evaluate(files, split="test")  # dev 문서의 예측이 섞여 있다
    assert not files["out_dir"].exists()


def test_run_log_with_another_split_stops(files):
    write_jsonl(
        files["run_log_path"], [run_record(), run_record(CLEAN_GROUP), run_record(TEST_GROUP)]
    )
    with pytest.raises(SplitError):
        evaluate(files)
    assert not files["out_dir"].exists()


def test_empty_answers_directory_stops(files, tmp_path):
    with pytest.raises(InputError, match="정답 파일"):
        evaluate(files, answers_dir=tmp_path / "nothing")


def test_broken_manifest_json_is_an_input_error(files):
    files["manifest_path"].write_text("{", encoding="utf-8")
    with pytest.raises(InputError, match="manifest"):
        evaluate(files)


def test_tables_show_numerator_and_denominator(files):
    text = format_tables(evaluate(files)[0])
    assert "overall" in text
    assert "2/3 (66.7%)" in text
    assert "N/A" in text
    assert "FMT-04" in text
    assert "## by_provenance\n| 구분 | recall |" in text


def test_git_state_ignores_only_result_files(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / "code.py").write_text("x = 1\n")
    git("add", "code.py")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    sha, dirty = git_state(tmp_path)
    assert len(sha) == 40 and not dirty
    (tmp_path / "eval" / "results").mkdir(parents=True)
    (tmp_path / "eval" / "results" / "r.json").write_text("{}")
    assert git_state(tmp_path) == (sha, False)
    (tmp_path / "eval" / "answers.jsonl").write_text("{}")
    assert git_state(tmp_path) == (sha, True)


# eval/run.py: 인자 처리


def cli(files, *extra):
    command = [
        sys.executable, str(SCRIPT),
        "--predictions", str(files["predictions_path"]),
        "--run-log", str(files["run_log_path"]),
        "--answers-dir", str(files["answers_dir"]),
        "--manifest", str(files["manifest_path"]),
        "--out-dir", str(files["out_dir"]),
        *extra,
    ]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    return subprocess.run(command, capture_output=True, text=True, env=env, cwd=files["out_dir"].parent)


def test_cli_defaults_to_dev_and_prints_tables(files):
    done = cli(files, "--feature", "cbr=off", "--feature", "rma=on")
    assert done.returncode == 0, done.stderr
    [path] = files["out_dir"].glob("*.dev.*.json")
    meta = json.loads(path.read_text(encoding="utf-8"))["meta"]
    assert meta["features"] == {"cbr": "off", "rma": "on"}
    assert meta["git_sha"]["bareum-ai"] == path.name.split(".")[0]
    assert "2/3" in done.stdout
    assert str(path) in done.stdout


@pytest.mark.parametrize(
    "extra", [("--split", "cbr"), ("--feature", "cbr"), ("--feature", "a=1", "--feature", "a=2")]
)
def test_cli_rejects_bad_arguments(files, extra):
    assert cli(files, *extra).returncode == 2
    assert not files["out_dir"].exists()


def test_cli_reports_evaluation_errors_without_traceback(files):
    done = cli(files, "--split", "test")
    assert done.returncode == 1
    assert "Traceback" not in done.stderr
    assert "분할" in done.stderr
