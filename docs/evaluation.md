# SWE-bench Evaluation

IssuePilot's P4 adapter produces predictions for the official SWE-bench harness. It does not treat patch application,
agent-authored tests, or Reviewer approval as an official resolution verdict. Every instance starts with
`resolved: null`; only importing an official harness report can set it to `true` or `false`.

## Reproducibility contract

Every run records a `manifest.json` containing the full dataset name, immutable dataset revision, split, model name,
shared prompt hash, ordered instance IDs, resolved image names, variant, and per-instance cost ceiling. Resuming with
a different manifest fails closed.

Remote Hugging Face datasets require a 40-character commit revision. Local JSON or JSONL fixtures use the input
file's SHA-256 instead. Image lookup uses `image`, then `image_name`, then `docker_image`, and finally the legacy
SWE-bench image-name construction.

The four comparable variants share `issuepilot.config/swebench.yaml`:

| Variant | Locator context | Reviewer | Same-session retry |
| --- | --- | --- | --- |
| `baseline` | No; all context slots are empty | No | No |
| `locator` | Yes | No | No |
| `reviewer` | Yes | Yes | No |
| `full` | Yes | Yes | Yes |

An upstream mini-swe-agent prompt may be run as a separate reference, but it is not part of this four-group ablation
because its prompt differs.

## Generate predictions

First preview the maximum budget. This does not require model credentials and does not start model work:

```bash
python -m issuepilot.eval.swebench run \
  --dataset SWE-bench/SWE-bench_Lite \
  --revision <40-character-hugging-face-commit> \
  --split test \
  --variant full \
  --output reports/swebench/full \
  --limit 20 \
  --workers 4 \
  --max-cost-per-instance 2.0 \
  --max-total-cost 20.0
```

After reviewing the estimate, repeat with `--confirm-budget`. The runner stops dispatching new instances when the
total ceiling cannot reserve another per-instance budget. Completed results remain resumable.
`run_status.json` and the final CLI output record `stopped_reason: budget_limit` plus the remaining pending count when
the total budget truncates a run.

`--redo-failed` reruns only process errors, non-Submitted engine exits, and dirty/broken baselines. Test failures and
Reviewer rejections are valid evaluation outcomes and are not data-mined through repeated attempts.

SWE-bench repositories live only inside their image at `/testbed`. The adapter does not clone or bind-mount a host
worktree, and Locator reads through `EnvFileAccess`. A dirty baseline is recorded as one instance's `baseline_error`;
it does not terminate the batch.

The Hugging Face records do not contain one portable test command for IssuePilot's independent verifier. In this
path, independent evidence therefore records `verification_scope: patch_only`, `test_executed: false`, and
`test_passed: false`. Reviewer variants perform a semantic patch gate without claiming a local test verdict. The
official harness is the only component allowed to populate `resolved`.

### Gate strength in variants C and D

This limitation materially changes how the ablation must be interpreted: `reviewer` and `full` use a **pure semantic
gate with no test evidence**. It is weaker than IssuePilot's GitHub repository path, where the configured test command
is independently rerun before publication. False-rejection results must always be reported with this qualification.

IssuePilot intentionally does not execute the dataset's `FAIL_TO_PASS` or `PASS_TO_PASS` tests during generation.
Those tests are reserved for the official harness so results stay comparable with the SWE-bench leaderboard; this is
an evaluation-integrity boundary, not a claim that running tests is unnecessary. A possible follow-up fifth variant is
to have the agent create a task-specific reproduction script and let the gate independently rerun that script without
revealing official tests.

## Output and official scoring

Each `instances/<id>/result.json` is the source of truth. The runner atomically rebuilds these harness projections:

- `preds.json`
- `predictions.jsonl`
- `preds_rejected.json`
- `predictions_rejected.jsonl`

When Reviewer first rejects a patch, that exact patch is also stored in `instances/<id>/rejected_attempt.json`. Run
the official harness once for `predictions.jsonl` and, when non-empty, once more for
`predictions_rejected.jsonl`. The second pass does not call a model; it measures whether the gate rejected a patch
that the official harness would have resolved.

Follow the current official SWE-bench harness guide to produce its run report, then import each report:

```bash
python -m issuepilot.eval.swebench import-results \
  --output reports/swebench/full \
  --results path/to/official-run-report.json

python -m issuepilot.eval.swebench import-results \
  --output reports/swebench/full \
  --results path/to/official-rejected-run-report.json \
  --rejected
```

Import requires exact submitted-prediction coverage. Partial reports are rejected. The gate false-rejection rate is:

```text
officially resolved rejected patches / all rejected patches
```

It is `null` until every rejected patch has an official verdict. Ablation summaries remain available during partial
scoring: unresolved rates stay `null`, while `scored_coverage` and `rejected_scored_coverage` make the current
numerators and denominators explicit.

After all four runs have complete official verdicts, aggregate them:

```bash
python -m issuepilot.eval.swebench aggregate \
  --baseline reports/swebench/baseline \
  --locator reports/swebench/locator \
  --reviewer reports/swebench/reviewer \
  --full reports/swebench/full
```

Aggregation refuses different datasets, revisions, models, prompt hashes, or instance sets. No scores are recorded in
this document until the corresponding official harness runs have actually completed.

Inspect an instance trajectory with mini-swe-agent's existing inspector:

```bash
MSWEA_GLOBAL_CONFIG_DIR="$PWD/.tmp_mini_config/inspector" \
  mini-extra inspector reports/swebench/full/instances/<id>/trajectory.json
```

## Component evaluations without an agent run

Generating predictions is the expensive part of SWE-bench, and the resulting resolve rate mostly measures the inner
bash loop that IssuePilot inherits from mini-swe-agent. The two components IssuePilot actually contributes, the review
gate and the locator, can each be measured at full dataset size without running an agent.

### Review gate as a classifier

[SWE-bench/experiments](https://github.com/SWE-bench/experiments) publishes, for every leaderboard submission, the
official verdict list and (in git history, before the S3 migration) the patches themselves. Replaying the gate over
those pairs measures the gate directly. The bulky `logs/` trees now live on S3 and need an AWS account; the loader
accepts either `logs/<id>/{patch.diff,report.json}` or `all_preds.jsonl` plus `results/results.json`.

```bash
git clone --filter=blob:none --sparse https://github.com/SWE-bench/experiments
cd experiments && git sparse-checkout set evaluation/lite/20240630_agentless_gpt4o
git checkout e6dd51f -- evaluation/lite/20240630_agentless_gpt4o/all_preds.jsonl
```

```bash
python -m issuepilot.eval.shadow_gate \
  --submission experiments/evaluation/lite/20240402_sweagent_gpt4 \
  --dataset SWE-bench/SWE-bench_Lite --split test --revision <40-char-sha> \
  --output reports/shadow-gate/sweagent-gpt4 \
  --reviewer-mode llm --workers 4
```

The gate issues exactly one model call per patch. Use `--estimate-only` to print the matched case count before
spending anything, and `--reviewer-mode rule` for a free accept-everything control that shows what the LLM gate adds.
Runs resume from `decisions.jsonl`.

The submission's `test_output.txt` is the harness running FAIL_TO_PASS, so it is the label. It is never read into the
gate's evidence. The gate runs with `require_tests=False` and sees only the problem statement, the patch, and the
changed file list, matching the `reviewer` and `full` SWE-bench variants.

Rejection is the positive prediction, so `metrics.json` reports the full contingency table plus:

| Metric | Meaning |
| --- | --- |
| `resolve_rate_before_gate` | Share of submitted patches the harness resolved |
| `accepted_precision` | Share of patches the gate kept that the harness resolved |
| `precision_lift` | `accepted_precision` minus `resolve_rate_before_gate` |
| `yield` | Share of patches the gate kept |
| `false_rejection_rate` | Resolved patches among all rejected patches |
| `block_recall` | Unresolved patches the gate caught |

Rates carry a Wilson 95% interval. Decisions whose model call failed or whose output did not parse are counted in
`gate_errors` and excluded from every rate, so a transport failure is never scored as a rejection.

Tuning prompts on one submission and reporting on another keeps the measurement honest, since the two submissions come
from different systems and therefore different patch distributions.

### Measured: Agentless GPT-4o on SWE-bench Lite

Patches and official verdicts come from `evaluation/lite/20240630_agentless_gpt4o` (82 / 292 harness-resolved,
28.1%). The gate ran with `require_tests=False` and never saw FAIL_TO_PASS output. Model: `deepseek-chat`. Three
JSON-parse failures were excluded (`gate_errors=3`).

| | Rule control | LLM gate |
| --- | --- | --- |
| Scored patches | 292 | 289 |
| Resolve rate before gate | 28.1% | 28.4% |
| Accepted precision | 28.1% | **44.0%** (95% CI 36.3–52.0) |
| Precision lift | 0 | **+15.6 pp** |
| Yield (kept) | 100% | 51.9% |
| Block recall | 0% | 59.4% |
| False rejection rate | n/a | 11.5% (16 / 139) |
| Cost | $0 | $0.073 / 292 calls |

The rule control accepts everything, so it is the no-gate baseline rather than a competing reviewer. The LLM gate
throws away about half the patches and raises the fraction of remaining patches that the official harness later
resolved from 28% to 44%. Sixteen of the 82 actually-resolved patches were rejected.

### Measured: two held-out submissions

The `require_tests=False` prompt amendment in `agents/reviewer.py` was written after observing the Agentless run, so
that run is in-sample. Two further submissions score the same prompt without any further change. Both come from
SWE-agent, an agentic system whose patches have a different shape from Agentless pipeline output.

| | Agentless GPT-4o | SWE-agent Sonnet 3.5 | SWE-agent GPT-4o |
| --- | --- | --- | --- |
| | in-sample | held-out | held-out |
| Scored patches | 289 | 285 | 256 |
| Resolve rate before gate | 28.4% | 24.2% | 21.1% |
| Accepted precision | 44.0% | **61.2%** (95% CI 49.2–72.0) | **50.8%** (95% CI 38.9–62.5) |
| Precision lift | +15.6 pp | **+37.0 pp** | **+29.7 pp** |
| Yield (kept) | 51.9% | 23.5% | 25.4% |
| Block recall | 59.4% | 88.0% | 84.2% |
| False rejection rate | 11.5% | 12.8% | 11.0% |
| Cost | $0.073 | $0.114 | $0.069 |

Pooled over all three (830 scored patches, $0.255, 843 calls): resolve rate before the gate 24.7%, accepted precision
**49.6%** (95% CI 43.9–55.4), a **+24.9 pp** lift. The gate keeps 68.3% of the patches the harness later resolved,
blocks 77.3% of the ones it did not, and cuts the volume a human would review by 66%. When the gate rejects, the
harness agrees 88.1% of the time.

Two things generalize and one does not. False rejection rate is stable at 11.0–12.8% across all three systems, and
the lift is positive and larger on both held-out sets, so the prompt is not overfit to the tuning submission. Yield
is not stable: the gate keeps about half of Agentless patches but only a quarter of SWE-agent patches. SWE-agent
edits are larger and touch more files, and the gate reads patch shape as risk, so the same prompt sits at a much more
conservative operating point on agentic output. Any deployment that cares about throughput has to calibrate per
producer.

This is a semantic patch classifier, not the GitHub-path gate that re-runs tests.

### Locator file-level accuracy

Each SWE-bench instance ships a gold `patch`, which names the files a correct fix must touch. Scoring the locator
against it needs no model calls and no Docker, only host checkouts at each `base_commit`:

```bash
python -m issuepilot.eval.localization \
  --dataset SWE-bench/SWE-bench_Lite --split test --revision <40-char-sha> \
  --repos-root ~/.cache/issuepilot/repos --clone \
  --output reports/localization/lite
```

Results separate three different questions at each rank: `any_hit@k` (at least one gold file retrieved), `all_hit@k`
(every gold file retrieved), and `file_recall@k` (micro-averaged over gold files). Gold files that the locator's text
extension filter cannot reach are excluded from the rank denominators and reported as `unreachable_gold_only`, so the
retrieval score is never inflated by files that were never searchable.

### Measured: SWE-bench Lite gold-file recall

Host checkouts at each `base_commit`, no model calls. 277 / 300 instances scored; the 23 Matplotlib tasks are
missing because the upstream clone repeatedly failed mid-transfer.

The first run scored `any_hit@5` at 41.9% and exposed a specific defect. On the 47 instances where the issue text
spells out the gold path verbatim, usually inside a traceback frame, the locator retrieved it in the top 5 only
42.6% of the time, slightly *worse* than its average. Keyword scoring treated a path in a traceback as ordinary
prose, and 45% of gold files never entered the candidate list at all.

`planner._extract_mentioned_paths` now collects Python paths named in the issue and `hybrid_search` resolves them
against the repository, ranking a matched full path above any keyword score. Bare file names are weak evidence and
are ignored when they match more than three files. The boost is applied after the import-neighbor pass, otherwise a
mentioned file's imports outrank the mentioned file itself.

| Rank | Before | After | Delta | After 95% CI |
| --- | --- | --- | --- | --- |
| @1 | 18.1% | **29.6%** | +11.6 pp | 24.5–35.2 |
| @3 | 32.5% | **44.4%** | +11.9 pp | 38.7–50.3 |
| @5 | 41.9% | **53.4%** | +11.6 pp | 47.5–59.2 |
| @10 | 51.6% | **62.1%** | +10.5 pp | 56.3–67.6 |
| MRR | 0.280 | **0.394** | +0.114 | |

On the 47-instance diagnostic subset, `any_hit@5` went from 42.6% to 100%. That accounts for 27 of the 32 newly
retrieved instances; the rest come from traceback path prefixes such as `/testbed/...` and from unambiguous bare
file names.

`any_hit` and `all_hit` match because every scored Lite gold patch touches a single file. This is file-level
retrieval of the gold path, not end-to-end resolve rate, and it is still lexical retrieval with no model call.
