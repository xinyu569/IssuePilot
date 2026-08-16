# IssuePilot - Issue-to-PR Coding Agent

IssuePilot is a lightweight Coding Agent system that turns a GitHub Issue or plain issue text into an executable patch, a PR draft, and a reproducible evaluation report.

The project is designed for Coding Agent, Agent evaluation, and LLM application engineering scenarios. It focuses on controllable state transitions, code localization, patch generation, test-based verification, reviewer feedback, and traceable reporting.

## Project Positioning

Input:

- GitHub Issue URL, or issue title and issue body
- Target repository path
- Optional test command and benchmark metadata

Output:

- Unified diff patch
- PR title and PR body
- Trace file for each node execution
- Markdown evaluation report
- Metrics for benchmark comparison

Core value:

- End-to-end Issue-to-PR workflow, not a chat demo
- Explicit state machine for controllable Agent execution
- Hybrid code localization reused from RepoPilot-style Context Builder ideas
- Test-aware verification instead of relying only on LLM self-review
- Reproducible benchmark, ablation, and failure analysis

## Architecture Overview

```text
GitHub Issue (title/body/labels only)
    |
    v
Planner -> Locator -> MiniEngine bash loop (Docker)
                         |
                         v
Independent patch apply + test verification
                         |
                         v
Reviewer fail-closed gate -> resume the same MiniEngine session
                         |
                         v
Reporter -> immutable analysis artifact -> explicit publish job
```

Retry policy:

- The outer runner retries at most 3 times by default.
- Reviewer feedback and test output resume the same MiniEngine session.
- If the retry budget is exhausted, the run is marked as `max_retry`.
- Inner-agent and Reviewer usage share a hard `--max-cost` limit.

Success criteria:

- Patch is syntactically valid.
- Patch can be applied to the target repository.
- Required tests pass.
- Reviewer confirms that acceptance criteria are satisfied.

## Repository Layout

```text
issuepilot/
|-- README.md
|-- src/issuepilot/
|   |-- agents/
|   |-- core/
|   |-- engines/
|   |-- eval/
|   |-- integrations/
|   |-- run/
|   |-- search/
|   `-- prompts/
|-- benchmark/
|-- examples/
|-- tests/
|-- reports/
`-- docs/
```

## MVP Scope

The first working version should include:

- Local issue text input
- Local repository input
- Planner JSON output
- Hybrid file localization
- Unified diff generation
- Patch validation and application
- Pytest command execution
- Reviewer feedback loop
- Trace recording
- Markdown report generation
- 6-10 self-constructed benchmark tasks

SWE-bench Lite and Verified runs are supported through a resumable, budget-gated evaluation adapter. Real model and
official harness runs remain explicit operator actions rather than CI jobs.

## Current Status

Completed:

- Project direction selected: Issue-to-PR Coding Agent
- Core pipeline defined
- State fields drafted
- Node responsibilities drafted
- Evaluation metrics drafted
- Risk review completed for Reviewer reliability and SWE-bench Lite integration
- Python package skeleton created
- Explicit state-machine runner implemented
- Initial deterministic PatchApplier, TestRunner, Reviewer guardrails, and Reporter implemented
- Hand-written patch injection supported through the CLI
- Unit smoke tests added for patch apply, test execution, trace, and reporting
- Local benchmark runner implemented with synthetic tasks, adapted real issues, and real repository snapshots, including 1 intended hard failure for attribution
- Hybrid search now includes keyword, filename, Python symbol, and import-neighbor scoring
- Benchmark tasks support expected outcomes and expected failure types
- Reviewer output now has a strict schema validator
- Reviewer supports optional DeepSeek-backed semantic review through `--reviewer-mode llm`, with fail-closed hard gates
- Locator ablation runner compares `keyword_only`, `keyword_symbol`, and `full` retrieval modes
- Planner, Coder, and Reviewer prompts now define concrete input/output contracts
- PatchApplier now classifies `empty_patch`, `invalid_diff_format`, `apply_check_failed`, `apply_failed`, and `changed_files_empty`
- Coder supports `dummy`, `patch_file`, and `llm` modes
- DeepSeek HTTP transport, `CoderResult`, and LLM output parsing are implemented
- DeepSeek-backed LLM smoke suite runs multiple benchmark tasks without gold patches
- Coder prompt contract is injected into the LLM request; latest LLM suite reached exact contract rate `1.0`
- Coder and Reviewer prompts wrap issue text, repository context, patches, test output, and retry feedback as untrusted data with prompt-injection guardrails
- PatchApplier includes guarded repair for common LLM diff defects:
  - missing final newline
  - incorrect unified diff hunk counts
  - unique deleted-line fuzzy apply with regenerated diff
- Patch repair can be disabled with `--disable-patch-repair`, enabling repair ablation
- Local Git workspace manager can turn a modified git worktree into a PR-ready branch, commit, and JSON/Markdown artifact
- Successful pipeline runs can optionally emit PR artifacts with `--prepare-pr-artifact`; dry-run is the default unless `--create-pr-branch` is passed
- Reviewer-only evaluation supports expected reviewer outcomes, including negative fixed-patch cases under `benchmark/reviewer_negative`
- Benchmark metadata includes `source_pr_url` for real issues with corresponding merged PRs
- MiniEngine provides a resumable bash inner loop with Docker and local environments
- Locator file access works against host and sandbox environments
- Submitted patches are independently reapplied and tested before Reviewer approval
- GitHub issue ingestion is allowlisted and read-only; comments are intentionally excluded
- GitHub analysis defaults to dry-run and emits a hash-bound publication artifact
- Publication blocks secrets, unsafe paths, binary patches, and `.github/workflows/` changes
- GitHub Actions separates token-free analysis from opt-in, least-privilege publishing
- SWE-bench evaluation emits official JSON/JSONL predictions, keeps official resolution verdicts fail-closed, and
  supports four prompt-controlled ablation variants plus separately scored Reviewer rejection patches

Not implemented yet:

- Coder ablation runner
- GitHub App authentication

## Local Benchmark

Run the local benchmark suite:

```bash
python -m issuepilot.eval.benchmark
```

Current included task:

- `answer-001`: tiny single-file Python bug fix
- `parser-001`: single-file parser bug fix
- `config-001`: cross-file config bug fix where the issue appears in `load_config` but the root cause is in an imported helper
- `slug-001`: feature task that adds punctuation-aware slug generation
- `stats-001`: bug-fix task with two collected `unittest` cases in the target repository
- `hard-001`: intentionally incomplete hard feature task that fails tests and exercises failure attribution
- `cpython-114310`: real CPython issue adapted to a local minimal snapshot, preserving source issue and repo metadata
- `requests-6628`: real Requests issue/PR snapshot for `JSONDecodeError` pickle deserialization, preserving source issue and merged PR metadata

The benchmark report separates task success from expected outcome matching. This keeps intended failures visible in `task_success_rate` while still proving failure attribution behaved as expected.

## SWE-bench Evaluation

Preview a run's upper-bound cost without loading model credentials or starting work:

```bash
python -m issuepilot.eval.swebench run \
  --dataset SWE-bench/SWE-bench_Lite \
  --revision <40-character-hugging-face-commit> \
  --variant baseline \
  --output reports/swebench/baseline \
  --limit 20 \
  --max-cost-per-instance 2.0 \
  --max-total-cost 20.0
```

Add `--confirm-budget` only after reviewing the estimate. The four comparable variants are `baseline`, `locator`,
`reviewer`, and `full`; all use the same packaged SWE-bench prompt. `resolved` remains unknown until an official
SWE-bench harness report is explicitly imported. See [docs/evaluation.md](docs/evaluation.md) for the complete,
two-pass scoring and resume procedure.

Latest deterministic benchmark:

- Report: `reports/benchmark_20260814_162335`
- Tasks: `8`
- `task_success_rate = 0.875`
- `expected_outcome_match_rate = 1.0`
- `patch_apply_rate = 1.0`
- `test_pass_rate = 0.875`
- `root_cause_file_hit_rate = 1.0`
- `top1_root_cause_accuracy = 1.0`
- `real_repo_snapshot` task: `requests-6628` passed with root cause `requests/exceptions.py`
- `stats-001` now executes two discovered tests. Earlier reports accidentally treated its pytest-style
  functions as a passing zero-test `unittest` run and are not comparable for that task.

## Current CLI Smoke Path

Run the pipeline with a pre-written unified diff:

```bash
python -m issuepilot.core.runner \
  --issue-id local-001 \
  --issue-title "Fix failing behavior" \
  --issue-body "Expected behavior: describe the acceptance criteria." \
  --repo-path path/to/repo \
  --test-command "pytest" \
  --coder-mode patch_file \
  --patch-file path/to/change.diff
```

Run with any LiteLLM-supported model:

```bash
python -m issuepilot.core.runner --issue-title "Fix issue" --repo-path path/to/repo --coder-mode llm
```

Configure:

- `ISSUEPILOT_LLM_API_KEY`
- `ISSUEPILOT_LLM_MODEL`, default `deepseek-chat` and mapped to `deepseek/deepseek-chat`
- `ISSUEPILOT_LLM_PROVIDER`, default `deepseek` for unqualified model names
- `ISSUEPILOT_LLM_BASE_URL`, optional; defaults to `https://api.deepseek.com` for DeepSeek

Missing configuration is reported as `llm_configuration_error`; malformed LLM JSON is reported as `llm_parse_error`.

## GitHub Issue Workflow

The public issue workflow requires Docker. It reads only the issue title, body, and labels; issue comments are not
included. The repository must be explicitly allowlisted:

```bash
export ISSUEPILOT_ALLOWED_REPOS=owner/repository
export ISSUEPILOT_LLM_API_KEY=...
export ISSUEPILOT_LLM_MODEL=deepseek-chat

issuepilot fix https://github.com/owner/repository/issues/123 \
  --env docker \
  --engine mini \
  --docker-image your-project-test-image \
  --test-command "python -m pytest" \
  --max-cost 2.0
```

This command is a dry run by default. It writes `github_analysis.json` and `publication_draft.json` under
`reports/github/` and performs no GitHub write request. Publish a reviewed artifact explicitly with:

```bash
GITHUB_TOKEN=... issuepilot publish reports/github/github_analysis.json --open-pr
```

Publishing uses a fresh clone and rejects a changed base commit or patch hash. A successful artifact creates
`issuepilot/issue-{number}` and opens a PR; a failed artifact posts its prepared failure comment. The agent container
never receives the GitHub token or model API key.

The `IssuePilot` workflow runs only for the `issuepilot` label. Its publish job is disabled unless the repository
variable `ISSUEPILOT_OPEN_PR` is exactly `true`. Configure these repository settings before enabling it:

- Variable: `ISSUEPILOT_DOCKER_IMAGE`
- Variable: `ISSUEPILOT_TEST_COMMAND`
- Optional variables: `ISSUEPILOT_LLM_PROVIDER`, `ISSUEPILOT_LLM_MODEL`, and `ISSUEPILOT_LLM_BASE_URL`
- Secret: `ISSUEPILOT_LLM_API_KEY`

Run a safe single-task LLM smoke without using gold patches:

```bash
python -m issuepilot.eval.llm_smoke --task benchmark/tasks/answer-001.yaml
```

Run the multi-task DeepSeek LLM smoke suite with secure key prompting:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_llm_smoke_suite.ps1 -MaxRetries 2
```

Latest LLM smoke suite result:

- Report: `reports/llm_smoke_suite_20260506_145337`
- Tasks: `5`
- `success_rate = 1.0`
- `exact_contract_rate = 1.0`
- `parse_failure_rate = 0.0`
- `patch_apply_rate = 1.0`
- `test_pass_rate = 1.0`
- `repair_type_distribution` tracks deterministic guardrail usage.

Run local tests:

```bash
python -m unittest discover -s tests -v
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

Current local test suite covers coder modes, runner behavior, patch application failure taxonomy, guarded patch repair, reviewer schema validation, hybrid search, benchmark reports, LLM smoke reporting, and locator ablation.

Run locator ablation:

```bash
python -m issuepilot.eval.ablation
```

Run LLM patch repair ablation:

```powershell
python -m issuepilot.eval.repair_ablation --task-ids answer-001 parser-001
```

Run DeepSeek-backed repair ablation with secure key prompting:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_repair_ablation.ps1
```

Latest repair ablation:

- Report: `reports/repair_ablation_20260506_154354`
- Repair off: `success_rate = 0.2`, `patch_apply_rate = 0.2`, `test_pass_rate = 0.2`
- Repair on: `success_rate = 0.8`, `patch_apply_rate = 0.8`, `test_pass_rate = 0.8`
- `exact_contract_rate = 1.0` in both variants
- Repair types observed with repair on: `hunk_count`, `final_newline`, `unique_deleted_line_fuzzy`

Run DeepSeek-backed Reviewer ablation with secure key prompting:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_ablation.ps1
```

Run Reviewer-only evaluation on fixed benchmark patches:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_only.ps1
```

Run Reviewer-only negative fixed-patch cases:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_negative.ps1
```

Latest Reviewer ablation:

- Report: `reports/reviewer_ablation_20260506_155557`
- Rule Reviewer variant: `success_rate = 0.8`, `review_pass_rate = 0.8`, `reviewer_parse_success_rate = 1.0`
- LLM Reviewer variant: `success_rate = 1.0`, `review_pass_rate = 1.0`, `reviewer_parse_success_rate = 1.0`
- Interpretation: this run proves LLM Reviewer transport, schema parsing, and fail-closed integration work. The success-rate difference is not a controlled semantic-review comparison because each variant generated fresh LLM Coder patches.

Latest Reviewer-only fixed-patch evaluation:

- Report: `reports/reviewer_only_20260506_160317`
- Rule Reviewer: `review_pass_rate = 1.0`, `reviewer_parse_success_rate = 1.0`
- LLM Reviewer: `review_pass_rate = 1.0`, `reviewer_parse_success_rate = 1.0`
- Interpretation: on the same passing fixed patches, both reviewers approve all tasks; LLM Reviewer produces more task-specific review reasons, while the rule Reviewer remains a deterministic gate.

Reviewer-only negative case support:

- Case path: `benchmark/reviewer_negative/semantic-comment-001.yaml`
- Fixture: issue asks `answer()` to return `43`, patch only changes a comment, and the intentionally weak test still asserts `42`
- Expected reviewer outcome: `expected_review_passed = false`
- Latest report: `reports/reviewer_only_20260506_161602`
- Rule Reviewer: `review_pass_rate = 1.0`, `expected_review_match_rate = 0.0`
- LLM Reviewer: `review_pass_rate = 0.0`, `expected_review_match_rate = 1.0`, `failure_distribution = {'review_failed': 1}`
- Interpretation: with the same fixed patch and passing weak tests, LLM Reviewer correctly rejected the semantic miss: `answer() still returns 42 instead of 43.`

Current locator ablation result:

- Report: `reports/ablation_20260506_162439`
- `keyword_only`: top-1 root-cause accuracy `0.25`
- `keyword_symbol`: top-1 root-cause accuracy `0.75`
- `full`: top-1 root-cause accuracy `1.0`

Interview walkthrough:

- Demo script: `docs/demo-script.md`

## Resume Draft

IssuePilot - Issue-to-PR Coding Agent

Designed and implemented a lightweight state-machine-based Multi-Agent system covering issue understanding, code localization, patch generation, test verification, reviewer feedback, and PR draft generation. Built a hybrid search strategy for cross-file context retrieval, added test-aware self-repair with up to 3 retry rounds, and generated traceable Markdown reports for benchmark analysis and failure attribution.
