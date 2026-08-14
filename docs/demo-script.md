# IssuePilot Demo Script

Last updated: 2026-05-06

## 1. Opening

IssuePilot is a local Issue-to-PR Coding Agent.

The goal is not to build a chat coding demo. The goal is to model the software engineering workflow as a reproducible state machine:

```text
Planner -> Locator -> Coder -> PatchApplier -> TestRunner -> Reviewer -> Reporter
```

Each node writes structured state. The final output is a patch, PR draft, execution trace, metrics, and benchmark report.

## 2. Core Message

The project demonstrates three things:

- An end-to-end issue-to-patch workflow with explicit gates.
- Evaluation beyond a single happy-path demo.
- Practical hardening around LLM outputs: strict parsing, prompt-injection boundaries, patch repair, and reviewer fail-closed behavior.

## 3. Quick Architecture Walkthrough

Start with:

- `core/runner.py`
- `core/state.py`
- `agents/coder.py`
- `core/patch_applier.py`
- `agents/reviewer.py`
- `eval/benchmark.py`

Explain:

- `AgentState` is the contract between nodes.
- `Planner` extracts intent, acceptance criteria, and keywords.
- `Locator` ranks candidate files with hybrid search.
- `Coder` can use a fixed patch or DeepSeek LLM mode.
- `PatchApplier` validates and applies unified diffs.
- `TestRunner` runs the configured command.
- `Reviewer` is rule-based by default, with optional LLM semantic review.
- `Reporter` writes trace, metrics, patch, PR draft, and report artifacts.

## 4. Deterministic Benchmark

Run:

```powershell
python -m issuepilot.eval.benchmark
```

Latest report:

```text
reports/benchmark_20260506_162326
```

Key numbers:

```text
tasks: 8
task_success_rate: 0.875
expected_outcome_match_rate: 1.0
patch_apply_rate: 1.0
test_pass_rate: 0.875
root_cause_file_hit_rate: 1.0
top1_root_cause_accuracy: 1.0
```

How to explain:

The benchmark includes 7 successful tasks and 1 intended hard failure. The hard failure is counted against raw task success, but `expected_outcome_match_rate = 1.0` shows the system correctly attributes the intended failure as `test_failure`.

Mention the task mix:

- Synthetic tasks for controlled coverage.
- `cpython-114310` as a real issue adapted to a local snapshot.
- `requests-6628` as a real repo snapshot with source issue and merged PR metadata.

## 5. Real Repo Snapshot

Highlight:

```text
benchmark/tasks/requests-6628.yaml
examples/requests-jsondecode-mini
benchmark/patches/requests-6628.diff
```

Source:

- Issue: `https://github.com/psf/requests/issues/6628`
- PR: `https://github.com/psf/requests/pull/6629`

Story:

Requests had a bug where `requests.exceptions.JSONDecodeError` could not survive a pickle round-trip. The real fix adds `__reduce__` so pickle uses the JSON library's constructor arguments instead of reducing it as an `IOError`.

Why this matters:

This is not just a toy task. It preserves real issue metadata, a real merged PR, a local executable reproduction, and a gold patch aligned with upstream behavior.

## 6. Locator Ablation

Run:

```powershell
python -m issuepilot.eval.ablation
```

Latest report:

```text
reports/ablation_20260506_162439
```

Key numbers:

```text
keyword_only top1_root_cause_accuracy: 0.25
keyword_symbol top1_root_cause_accuracy: 0.75
full top1_root_cause_accuracy: 1.0
```

How to explain:

Patch files are fixed in this deterministic benchmark, so locator ablation isolates retrieval quality. Adding symbol extraction and import-neighbor boosting materially improves root-cause ranking.

## 7. LLM Coder Smoke

Run safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_llm_smoke_suite.ps1 -MaxRetries 2
```

Latest report:

```text
reports/llm_smoke_suite_20260506_145337
```

Key numbers:

```text
success_rate: 1.0
exact_contract_rate: 1.0
patch_apply_rate: 1.0
test_pass_rate: 1.0
```

How to explain:

This run does not use gold patches. The LLM Coder has to produce strict JSON with `patch`, `pr_title`, and `pr_body`. The Coder prompt contract is injected from `prompts/coder.txt`, and untrusted issue/repo/test/retry content is wrapped with prompt-injection guardrails.

## 8. Patch Repair Ablation

Run safely:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_repair_ablation.ps1
```

Latest report:

```text
reports/repair_ablation_20260506_154354
```

Key result:

```text
repair off success_rate: 0.2
repair on success_rate: 0.8
```

Observed repair types:

```text
hunk_count
final_newline
unique_deleted_line_fuzzy
```

How to explain:

LLMs often produce diffs that are nearly correct but fail mechanical application. The repair layer is intentionally guarded:

- It can normalize missing final newlines.
- It can recompute corrupt hunk counts only if `git apply --check` passes.
- It can apply fuzzy deleted-line repair only when the deleted line sequence appears exactly once.

The rejection tests are as important as the repairs: missing files, parent-directory paths, add-only failed hunks, and non-unique deleted lines are rejected.

## 9. Reviewer Evidence

Run fixed-patch reviewer evaluation:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_only.ps1
```

Latest passing-patch report:

```text
reports/reviewer_only_20260506_160317
```

Interpretation:

On fixed passing patches, both rule and LLM reviewers approve all tasks. This controls for Coder randomness and shows the LLM Reviewer integration, schema parsing, and fail-closed behavior work.

Then show the negative reviewer case:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_reviewer_negative.ps1
```

Latest report:

```text
reports/reviewer_only_20260506_161602
```

Key result:

```text
rule expected_review_match_rate: 0.0
llm expected_review_match_rate: 1.0
```

Story:

The issue asks `answer()` to return `43`. The patch only changes a comment and leaves `return 42`. The intentionally weak test still passes. The rule reviewer approves because apply/tests/changed files are green. The LLM Reviewer rejects it with:

```text
answer() still returns 42 instead of 43.
```

This is controlled evidence that the LLM Reviewer can catch a semantic miss beyond tests.

## 10. PR Artifact

Show:

- `core/git_workspace.py`
- `tests/test_git_workspace.py`
- `core/reporter.py`

Explain:

Successful runs can optionally prepare PR-ready artifacts:

```powershell
python -m issuepilot.core.runner `
  --issue-id local-001 `
  --issue-title "Fix issue" `
  --issue-body "Expected behavior: ..." `
  --repo-path path/to/repo `
  --test-command "pytest" `
  --coder-mode patch_file `
  --patch-file path/to/change.diff `
  --prepare-pr-artifact
```

Default behavior is dry-run artifact generation. Creating a local branch and commit is opt-in with `--create-pr-branch`.

Positioning:

This keeps the demo focused on reproducible local PR readiness without adding GitHub auth, branch protection, or hosted CI complexity.

## 11. Tests

Run:

```powershell
python -m unittest discover -s tests -v
```

Latest result:

```text
51 tests OK
```

Coverage areas:

- Coder modes and parser contract.
- LLM client configuration errors.
- Prompt-injection wrapping.
- Patch apply taxonomy and repair guardrails.
- Reviewer schema and LLM mode fail-closed behavior.
- Reviewer-only positive and negative fixed-patch evaluation.
- Git workspace PR artifacts.
- Benchmark and ablation reports.

## 12. Suggested Interview Narrative

Use this order:

1. Start with the state-machine pipeline.
2. Show deterministic benchmark and expected outcome matching.
3. Show the real Requests snapshot.
4. Show locator ablation.
5. Show LLM smoke suite without gold patches.
6. Show patch repair ablation.
7. Show reviewer negative case.
8. Close with PR artifact readiness.

Closing line:

IssuePilot is not just an agent that can produce a patch. It is an evaluated issue-to-PR workflow with explicit contracts, reproducible reports, and guardrails around the places where coding agents usually fail.

## 13. Good Follow-Up Answers

If asked why not LangGraph:

The explicit state machine made the node contracts, traces, and tests easier to reason about for the MVP. It can be migrated to LangGraph later once the behavior is stable.

If asked why not create hosted GitHub PRs:

The local Git workspace manager already creates PR-ready artifacts and can create a branch/commit. Hosted PR creation is mostly integration work around auth and repository permissions, so I kept it out of the core evaluation loop.

If asked whether rule Reviewer is enough:

Rule Reviewer is useful as a deterministic gate for patch application, tests, and non-empty changes. The negative fixed-patch case shows why semantic review needs either stronger tests or an LLM Reviewer.

If asked about reliability:

The system does not trust raw LLM output. Coder and Reviewer outputs are schema validated, prompts wrap untrusted input, patch application is checked by `git apply`, tests are required, and repair logic is deliberately conservative.
