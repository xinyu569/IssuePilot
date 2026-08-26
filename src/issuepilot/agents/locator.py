from __future__ import annotations

import ast
from pathlib import PurePosixPath

from issuepilot.core.state import AgentState
from issuepilot.search.code_graph import build_code_graph, rank_candidates, resolve_seed_sets
from issuepilot.search.file_access import FileAccess, HostFileAccess
from issuepilot.search.hybrid_search import SearchResult, find_primary_targets, hybrid_search
from issuepilot.search.issue_symbols import extract_issue_symbols


def locator(state: AgentState, *, file_access: FileAccess | None = None) -> AgentState:
    access = file_access if file_access is not None else HostFileAccess(state.repo_path)

    # Baseline lexical+mention retrieval stays source-of-truth.
    baseline_results = hybrid_search(
        access,
        state.keywords,
        limit=12,
        mode=state.locator_mode,
        mentioned_paths=state.mentioned_paths,
    )
    baseline_files = [result.file for result in baseline_results]

    # Build a lightweight per-call code graph and use it only as gated augmentation.
    cache_key = f"{state.repo_path}@{state.base_commit}" if state.base_commit else None
    graph = build_code_graph(access, cache_key=cache_key)
    strong_seed_files, weak_seed_files = resolve_seed_sets(
        graph, state.mentioned_paths, state.mentioned_symbols
    )
    if not strong_seed_files:
        # Required exact fallback: preserve baseline candidate order unchanged.
        state.candidate_files = baseline_files
        state.context_chunks = [result.to_context_chunk() for result in baseline_results[:8]]
        state.root_cause_file = state.candidate_files[0] if state.candidate_files else None
        _attach_symbol_targets(state, access, baseline_results)
        state.status = "located"
        return state

    graph_ranks = rank_candidates(
        graph,
        seed_files=[*strong_seed_files, *weak_seed_files],
        mentioned_paths=state.mentioned_paths,
        mentioned_symbols=state.mentioned_symbols,
        hops=1,
        limit=30,
    )
    graph_by_file = {rank.file: rank for rank in graph_ranks}
    baseline_rank = {path: idx + 1 for idx, path in enumerate(baseline_files)}
    baseline_top5 = list(baseline_files[:5])
    baseline_rest = list(baseline_files[5:])
    allow_test_top5 = _explicit_test_request(state)
    if not allow_test_top5:
        non_test = [f for f in baseline_top5 if not _is_test_file(f)]
        refill_pool = [f for f in baseline_rest if not _is_test_file(f)] + [
            f for f in baseline_rest if _is_test_file(f)
        ]
        baseline_top5 = [*non_test]
        for candidate in refill_pool:
            if candidate in baseline_top5:
                continue
            baseline_top5.append(candidate)
            if len(baseline_top5) >= 5:
                break
        baseline_rest = [f for f in baseline_files if f not in baseline_top5]

    # Constrained augmentation outside top-5: graph can re-rank baseline non-top5 and append extras.
    non_top5_augmented = sorted(
        baseline_rest,
        key=lambda f: (
            -(graph_by_file[f].score if f in graph_by_file else float("-inf")),
            baseline_rank.get(f, 10_000),
            f,
        ),
    )
    extras = [
        rank.file
        for rank in graph_ranks
        if rank.file not in baseline_top5 and rank.file not in baseline_rest
    ]
    merged = [*baseline_top5, *non_top5_augmented, *extras]

    # Promotion gate: at most one top-5 replacement with strong graph evidence.
    promoted = _maybe_promote_top5(
        baseline_top5=baseline_top5,
        merged=merged,
        graph_by_file=graph_by_file,
        baseline_rank=baseline_rank,
        allow_test_top5=allow_test_top5,
        strong_seed_count=len(strong_seed_files),
    )
    state.candidate_files = promoted[:12]

    matched_terms_by_file: dict[str, list[str]] = {
        result.file: list(result.matched_terms) for result in baseline_results
    }
    for rank in graph_ranks:
        terms = matched_terms_by_file.setdefault(rank.file, [])
        for term in rank.matched_terms:
            if term not in terms:
                terms.append(term)
    final_scores: dict[str, float] = {result.file: float(result.score) for result in baseline_results}
    for rank in graph_ranks:
        final_scores[rank.file] = max(final_scores.get(rank.file, float("-inf")), rank.score)

    # Context chunks for mini-engine: first 8 candidates.
    def _extract_symbols(rel_path: str, content: str) -> list[str]:
        if PurePosixPath(rel_path).suffix != ".py":
            return []
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return []
        symbols: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbols.append(node.name)
        return symbols

    state.context_chunks = []
    for rel in state.candidate_files[:8]:
        content = access.read_text(rel)
        preview = "\n".join(content.splitlines()[:80])
        end_line = min(80, preview.count("\n") + 1)
        state.context_chunks.append(
            {
                "file": rel,
                "start_line": 1,
                "end_line": end_line,
                "content": preview,
                "score": final_scores.get(rel, 0.0),
                "matched_terms": matched_terms_by_file.get(rel, []),
                "symbols": _extract_symbols(rel, content)[:20],
            }
        )

    state.root_cause_file = state.candidate_files[0] if state.candidate_files else None
    _attach_symbol_targets(state, access, baseline_results)
    state.status = "located"
    return state


def _attach_symbol_targets(
    state: AgentState,
    access: FileAccess,
    baseline_results: list[SearchResult],
) -> None:
    """Additive symbol-level localization on top of file ranking."""
    issue_symbols = extract_issue_symbols(state.issue_title, state.issue_body)
    # Prefer planner-extracted symbols when present; fall back to extractor.
    merged_symbols: list[str] = []
    seen: set[str] = set()
    for name in [*state.mentioned_symbols, *issue_symbols]:
        if name in seen:
            continue
        seen.add(name)
        merged_symbols.append(name)
    state.issue_symbols = merged_symbols
    file_scores = {result.file: result.score for result in baseline_results}
    for path in state.candidate_files:
        file_scores.setdefault(path, 0)
    targets = find_primary_targets(
        access,
        state.candidate_files,
        file_scores,
        state.issue_symbols,
        keywords=state.keywords,
    )
    state.primary_targets = [target.to_dict() for target in targets]
    if targets:
        top = targets[0]
        state.root_cause_symbol = top.symbol
        state.root_cause_span = {
            "file": top.file,
            "start": top.start_line,
            "end": top.end_line,
        }
    else:
        state.root_cause_symbol = None
        state.root_cause_span = None


def _explicit_test_request(state: AgentState) -> bool:
    content = f"{state.issue_title}\n{state.issue_body}".lower()
    if "traceback" in content and "test" in content:
        return True
    if "test " in content or "tests/" in content or "/tests/" in content:
        return True
    return any("test" in path.lower() for path in state.mentioned_paths)


def _is_test_file(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path or path.endswith("_test.py")


def _maybe_promote_top5(
    *,
    baseline_top5: list[str],
    merged: list[str],
    graph_by_file: dict[str, object],
    baseline_rank: dict[str, int],
    allow_test_top5: bool,
    strong_seed_count: int,
) -> list[str]:
    if not baseline_top5:
        return merged
    graph_candidates = [f for f in merged if f not in baseline_top5]
    replacement: str | None = None
    weakest_index = len(baseline_top5) - 1
    weakest_file = baseline_top5[weakest_index]
    weakest_graph = graph_by_file.get(weakest_file)
    weakest_score = float(getattr(weakest_graph, "score", float("-inf")))

    for candidate in graph_candidates:
        rank = graph_by_file.get(candidate)
        if rank is None:
            continue
        if getattr(rank, "is_test_file", False) and not allow_test_top5:
            continue
        if getattr(rank, "is_hub", False):
            # Hub hard gate: require lexical top-20 or >=2 strong seed support.
            if baseline_rank.get(candidate, 10_000) > 20 and getattr(rank, "strong_seed_support", 0) < 2:
                continue
        strong_evidence = (
            getattr(rank, "strong_seed_support", 0) >= 2
            or getattr(rank, "direct_path_seed_dependency", False)
            or (getattr(rank, "hop", 99) <= 1 and baseline_rank.get(candidate, 10_000) <= 20)
            or getattr(rank, "has_traceable_link", False)
        )
        if not strong_evidence:
            continue
        # Safety: candidate must materially outrank weakest baseline top5 in graph score.
        if float(getattr(rank, "score", float("-inf"))) <= weakest_score + 5.0:
            continue
        if strong_seed_count < 1:
            continue
        replacement = candidate
        break

    if replacement is None:
        return merged
    updated_top5 = list(baseline_top5)
    updated_top5[weakest_index] = replacement
    deduped_rest = [f for f in merged if f not in updated_top5]
    return [*updated_top5, *deduped_rest]
