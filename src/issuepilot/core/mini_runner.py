from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

try:
    from datetime import UTC  # Python 3.11+
except ImportError:  # pragma: no cover

    UTC = UTC  # type: ignore[misc]
from typing import Any

from issuepilot.agents.locator import locator
from issuepilot.agents.planner import planner
from issuepilot.agents.retrospector import analyze_failure
from issuepilot.agents.reviewer import reviewer
from issuepilot.core.failure_memory import DEFAULT_MEMORY_PATH, recall, record_failure
from issuepilot.core.reporter import reporter
from issuepilot.core.state import AgentState, infer_failure_type, record_attempt
from issuepilot.engines.base import EngineInput, EngineResult
from issuepilot.engines.mini_engine import MiniEngine
from issuepilot.engines.verification import check_clean_worktree
from issuepilot.search.file_access import EnvFileAccess, FileAccess, HostFileAccess

StateNode = Callable[[AgentState], AgentState]


@dataclass(frozen=True)
class MiniRunPolicy:
    """Outer-loop switches used by controlled ablation variants."""

    use_locator: bool = True
    use_reviewer: bool = True
    allow_retry: bool = True
    require_tests: bool = True


def run_mini(
    state: AgentState,
    engine: MiniEngine,
    *,
    file_access: FileAccess | None = None,
    max_cost: float | None = None,
    policy: MiniRunPolicy | None = None,
) -> AgentState:
    """Run the P2 outer loop around a resumable MiniEngine session."""

    if max_cost is not None and max_cost <= 0:
        raise ValueError("max_cost must be greater than zero.")

    policy = policy or MiniRunPolicy()
    tests_required = policy.require_tests or bool(state.test_command)
    trajectory_cursor = 0
    try:
        state = _run_outer_node("Planner", planner, state)
        environment = engine.prepare_environment(state.repo_path, workdir=state.workdir)
        clean, baseline_error = check_clean_worktree(environment, workdir=engine.workdir)
        if not clean:
            state.status = "failed"
            state.failure_type = "baseline_error"
            state.patch_error_detail = baseline_error
            return _report(state)

        if policy.use_locator:
            access = file_access or (
                HostFileAccess(state.repo_path)
                if engine.environment_kind == "local"
                else EnvFileAccess(environment, workdir=engine.workdir)
            )
            state = _run_outer_node("Locator", lambda current: locator(current, file_access=access), state)

        if state.feedback_enabled:
            try:
                state.recalled_lessons = recall(
                    repo=state.repo_path,
                    keywords=state.keywords,
                    exclude_issue_id=state.issue_id,
                    limit=3,
                    memory_path=state.failure_memory_path or DEFAULT_MEMORY_PATH,
                )
            except OSError:
                state.recalled_lessons = []

        feedback: str | None = None
        while state.retry_count < state.max_retries:
            if _cost_limit_reached(state, max_cost):
                _mark_cost_limit(state, max_cost)
                break
            if max_cost is not None:
                engine.set_cost_limit(max_cost - engine.model_client.cost)
            task = _engine_input(state, feedback, include_context=policy.use_locator)
            result = engine.run(task)
            state.engine_exit_status = result.exit_status
            state.patch = result.patch
            state.trajectory.extend(result.trajectory[trajectory_cursor:])
            trajectory_cursor = len(result.trajectory)
            _sync_model_usage(state, engine, result)

            if result.exit_status != "Submitted":
                if _cost_limit_reached(state, max_cost):
                    _mark_cost_limit(state, max_cost)
                else:
                    state.status = "failed"
                    state.failure_type = "engine_exit"
                    state.patch_error_detail = (
                        f"MiniEngine exited with {result.exit_status or 'unknown status'}."
                    )
                record_attempt(state)
                break

            result = engine.verify(task, result)
            _apply_test_evidence(state, result, require_tests=tests_required)
            if _cost_limit_reached(state, max_cost):
                _mark_cost_limit(state, max_cost)
                record_attempt(state)
                break
            if policy.use_reviewer:
                state = _run_outer_node(
                    "Reviewer",
                    lambda current: reviewer(
                        current,
                        llm_client=engine.model_client,
                        require_tests=tests_required,
                    ),
                    state,
                )
            else:
                state.review_passed = state.patch_apply_ok and (
                    state.test_passed or not tests_required
                )
                state.review_reason = "Reviewer disabled by evaluation policy."
            _sync_model_usage(state, engine, result)
            if _cost_limit_reached(state, max_cost):
                _mark_cost_limit(state, max_cost)
            record_attempt(state)

            if state.failure_type == "cost_limit":
                break

            tests_satisfied = state.test_passed or not tests_required
            if state.patch_apply_ok and tests_satisfied and state.review_passed:
                state.status = "success"
                state.failure_type = None
                break

            if not policy.allow_retry:
                state.status = "failed"
                state.failure_type = infer_failure_type(state)
                break
            if state.feedback_enabled:
                prior = [fa.get("root_cause_category") for fa in state.failure_analyses]
                analysis = analyze_failure(
                    state,
                    prior_categories=[c for c in prior if isinstance(c, str)],
                )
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
                feedback = analysis.as_lesson()
            else:
                feedback = state.retry_instruction or state.review_reason or state.patch_error_detail
            state.retry_count += 1
            if state.retry_count >= state.max_retries:
                state.status = "max_retry"
                state.failure_type = infer_failure_type(state)
                break

        return _report(state)
    finally:
        engine.close()


def _engine_input(
    state: AgentState,
    feedback: str | None,
    *,
    include_context: bool = True,
) -> EngineInput:
    return EngineInput(
        issue_title=state.issue_title,
        issue_body=state.issue_body,
        acceptance_criteria=list(state.acceptance_criteria) if include_context else [],
        context_chunks=[dict(chunk) for chunk in state.context_chunks] if include_context else [],
        repo_path=state.repo_path,
        workdir=state.workdir,
        test_command=state.test_command,
        feedback=feedback,
    )


def _apply_test_evidence(
    state: AgentState,
    result: EngineResult,
    *,
    require_tests: bool = True,
) -> None:
    evidence = result.test_evidence or {}
    if not require_tests and not evidence.get("test_command"):
        evidence["test_executed"] = False
        evidence["verification_scope"] = "patch_only"
        evidence["test_passed"] = False
    state.test_evidence = evidence
    state.patch_apply_ok = bool(evidence.get("patch_apply_ok"))
    state.test_passed = bool(evidence.get("test_passed"))
    state.test_stdout = str(evidence.get("test_stdout", ""))
    state.test_stderr = str(evidence.get("test_stderr", ""))
    state.test_duration_sec = float(evidence.get("test_duration_sec", 0.0))
    state.changed_files = [str(path) for path in evidence.get("changed_files", [])]
    state.failure_type = str(evidence["failure_type"]) if evidence.get("failure_type") else None
    state.patch_error_detail = str(evidence.get("failure_detail", ""))
    state.failing_tests = _extract_failing_tests(f"{state.test_stdout}\n{state.test_stderr}")


def _sync_model_usage(state: AgentState, engine: MiniEngine, result: EngineResult) -> None:
    state.model_cost = result.cost + engine.model_client.cost
    state.model_calls = result.n_calls + engine.model_client.n_calls


def _cost_limit_reached(state: AgentState, max_cost: float | None) -> bool:
    return max_cost is not None and state.model_cost >= max_cost


def _mark_cost_limit(state: AgentState, max_cost: float | None) -> None:
    state.status = "failed"
    state.failure_type = "cost_limit"
    state.review_passed = False
    state.review_reason = f"Model cost limit reached (${max_cost:.6f})."


def _run_outer_node(name: str, node: StateNode, state: AgentState) -> AgentState:
    started_at = datetime.now(UTC).isoformat()
    started = time.perf_counter()
    error: str | None = None
    try:
        return node(state)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        state.status = "failed"
        state.failure_type = "node_error"
        raise
    finally:
        state.trajectory.append(
            {
                "node": name,
                "started_at": started_at,
                "ended_at": datetime.now(UTC).isoformat(),
                "duration_sec": round(time.perf_counter() - started, 3),
                "error": error,
            }
        )


def _report(state: AgentState) -> AgentState:
    started_at = datetime.now(UTC).isoformat()
    started = time.perf_counter()
    event: dict[str, Any] = {
        "node": "Reporter",
        "started_at": started_at,
        "ended_at": None,
        "duration_sec": None,
        "error": None,
    }
    state.trajectory.append(event)
    try:
        state = reporter(state)
    except Exception as exc:
        event["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        event["ended_at"] = datetime.now(UTC).isoformat()
        event["duration_sec"] = round(time.perf_counter() - started, 3)
        if state.report_dir:
            reporter(state)
    return state


def _extract_failing_tests(output: str) -> list[str]:
    return [line.strip() for line in output.splitlines() if line.strip().startswith("FAILED ")][:20]
