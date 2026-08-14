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
from issuepilot.core.state import AgentState, ReviewerMode
from issuepilot.eval.task import BenchmarkTask, load_tasks

DEFAULT_TASKS = [
    "answer-001",
    "parser-001",
    "slug-001",
    "stats-001",
    "cpython-114310",
]


def run_llm_smoke_suite(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_llm_smoke_suite",
    task_ids: list[str] | None = None,
    max_retries: int = 1,
    patch_repair_enabled: bool = True,
    reviewer_mode: ReviewerMode = "rule",
) -> Path:
    project_root = Path.cwd()
    tasks = _select_tasks(load_tasks(tasks_path), task_ids or DEFAULT_TASKS)
    run_dir = Path(reports_root) / f"llm_smoke_suite_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    task_reports_dir = run_dir / "tasks"
    task_reports_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for task in tasks:
        rows.append(
            _run_task(
                task,
                project_root,
                Path(work_root),
                task_reports_dir,
                max_retries,
                patch_repair_enabled,
                reviewer_mode,
            )
        )

    summary = _aggregate(rows)
    _write_json(run_dir / "summary.json", summary)
    _write_tasks_csv(run_dir / "tasks.csv", rows)
    (run_dir / "summary.md").write_text(_render_summary(summary, rows), encoding="utf-8")
    return run_dir.resolve()


def _select_tasks(tasks: list[BenchmarkTask], task_ids: list[str]) -> list[BenchmarkTask]:
    by_id = {task.id: task for task in tasks}
    missing = [task_id for task_id in task_ids if task_id not in by_id]
    if missing:
        raise ValueError(f"Unknown LLM smoke task id(s): {', '.join(missing)}")
    return [by_id[task_id] for task_id in task_ids]


def _run_task(
    task: BenchmarkTask,
    project_root: Path,
    work_root: Path,
    task_reports_dir: Path,
    max_retries: int,
    patch_repair_enabled: bool,
    reviewer_mode: ReviewerMode,
) -> dict[str, Any]:
    task_work_dir = work_root / task.id
    if task_work_dir.exists():
        shutil.rmtree(task_work_dir)
    task_work_dir.mkdir(parents=True, exist_ok=True)

    repo_copy = task_work_dir / "repo"
    shutil.copytree(_resolve_project_path(project_root, task.repo), repo_copy)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_copy, check=True, capture_output=True)

    started = time.perf_counter()
    state = AgentState(
        issue_id=f"llm-smoke-suite-{task.id}",
        issue_title=task.issue_title,
        issue_body=task.issue_body,
        repo_path=str(repo_copy.resolve()),
        base_commit=task.base_commit,
        test_command=task.resolved_test_command(),
        max_retries=max_retries,
        coder_mode="llm",
        reviewer_mode=reviewer_mode,
        patch_repair_enabled=patch_repair_enabled,
        locator_mode="full",
        report_dir=str((task_reports_dir / task.id).resolve()),
    )
    final_state = run(state)
    runtime_sec = round(time.perf_counter() - started, 3)

    return {
        "task_id": task.id,
        "status": final_state.status,
        "failure_type": final_state.failure_type,
        "patch_apply_ok": final_state.patch_apply_ok,
        "patch_repair_enabled": final_state.patch_repair_enabled,
        "patch_repair_applied": final_state.patch_repair_applied,
        "patch_repair_types": ";".join(final_state.patch_repair_types),
        "patch_repair_warning": final_state.patch_repair_warning,
        "test_passed": final_state.test_passed,
        "review_passed": final_state.review_passed,
        "reviewer_mode": final_state.reviewer_mode,
        "reviewer_parse_success": final_state.reviewer_parse_success,
        "reviewer_parse_error": final_state.reviewer_parse_error,
        "success": final_state.patch_apply_ok and final_state.test_passed and final_state.review_passed,
        "coder_parse_success": final_state.coder_parse_success,
        "coder_parse_error": final_state.coder_parse_error,
        "coder_parse_warning": final_state.coder_parse_warning,
        "coder_contract_exact": final_state.coder_contract_exact,
        "used_changes_diff_fallback": (
            final_state.coder_parse_warning == "Recovered patch from non-contract changes[].diff output."
        ),
        "patch_error_detail": final_state.patch_error_detail,
        "patch_error_kind": _patch_error_kind(final_state.failure_type, final_state.patch_error_detail),
        "changed_file_count": len(final_state.changed_files),
        "retry_count": final_state.retry_count,
        "runtime_sec": runtime_sec,
        "report_dir": final_state.report_dir,
        "raw_output_preview": final_state.coder_raw_output[:500],
    }


def _resolve_project_path(project_root: Path, path: str) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "task_count": len(rows),
        "success_rate": _rate(rows, "success"),
        "exact_contract_rate": _rate(rows, "coder_contract_exact"),
        "fallback_recovery_rate": _rate(rows, "used_changes_diff_fallback"),
        "parse_failure_rate": 1.0 - _rate(rows, "coder_parse_success"),
        "patch_apply_rate": _rate(rows, "patch_apply_ok"),
        "patch_repair_rate": _rate(rows, "patch_repair_applied"),
        "repair_type_distribution": _repair_type_distribution(rows),
        "test_pass_rate": _rate(rows, "test_passed"),
        "review_pass_rate": _rate(rows, "review_passed"),
        "reviewer_parse_success_rate": _rate(rows, "reviewer_parse_success"),
        "failure_distribution": _failure_distribution(rows),
        "patch_error_kind_distribution": _patch_error_kind_distribution(rows),
    }


def _rate(rows: list[dict[str, Any]], key: str) -> float:
    if not rows:
        return 0.0
    return round(sum(1 for row in rows if row.get(key)) / len(rows), 3)


def _failure_distribution(rows: list[dict[str, Any]]) -> dict[str, int]:
    distribution: dict[str, int] = {}
    for row in rows:
        key = str(row.get("failure_type") or "none")
        distribution[key] = distribution.get(key, 0) + 1
    return distribution


def _patch_error_kind(failure_type: str | None, detail: str) -> str | None:
    if failure_type not in {"apply_check_failed", "apply_failed"}:
        return None
    lowered = detail.lower()
    if not lowered:
        return None
    if "corrupt patch" in lowered:
        return "corrupt_patch"
    if "patch does not apply" in lowered or "patch failed" in lowered:
        return "context_mismatch"
    if "no such file" in lowered or "does not exist" in lowered:
        return "missing_path"
    return "apply_check_failed"


def _patch_error_kind_distribution(rows: list[dict[str, Any]]) -> dict[str, int]:
    distribution: dict[str, int] = {}
    for row in rows:
        key = row.get("patch_error_kind")
        if not key:
            continue
        text_key = str(key)
        distribution[text_key] = distribution.get(text_key, 0) + 1
    return distribution


def _repair_type_distribution(rows: list[dict[str, Any]]) -> dict[str, int]:
    distribution: dict[str, int] = {}
    for row in rows:
        raw_types = str(row.get("patch_repair_types") or "")
        for repair_type in [item for item in raw_types.split(";") if item]:
            distribution[repair_type] = distribution.get(repair_type, 0) + 1
    return distribution


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _write_tasks_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = [
        "task_id",
        "status",
        "failure_type",
        "success",
        "coder_parse_success",
        "coder_parse_error",
        "coder_parse_warning",
        "coder_contract_exact",
        "used_changes_diff_fallback",
        "patch_apply_ok",
        "patch_repair_enabled",
        "patch_repair_applied",
        "patch_repair_types",
        "patch_repair_warning",
        "patch_error_kind",
        "patch_error_detail",
        "test_passed",
        "review_passed",
        "reviewer_mode",
        "reviewer_parse_success",
        "reviewer_parse_error",
        "changed_file_count",
        "retry_count",
        "runtime_sec",
        "report_dir",
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _render_summary(summary: dict[str, Any], rows: list[dict[str, Any]]) -> str:
    lines = [
        "# IssuePilot LLM Smoke Suite",
        "",
        "## Aggregate Metrics",
        "",
    ]
    for key, value in summary.items():
        lines.append(f"- {key}: `{value}`")

    lines.extend(
        [
            "",
            "## Tasks",
            "",
            "| Task | Status | Failure | Parse | Exact Contract | Fallback | Repair | Apply | Tests | Review |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    for row in rows:
        lines.append(
            f"| {row['task_id']} | `{row['status']}` | `{row.get('failure_type') or 'none'}` | "
            f"`{row['coder_parse_success']}` | `{row['coder_contract_exact']}` | "
            f"`{row['used_changes_diff_fallback']}` | `{row['patch_repair_applied']}` | "
            f"`{row['patch_apply_ok']}` | `{row['test_passed']}` | `{row['review_passed']}` |"
        )
    lines.extend(["", "## Patch Apply Diagnostics", ""])
    for row in rows:
        if not row.get("patch_error_kind"):
            continue
        detail = str(row.get("patch_error_detail") or "").replace("\n", " ")[:200]
        lines.append(f"- `{row['task_id']}`: `{row['patch_error_kind']}` - {detail}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a DeepSeek-backed LLM smoke suite.")
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_llm_smoke_suite")
    parser.add_argument("--task-ids", nargs="*", default=DEFAULT_TASKS)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--disable-patch-repair", action="store_true")
    parser.add_argument("--reviewer-mode", choices=["rule", "llm"], default="rule")
    args = parser.parse_args(argv)

    report_dir = run_llm_smoke_suite(
        tasks_path=args.tasks,
        reports_root=args.reports_root,
        work_root=args.work_root,
        task_ids=args.task_ids,
        max_retries=args.max_retries,
        patch_repair_enabled=not args.disable_patch_repair,
        reviewer_mode=args.reviewer_mode,
    )
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
