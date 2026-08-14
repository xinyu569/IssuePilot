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

from issuepilot.agents.locator import locator
from issuepilot.agents.planner import planner
from issuepilot.agents.reviewer import reviewer
from issuepilot.core.models import LLMClient
from issuepilot.core.patch_applier import patch_applier
from issuepilot.core.state import AgentState, ReviewerMode
from issuepilot.core.test_runner import test_runner
from issuepilot.eval.task import BenchmarkTask, load_tasks


def run_reviewer_only_eval(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_reviewer_only",
    task_ids: list[str] | None = None,
    reviewer_modes: list[ReviewerMode] | None = None,
) -> Path:
    project_root = Path.cwd()
    tasks = _select_tasks(load_tasks(tasks_path), task_ids)
    modes = reviewer_modes or ["rule", "llm"]
    run_dir = Path(reports_root) / f"reviewer_only_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for mode in modes:
        for task in tasks:
            rows.append(_run_task(task, mode, project_root, Path(work_root), run_dir))

    summary = _aggregate(rows)
    _write_json(run_dir / "summary.json", summary)
    _write_tasks_csv(run_dir / "tasks.csv", rows)
    (run_dir / "summary.md").write_text(_render_summary(summary, rows), encoding="utf-8")
    return run_dir.resolve()


def _select_tasks(tasks: list[BenchmarkTask], task_ids: list[str] | None) -> list[BenchmarkTask]:
    if not task_ids:
        return [task for task in tasks if task.patch_file]
    by_id = {task.id: task for task in tasks}
    missing = [task_id for task_id in task_ids if task_id not in by_id]
    if missing:
        raise ValueError(f"Unknown reviewer-only task id(s): {', '.join(missing)}")
    return [by_id[task_id] for task_id in task_ids]


def _run_task(
    task: BenchmarkTask,
    reviewer_mode: ReviewerMode,
    project_root: Path,
    work_root: Path,
    run_dir: Path,
) -> dict[str, Any]:
    started = time.perf_counter()
    task_work_dir = work_root / reviewer_mode / task.id
    if task_work_dir.exists():
        shutil.rmtree(task_work_dir)
    task_work_dir.mkdir(parents=True, exist_ok=True)

    repo_copy = task_work_dir / "repo"
    shutil.copytree(_resolve_project_path(project_root, task.repo), repo_copy)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_copy, check=True, capture_output=True)
    patch = _resolve_project_path(project_root, task.patch_file or "").read_text(encoding="utf-8")

    state = AgentState(
        issue_id=f"reviewer-only-{task.id}-{reviewer_mode}",
        issue_title=task.issue_title,
        issue_body=task.issue_body,
        repo_path=str(repo_copy.resolve()),
        test_command=task.resolved_test_command(),
        input_patch=patch,
        coder_mode="patch_file",
        reviewer_mode=reviewer_mode,
    )
    state = planner(state)
    state = locator(state)
    state.patch = patch
    state.pr_title = f"Resolve: {state.issue_title}".strip()
    state.pr_body = "## Summary\n- Reviewer-only fixed patch evaluation.\n\n## Tests\n- Run configured test command.\n"
    state = patch_applier(state)
    if state.patch_apply_ok:
        state = test_runner(state)
    state = reviewer(state, llm_client=LLMClient() if reviewer_mode == "llm" else None)
    runtime_sec = round(time.perf_counter() - started, 3)

    return {
        "task_id": task.id,
        "reviewer_mode": reviewer_mode,
        "expected_review_passed": task.expected_review_passed,
        "expected_failure_type": task.expected_failure_type,
        "review_expected_match": (
            None if task.expected_review_passed is None else state.review_passed == task.expected_review_passed
        ),
        "patch_apply_ok": state.patch_apply_ok,
        "test_passed": state.test_passed,
        "review_passed": state.review_passed,
        "reviewer_parse_success": state.reviewer_parse_success,
        "reviewer_parse_error": state.reviewer_parse_error,
        "failure_type": state.failure_type,
        "review_reason": state.review_reason,
        "changed_file_count": len(state.changed_files),
        "runtime_sec": runtime_sec,
    }


def _resolve_project_path(project_root: Path, path: str) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_mode: dict[str, dict[str, Any]] = {}
    for mode in sorted({str(row["reviewer_mode"]) for row in rows}):
        mode_rows = [row for row in rows if row["reviewer_mode"] == mode]
        by_mode[mode] = {
            "task_count": len(mode_rows),
            "patch_apply_rate": _rate(mode_rows, "patch_apply_ok"),
            "test_pass_rate": _rate(mode_rows, "test_passed"),
            "review_pass_rate": _rate(mode_rows, "review_passed"),
            "expected_review_match_rate": _optional_rate(mode_rows, "review_expected_match"),
            "reviewer_parse_success_rate": _rate(mode_rows, "reviewer_parse_success"),
            "failure_distribution": _failure_distribution(mode_rows),
        }
    return {"task_count": len(rows), "by_reviewer_mode": by_mode}


def _rate(rows: list[dict[str, Any]], key: str) -> float:
    if not rows:
        return 0.0
    return round(sum(1 for row in rows if row.get(key)) / len(rows), 3)


def _optional_rate(rows: list[dict[str, Any]], key: str) -> float | None:
    scored = [row for row in rows if row.get(key) is not None]
    if not scored:
        return None
    return round(sum(1 for row in scored if row.get(key)) / len(scored), 3)


def _failure_distribution(rows: list[dict[str, Any]]) -> dict[str, int]:
    distribution: dict[str, int] = {}
    for row in rows:
        key = str(row.get("failure_type") or "none")
        distribution[key] = distribution.get(key, 0) + 1
    return distribution


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _write_tasks_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = [
        "task_id",
        "reviewer_mode",
        "patch_apply_ok",
        "test_passed",
        "review_passed",
        "reviewer_parse_success",
        "reviewer_parse_error",
        "expected_review_passed",
        "review_expected_match",
        "expected_failure_type",
        "failure_type",
        "review_reason",
        "changed_file_count",
        "runtime_sec",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _render_summary(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    lines = [
        "# IssuePilot Reviewer-Only Evaluation",
        "",
        "## By Reviewer Mode",
        "",
        "| Mode | Tasks | Apply | Tests | Review | Parse | Failures |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for mode, metrics in summary["by_reviewer_mode"].items():
        review_cell = f"{metrics['review_pass_rate']}"
        if metrics["expected_review_match_rate"] is not None:
            review_cell = f"{review_cell} / match {metrics['expected_review_match_rate']}"
        lines.append(
            f"| `{mode}` | `{metrics['task_count']}` | `{metrics['patch_apply_rate']}` | "
            f"`{metrics['test_pass_rate']}` | `{review_cell}` | "
            f"`{metrics['reviewer_parse_success_rate']}` | `{metrics['failure_distribution']}` |"
        )
    lines.extend(
        [
            "",
            "## Tasks",
            "",
            "| Task | Mode | Apply | Tests | Review | Expected | Match | Failure |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in rows:
        lines.append(
            f"| `{row['task_id']}` | `{row['reviewer_mode']}` | `{row['patch_apply_ok']}` | "
            f"`{row['test_passed']}` | `{row['review_passed']}` | `{row.get('expected_review_passed')}` | "
            f"`{row.get('review_expected_match')}` | `{row.get('failure_type') or 'none'}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Evaluate Reviewers on fixed benchmark patches without rerunning Coder."
    )
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_reviewer_only")
    parser.add_argument("--task-ids", nargs="*", default=None)
    parser.add_argument("--reviewer-modes", nargs="*", choices=["rule", "llm"], default=["rule", "llm"])
    args = parser.parse_args(argv)

    report_dir = run_reviewer_only_eval(
        tasks_path=args.tasks,
        reports_root=args.reports_root,
        work_root=args.work_root,
        task_ids=args.task_ids,
        reviewer_modes=args.reviewer_modes,
    )
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
