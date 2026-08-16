# Evaluation Plan

## Benchmark Strategy

The evaluation should be staged.

Stage 1:

- Use 6-10 self-constructed local benchmark tasks.
- Each task should be small enough to run quickly.
- Each task should have a known ground-truth file list and a test command.

Stage 2:

- Add a SWE-bench Lite compatible loader.
- Start with a very small subset, preferably the dev split or manually selected instances.
- Do not claim full SWE-bench Lite evaluation until the official harness is actually running.

## Why Not Start With Full SWE-bench Lite

SWE-bench Lite is valuable but heavy for an MVP:

- It is mostly bug-fix oriented, not balanced across feature and refactor tasks.
- The official evaluation path depends on controlled environments and test patches.
- Environment setup can consume more time than the Agent implementation.
- Gold patches must not be leaked into the Agent context.
- Some instances require nontrivial dependency and version handling.

The project should first prove its own pipeline on a controlled benchmark, then add SWE-bench compatibility.

## Local Benchmark Format

```yaml
id: dotenv-001
repo: examples/python-dotenv
base_commit: null
issue_title: "Variable expansion fails when default value contains colon"
issue_body: |
  When parsing ${HOST:-localhost:8000}, the parser incorrectly splits the value.
  Expected behavior: the default value should preserve the colon.
test_command: "pytest tests/test_parser.py"
ground_truth_files:
  - src/dotenv/parser.py
difficulty: medium
task_type: bug_fix
tags:
  - parser
  - regression
```

## Metrics

| Metric | Meaning |
| --- | --- |
| `patch_generation_rate` | Ratio of runs that produce a valid unified diff |
| `patch_apply_rate` | Ratio of runs whose patch applies cleanly |
| `test_pass_rate` | Ratio of runs whose configured tests pass |
| `review_pass_rate` | Ratio of runs approved by Reviewer |
| `task_success_rate` | Ratio of runs satisfying all success criteria |
| `root_cause_file_hit_rate` | Whether Locator recalled at least one ground-truth file |
| `top1_root_cause_accuracy` | Whether `root_cause_file` matches a ground-truth file |
| `average_retry_count` | Average number of Coder attempts |
| `average_runtime_sec` | End-to-end runtime |
| `failure_distribution` | Distribution of `patch_error`, `test_failure`, `review_failed`, `context_missing`, `max_retry` |

## Ablation Experiments

Baseline:

- Direct Coder only
- Input issue text plus naive repository context
- No Planner, no Locator, no Reviewer retry

Ablation 1:

- Planner + Coder
- No hybrid search

Ablation 2:

- Planner + keyword search + Coder + tests
- No trace search or test affinity

Full pipeline:

- Planner + hybrid Locator + Coder + PatchApplier + TestRunner + Reviewer retry

Expected comparison:

- Full pipeline should improve root-cause hit rate and task success rate.
- Reviewer retry should reduce obvious patch and semantic errors.
- Hybrid Locator should outperform keyword-only retrieval on cross-module issues.

## Report Output

Each benchmark run should produce:

```text
reports/
`-- run_YYYYMMDD_HHMMSS/
    |-- summary.md
    |-- metrics.json
    |-- tasks.csv
    |-- traces/
    |   |-- dotenv-001.trace.json
    |   `-- ...
    `-- patches/
        |-- dotenv-001.patch
        `-- ...
```

`summary.md` should include:

- Experiment configuration
- Overall metrics
- Per-task result table
- Failure category distribution
- Representative success case
- Representative failure case
- Notes for next iteration

## Reproducibility

- Evaluation entry points isolate mini-swe-agent's user-level configuration by setting
  `MSWEA_GLOBAL_CONFIG_DIR` to an empty per-process directory under `.tmp_mini_config/` before mini is imported.
- Do not rely on `~/.config`, `~/Library/Application Support/mini-swe-agent/.env`, or another machine-local mini
  configuration when reporting benchmark results.
- Dependency resolution must use the committed `uv.lock`; CI verifies it with `uv lock --check` and installs with
  `uv sync --locked`.
- Record the model name, mini-swe-agent version, environment kind, cost limit, and step limit alongside every
  externally reported score.
