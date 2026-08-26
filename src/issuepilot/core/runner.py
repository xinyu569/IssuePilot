from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from datetime import datetime

try:
    from datetime import UTC  # Python 3.11+
except ImportError:  # pragma: no cover

    UTC = UTC  # type: ignore[misc]
from pathlib import Path
from typing import Any

from issuepilot.agents.coder import coder
from issuepilot.agents.locator import locator
from issuepilot.agents.planner import planner
from issuepilot.agents.retrospector import FailureAnalysis, analyze_failure
from issuepilot.agents.reviewer import reviewer
from issuepilot.core.failure_memory import DEFAULT_MEMORY_PATH, recall, record_failure, write_prompt_suggestions
from issuepilot.core.models import LLMClient
from issuepilot.core.patch_applier import patch_applier
from issuepilot.core.reporter import reporter
from issuepilot.core.state import AgentState, infer_failure_type, record_attempt
from issuepilot.core.test_runner import test_runner

Node = Callable[[AgentState], AgentState]

_RECOVERY_KEYWORD_STOPWORDS = {
    "error",
    "failed",
    "failure",
    "none",
    "null",
    "true",
    "false",
    "test",
    "tests",
}


def run(state: AgentState, *, llm_client: LLMClient | None = None) -> AgentState:
    state = _run_node(
        "Planner",
        planner,
        state,
        ["issue_title", "issue_body"],
        ["task_type", "intent", "acceptance_criteria", "keywords"],
    )
    state = _run_node(
        "Locator",
        locator,
        state,
        ["repo_path", "keywords", "issue_body"],
        ["candidate_files", "context_chunks", "root_cause_file"],
    )
    state = run_prepared(state, llm_client=llm_client)
    state = _run_reporter(state)
    return state


def run_prepared(state: AgentState, *, llm_client: LLMClient | None = None) -> AgentState:
    """Run the legacy inner loop for an already planned and located task."""

    model_client = llm_client if llm_client is not None else LLMClient()
    try:
        return _run_attempt_loop(state, model_client)
    finally:
        _sync_model_usage(state, model_client)


def _run_attempt_loop(state: AgentState, model_client: LLMClient) -> AgentState:
    if state.feedback_enabled:
        _recall_prior_lessons(state)

    while state.retry_count < state.max_retries:
        state = _run_node(
            "Coder",
            lambda current: coder(current, llm_client=model_client),
            state,
            [
                "intent",
                "acceptance_criteria",
                "context_chunks",
                "review_reason",
                "test_stdout",
                "test_stderr",
                "input_patch",
                "coder_mode",
                "reviewer_mode",
                "retry_lessons",
            ],
            ["patch", "pr_title", "pr_body"],
        )
        state = _run_node(
            "PatchApplier",
            patch_applier,
            state,
            ["repo_path", "patch"],
            ["patch_apply_ok", "changed_files", "failure_type"],
        )

        if not state.patch_apply_ok:
            state.status = "patch_error"
            record_attempt(state)
            analysis = _retrospect(state) if state.feedback_enabled else None
            state.retry_count += 1
            if state.retry_count >= state.max_retries:
                break
            state = _apply_recovery_route(state, analysis)
            continue

        state = _run_node(
            "TestRunner",
            test_runner,
            state,
            ["repo_path", "test_command", "changed_files"],
            ["test_passed", "test_stdout", "test_stderr", "failing_tests", "test_duration_sec"],
        )
        state = _run_node(
            "Reviewer",
            lambda current: reviewer(current, llm_client=model_client),
            state,
            ["patch", "acceptance_criteria", "context_chunks", "test_passed", "test_stdout", "test_stderr"],
            ["review_passed", "review_reason", "retry_instruction"],
        )
        record_attempt(state)

        if state.patch_apply_ok and state.test_passed and state.review_passed:
            state.status = "success"
            state.failure_type = None
            break

        analysis = _retrospect(state) if state.feedback_enabled else None
        if analysis is not None:
            state.retry_instruction = analysis.as_lesson()
        state.retry_count += 1
        if state.retry_count >= state.max_retries:
            state.status = "max_retry"
            state.failure_type = infer_failure_type(state)
            break
        state = _apply_recovery_route(state, analysis)

    if state.feedback_enabled:
        try:
            write_prompt_suggestions(memory_path=state.failure_memory_path or DEFAULT_MEMORY_PATH)
        except OSError:
            pass

    return state


def _recall_prior_lessons(state: AgentState) -> None:
    try:
        lessons = recall(
            repo=state.repo_path,
            keywords=state.keywords,
            exclude_issue_id=state.issue_id,
            limit=3,
            memory_path=state.failure_memory_path or DEFAULT_MEMORY_PATH,
        )
    except OSError:
        lessons = []
    state.recalled_lessons = lessons


def _retrospect(state: AgentState) -> FailureAnalysis:
    prior = [fa.get("root_cause_category") for fa in state.failure_analyses]
    analysis = analyze_failure(state, prior_categories=[c for c in prior if isinstance(c, str)])
    state.failure_analyses.append(analysis.to_dict())
    state.retry_lessons.append(analysis.as_lesson())
    try:
        record_failure(
            analysis,
            issue_id=state.issue_id,
            repo=state.repo_path,
            keywords=state.keywords,
            memory_path=state.failure_memory_path or DEFAULT_MEMORY_PATH,
        )
    except OSError:
        pass
    return analysis


def _apply_recovery_route(state: AgentState, analysis: FailureAnalysis | None) -> AgentState:
    if not analysis or analysis.recommended_reentry_node != "Locator":
        return state
    _augment_keywords_from_failure_signature(state, analysis.failure_signature)
    return _run_node(
        "LocatorRecovery",
        locator,
        state,
        ["repo_path", "keywords", "issue_body"],
        [
            "candidate_files",
            "context_chunks",
            "root_cause_file",
            "issue_symbols",
            "primary_targets",
            "root_cause_symbol",
            "root_cause_span",
        ],
    )


def _augment_keywords_from_failure_signature(state: AgentState, signature: str) -> list[str]:
    import re

    existing = {keyword.lower() for keyword in state.keywords}
    added: list[str] = []
    for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", signature or ""):
        lower = token.lower()
        if lower in existing or lower in _RECOVERY_KEYWORD_STOPWORDS:
            continue
        state.keywords.append(token)
        existing.add(lower)
        added.append(token)
        if len(added) >= 5:
            break
    return added


def _sync_model_usage(state: AgentState, model_client: LLMClient) -> None:
    state.model_cost = model_client.cost
    state.model_calls = model_client.n_calls


def _run_node(
    name: str,
    node: Node,
    state: AgentState,
    input_keys: list[str],
    output_keys: list[str],
) -> AgentState:
    started_at = _now_iso()
    started = time.perf_counter()
    error: str | None = None
    try:
        state = node(state)
        return state
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        state.status = "failed"
        state.failure_type = "node_error"
        raise
    finally:
        ended_at = _now_iso()
        duration = round(time.perf_counter() - started, 3)
        state.trajectory.append(
            {
                "node": name,
                "started_at": started_at,
                "ended_at": ended_at,
                "duration_sec": duration,
                "input_keys": input_keys,
                "output_keys": output_keys,
                "summary": _summarize_node(name, state),
                "error": error,
            }
        )


def _run_reporter(state: AgentState) -> AgentState:
    name = "Reporter"
    started_at = _now_iso()
    started = time.perf_counter()
    error: str | None = None
    try:
        state.trajectory.append(
            {
                "node": name,
                "started_at": started_at,
                "ended_at": None,
                "duration_sec": None,
                "input_keys": ["full_state"],
                "output_keys": ["report_dir", "metrics"],
                "summary": "Reporter started.",
                "error": None,
            }
        )
        state = reporter(state)
        return state
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        state.status = "failed"
        state.failure_type = "node_error"
        raise
    finally:
        ended_at = _now_iso()
        duration = round(time.perf_counter() - started, 3)
        state.trajectory[-1].update(
            {
                "ended_at": ended_at,
                "duration_sec": duration,
                "summary": _summarize_node(name, state),
                "error": error,
            }
        )
        if state.report_dir:
            reporter(state)


def _summarize_node(name: str, state: AgentState) -> str:
    if name == "Planner":
        return f"Parsed task as {state.task_type} with {len(state.keywords)} keywords."
    if name == "Locator":
        return f"Found {len(state.candidate_files)} candidate files."
    if name == "Coder":
        return f"coder_mode={state.coder_mode}; generated {'a patch' if state.patch.strip() else 'no patch'}."
    if name == "PatchApplier":
        return f"patch_apply_ok={state.patch_apply_ok}, changed_files={len(state.changed_files)}."
    if name == "TestRunner":
        return f"test_passed={state.test_passed}, duration={state.test_duration_sec}s."
    if name == "Reviewer":
        return f"review_passed={state.review_passed}."
    if name == "Reporter":
        return f"Wrote report artifacts to {state.report_dir}."
    return "Node completed."


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the IssuePilot MVP state machine.")
    parser.add_argument("--issue-id", default="local-001")
    parser.add_argument("--issue-title", required=True)
    parser.add_argument("--issue-body", default="")
    parser.add_argument("--repo-path", default=".")
    parser.add_argument("--test-command", default=None)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--patch-file", default=None, help="Use a pre-written unified diff as the Coder output.")
    parser.add_argument("--coder-mode", choices=["dummy", "patch_file", "llm"], default=None)
    parser.add_argument("--reviewer-mode", choices=["rule", "llm"], default="rule")
    parser.add_argument("--prepare-pr-artifact", action="store_true")
    parser.add_argument("--disable-patch-repair", action="store_true")
    parser.add_argument(
        "--create-pr-branch",
        action="store_true",
        help="Create a local branch and commit for the PR artifact. Without this, PR artifact mode is dry-run.",
    )
    parser.add_argument(
        "--locator-mode",
        choices=["keyword_only", "keyword_symbol", "full"],
        default="full",
        help="Repository localization strategy.",
    )
    args = parser.parse_args(argv)

    input_patch = Path(args.patch_file).read_text(encoding="utf-8") if args.patch_file else None
    coder_mode = args.coder_mode or ("patch_file" if input_patch else "dummy")
    state = AgentState(
        issue_id=args.issue_id,
        issue_title=args.issue_title,
        issue_body=args.issue_body,
        repo_path=str(Path(args.repo_path).resolve()),
        test_command=args.test_command,
        max_retries=args.max_retries,
        input_patch=input_patch,
        coder_mode=coder_mode,
        reviewer_mode=args.reviewer_mode,
        patch_repair_enabled=not args.disable_patch_repair,
        prepare_pr_artifact=args.prepare_pr_artifact,
        pr_artifact_dry_run=not args.create_pr_branch,
        locator_mode=args.locator_mode,
    )
    final_state = run(state)
    print(json.dumps(_cli_summary(final_state), indent=2, ensure_ascii=False))
    return 0 if final_state.status == "success" else 1


def _cli_summary(state: AgentState) -> dict[str, Any]:
    return {
        "issue_id": state.issue_id,
        "status": state.status,
        "failure_type": state.failure_type,
        "report_dir": state.report_dir,
        "pr_artifact_created": bool(state.pr_artifact),
        "pr_artifact_error": state.pr_artifact_error,
        "patch_apply_ok": state.patch_apply_ok,
        "test_passed": state.test_passed,
        "review_passed": state.review_passed,
        "reviewer_mode": state.reviewer_mode,
    }


if __name__ == "__main__":
    raise SystemExit(main())
