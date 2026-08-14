from __future__ import annotations

from dataclasses import dataclass

from issuepilot.core.models import LLMClient
from issuepilot.core.runner import run_prepared
from issuepilot.core.state import AgentState, CoderMode, LocatorMode, ReviewerMode
from issuepilot.engines.base import EngineInput, EngineResult


@dataclass
class LegacyEngine:
    """Adapter that preserves the pre-mini Coder/PatchApplier/TestRunner loop."""

    issue_id: str = "legacy-engine"
    coder_mode: CoderMode = "dummy"
    reviewer_mode: ReviewerMode = "rule"
    locator_mode: LocatorMode = "full"
    input_patch: str | None = None
    max_retries: int = 3
    patch_repair_enabled: bool = True
    llm_client: LLMClient | None = None

    def run(self, task: EngineInput) -> EngineResult:
        state = AgentState(
            issue_id=self.issue_id,
            issue_title=task.issue_title,
            issue_body=task.issue_body,
            repo_path=task.repo_path,
            test_command=task.test_command,
            input_patch=self.input_patch,
            locator_mode=self.locator_mode,
            coder_mode=self.coder_mode,
            reviewer_mode=self.reviewer_mode,
            max_retries=self.max_retries,
            patch_repair_enabled=self.patch_repair_enabled,
            acceptance_criteria=list(task.acceptance_criteria),
            context_chunks=[dict(chunk) for chunk in task.context_chunks],
            review_reason=task.feedback or "",
            retry_instruction=task.feedback or "",
        )
        final_state = run_prepared(state, llm_client=self.llm_client)
        return EngineResult(
            patch=final_state.patch,
            exit_status=final_state.status,
            trajectory=list(final_state.trajectory),
            cost=final_state.model_cost,
            n_calls=final_state.model_calls,
            test_evidence=_test_evidence(final_state),
        )


def _test_evidence(state: AgentState) -> dict[str, object] | None:
    if not any(event.get("node") == "TestRunner" for event in state.trajectory):
        return None
    return {
        "command": state.test_command,
        "passed": state.test_passed,
        "stdout": state.test_stdout,
        "stderr": state.test_stderr,
        "failing_tests": list(state.failing_tests),
        "duration_sec": state.test_duration_sec,
    }
