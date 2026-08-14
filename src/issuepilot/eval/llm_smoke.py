from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.core.runner import run
from issuepilot.core.state import AgentState, ReviewerMode
from issuepilot.eval.task import load_task


def run_llm_smoke(
    task_path: str | Path = "benchmark/tasks/answer-001.yaml",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_llm_smoke",
    patch_repair_enabled: bool = True,
    reviewer_mode: ReviewerMode = "rule",
) -> Path:
    project_root = Path.cwd()
    task = load_task(task_path)
    run_dir = Path(reports_root) / f"llm_smoke_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{task.id}"
    run_dir.mkdir(parents=True, exist_ok=True)

    work_dir = Path(work_root) / task.id
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    repo_copy = work_dir / "repo"
    shutil.copytree(_resolve_project_path(project_root, task.repo), repo_copy)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_copy, check=True, capture_output=True)

    state = AgentState(
        issue_id=f"llm-smoke-{task.id}",
        issue_title=task.issue_title,
        issue_body=task.issue_body,
        repo_path=str(repo_copy.resolve()),
        test_command=task.resolved_test_command(),
        max_retries=1,
        coder_mode="llm",
        reviewer_mode=reviewer_mode,
        patch_repair_enabled=patch_repair_enabled,
        locator_mode="full",
        report_dir=str((run_dir / "task").resolve()),
    )
    final_state = run(state)

    summary = _build_summary(final_state, task.id)
    _write_json(run_dir / "summary.json", summary)
    (run_dir / "summary.md").write_text(_render_summary(summary), encoding="utf-8")
    return run_dir.resolve()


def _resolve_project_path(project_root: Path, path: str) -> Path:
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _build_summary(state: AgentState, task_id: str) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "status": state.status,
        "failure_type": state.failure_type,
        "patch_apply_ok": state.patch_apply_ok,
        "patch_repair_enabled": state.patch_repair_enabled,
        "patch_repair_applied": state.patch_repair_applied,
        "patch_repair_types": state.patch_repair_types,
        "patch_repair_warning": state.patch_repair_warning,
        "test_passed": state.test_passed,
        "review_passed": state.review_passed,
        "reviewer_mode": state.reviewer_mode,
        "reviewer_parse_success": state.reviewer_parse_success,
        "reviewer_parse_error": state.reviewer_parse_error,
        "coder_parse_success": state.coder_parse_success,
        "coder_parse_error": state.coder_parse_error,
        "coder_parse_warning": state.coder_parse_warning,
        "coder_contract_exact": state.coder_contract_exact,
        "patch_error_detail": state.patch_error_detail,
        "report_dir": state.report_dir,
        "raw_output_preview": state.coder_raw_output[:1000],
    }


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _render_summary(summary: dict[str, Any]) -> str:
    lines = [
        "# IssuePilot LLM Smoke",
        "",
        f"- Task: `{summary['task_id']}`",
        f"- Status: `{summary['status']}`",
        f"- Failure type: `{summary['failure_type']}`",
        f"- Patch apply ok: `{summary['patch_apply_ok']}`",
        f"- Patch repair enabled: `{summary['patch_repair_enabled']}`",
        f"- Patch repair applied: `{summary['patch_repair_applied']}`",
        f"- Patch repair types: `{summary['patch_repair_types']}`",
        f"- Patch repair warning: `{summary['patch_repair_warning']}`",
        f"- Tests passed: `{summary['test_passed']}`",
        f"- Review passed: `{summary['review_passed']}`",
        f"- Reviewer mode: `{summary['reviewer_mode']}`",
        f"- Reviewer parse success: `{summary['reviewer_parse_success']}`",
        f"- Reviewer parse error: `{summary['reviewer_parse_error']}`",
        f"- Coder parse success: `{summary['coder_parse_success']}`",
        f"- Coder parse error: `{summary['coder_parse_error']}`",
        f"- Coder parse warning: `{summary['coder_parse_warning']}`",
        f"- Coder contract exact: `{summary['coder_contract_exact']}`",
        f"- Patch error detail: `{summary['patch_error_detail']}`",
        f"- Task report dir: `{summary['report_dir']}`",
        "",
        "## Raw Output Preview",
        "",
        "```text",
        summary["raw_output_preview"],
        "```",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one DeepSeek-backed LLM smoke task.")
    parser.add_argument("--task", default="benchmark/tasks/answer-001.yaml")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_llm_smoke")
    parser.add_argument("--disable-patch-repair", action="store_true")
    parser.add_argument("--reviewer-mode", choices=["rule", "llm"], default="rule")
    args = parser.parse_args(argv)

    report_dir = run_llm_smoke(
        args.task,
        args.reports_root,
        args.work_root,
        not args.disable_patch_repair,
        args.reviewer_mode,
    )
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
