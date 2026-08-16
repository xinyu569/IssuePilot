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
