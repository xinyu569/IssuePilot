from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.core.git_workspace import (
    GitWorkspaceError,
    create_pr_ready_branch,
    render_pr_artifact_markdown,
    write_pr_artifact,
)
from issuepilot.core.state import AgentState


def reporter(state: AgentState, reports_root: str | Path = "reports") -> AgentState:
    run_dir = Path(state.report_dir) if state.report_dir else _next_run_dir(Path(reports_root), state.issue_id)
    run_dir.mkdir(parents=True, exist_ok=True)

    state.metrics = build_metrics(state)
    state.report_dir = str(run_dir.resolve())

    _maybe_write_pr_artifact(state, run_dir)

    _write_json(run_dir / "trace.json", state.trajectory)
    _write_json(run_dir / "metrics.json", state.metrics)
    (run_dir / "patch.diff").write_text(state.patch or "", encoding="utf-8")
    (run_dir / "pr.md").write_text(_render_pr(state), encoding="utf-8")
    (run_dir / "report.md").write_text(_render_report(state), encoding="utf-8")
    return state


def build_metrics(state: AgentState) -> dict[str, Any]:
    return {
        "issue_id": state.issue_id,
        "status": state.status,
        "failure_type": state.failure_type,
        "retry_count": state.retry_count,
        "attempt_count": len(state.attempts),
        "patch_generated": bool(state.patch.strip()),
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
        "success": state.patch_apply_ok and state.test_passed and state.review_passed,
        "prepare_pr_artifact": state.prepare_pr_artifact,
        "pr_artifact_dry_run": state.pr_artifact_dry_run,
        "pr_artifact_created": bool(state.pr_artifact),
        "pr_artifact_error": state.pr_artifact_error,
        "coder_parse_success": state.coder_parse_success,
        "coder_parse_error": state.coder_parse_error,
        "coder_parse_warning": state.coder_parse_warning,
        "coder_contract_exact": state.coder_contract_exact,
        "candidate_file_count": len(state.candidate_files),
        "changed_file_count": len(state.changed_files),
        "test_duration_sec": state.test_duration_sec,
        "model_cost": state.model_cost,
        "model_calls": state.model_calls,
        "engine_exit_status": state.engine_exit_status,
        "test_evidence": state.test_evidence,
    }


def _next_run_dir(root: Path, issue_id: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_issue_id = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in issue_id)
    return root / f"run_{timestamp}_{safe_issue_id}"


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _maybe_write_pr_artifact(state: AgentState, run_dir: Path) -> None:
    if not state.prepare_pr_artifact:
        return
    if not (state.patch_apply_ok and state.test_passed and state.review_passed):
        state.pr_artifact_error = "PR artifact skipped because the run did not satisfy success gates."
        return
    try:
        artifact = create_pr_ready_branch(
            repo_path=state.repo_path,
            issue_id=state.issue_id,
            pr_title=state.pr_title or state.issue_title,
            pr_body=state.pr_body,
            changed_files=state.changed_files,
            dry_run=state.pr_artifact_dry_run,
        )
    except GitWorkspaceError as exc:
        state.pr_artifact_error = str(exc)
        return

    state.pr_artifact = {
        "branch_name": artifact.branch_name,
        "commit_sha": artifact.commit_sha,
        "commit_message": artifact.commit_message,
        "pr_title": artifact.pr_title,
        "pr_body": artifact.pr_body,
        "changed_files": artifact.changed_files,
        "dry_run": artifact.dry_run,
    }
    write_pr_artifact(run_dir / "pr_artifact.json", artifact)
    (run_dir / "pr_artifact.md").write_text(render_pr_artifact_markdown(artifact), encoding="utf-8")


def _render_pr(state: AgentState) -> str:
    return f"# {state.pr_title or state.issue_title}\n\n{state.pr_body}".strip() + "\n"


def _render_report(state: AgentState) -> str:
    lines = [
        f"# IssuePilot Report: {state.issue_id}",
        "",
        f"- Status: `{state.status}`",
        f"- Failure type: `{state.failure_type}`",
        f"- Task type: `{state.task_type}`",
        f"- Retry count: `{state.retry_count}`",
        f"- Patch apply ok: `{state.patch_apply_ok}`",
        f"- Tests passed: `{state.test_passed}`",
        f"- Review passed: `{state.review_passed}`",
        "",
        "## Intent",
        "",
        state.intent or "N/A",
        "",
        "## Acceptance Criteria",
        "",
    ]
    lines.extend(f"- {item}" for item in state.acceptance_criteria)
    lines.extend(
        [
            "",
            "## Candidate Files",
            "",
        ]
    )
    if state.candidate_files:
        lines.extend(f"- `{item}`" for item in state.candidate_files)
    else:
        lines.append("- N/A")
    lines.extend(
        [
            "",
            "## Attempts",
            "",
        ]
    )
    for attempt in state.attempts:
        lines.append(
            f"- Attempt {attempt.attempt_id}: patch_apply={attempt.patch_apply_ok}, "
            f"test={attempt.test_passed}, review={attempt.review_passed}, "
            f"failure={attempt.failure_type}"
        )
    if not state.attempts:
        lines.append("- N/A")
    lines.extend(["", "## Patch Repair", ""])
    lines.append(f"- Enabled: `{state.patch_repair_enabled}`")
    if state.patch_repair_applied:
        lines.append("- Applied: `True`")
        lines.append(f"- Types: `{', '.join(state.patch_repair_types)}`")
        lines.append(f"- Warning: `{state.patch_repair_warning}`")
        lines.append(
            "- Safety: repairs are accepted only after validation or unique deleted-line matching "
            "with regenerated diff."
        )
    else:
        lines.append("- Applied: `False`")
    lines.extend(["", "## Reviewer", ""])
    lines.append(f"- Mode: `{state.reviewer_mode}`")
    lines.append(f"- Parse success: `{state.reviewer_parse_success}`")
    if state.reviewer_parse_error:
        lines.append(f"- Parse error: `{state.reviewer_parse_error}`")
    lines.extend(["", "## PR Artifact", ""])
    lines.append(f"- Requested: `{state.prepare_pr_artifact}`")
    lines.append(f"- Dry run: `{state.pr_artifact_dry_run}`")
    lines.append(f"- Created: `{bool(state.pr_artifact)}`")
    if state.pr_artifact:
        lines.append(f"- Branch: `{state.pr_artifact.get('branch_name')}`")
        lines.append(f"- Commit: `{state.pr_artifact.get('commit_sha') or 'not created'}`")
    if state.pr_artifact_error:
        lines.append(f"- Error: `{state.pr_artifact_error}`")
    return "\n".join(lines) + "\n"
