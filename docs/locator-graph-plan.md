# Locator Plan V3: Confidence-Gated Graph Augmentation

> Goal: replace the failed "graph-as-primary-retriever" design with a safer architecture that preserves the proven lexical baseline and uses graph evidence only when confidence is high.

## Why V2 failed

The current graph-first path gave graph expansion the power to overwrite strong lexical rankings even when seeds were weak. Early failures show the mechanism issue clearly:
- unreliable seeds trigger noisy expansion,
- tests/hub files can take top slots,
- baseline top-5 wins can be turned into losses.

This is architectural, not just weight tuning.

## New architecture (must follow)

```text
Issue
  -> lexical + mention baseline ranking (source of truth)
  -> detect high-confidence graph seeds
     - no seeds: return baseline unchanged
     - has seeds: run constrained graph augmentation
  -> graph promotion gate
     - if evidence weak: keep baseline top-5 unchanged
     - if evidence strong: allow at most one top-5 replacement
  -> output top-12 candidate_files
```

Core policy:
- Graph has the right to add evidence, not to override baseline by default.
- Default hop is 1.
- Preserve baseline safety first, then seek net gain.

## Seed confidence policy

### High-confidence seeds (allowed to trigger graph)
Only these can activate graph augmentation:
1. traceback explicit repository path,
2. issue explicit file path,
3. unique basename file hit,
4. traceback function name uniquely mapped to definition,
5. backticked class/function symbol uniquely mapped and not generic.

### Not high-confidence (cannot activate graph)
- prose snake_case tokens,
- generic CamelCase tokens,
- symbols defined in multiple files,
- broad package/module names,
- plain lexical/BM25 keywords.

No strong seed behavior:
```python
return lexical_results
```
The returned candidate order must match the existing `lite-mentions` behavior.

## Graph expansion constraints

- Default production path: `hops = 1`.
- `hops = 2` allowed only as diagnostic ablation, not default.
- Build file graph with conservative edges:
  - import edges,
  - safe alias/symbol references only under low ambiguity,
  - no global free-form name-ref fanout.

## Promotion gate (top-5 protection)

Start from baseline top-12.
Graph candidates may only modify top-5 under strict conditions.

Rules:
1. Graph may promote **at most one file into top-5**.
2. Promotion requires at least one strong evidence condition:
   - reached by >=2 high-confidence seeds,
   - direct 1-hop dependency from traceback/path seed,
   - 1-hop graph hit and also in lexical top-20,
   - traceable import alias or unique-symbol link.
3. If conditions fail, top-5 stays exactly baseline.
4. Tests cannot take production top-5 unless issue/traceback explicitly points to tests.

## Tests and hub penalties

### Tests isolation
Maintain separate conceptual tracks:
- production ranking for localization metrics,
- test-context suggestions for engine support.

In production top-5:
- test files are blocked unless explicitly justified (issue asks test changes or traceback points there).

### Hub penalties
Use structure-based suppression, not filename-only heuristics.

Suggested penalty:
```text
hubPenalty(v) = 1 / log(2 + degree(v))
```

Hard gate for very high-degree nodes (>= repository P95):
- cannot enter top-5 from a single weak graph edge,
- needs lexical top-20 or >=2 strong seed support.

## Implementation scope

### Keep
- `planner`, `locator`, `code_graph`, existing eval pipeline.
- `candidate_files` as output contract.

### Do not change
- MiniEngine repair loop,
- Reviewer,
- official SWE-bench resolve harness.

### Required code updates
1. `agents/locator.py`
   - baseline-first orchestration,
   - seed gate,
   - constrained graph augmentation,
   - top-5 single-slot promotion gate.
2. `search/code_graph.py`
   - default `hops=1` path,
   - evidence scoring API for promotion decisions,
   - tests/hub penalties support.
3. `agents/planner.py`
   - keep conservative symbol extraction; no broadening.
4. tests
   - add protection tests: no-seed exact fallback order, no baseline top-5 regression without strong evidence, test-file exclusion behavior, hub demotion behavior.

## Evaluation protocol (anti-overfitting)

Do not jump directly to full 277 while tuning.

### Dev set
- fixed 50 instances (deterministic list checked into repo output folder),
- compare A/B/C/D/E variants.

### Held-out set
- remaining 227 instances, run once after parameter lock.

### Variants to run
- A: lexical+mention baseline (`lite-mentions`) – frozen reference,
- B: graph-primary (current failure control),
- C: strong-seed gate + 1-hop,
- D: C + hub penalty,
- E: D + top-5 single-slot promotion gate.

### Metrics to report
- any_hit@1/@3/@5/@10, MRR,
- Graph Wins: baseline miss@5 -> gated graph hit@5,
- Graph Losses: baseline hit@5 -> gated graph miss@5,
- Net Gain = Wins - Losses.

Primary acceptance criteria:
1. Graph Losses near 0,
2. Graph Wins > 0,
3. any_hit@5 not below baseline on held-out,
4. if gains are marginal but stable and safe, keep gated architecture.

## Deliverables

1. Updated code implementing gated graph augmentation.
2. New tests proving fallback/protection behavior.
3. `reports/localization/lite-gated-dev` and `reports/localization/lite-gated-heldout` metrics.
4. Short markdown summary in `docs/evaluation.md` with:
   - method,
   - held-out metrics,
   - wins/losses/net gain,
   - explicit statement that graph is augmentation, not primary retriever.

