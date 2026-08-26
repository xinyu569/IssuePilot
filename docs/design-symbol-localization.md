# Design: symbol-level localization (for review)

Status: IMPLEMENTED (P1 + P2). Originally written as a proposal after blind
LLM-coder runs on `httpx-2671`. The plan below is kept for context; the actual
outcome is recorded in section 8 at the end.

Result: symbol-level recall on the 10-task smoke set went 0.4 -> 0.8 (P1) -> 0.9
(P2), with file-level Recall@3 unchanged at 1.0.

## 1. Problem, with evidence

File-level localization already works: Locator picks the right file
(`Recall@3 = 1.0` on the 10-task smoke set). The wall is one level deeper.

In the blind `httpx-2671` runs (real model, no gold patch):

- The bug is in the body of `def quote(...)` at `httpx/_urlparse.py:414`
  (the `is_safe` / `NON_ESCAPED_CHARS` logic).
- `claude-3-5-sonnet`, once context noise was trimmed, produced an **applying**
  patch — but it edited the **call site** `username = quote(...)` at line ~176
  (added `safe=""`), not the definition. Wrong location, valid diff.
- The retrospector correctly labeled this `incomplete_fix`.

So: the system localizes to the right *file* but not the right *symbol*, and the
coder edits a *usage* instead of the *definition*.

Current relevant code:
- `search/hybrid_search.py::_build_preview` returns exactly one ±window region
  per file; `_best_matching_line_index` already ×3-boosts `def/class` lines, so
  the definition region is usually the one selected (it was, here: chunk was
  lines 394-439 containing `def quote`).
- We already added two soft mitigations: a "edit the definition, not the call
  site" prompt rule (`prompts/coder.txt` rule 9) and test-chunk trimming
  (`agents/coder.py::_coder_relevant_chunks`). They did **not** reliably fix it.

The soft prompt rule is not enough. We need the definition to be a *structured,
explicit edit target*, plus a metric that actually measures symbol localization.

## 2. Goal

1. Identify the target symbol's **definition span** from the issue + repo (blind).
2. Present that definition as the **primary edit target**, in full (uncut).
3. **Measure** symbol-level localization honestly (gold used only for scoring).

## 3. Proposed design

### Part A — issue symbol extraction (blind, no gold)
Extract candidate symbol names from issue title+body:
- backticked identifiers: `` `quote()` ``, `` `from_pyfile` ``, `` `Markup` ``;
- `name(...)` call patterns;
- traceback frames `File "...", line N, in <name>`;
- CamelCase / snake_case tokens that also appear as repo symbols.
Output: a ranked list `issue_symbols`. Implement in the planner (it already
produces `keywords`) or a small `search/issue_symbols.py`.

### Part B — AST definition index + definition-span context
Extend `hybrid_search.py`:
- `build_symbol_index(content) -> {name: [(lineno, end_lineno, kind, qualname)]}`
  via `ast` (`FunctionDef/AsyncFunctionDef/ClassDef`, `end_lineno` is py3.8+,
  we are on 3.11). Regex fallback (`^\s*(def|class)\s+name`) for parse failures
  and non-`.py` files.
- When an `issue_symbol` matches a definition in a high-scoring file, the
  **primary chunk = the full def/class span** (`lineno..end_lineno`), not a
  ±window that can clip the body.
- Keep existing keyword-window previews as **secondary** chunks.

### Part C — explicit edit target in the coder prompt
- New `AgentState` fields: `root_cause_symbol`, `root_cause_span`
  (`{file, start, end}`), `primary_edit_target` (the full def chunk).
- Coder prompt gains a labeled section, e.g.:
  `PRIMARY EDIT TARGET: def quote (httpx/_urlparse.py:414-423), full body below.
  Edit this definition. The other chunks are read-only reference (callers).`
  This is the structural version of the soft rule already in place.

### Part D — symbol-level localization metric (eval)
- Parse the gold patch hunks → edited line ranges per file.
- AST the pre-patch file → map each edited line to its enclosing def/class →
  the set of **gold-edited symbols/spans**.
- `symbol_localization_recall` = did the agent's `root_cause_span` overlap a
  gold-edited span? Report **file-level vs symbol-level side by side**; the
  symbol number will be lower and is the honest one.
- Gold is used only to compute the metric, never shown to the agent.

### Part E (optional) — close the loop with the retrospector
- New failure category `edited_usage_not_definition`: detected when the patch
  edits only call sites of the target symbol while its definition was offered.
- Routed retry with a hard instruction (uses the feedback loop we already built).

## 4. Open questions for the reviewer (please push on these)

1. **Training-data contamination of "blind" localization.** For popular repos
   (httpx, flask, requests) the model has memorized the source. Evidence: in
   `flip3`, sonnet's patch edited `httpx/_urlparse.py:176`, a line that was
   **not in the context we provided** — it recalled httpx's structure from
   training. So our blind localization eval is partly measuring
   recall-from-training, not retrieval. Options: (a) bias the localization eval
   toward less-popular / newer code; (b) rely on symbol-level recall, which is
   more robust to this; (c) accept and document. Which?
2. **Module-level fixes** (not inside any def/class) — definition-scoping would
   miss them. Plan: keep secondary chunks, do not hard-restrict the patch to the
   def span. Sufficient?
3. **Name collisions** (same method name across classes; overloads) —
   disambiguate by qualname + file score. Good enough, or needed: call-graph?
4. **Symbol-extraction precision** — issues name non-target symbols (e.g. a
   victim function in a traceback). Plan: rank + provide top-N, never
   hard-select a single symbol. Risk of diluting the prompt again?
5. **Scope creep vs. the soft rule.** Is Part C (structured target) worth the
   added state/plumbing over just keeping the prompt rule? The data says the
   soft rule is unreliable, but confirm before building.

## 5. Phasing
- P1: AST def-index + def-span primary context + edit-target labeling (B, C).
- P2: symbol-level recall metric; re-run smoke; report file vs symbol (D).
- P3: retrospector category + routed retry (E).
Part A is a prerequisite for B.

## 6. Validation plan
- Unit: issue symbol extraction; def-span extraction incl. no-clipping on long
  files; gold-symbol parsing from patches.
- Integration: re-run blind LLM on the smoke set; compare symbol-level recall
  before/after; check whether the coder now edits definitions.
- Honesty: report the symbol-level number even if it is low; do not present a
  green result that the runs do not support.

## 7. Files likely touched
- `search/hybrid_search.py` (def index, def-span chunk)
- `agents/planner.py` or `search/issue_symbols.py` (issue symbols)
- `agents/locator.py`, `core/state.py` (root_cause_symbol/span, primary target)
- `agents/coder.py` (prompt: primary edit target section)
- `eval/metrics.py` (symbol_localization_recall; gold-symbol parsing)
- `agents/retrospector.py` (optional new category)
- tests for each

## 8. Outcome (implemented)

Built in four parts (issue symbols -> AST def index/primary targets -> coder
prompt split -> symbol-level recall metric), then improved in two measured
passes. All measured on the 10-task smoke set in patch_file mode (no LLM, so the
number reflects the LOCATOR, independent of coder/model). Metric counts a hit if
any of the top-K primary targets overlaps a gold-edited symbol span; recall@1 is
the top target only.

| stage | what | symbol recall (any) | recall@1 |
|-------|------|---------------------|----------|
| base  | primary target only if the issue names the def | 0.4 | — |
| P1    | + definition-body keyword density ranking; exclude test files | 0.8 | 0.7 |
| P2    | + inheritance propagation (subclass -> base) | 0.9 | 0.7 |

File-level Recall@3 stayed 1.0 throughout — file localization was never the
problem; symbol localization was.

Per-task at 0.9 (9/10): the single residual miss is `httpx-2671`, whose ingested
issue body is a near-empty PR stub ("Closes #2670 / Tests / Fix"). With almost no
keywords and no named symbol, neither body ranking nor inheritance can reach the
target. This is an issue-text quality boundary, not a localization-algorithm gap,
and is left as an honest miss.

On the open questions from section 4:
- (1) training-data contamination: still real and documented. The symbol-recall
  metric is more robust to it than blind end-to-end solve, because it measures
  retrieval against the gold-edited span, not whether the model can reproduce a
  memorized fix.
- (call graph): NOT built. The data showed body-keyword ranking subsumes the
  entry-point -> implementation case (httpx-2701: `urlparse` surfaces via its
  body), so only inheritance propagation was needed. Avoided the complexity.
- networkx / PageRank (Aider): NOT adopted wholesale. Aider's repo map uses
  personalized PageRank over a file-level reference graph, tuned for large repos
  and context budgeting. We borrowed the principle (propagate the "mentioned"
  signal along code edges) but at symbol level via inheritance edges, with no
  external dependency — appropriate for small mini-repos where file-level
  centrality carries no signal.

End-to-end check: with an issue body that names `quote()`, the full pipeline
(symbol -> primary target = the `quote` definition -> coder) blind-solved
httpx-2671 correctly editing the definition (commit d527a93), where before the
coder edited the call site.
