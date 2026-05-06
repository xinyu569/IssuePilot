# Architecture Design

## Design Goal

IssuePilot should demonstrate practical Coding Agent engineering ability:

- It can understand an issue and convert it into structured repair intent.
- It can locate likely root-cause files instead of sending the whole repository to the model.
- It can generate a patch in unified diff format.
- It can apply the patch and run tests.
- It can use reviewer feedback and test output to drive controlled retries.
- It can produce reproducible traces, metrics, and reports.

The project deliberately uses a lightweight custom state machine instead of hiding the flow behind a heavy orchestration framework. This makes the decision process, failure routing, retry logic, and context update strategy easier to explain in interviews.

## Pipeline

```text
Planner -> Locator -> Coder -> PatchApplier -> TestRunner -> Reviewer -> Reporter
```

### Planner Agent

Responsibility:

- Parse issue title and body.
- Identify task type: `bug_fix`, `feature`, or `refactor`.
- Produce one-sentence intent.
- Extract acceptance criteria.
- Generate search keywords.

Input:

- `issue_title`
- `issue_body`

Output:

- `task_type`
- `intent`
- `acceptance_criteria`
- `keywords`

### Locator Agent

Responsibility:

- Search the repository with a hybrid strategy.
- Recall candidate files and context chunks.
- Estimate the likely root-cause file.

Search strategy:

- Keyword search: match issue keywords against file names and file contents.
- Symbol search: extract functions, classes, and imports from candidate files.
- Test affinity: prioritize tests related to changed modules or mentioned behavior.
- Trace search: follow import relations and nearby call chains when direct matches are insufficient.

Input:

- `keywords`
- `repo_path`
- `issue_title`
- `issue_body`

Output:

- `candidate_files`
- `context_chunks`
- `root_cause_file`

### Coder Agent

Responsibility:

- Generate a unified diff patch.
- Generate PR title and PR body draft.
- Use reviewer feedback and test output during retry.

Input:

- `intent`
- `acceptance_criteria`
- `context_chunks`
- `review_reason`
- `test_stdout`
- `test_stderr`

Output:

- `patch`
- `pr_title`
- `pr_body`

### PatchApplier

Responsibility:

- Validate unified diff format.
- Apply patch to the local repository.
- Record changed files.
- Fail fast on invalid or unapplicable patch.

This is a deterministic tool node, not an LLM Agent.

Output status:

- `patch_apply_ok`
- `changed_files`
- `failure_type = patch_error` when needed

### TestRunner

Responsibility:

- Run the configured test command.
- Capture stdout, stderr, duration, and failed tests.
- Mark whether tests passed.

This is also a deterministic tool node.

Output status:

- `test_passed`
- `test_stdout`
- `test_stderr`
- `failing_tests`

### Reviewer Agent

Responsibility:

- Review the patch against acceptance criteria.
- Use test results as hard evidence.
- Decide whether a retry is needed.
- Produce concrete retry instructions for the Coder.

Reviewer is not the only success judge. Final success requires patch application, test pass, and reviewer pass.

### Reporter

Responsibility:

- Consume the final state and full trajectory.
- Generate `trace.json`, `pr.md`, and `report.md`.
- Summarize failure attribution and metrics.

Reporter is deterministic and should not call the LLM in the MVP.

## Failure Routing

```text
patch_error
    -> stop or retry Coder if the error is recoverable

test_failure
    -> Reviewer analyzes failure
    -> Coder retries with test output and review instruction

review_failed
    -> Coder retries with reviewer feedback

max_retry
    -> Reporter emits failure report
```

## Why Not Pure LangGraph

LangGraph is useful, but the first version should not depend on it heavily. The project is meant to demonstrate state design, node boundary design, retry policy, and failure attribution. A custom lightweight runner makes those mechanisms explicit.

A later version can expose each node with a LangGraph-style interface:

```python
def node(state: AgentState) -> AgentState:
    ...
```

This leaves room for future LangGraph integration without making the MVP depend on it.

