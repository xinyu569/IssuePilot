from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.core.runner import run
from issuepilot.core.state import AgentState
from issuepilot.eval.metrics import aggregate_metrics, expected_outcome_matched, task_metrics
from issuepilot.eval.task import BenchmarkTask, load_tasks


def run_benchmark(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_benchmark",
    locator_mode: str = "full",
) -> Path:
    project_root = Path.cwd()
    tasks = load_tasks(tasks_path)
    run_dir = Path(reports_root) / f"benchmark_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    task_reports_dir = run_dir / "tasks"
    traces_dir = run_dir / "traces"
    patches_dir = run_dir / "patches"
    for directory in (task_reports_dir, traces_dir, patches_dir):
        directory.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for task in tasks:
        rows.append(
            _run_task(task, project_root, Path(work_root), task_reports_dir, traces_dir, patches_dir, locator_mode)
        )

    summary = aggregate_metrics(rows)
    _write_json(run_dir / "metrics.json", summary)
    _write_tasks_csv(run_dir / "tasks.csv", rows)
    (run_dir / "summary.md").write_text(_render_summary(summary, rows), encoding="utf-8")
    return run_dir.resolve()


def _run_task(
    task: BenchmarkTask,
    project_root: Path,
    work_root: Path,
    task_reports_dir: Path,
    traces_dir: Path,
    patches_dir: Path,
    locator_mode: str,
) -> dict[str, Any]:
    task_work_dir = work_root / task.id
    if task_work_dir.exists():
        shutil.rmtree(task_work_dir)
    task_work_dir.mkdir(parents=True, exist_ok=True)

    source_repo = _resolve_project_path(project_root, task.repo)
    repo_copy = task_work_dir / "repo"
    shutil.copytree(source_repo, repo_copy)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_copy, check=True, capture_output=True)

    patch = ""
    if task.patch_file:
        patch = _resolve_project_path(project_root, task.patch_file).read_text(encoding="utf-8")

    started = time.perf_counter()
    state = AgentState(
        issue_id=task.id,
        issue_title=task.issue_title,
        issue_body=task.issue_body,
        repo_path=str(repo_copy.resolve()),
        base_commit=task.base_commit,
        test_command=task.resolved_test_command(),
        input_patch=patch,
        max_retries=1 if patch else 3,
        coder_mode="patch_file" if patch else "dummy",
        locator_mode=locator_mode,  # type: ignore[arg-type]
        report_dir=str((task_reports_dir / task.id).resolve()),
    )
    final_state = run(state)
    runtime_sec = round(time.perf_counter() - started, 3)

    report_dir = Path(final_state.report_dir or "")
    _copy_if_exists(report_dir / "trace.json", traces_dir / f"{task.id}.trace.json")
    _copy_if_exists(report_dir / "patch.diff", patches_dir / f"{task.id}.patch")

    row = task_metrics(final_state.metrics, task.ground_truth_files, final_state.candidate_files)
    row.update(
        {
            "id": task.id,
            "difficulty": task.difficulty,
            "task_type": task.task_type,
            "source_kind": task.source_kind,
            "source_issue_url": task.source_issue_url,
            "source_pr_url": task.source_pr_url,
            "source_repo_url": task.source_repo_url,
            "expected_outcome": task.expected_outcome,
            "expected_failure_type": task.expected_failure_type,
            "runtime_sec": runtime_sec,
            "report_dir": final_state.report_dir,
            "root_cause_file": final_state.root_cause_file,
            "locator_mode": locator_mode,
        }
    )
    return row


def _resolve_project_path(project_root: Path, path: str) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _copy_if_exists(source: Path, destination: Path) -> None:
    if source.exists():
        shutil.copyfile(source, destination)


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _write_tasks_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = [
        "id",
        "status",
        "failure_type",
        "success",
        "difficulty",
        "task_type",
        "source_kind",
        "source_issue_url",
        "source_pr_url",
        "locator_mode",
        "expected_outcome",
        "expected_failure_type",
        "expected_outcome_matched",
        "patch_apply_ok",
        "test_passed",
        "review_passed",
        "changed_file_count",
        "root_cause_file_hit",
        "top1_root_cause_correct",
        "retry_count",
        "runtime_sec",
        "root_cause_file",
        "report_dir",
    ]
    for row in rows:
        row["expected_outcome_matched"] = expected_outcome_matched(row)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _render_summary(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    lines = [
        "# IssuePilot Benchmark Summary",
        "",
        "## Overall Metrics",
        "",
    ]
    for key, value in summary.items():
        lines.append(f"- {key}: `{value}`")

    success_case = _representative_success(rows)
    failure_case = _representative_failure(rows)
    lines.extend(["", "## Representative Cases", ""])
    if success_case:
        lines.extend(
            [
                f"- Success: `{success_case['id']}` passed as `{success_case['task_type']}` "
                f"with root cause `{success_case.get('root_cause_file')}`.",
            ]
        )
    if failure_case:
        lines.extend(
            [
                f"- Failure: `{failure_case['id']}` ended as `{failure_case['status']}` "
                f"with `{failure_case.get('failure_type')}`. Expected outcome: "
                f"`{failure_case.get('expected_outcome')}` / `{failure_case.get('expected_failure_type') or 'any'}`.",
            ]
        )

    lines.extend(["", "## Notes", ""])
    expected_matches = sum(1 for row in rows if expected_outcome_matched(row))
    lines.append(f"- Expected outcome matches: `{expected_matches}/{len(rows)}`.")
    lines.append(
        "- Intended failures are counted in task success rate but separately tracked by expected outcome match rate."
    )

    lines.extend(
        [
            "",
            "## Tasks",
            "",
            "| Task | Source | Type | Difficulty | Status | Failure | Success | Root Cause Hit | Top-1 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in rows:
        lines.append(
            f"| {row['id']} | `{row['source_kind']}` | `{row['task_type']}` | `{row['difficulty']}` | "
            f"`{row['status']}` | "
            f"`{row.get('failure_type') or 'none'}` | `{row['success']}` | "
            f"`{row['root_cause_file_hit']}` | `{row['top1_root_cause_correct']}` |"
        )
    return "\n".join(lines) + "\n"


def _representative_success(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in rows:
        if row.get("success"):
            return row
    return None


def _representative_failure(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in rows:
        if not row.get("success"):
            return row
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run IssuePilot local benchmark tasks.")
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_benchmark")
    parser.add_argument("--locator-mode", choices=["keyword_only", "keyword_symbol", "full"], default="full")
    args = parser.parse_args(argv)

    run_dir = run_benchmark(args.tasks, args.reports_root, args.work_root, args.locator_mode)
    print(json.dumps({"report_dir": str(run_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
