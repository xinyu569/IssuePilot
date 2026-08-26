from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

TaskType = Literal["bug_fix", "feature", "refactor", "unknown"]
LocatorMode = Literal["keyword_only", "keyword_symbol", "full"]
CoderMode = Literal["dummy", "patch_file", "llm"]
ReviewerMode = Literal["rule", "llm"]
RunStatus = Literal[
    "initialized",
    "planned",
    "located",
    "patched",
    "tested",
    "reviewed",
    "success",
    "patch_error",
    "test_failure",
    "review_failed",
    "max_retry",
    "failed",
]


@dataclass
class AttemptRecord:
    attempt_id: int
    patch: str | None = None
    patch_apply_ok: bool = False
    changed_files: list[str] = field(default_factory=list)
    test_passed: bool = False
    review_passed: bool = False
    failure_type: str | None = None
    review_reason: str | None = None


@dataclass
class AgentState:
    # Input
    issue_id: str
    issue_title: str
    issue_body: str
    repo_path: str
    workdir: str | None = None
    base_commit: str | None = None
    test_command: str | None = None
    input_patch: str | None = None
    locator_mode: LocatorMode = "full"
    coder_mode: CoderMode = "dummy"
    reviewer_mode: ReviewerMode = "rule"
    prepare_pr_artifact: bool = False
    pr_artifact_dry_run: bool = True

    # Planner output
    task_type: TaskType = "unknown"
    intent: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    mentioned_paths: list[str] = field(default_factory=list)
    mentioned_symbols: list[str] = field(default_factory=list)

    # Locator output
    candidate_files: list[str] = field(default_factory=list)
    context_chunks: list[dict[str, Any]] = field(default_factory=list)
    root_cause_file: str | None = None
    issue_symbols: list[str] = field(default_factory=list)
    primary_targets: list[dict[str, Any]] = field(default_factory=list)
    root_cause_symbol: str | None = None
    root_cause_span: dict[str, Any] | None = None

    # Coder output
    patch: str = ""
    pr_title: str = ""
    pr_body: str = ""
    coder_raw_output: str = ""
    coder_parse_success: bool = True
    coder_parse_error: str | None = None
    coder_parse_warning: str | None = None
    coder_contract_exact: bool = True
    retry_count: int = 0
    max_retries: int = 3

    # Patch and test output
    patch_apply_ok: bool = False
    patch_repair_enabled: bool = True
    patch_repair_applied: bool = False
    patch_repair_types: list[str] = field(default_factory=list)
    patch_repair_warning: str | None = None
    changed_files: list[str] = field(default_factory=list)
    test_passed: bool = False
    test_stdout: str = ""
    test_stderr: str = ""
    failing_tests: list[str] = field(default_factory=list)
    test_duration_sec: float = 0.0
    patch_error_detail: str = ""
    # Optional layered-test fields retained for retrospector compatibility.
    test_l1_syntax_ok: bool = True
    test_l1_syntax_failures: list[str] = field(default_factory=list)
    test_l3_regression_ran: bool = False
    test_l3_regression_passed: bool = True
    test_l3_failing_tests: list[str] = field(default_factory=list)

    # Reviewer output
    review_passed: bool = False
    review_reason: str = ""
    retry_instruction: str = ""
    reviewer_output: dict[str, Any] = field(default_factory=dict)
    reviewer_raw_output: str = ""
    reviewer_parse_success: bool = True
    reviewer_parse_error: str | None = None

    # Feedback loop (ported from legacy x-title)
    feedback_enabled: bool = True
    failure_memory_path: str | None = None
    failure_analyses: list[dict[str, Any]] = field(default_factory=list)
    retry_lessons: list[str] = field(default_factory=list)
    recalled_lessons: list[str] = field(default_factory=list)

    # Trace and metrics
    attempts: list[AttemptRecord] = field(default_factory=list)
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    model_cost: float = 0.0
    model_calls: int = 0
    engine_exit_status: str = ""
    test_evidence: dict[str, Any] | None = None

    # Reporter output
    report_dir: str | None = None
    pr_artifact: dict[str, Any] = field(default_factory=dict)
    pr_artifact_error: str | None = None

    # Final status
    status: RunStatus = "initialized"
    failure_type: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def infer_failure_type(state: AgentState) -> str | None:
    if not state.patch_apply_ok:
        return "patch_error"
    if not state.test_passed:
        return "test_failure"
    if not state.review_passed:
        return "review_failed"
    return state.failure_type


def record_attempt(state: AgentState) -> None:
    state.attempts.append(
        AttemptRecord(
            attempt_id=state.retry_count + 1,
            patch=state.patch,
            patch_apply_ok=state.patch_apply_ok,
            changed_files=list(state.changed_files),
            test_passed=state.test_passed,
            review_passed=state.review_passed,
            failure_type=infer_failure_type(state),
            review_reason=state.review_reason or None,
        )
    )
