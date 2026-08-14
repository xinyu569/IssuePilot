# Progress And Roadmap

## Current Progress

As of 2026-05-05, the project has moved from design into the first runnable skeleton.

Completed design decisions:

- Selected project direction: Issue-to-PR Coding Agent
- Chosen orchestration style: custom lightweight state machine
- Defined main pipeline: Planner, Locator, Coder, PatchApplier, TestRunner, Reviewer, Reporter
- Defined retry limit: up to 3 Coder attempts
- Defined success criteria: patch applies, tests pass, Reviewer passes
- Defined first benchmark strategy: local controlled tasks before SWE-bench Lite
- Defined core evaluation metrics and ablation settings

Current produced artifacts:

- `README.md`: project positioning, architecture, MVP scope
- `docs/architecture.md`: pipeline, node boundaries, failure routing
- `docs/state-and-nodes.md`: AgentState draft and node IO contract
- `docs/reviewer-design.md`: Reviewer prompt and reliability guardrails
- `docs/evaluation-plan.md`: benchmark, metrics, and ablation plan
- `docs/progress-and-roadmap.md`: current status and implementation roadmap
- `core/state.py`: explicit `AgentState`, `AttemptRecord`, and failure inference
- `core/runner.py`: lightweight state-machine runner with retry routing and trajectory events
- `core/reporter.py`: deterministic report writer for trace, metrics, patch, PR draft, and Markdown report
- `core/patch_applier.py`: initial unified diff apply path using `git apply`
- `core/test_runner.py`: configurable test command execution with stdout/stderr capture
- `agents/*.py`: placeholder Planner, Locator, Coder, and Reviewer nodes for a dummy end-to-end run
- `prompts/*.txt`: concrete Planner, Coder, and Reviewer contracts for future LLM-backed agents
- `search/hybrid_search.py`: keyword, filename, Python symbol, and import-neighbor search implementation
- `eval/task.py`, `eval/benchmark.py`, `eval/metrics.py`: local benchmark loading, execution, and aggregation
- `benchmark/tasks/*.yaml`: seven benchmark tasks covering synthetic cases plus one real CPython issue adapted to a local minimal snapshot
- `agents/reviewer_schema.py`: strict Reviewer output validation for the future LLM-backed Reviewer
- `eval/ablation.py`: locator ablation runner for `keyword_only`, `keyword_symbol`, and `full`
- `core/patch_applier.py`: patch failure taxonomy for empty patches, invalid diffs, apply-check failures, apply failures, and empty changed-file sets
- `src/issuepilot/core/models.py`: mini-swe-agent/LiteLLM model wrapper and configuration diagnostics
- `agents/coder.py`: `dummy`, `patch_file`, and `llm` coder modes
- `agents/coder_parser.py`: `CoderResult` parser with raw output retention and `llm_parse_error` classification

## Not Started Yet

- Production prompt templates
- LLM-backed Planner and Reviewer execution
- Hybrid search beyond keyword, filename, Python symbol, and one-hop import-neighbor scoring
- More local benchmark tasks beyond the initial six
- Coder and Reviewer ablation runners
- LLM-backed Reviewer invocation

## Implemented Smoke Path

Command without a patch file:

```bash
python -m issuepilot.core.runner --issue-id smoke-002 --issue-title "Smoke test full trace" --issue-body "Expected behavior: trace includes Reporter." --repo-path .
```

Result:

- Status: `max_retry` for no-op dummy Coder output, because Reviewer now fails closed when no real change is made
- Report directory: `reports/run_<timestamp>_<issue-id>`
- Generated artifacts: `trace.json`, `metrics.json`, `patch.diff`, `pr.md`, `report.md`

Additional verification:

```bash
python -m unittest discover -s tests -v
```

Result:

- `4` tests passed
- Current suite has `22` tests covering coder modes, parser behavior, runner behavior, patch failure taxonomy, reviewer schema, search, benchmark, and ablation.
- LLM smoke is available through `python -m issuepilot.eval.llm_smoke --task benchmark/tasks/answer-001.yaml`.
- A hand-written patch can be injected as Coder output, applied, tested, reviewed, and reported
- A no-op patch fails closed instead of being counted as success

Benchmark smoke:

```bash
python -m issuepilot.eval.benchmark
```

Result:

- `answer-001` passes end to end
- `parser-001` passes end to end
- `config-001` passes end to end and validates cross-file import-neighbor ranking
- `slug-001` passes as a feature task
- `stats-001` passes using tests that already live in the target repository
- `hard-001` intentionally fails with `test_failure`, proving failure attribution appears in reports
- Aggregate `summary.md`, `metrics.json`, `tasks.csv`, per-task trace, and patch archive are generated

## MVP Milestones

### Milestone 1: Project Skeleton

Goal:

- Create runnable Python package structure.

Deliverables:

- `core/state.py`
- `core/runner.py`
- `core/reporter.py`
- `agents/planner.py`
- `agents/locator.py`
- `agents/coder.py`
- `agents/reviewer.py`
- `prompts/*.txt`

Acceptance:

- A dummy run can pass through all nodes and emit a trace.

Status:

- Completed.

### Milestone 2: Deterministic Tool Nodes

Goal:

- Make patch and test verification real.

Deliverables:

- Unified diff validation
- Patch application
- Test command runner
- stdout/stderr capture
- failure type inference

Acceptance:

- Given a hand-written patch, the system can apply it, run tests, and produce a report.

Status:

- First pass completed for local command execution and `git apply`.
- Needs broader patch validation and failure parsing.

### Milestone 3: Planner And Locator

Goal:

- Implement issue structuring and repository context recall.

Deliverables:

- Planner JSON schema
- Keyword search
- Symbol extraction
- Test affinity scoring
- Context chunk formatting

Acceptance:

- For local benchmark tasks, Locator recalls the ground-truth file in top-k candidate files.

### Milestone 4: Coder And Reviewer Loop

Goal:

- Make the Agent produce and revise patches.

Deliverables:

- Coder prompt
- Reviewer prompt
- JSON validation
- Retry loop with review and test feedback

Acceptance:

- The system can solve at least 2-3 simple local benchmark tasks end to end.

### Milestone 5: Benchmark And Report

Goal:

- Make the project measurable.

Deliverables:

- 6-10 local tasks
- Metrics aggregation
- Per-task traces
- `summary.md`
- Baseline and ablation runners

Acceptance:

- The report compares direct Coder, keyword-only retrieval, and full pipeline.

Status:

- First local benchmark runner and one smoke task are implemented.
- Seven local benchmark tasks are implemented; current smoke result is 6 successes and 1 intended hard failure.
- Latest benchmark shape: `task_success_rate = 0.857`, `patch_apply_rate = 1.0`, `test_pass_rate = 0.857`, `root_cause_file_hit_rate = 1.0`, `top1_root_cause_accuracy = 1.0`.
- Expected outcome matching is tracked separately; current `expected_outcome_match_rate = 1.0`.
- `cpython-114310` records `source_issue_url`, `source_repo_url`, and `source_kind = real_issue_adapted`.
- Locator ablation is implemented; Coder and Reviewer ablations are still pending.
- Locator ablation result: `keyword_only` top-1 `0.286`, `keyword_symbol` top-1 `0.714`, `full` top-1 `1.0`.

## Engineering Notes

- On Windows, `git apply -` should receive patch content as bytes rather than `text=True` stdin. Text-mode stdin can alter newline handling enough for otherwise valid patches to fail.

### Milestone 6: SWE-bench Lite Compatibility

Goal:

- Add compatibility with SWE-bench Lite style metadata.

Deliverables:

- Dataset loader adapter
- Field mapping from `problem_statement`, `repo`, `base_commit`, and test metadata
- Small manual subset runner

Acceptance:

- The system can load and run a small selected subset without leaking gold patches to the Agent.

## Planned Resume Version After MVP

IssuePilot - Issue-to-PR Coding Agent

- Built a lightweight state-machine-based Coding Agent pipeline covering issue parsing, hybrid code localization, patch generation, test verification, reviewer feedback, and PR draft generation.
- Designed a hybrid Locator combining keyword search, symbol extraction, import tracing, and test affinity scoring to recall root-cause files from repositories.
- Implemented test-aware retry and failure attribution, routing `patch_error`, `test_failure`, `review_failed`, and `context_missing` cases into targeted repair attempts.
- Constructed a reproducible benchmark and ablation suite, reporting patch apply rate, test pass rate, root-cause file hit rate, retry count, and failure distribution with automatic Markdown reports.

## Risk Register

| Risk | Impact | Mitigation |
| --- | --- | --- |
| LLM outputs invalid diff | Patch cannot apply | Add diff validation and retry with parser error |
| Reviewer over-approves | False success | Force tests and patch application as hard gates |
| Locator misses root-cause file | Coder lacks context | Add expanded search when Reviewer classifies context missing |
| SWE-bench setup takes too long | MVP delayed | Start with local benchmark, add SWE-bench adapter later |
| Project looks like RepoPilot duplicate | Resume impact reduced | Emphasize Issue-to-PR workflow, PR draft, test-aware retry, and benchmark comparison |
