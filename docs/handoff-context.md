# IssuePilot Handoff Context

Last updated: 2026-05-06

## Project

IssuePilot is an Issue-to-PR Coding Agent.

Input:

- GitHub Issue URL or issue title/body
- Target repository
- Optional test command and benchmark metadata

Output:

- Unified diff patch
- PR title and body
- Node trajectory trace
- Evaluation report
- Metrics for benchmark and ablation

Core pipeline:

```text
Planner -> Locator -> Coder -> PatchApplier -> TestRunner -> Reviewer -> Reporter
```

Success requires:

```text
patch_apply_ok == True
test_passed == True
review_passed == True
```

The first version intentionally uses a lightweight explicit state machine instead of LangGraph.

## Current Implementation

Important modules:

- `core/state.py`
  - `AgentState`
  - `AttemptRecord`
  - `coder_mode`
  - `locator_mode`
  - `patch_error_detail`
  - `coder_raw_output`
  - `coder_parse_success`
  - `coder_parse_error`
  - `coder_parse_warning`
  - `coder_contract_exact`
  - `patch_repair_applied`
  - `patch_repair_types`
  - `patch_repair_warning`
- `core/runner.py`
  - Main explicit state machine runner
  - CLI entrypoint
- `core/patch_applier.py`
  - Applies unified diff with `git apply`
  - Uses bytes stdin on Windows
  - Guarded repair for common LLM diff defects:
    - `final_newline`
    - `hunk_count`
    - `unique_deleted_line_fuzzy`
  - Fuzzy repair only applies when deleted-line sequence is unique in the target file, then regenerates a clean unified diff.
  - Repair can be disabled with `patch_repair_enabled=False` or `--disable-patch-repair`
  - Failure taxonomy:
    - `empty_patch`
    - `invalid_diff_format`
    - `apply_check_failed`
    - `apply_failed`
    - `changed_files_empty`
- `core/test_runner.py`
  - Runs configured test command
  - Captures stdout/stderr/duration/failing tests
- `core/reporter.py`
  - Writes `trace.json`, `metrics.json`, `patch.diff`, `pr.md`, `report.md`
  - Optionally writes `pr_artifact.json` and `pr_artifact.md` for successful runs when `prepare_pr_artifact=True`
- `src/issuepilot/core/models.py`
  - mini-swe-agent/LiteLLM model wrapper
  - Env config:
    - `ISSUEPILOT_LLM_API_KEY`
    - `ISSUEPILOT_LLM_MODEL`, default `deepseek-chat` and mapped to `deepseek/deepseek-chat`
    - `ISSUEPILOT_LLM_PROVIDER`, default `deepseek` for unqualified model names
    - `ISSUEPILOT_LLM_BASE_URL`, optional with a DeepSeek-compatible default
  - Supports any LiteLLM model name
- `core/git_workspace.py`
  - Local Git workspace manager for PR-ready artifacts
  - Can create `issuepilot/...` branch and commit selected changed files
  - Can run in `--dry-run` mode to emit artifacts without branch/commit
  - Writes JSON artifact and optional Markdown artifact
  - Rejects non-git repos, missing changes, empty changed file lists, and unsafe paths
  - Integrated into successful pipeline reporting behind opt-in flags; dry-run is the default
- `agents/planner.py`
  - Rule-based placeholder Planner
- `agents/locator.py`
  - Calls hybrid search
- `agents/coder.py`
  - Supports `dummy`, `patch_file`, and `llm` modes
  - LLM mode calls DeepSeek, parses output, writes result to state
  - Injects `prompts/coder.txt` contract into the LLM prompt
  - Wraps issue text, context chunks, test output, reviewer output, and retry instructions as untrusted data
  - Retry prompt includes previous patch application error, test output, reviewer output, and retry instruction
- `agents/coder_parser.py`
  - `CoderResult`
  - Parses LLM raw output into:
    - `patch`
    - `pr_title`
    - `pr_body`
    - `raw_output`
    - `parse_success`
    - `parse_error`
    - `parse_warning`
    - `contract_exact`
  - Handles plain JSON and fenced JSON
  - Bad JSON or missing required fields becomes `llm_parse_error`
  - Compatibility fallback recovers non-contract `changes[].diff` output when safe
- `agents/reviewer.py`
  - Rule-based Reviewer by default
  - Optional LLM-backed Reviewer with `reviewer_mode=llm`
  - LLM Reviewer injects `prompts/reviewer.txt`, validates strict schema, and fails closed on configuration, transport, JSON, or schema errors
  - Wraps issue text, context chunks, patch, changed files, and test output as untrusted data
  - Hard gates still override LLM output: patch must apply, tests must pass, and changed files must be non-empty
  - Emits schema-shaped reviewer output
- `agents/prompt_security.py`
  - Shared prompt-injection guardrails
  - Provides `UNTRUSTED_INPUT_RULES` and XML-like untrusted input blocks
- `agents/reviewer_schema.py`
  - Strict Reviewer output validator
- `search/hybrid_search.py`
  - Modes:
    - `keyword_only`
    - `keyword_symbol`
    - `full`
  - `full` includes one-hop import-neighbor boost
- `eval/benchmark.py`
  - Runs local benchmark tasks with fixed patch files
  - Writes `source_pr_url` for real issue tasks that have a corresponding merged PR
- `eval/ablation.py`
  - Runs locator ablation across `keyword_only`, `keyword_symbol`, `full`
- `eval/repair_ablation.py`
  - Runs LLM smoke suite twice: patch repair disabled and enabled
  - Reports side-by-side success/apply/test/repair rates
- `eval/reviewer_ablation.py`
  - Runs LLM smoke suite twice: rule-based Reviewer and LLM-backed Reviewer
  - Reports side-by-side success/review/parse/apply/test rates
- `eval/reviewer_only.py`
  - Evaluates rule vs LLM Reviewer on fixed benchmark patches without rerunning Coder
  - Applies fixed patch, runs tests, then calls Reviewer modes for fairer Reviewer comparison
  - Supports expected reviewer outcomes for negative fixed-patch cases
- `eval/llm_smoke.py`
  - Runs a single task with `coder_mode=llm`
  - Does not use gold patch
  - Writes `summary.md` and `summary.json`
- `eval/llm_smoke_suite.py`
  - Runs multiple tasks with `coder_mode=llm`
  - Does not use gold patches
  - Writes `summary.md`, `summary.json`, and `tasks.csv`
  - Reports exact contract rate, fallback recovery rate, parse failure rate, patch repair rate, and repair type distribution
- `scripts/run_llm_smoke.ps1`
  - Prompts for DeepSeek API key securely
  - Sets env var only for the script process
  - Runs LLM smoke
  - Removes key after run
- `scripts/run_llm_smoke_suite.ps1`
  - Prompts for DeepSeek API key securely
  - Runs the multi-task LLM smoke suite
  - Removes key after run
- `scripts/run_repair_ablation.ps1`
  - Prompts for DeepSeek API key securely
  - Runs patch repair ablation with repair disabled vs enabled
  - Removes key after run
- `scripts/run_reviewer_ablation.ps1`
  - Prompts for DeepSeek API key securely
  - Runs Reviewer ablation with rule vs LLM Reviewer
  - Removes key after run
- `scripts/run_reviewer_only.ps1`
  - Prompts for DeepSeek API key securely
  - Runs Reviewer-only evaluation on fixed patches
  - Removes key after run
- `scripts/run_reviewer_negative.ps1`
  - Prompts for DeepSeek API key securely
  - Runs Reviewer-only negative fixed-patch cases from `benchmark/reviewer_negative`
  - Removes key after run

## Prompts

Prompt files are real contracts now:

- `prompts/planner.txt`
  - Strict JSON plan
  - Fields: `task_type`, `intent`, `acceptance_criteria`, `keywords`, `risk_notes`
- `prompts/coder.txt`
  - Strict JSON Coder result
  - Fields: `patch`, `pr_title`, `pr_body`, `changed_files`, `assumptions`
  - Requires valid unified diff with `diff --git`
- `prompts/reviewer.txt`
  - Strict JSON Reviewer output
  - Matches `agents/reviewer_schema.py`

## Benchmark Tasks

There are 8 benchmark tasks:

- `answer-001`
  - Synthetic
  - Easy bug fix
  - Single-file
- `parser-001`
  - Synthetic
  - Easy bug fix
  - Single-file parser issue
- `config-001`
  - Synthetic
  - Medium bug fix
  - Cross-file issue
  - Issue appears in `load_config`, root cause is `env_reader.py`
- `slug-001`
  - Synthetic
  - Medium feature
  - Adds punctuation-aware slugify behavior
- `stats-001`
  - Synthetic
  - Medium bug fix
  - Target repo includes existing tests
- `hard-001`
  - Synthetic
  - Hard feature
  - Intentionally incomplete patch
  - Expected failure:
    - `expected_outcome: fail`
    - `expected_failure_type: test_failure`
- `cpython-114310`
  - Real issue adapted to local minimal snapshot
  - Source issue: `https://github.com/python/cpython/issues/114310`
  - Source repo: `https://github.com/python/cpython`
  - Bug: `urllib.robotparser` wildcard `*` gets quoted to `%2A`
- `requests-6628`
  - Real repo snapshot adapted from Requests
  - Source issue: `https://github.com/psf/requests/issues/6628`
  - Source PR: `https://github.com/psf/requests/pull/6629`
  - Source repo: `https://github.com/psf/requests`
  - Bug: `requests.exceptions.JSONDecodeError` cannot survive a pickle round-trip because the inherited reduce method drops JSON-specific constructor arguments.

Benchmark expected result:

- 8 tasks total
- 7 success
- 1 intended failure
- `task_success_rate = 0.875`
- `expected_outcome_match_rate = 1.0`
- `patch_apply_rate = 1.0`
- `test_pass_rate = 0.875`
- `root_cause_file_hit_rate = 1.0`
- `top1_root_cause_accuracy = 1.0`
- `failure_distribution = {'none': 7, 'test_failure': 1}`

Latest known benchmark report:

- `reports/benchmark_20260506_162326`

## Locator Ablation

Command:

```powershell
python -m issuepilot.eval.ablation
```

Latest known result:

- Report: `reports/ablation_20260506_162439`
- `keyword_only`
  - top-1 root-cause accuracy `0.25`
- `keyword_symbol`
  - top-1 root-cause accuracy `0.75`
- `full`
  - top-1 root-cause accuracy `1.0`

This is useful for resume/interview:

- The full Locator improves cross-module root-cause ranking over keyword-only retrieval.
- Patch files are fixed in MVP benchmark, so ablation evaluates localization quality, not patch generation quality.

## LLM Smoke

Safe helper:

```powershell
cd F:\front\issue-to-pr-agent
powershell -ExecutionPolicy Bypass -File .\scripts\run_llm_smoke.ps1
```

It prompts for the DeepSeek key, sets env only in the script process, runs:

```powershell
python -m issuepilot.eval.llm_smoke --task benchmark/tasks/answer-001.yaml
```

Then removes the key.

Latest real DeepSeek LLM smoke suite:

- Report: `reports/llm_smoke_suite_20260506_145337`
- Task count: `5`
- Status: all 5 tasks successful
- `success_rate = 1.0`
- `exact_contract_rate = 1.0`
- `fallback_recovery_rate = 0.0`
- `parse_failure_rate = 0.0`
- `patch_apply_rate = 1.0`
- `patch_repair_rate = 0.8`
- `test_pass_rate = 1.0`
- `review_pass_rate = 1.0`
- `failure_distribution = {'none': 5}`

Repair type interpretation:

- `final_newline`: normalizes patches missing a trailing newline.
- `hunk_count`: recomputes unified diff hunk line counts and only keeps the repair if `git apply --check` passes.
- `unique_deleted_line_fuzzy`: applies context-mismatched hunks only when deleted lines appear exactly once in the target file, then regenerates a clean unified diff.

Latest deterministic benchmark after real repo snapshot addition:

- Report: `reports/benchmark_20260506_162326`
- Task count: `8`
- `task_success_rate = 0.875`
- `expected_outcome_match_rate = 1.0`
- `patch_apply_rate = 1.0`
- `test_pass_rate = 0.875`
- `root_cause_file_hit_rate = 1.0`
- `top1_root_cause_accuracy = 1.0`
- `real_repo_snapshot` group:
  - `task_count = 1`
  - `task_success_rate = 1.0`
  - task `requests-6628` passed with root cause `requests/exceptions.py`

## Commands

Run tests:

```powershell
python -m unittest discover -s tests -v
```

Current suite:

- 51 tests passing

Run benchmark:

```powershell
python -m issuepilot.eval.benchmark
```

Run locator ablation:

```powershell
python -m issuepilot.eval.ablation
```

Run patch repair ablation:

```powershell
python -m issuepilot.eval.repair_ablation --task-ids answer-001 parser-001
```

Run DeepSeek-backed patch repair ablation safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_repair_ablation.ps1
```

Run DeepSeek-backed Reviewer ablation safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_ablation.ps1
```

Run Reviewer-only fixed-patch evaluation safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_only.ps1
```

Run Reviewer-only negative fixed-patch evaluation safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_negative.ps1
```

Latest real DeepSeek Reviewer-only fixed-patch evaluation:

- Report: `reports/reviewer_only_20260506_160317`
- Rule Reviewer:
  - `review_pass_rate = 1.0`
  - `reviewer_parse_success_rate = 1.0`
- LLM Reviewer:
  - `review_pass_rate = 1.0`
  - `reviewer_parse_success_rate = 1.0`
- Interpretation:
  - Fixed patch evaluation controls for Coder randomness.
  - Both Reviewers approve all passing patches.
  - LLM Reviewer produces more task-specific review reasons than the deterministic rule Reviewer.
  - Passing-patch evaluation alone does not prove semantic defect detection; use the negative fixed-patch suite below for that.

Reviewer-only negative fixed-patch suite:

- Case path: `benchmark/reviewer_negative/semantic-comment-001.yaml`
- Patch path: `benchmark/reviewer_negative/semantic-comment-001.diff`
- Repo path: `examples/reviewer-negative-answer`
- Scenario:
  - issue asks `answer()` to return `43`
  - fixed patch only changes a comment and leaves `return 42`
  - weak test command still asserts `answer() == 42`
  - `expected_review_passed: false`
- Deterministic local check:
  - Rule Reviewer passes because apply/tests/changed_files are all green
  - `expected_review_match_rate = 0.0` for rule mode on this negative case
- Latest real DeepSeek negative Reviewer-only run:
  - Report: `reports/reviewer_only_20260506_161602`
  - Rule Reviewer:
    - `review_pass_rate = 1.0`
    - `expected_review_match_rate = 0.0`
    - Failure distribution: `{'none': 1}`
  - LLM Reviewer:
    - `review_pass_rate = 0.0`
    - `expected_review_match_rate = 1.0`
    - `reviewer_parse_success_rate = 1.0`
    - Failure distribution: `{'review_failed': 1}`
    - Reason: `answer() still returns 42 instead of 43.`
  - Interpretation:
    - This is the first controlled evidence that LLM Reviewer can catch a semantic miss that rule Reviewer and weak tests both miss.

Latest real DeepSeek Reviewer ablation:

- Report: `reports/reviewer_ablation_20260506_155557`
- Rule Reviewer variant:
  - `success_rate = 0.8`
  - `review_pass_rate = 0.8`
  - `reviewer_parse_success_rate = 1.0`
- LLM Reviewer variant:
  - `success_rate = 1.0`
  - `review_pass_rate = 1.0`
  - `reviewer_parse_success_rate = 1.0`
- Interpretation:
  - LLM Reviewer transport, schema parsing, and fail-closed integration work.
  - Do not overclaim semantic superiority from this ablation because each variant generated fresh LLM Coder patches; the rule variant failed on `slug-001` before review due to patch apply failure.

Latest real DeepSeek patch repair ablation:

- Report: `reports/repair_ablation_20260506_154354`
- Repair off:
  - `success_rate = 0.2`
  - `patch_apply_rate = 0.2`
  - `test_pass_rate = 0.2`
  - `failure_distribution = {'apply_failed': 4, 'none': 1}`
  - `patch_error_kind_distribution = {'corrupt_patch': 3, 'context_mismatch': 1}`
- Repair on:
  - `success_rate = 0.8`
  - `patch_apply_rate = 0.8`
  - `test_pass_rate = 0.8`
  - `patch_repair_rate = 0.8`
  - `repair_type_distribution = {'hunk_count': 2, 'final_newline': 3, 'unique_deleted_line_fuzzy': 1}`
- `exact_contract_rate = 1.0` in both variants, so the lift comes from patch repair guardrails rather than output contract recovery.

Run LLM smoke:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_llm_smoke.ps1
```

Run multi-task LLM smoke suite:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_llm_smoke_suite.ps1 -MaxRetries 2
```

Run a patch-file task manually:

```powershell
python -m issuepilot.core.runner `
  --issue-id local-001 `
  --issue-title "Fix failing behavior" `
  --issue-body "Expected behavior: describe the acceptance criteria." `
  --repo-path path/to/repo `
  --test-command "pytest" `
  --coder-mode patch_file `
  --patch-file path/to/change.diff
```

Create a local PR-ready branch artifact from an already modified git repository:

```powershell
python -m issuepilot.core.git_workspace `
  --repo-path path/to/repo `
  --issue-id local-001 `
  --pr-title "Fix issue" `
  --pr-body-file path/to/pr.md `
  --changed-files app.py `
  --artifact-out reports/pr_artifact.json `
  --markdown-out reports/pr_artifact.md
```

Use `--dry-run` to write artifacts without creating a branch or commit.

## Important Security Note

Do not commit API keys or pass them on the command line.

Use the PowerShell helper scripts, which prompt securely and clear `ISSUEPILOT_LLM_API_KEY` after running.

## Engineering Notes

- On Windows, `git apply -` must receive patch content as bytes rather than `text=True` stdin. Text-mode stdin can alter newline handling and make valid patches fail.
- No `.git` repo currently exists in the project directory unless the user initializes one later.
- The workspace path is:

```text
F:\front\issue-to-pr-agent
```

## Suggested Next Step

The project is now in a strong interview-demo state. Use `docs/demo-script.md` as the primary walkthrough.

Potential next implementation work:

1. Add a second `real_repo_snapshot` task from python-dotenv.
2. Add more negative Reviewer-only cases with wrong file, incomplete behavior, and misleading tests.
3. Add a Coder ablation runner.
