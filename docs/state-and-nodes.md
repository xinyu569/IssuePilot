# State And Nodes

## AgentState

The state is the single source of truth passed between nodes. It supports three goals:

- Runtime control
- Trace replay
- Benchmark evaluation

```python
from dataclasses import dataclass, field
from typing import Any, Literal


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
    base_commit: str | None = None
    test_command: str | None = None

    # Planner output
    task_type: Literal["bug_fix", "feature", "refactor", "unknown"] = "unknown"
    intent: str = ""
    acceptance_criteria: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)

    # Locator output
    candidate_files: list[str] = field(default_factory=list)
    context_chunks: list[dict[str, Any]] = field(default_factory=list)
    root_cause_file: str | None = None

    # Coder output
    patch: str = ""
    pr_title: str = ""
    pr_body: str = ""
    retry_count: int = 0
    max_retries: int = 3

    # Patch and test output
    patch_apply_ok: bool = False
    changed_files: list[str] = field(default_factory=list)
    test_passed: bool = False
    test_stdout: str = ""
    test_stderr: str = ""
    failing_tests: list[str] = field(default_factory=list)
    test_duration_sec: float = 0.0

    # Reviewer output
    review_passed: bool = False
    review_reason: str = ""
    retry_instruction: str = ""

    # Trace and metrics
    attempts: list[AttemptRecord] = field(default_factory=list)
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    # Final status
    status: Literal[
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
    ] = "initialized"
    failure_type: str | None = None
```

## State Machine

```python
def run(state: AgentState) -> AgentState:
    state = planner(state)
    state = locator(state)

    while state.retry_count < state.max_retries:
        state = coder(state)
        state = patch_applier(state)

        if not state.patch_apply_ok:
            state.status = "patch_error"
            state.failure_type = "patch_error"
            break

        state = test_runner(state)
        state = reviewer(state)

        if state.patch_apply_ok and state.test_passed and state.review_passed:
            state.status = "success"
            break

        state.retry_count += 1

        if state.retry_count >= state.max_retries:
            state.status = "max_retry"
            state.failure_type = infer_failure_type(state)
            break

    reporter(state)
    return state
```

## Node IO Contract

| Node | Reads | Writes |
| --- | --- | --- |
| Planner | `issue_title`, `issue_body` | `task_type`, `intent`, `acceptance_criteria`, `keywords` |
| Locator | `repo_path`, `keywords`, `issue_body` | `candidate_files`, `context_chunks`, `root_cause_file` |
| Coder | `intent`, `acceptance_criteria`, `context_chunks`, `review_reason`, `test_stdout`, `test_stderr` | `patch`, `pr_title`, `pr_body` |
| PatchApplier | `repo_path`, `patch` | `patch_apply_ok`, `changed_files`, `failure_type` |
| TestRunner | `repo_path`, `test_command`, `changed_files` | `test_passed`, `test_stdout`, `test_stderr`, `failing_tests`, `test_duration_sec` |
| Reviewer | `patch`, `acceptance_criteria`, `context_chunks`, `test_passed`, `test_stdout`, `test_stderr` | `review_passed`, `review_reason`, `retry_instruction` |
| Reporter | full state | `report.md`, `trace.json`, `pr.md`, `metrics.json` |

## Trajectory Event

Every node appends one trajectory event:

```python
{
    "node": "Planner",
    "started_at": "...",
    "ended_at": "...",
    "duration_sec": 1.42,
    "input_keys": ["issue_title", "issue_body"],
    "output_keys": ["task_type", "intent", "keywords"],
    "summary": "Parsed issue as bug_fix and extracted 6 search keywords.",
    "error": None,
}
```

The trace should avoid storing secrets or full prompts by default. For debugging, a local `debug_trace` flag can store expanded prompts and raw model outputs.

