from __future__ import annotations

import ast
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from issuepilot.search.file_access import FileAccess

_PY_SUFFIXES = (".py",)


def _is_py(rel_path: str) -> bool:
    return PurePosixPath(rel_path).suffix.lower() in _PY_SUFFIXES


def _resolve_module_to_files(module: str, module_to_files: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    # Module resolution is intentionally conservative and file-level.
    return module_to_files.get(module, ())


def _module_from_file(rel_path: str) -> str | None:
    path = PurePosixPath(rel_path)
    if path.suffix != ".py":
        return None
    if path.name == "__init__.py":
        return str(path.parent).replace("/", ".")
    return str(path.with_suffix("")).replace("/", ".")


def _resolve_relative_module(
    current_file: str,
    *,
    module: str | None,
    level: int,
) -> str | None:
    # Convert relative import into a fully-qualified module string.
    # For file `a/b/c.py`, its package is `a.b`.
    if level <= 0:
        return module
    current = PurePosixPath(current_file)
    pkg_parts = list(current.parent.parts)
    if level - 1:
        if level - 1 >= len(pkg_parts) + 1:
            return None
        pkg_parts = pkg_parts[: -(level - 1)]
    if not module:
        return ".".join(pkg_parts) if pkg_parts else None
    return ".".join([*pkg_parts, *module.split(".")])


def _extract_def_symbols(path: PurePosixPath, content: str) -> list[str]:
    if path.suffix != ".py":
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


def _walk_references(
    path: PurePosixPath,
    content: str,
) -> tuple[set[str], list[tuple[str, str]]]:
    """Return (bare_name_loads, alias_attr_loads).

    alias_attr_loads are (alias, attr) for `alias.attr` loads where alias is a Name.
    """
    if path.suffix != ".py":
        return set(), []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return set(), []

    bare_loads: set[str] = set()
    alias_attr_loads: list[tuple[str, str]] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            bare_loads.add(node.id)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Name):
                alias_attr_loads.append((node.value.id, node.attr))
    return bare_loads, alias_attr_loads


@dataclass(frozen=True)
class CodeGraph:
    files: tuple[str, ...]
    imports: dict[str, tuple[str, ...]]  # A.py -> imported B.py
    imported_by: dict[str, tuple[str, ...]]  # A.py -> files that import A.py
    safe_refs: dict[str, tuple[str, ...]]  # file A -> defnode targets
    referenced_by: dict[str, tuple[str, ...]]  # defnode -> file sources that reference it
    def_sites: dict[str, tuple[str, ...]]  # defnode -> file(s)
    symbol_to_files: dict[str, tuple[str, ...]]  # symbol -> defining file(s)


@dataclass(frozen=True)
class CandidateRank:
    file: str
    score: float
    matched_terms: tuple[str, ...]
    hop: int
    strong_seed_support: int = 0
    total_seed_support: int = 0
    best_edge_kind: str = "none"
    direct_path_seed_dependency: bool = False
    has_traceable_link: bool = False
    degree: int = 0
    is_hub: bool = False
    is_test_file: bool = False


_PATH_MENTION_BOOST = 1.0
_NAME_MENTION_BOOST = 0.4
_MAX_NAME_MATCHES = 3


def _resolve_mentioned_paths(mentioned: Sequence[str], available: Iterable[str]) -> dict[str, float]:
    """Resolve issue-mentioned paths into repository files with a conservative boost."""
    by_name: dict[str, list[str]] = {}
    available_list = list(available)
    for rel in available_list:
        by_name.setdefault(PurePosixPath(rel).name, []).append(rel)

    boosts: dict[str, float] = {}
    for raw in mentioned:
        cleaned = raw.strip().strip("/")
        if not cleaned:
            continue
        # Exact / suffix matches (tracebacks often carry a prefix like `testbed/...`).
        exact = [
            rel
            for rel in available_list
            if rel == cleaned or rel.endswith(f"/{cleaned}") or cleaned.endswith(f"/{rel}")
        ]
        if exact:
            weight = _PATH_MENTION_BOOST if "/" in cleaned else _NAME_MENTION_BOOST
            for rel in exact:
                boosts[rel] = max(boosts.get(rel, 0.0), weight)
            continue

        siblings = by_name.get(PurePosixPath(cleaned).name, [])
        if not siblings or len(siblings) > _MAX_NAME_MATCHES:
            continue
        for rel in siblings:
            boosts[rel] = max(boosts.get(rel, 0.0), _NAME_MENTION_BOOST)
    return boosts


def _cache_key_for_file_access(file_access: FileAccess | None, *, cache_key: str | None) -> str | None:
    if cache_key:
        return cache_key
    if file_access is None:
        return None
    repo_path = getattr(file_access, "repo_path", None)
    if repo_path:
        # Host repos may be re-checked out during evaluation, so do not use repo_path alone.
        # Caller should pass a commit-aware cache_key (recommended).
        return None
    return None


def build_code_graph(file_access: FileAccess, *, cache_key: str | None = None) -> CodeGraph:
    # Allow process-local caching for evaluation runs. We still must be commit-aware for HostFileAccess.
    key = _cache_key_for_file_access(file_access, cache_key=cache_key)
    if key is None:
        return _build_code_graph_uncached(file_access)
    cached = _GRAPH_CACHE.get(key)
    if cached is not None:
        return cached
    graph = _build_code_graph_uncached(file_access)
    _GRAPH_CACHE[key] = graph
    # Simple bounded cache.
    if len(_GRAPH_CACHE) > _GRAPH_CACHE_MAX:
        _GRAPH_CACHE.popitem(last=False)
    return graph


_GRAPH_CACHE_MAX = 8
_GRAPH_CACHE: OrderedDict[str, CodeGraph] = OrderedDict()


def _build_code_graph_uncached(file_access: FileAccess) -> CodeGraph:
    all_files = set(file_access.list_files())
    py_files = sorted(rel for rel in all_files if _is_py(rel))
    files = tuple(py_files)

    module_to_files: dict[str, list[str]] = {}
    for rel in py_files:
        mod = _module_from_file(rel)
        if not mod:
            continue
        module_to_files.setdefault(mod, []).append(rel)
    module_to_files_tuple: dict[str, tuple[str, ...]] = {k: tuple(v) for k, v in module_to_files.items()}

    imports: dict[str, set[str]] = {rel: set() for rel in py_files}
    imported_by: dict[str, set[str]] = {rel: set() for rel in py_files}

    # Function/class def nodes and symbol map.
    def_symbols_by_file: dict[str, list[str]] = {}
    symbol_to_files: dict[str, set[str]] = {}

    # Pre-extracted reference info to avoid re-parsing after we have symbol_to_files.
    alias_to_module_files_by_file: dict[str, dict[str, tuple[str, ...]]] = {}
    bare_name_loads_by_file: dict[str, set[str]] = {}
    alias_attr_loads_by_file: dict[str, list[tuple[str, str]]] = {}

    # Pass 1: imports + defs + import alias mapping + reference extraction.
    for rel in py_files:
        path = PurePosixPath(rel)
        content = file_access.read_text(rel)

        # defs
        defs = _extract_def_symbols(path, content)
        def_symbols_by_file[rel] = defs
        for sym in defs:
            symbol_to_files.setdefault(sym, set()).add(rel)

        # imports and alias mapping / references
        alias_to_module_files: dict[str, tuple[str, ...]] = {}
        try:
            tree = ast.parse(content)
        except SyntaxError:
            # Keep file node, but do not add edges.
            bare_loads, alias_attr_loads = set(), []
        else:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        module = alias.name
                        targets = _resolve_module_to_files(module, module_to_files_tuple)
                        if targets:
                            imports[rel].update(targets)
                        # Traceable alias mapping only for `import x as alias`.
                        if alias.asname and targets:
                            alias_to_module_files[alias.asname] = targets
                elif isinstance(node, ast.ImportFrom):
                    resolved = _resolve_relative_module(
                        rel, module=node.module, level=int(getattr(node, "level", 0) or 0)
                    )
                    if resolved is None:
                        continue
                    targets = _resolve_module_to_files(resolved, module_to_files_tuple)
                    if targets:
                        imports[rel].update(targets)
                # Collect reference info after parsing AST (cheap via ast.walk).
            bare_loads = set()
            alias_attr_loads: list[tuple[str, str]] = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    bare_loads.add(node.id)
                elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    if isinstance(node.value, ast.Name):
                        alias_attr_loads.append((node.value.id, node.attr))

        alias_to_module_files_by_file[rel] = alias_to_module_files
        bare_name_loads_by_file[rel] = bare_loads
        alias_attr_loads_by_file[rel] = alias_attr_loads

    # Build imported_by reverse edges.
    for src, targets in imports.items():
        for tgt in targets:
            if tgt == src:
                continue
            imported_by[tgt].add(src)

    # Compute fanout for fanout_max checks.
    fanout: dict[str, int] = {rel: len(imports[rel]) + len(imported_by[rel]) for rel in py_files}

    # safe-ref nodes (minimal function-level nodes).
    safe_refs: dict[str, set[str]] = {rel: set() for rel in py_files}  # file -> defnode
    referenced_by: dict[str, set[str]] = {}
    def_sites: dict[str, tuple[str, ...]] = {}

    def defnode_for(file_path: str, sym: str) -> str:
        return f"{file_path}::{sym}"

    # We only create def-sites for symbols we actually saw defined.
    for rel, defs in def_symbols_by_file.items():
        for sym in defs:
            dn = defnode_for(rel, sym)
            def_sites[dn] = (rel,)

    # Ambiguity thresholds (conservative).
    low_ambiguity_max_files = 2
    fanout_max = 25
    max_safe_refs_per_source = 8

    # Pass 2: safe-ref edges.
    for src in py_files:
        candidates: list[tuple[int, str]] = []  # (priority, defnode)
        # Attribute refs: alias.attr
        for alias, attr in alias_attr_loads_by_file.get(src, []):
            attr_sym = attr
            if attr_sym not in symbol_to_files:
                continue
            module_targets = alias_to_module_files_by_file.get(src, {}).get(alias)
            if not module_targets:
                continue  # alias not traceable, skip
            defining_files = list(symbol_to_files.get(attr_sym, set()))
            intersect = [f for f in defining_files if f in set(module_targets)]
            if len(intersect) != 1:
                continue
            def_file = intersect[0]
            if fanout.get(def_file, 0) > fanout_max:
                continue
            dn = defnode_for(def_file, attr_sym)
            candidates.append((2, dn))

        # Bare symbol refs: Foo (load)
        for sym in bare_name_loads_by_file.get(src, set()):
            if sym not in symbol_to_files:
                continue
            defining_files = list(symbol_to_files.get(sym, set()))
            if not defining_files:
                continue
            # Only allow low-ambiguity symbols into safe-ref.
            if len(defining_files) > low_ambiguity_max_files:
                continue
            # Pick the best defining file deterministically by fanout.
            viable = [f for f in defining_files if fanout.get(f, 0) <= fanout_max]
            if len(viable) != 1:
                continue
            def_file = viable[0]
            dn = defnode_for(def_file, sym)
            candidates.append((1, dn))

        # Fan-out cutoff for safety.
        candidates.sort(key=lambda t: (-t[0], t[1]))
        for _, dn in candidates[:max_safe_refs_per_source]:
            safe_refs[src].add(dn)

    # referenced_by reverse and referenced_by node init.
    for src, dns in safe_refs.items():
        for dn in dns:
            referenced_by.setdefault(dn, set()).add(src)

    safe_refs_tuple: dict[str, tuple[str, ...]] = {k: tuple(sorted(v)) for k, v in safe_refs.items()}
    imported_by_tuple: dict[str, tuple[str, ...]] = {k: tuple(sorted(v)) for k, v in imported_by.items()}
    imports_tuple: dict[str, tuple[str, ...]] = {k: tuple(sorted(v)) for k, v in imports.items()}
    referenced_by_tuple: dict[str, tuple[str, ...]] = {k: tuple(sorted(v)) for k, v in referenced_by.items()}

    symbol_to_files_tuple: dict[str, tuple[str, ...]] = {k: tuple(sorted(v)) for k, v in symbol_to_files.items()}

    return CodeGraph(
        files=files,
        imports=imports_tuple,
        imported_by=imported_by_tuple,
        safe_refs=safe_refs_tuple,
        referenced_by=referenced_by_tuple,
        def_sites=def_sites,
        symbol_to_files=symbol_to_files_tuple,
    )


def resolve_seeds(
    graph: CodeGraph,
    mentioned_paths: Sequence[str],
    mentioned_symbols: Sequence[str],
) -> list[str]:
    """Resolve seeds for graph expansion.

    Returns a file-node list in priority order (strong seeds first).
    """
    available = set(graph.files)
    mention_boosts = _resolve_mentioned_paths(mentioned_paths, available)
    strong: list[str] = []
    # Keep <=3 strong path seeds.
    for rel in mentioned_paths:
        cleaned = rel.strip().strip("/")
        if cleaned in available and cleaned not in strong:
            strong.append(cleaned)
        else:
            # Suffix mapping.
            for mapped, w in mention_boosts.items():
                if w <= 0:
                    continue
                if mapped not in strong and (
                    mapped == cleaned
                    or mapped.endswith(f"/{cleaned}")
                    or cleaned.endswith(f"/{mapped}")
                ):
                    strong.append(mapped)
        if len(strong) >= 3:
            break

    # Soft-expandable seeds from symbols, but only for low-ambiguity ones.
    symbol_to_files = graph.symbol_to_files
    weak: list[str] = []
    for sym in mentioned_symbols:
        files = symbol_to_files.get(sym)
        if not files:
            continue
        if len(files) > 2:
            continue
        for f in files:
            if f in available and f not in strong and f not in weak:
                weak.append(f)
        if len(strong) + len(weak) >= 8:
            break

    return [*strong, *weak][:8]


def resolve_seed_sets(
    graph: CodeGraph,
    mentioned_paths: Sequence[str],
    mentioned_symbols: Sequence[str],
) -> tuple[list[str], list[str]]:
    """Return (strong_seeds, weak_seeds) for confidence-gated graph use.

    Strong seeds:
    - explicit/suffix-resolved path mentions from the issue/traceback,
    - unique low-ambiguity symbol matches that look non-generic.
    """

    available = set(graph.files)
    mention_boosts = _resolve_mentioned_paths(mentioned_paths, available)
    strong: list[str] = []
    weak: list[str] = []

    for rel in mentioned_paths:
        cleaned = rel.strip().strip("/")
        if not cleaned:
            continue
        # exact path, traceback suffix, or unique basename mapping via mention boosts.
        for file_path in sorted(available):
            if not (
                file_path == cleaned
                or file_path.endswith(f"/{cleaned}")
                or cleaned.endswith(f"/{file_path}")
            ):
                continue
            if file_path not in strong:
                strong.append(file_path)
        if cleaned in available and cleaned not in strong:
            strong.append(cleaned)

    for file_path, weight in mention_boosts.items():
        if weight > 0 and file_path not in strong:
            strong.append(file_path)

    def _is_generic_symbol(sym: str) -> bool:
        lowered = sym.lower()
        generic = {"test", "tests", "config", "utils", "helper", "manager", "base", "main", "core"}
        if lowered in generic:
            return True
        if len(sym) < 3:
            return True
        return False

    for sym in mentioned_symbols:
        files = graph.symbol_to_files.get(sym)
        if not files:
            continue
        if len(files) == 1 and not _is_generic_symbol(sym):
            target = files[0]
            if target in available and target not in strong:
                strong.append(target)
            continue
        if len(files) <= 2:
            for target in files:
                if target in available and target not in strong and target not in weak:
                    weak.append(target)

    return strong[:8], weak[:8]


def expand_from_seeds(graph: CodeGraph, seed_files: Sequence[str], *, hops: int = 2, limit: int = 12) -> list[str]:
    """Compute reachable file nodes (projecting function nodes back to files)."""
    if not seed_files:
        return []

    # BFS in the mixed node space (file nodes + defnodes).
    queue: list[tuple[str, int]] = [(seed, 0) for seed in seed_files if seed in set(graph.files)]
    seen: dict[str, int] = {}
    for seed, dist in queue:
        seen[seed] = dist

    reached_files: dict[str, int] = {}
    while queue:
        node, dist = queue.pop(0)
        if dist > hops:
            continue
        if node in graph.files:
            reached_files.setdefault(node, dist)
        if dist == hops:
            continue

        # Outgoing edges:
        if node in graph.files:
            for nbr in graph.imports.get(node, ()):
                if nbr not in seen or dist + 1 < seen[nbr]:
                    seen[nbr] = dist + 1
                    queue.append((nbr, dist + 1))
            for nbr in graph.imported_by.get(node, ()):
                if nbr not in seen or dist + 1 < seen[nbr]:
                    seen[nbr] = dist + 1
                    queue.append((nbr, dist + 1))
            for dn in graph.safe_refs.get(node, ()):
                if dn not in seen or dist + 1 < seen[dn]:
                    seen[dn] = dist + 1
                    queue.append((dn, dist + 1))
        else:
            # defnode edges: def-site back to file and referenced-by reverse lookup
            for f in graph.def_sites.get(node, ()):
                if f not in seen or dist + 1 < seen[f]:
                    seen[f] = dist + 1
                    queue.append((f, dist + 1))
            for f in graph.referenced_by.get(node, ()):
                if f not in seen or dist + 1 < seen[f]:
                    seen[f] = dist + 1
                    queue.append((f, dist + 1))

    ordered = sorted(reached_files.items(), key=lambda it: (it[1], it[0]))
    return [f for f, _dist in ordered[:limit]]


def rank_candidates(
    graph: CodeGraph,
    *,
    seed_files: Sequence[str],
    mentioned_paths: Sequence[str],
    mentioned_symbols: Sequence[str],
    hops: int = 2,
    limit: int = 12,
) -> list[CandidateRank]:
    if not seed_files:
        return []

    available = set(graph.files)
    mention_boosts = _resolve_mentioned_paths(mentioned_paths, available)
    strong_seed_set = {f for f in seed_files if mention_boosts.get(f, 0.0) >= _PATH_MENTION_BOOST}
    soft_seeds = [f for f in seed_files if f not in strong_seed_set]
    degree_by_file: dict[str, int] = {
        rel: len(graph.imports.get(rel, ())) + len(graph.imported_by.get(rel, ()))
        for rel in graph.files
    }
    degree_values = sorted(degree_by_file.values())
    if degree_values:
        idx = max(0, int(0.95 * (len(degree_values) - 1)))
        hub_degree_threshold = degree_values[idx]
    else:
        hub_degree_threshold = 0

    # Weighting: keep ints-like ordering but allow floats for clarity.
    w_seed = 40.0
    w_mention = 25.0
    w_edge = 50.0
    w_distance = 30.0
    w_multi = 15.0

    def distance_term(h: int) -> float:
        if h <= 0:
            return 1.0
        if h == 1:
            return 0.7
        if h == 2:
            return 0.4
        return 0.2

    edge_term = {
        "import": 1.0,
        "import-reverse": 1.0,
        "safe-ref": 0.65,
        "def-site": 0.25,
        "ref-by": 0.25,
        "seed": 0.0,
        "mention": 1.0,
        "none": 0.0,
    }

    # For multi-seed score we count how many distinct seeds reach the candidate within <=hops.
    # For edge_term we take the best edge kind among the minimal-distance paths.
    # BFS per seed (small candidate sets; file parsing already dominant).
    candidate_info: dict[str, dict[str, Any]] = {}

    def _maybe_update(file: str, seed_id: int, hop: int, edge_kind: str, seed_file: str) -> None:
        info = candidate_info.setdefault(
            file,
            {
                "best_hop": hop,
                "best_edge_kind": edge_kind,
                "seeds": set(),
                "strong_seed_ids": set(),
                "direct_path_seed_dependency": False,
                "traceable_link": False,
            },
        )
        if hop < info["best_hop"]:
            info["best_hop"] = hop
            info["best_edge_kind"] = edge_kind
        elif hop == info["best_hop"]:
            # Prefer stronger edge kind.
            if edge_term.get(edge_kind, 0.0) > edge_term.get(info["best_edge_kind"], 0.0):
                info["best_edge_kind"] = edge_kind
        info["seeds"].add(seed_id)
        if seed_file in strong_seed_set:
            info["strong_seed_ids"].add(seed_id)
            if hop == 1 and edge_kind in ("import", "import-reverse"):
                info["direct_path_seed_dependency"] = True
        if edge_kind in ("safe-ref", "def-site", "ref-by"):
            info["traceable_link"] = True

    seed_files_list = [s for s in seed_files if s in available]
    for seed_id, start in enumerate(seed_files_list):
        # Node BFS state: (node, hop, edge_kind_of_last_hop)
        queue: list[tuple[str, int, str]] = [(start, 0, "seed")]
        seen_nodes: dict[str, int] = {start: 0}
        while queue:
            node, hop, last_edge_kind = queue.pop(0)
            if hop > hops:
                continue

            if node in available:
                _maybe_update(node, seed_id, hop, last_edge_kind, start)
                if hop == hops:
                    continue

            if node in available:
                # imports (forward)
                if last_edge_kind != "seed" or hop > 0:
                    pass
                for nbr in graph.imports.get(node, ()):
                    if nbr not in seen_nodes or hop + 1 < seen_nodes[nbr]:
                        seen_nodes[nbr] = hop + 1
                        queue.append((nbr, hop + 1, "import"))
                for nbr in graph.imported_by.get(node, ()):
                    if nbr not in seen_nodes or hop + 1 < seen_nodes[nbr]:
                        seen_nodes[nbr] = hop + 1
                        queue.append((nbr, hop + 1, "import-reverse"))
                for dn in graph.safe_refs.get(node, ()):
                    if dn not in seen_nodes or hop + 1 < seen_nodes[dn]:
                        seen_nodes[dn] = hop + 1
                        queue.append((dn, hop + 1, "safe-ref"))
            else:
                # defnode edges
                for f in graph.def_sites.get(node, ()):
                    if f not in seen_nodes or hop + 1 < seen_nodes[f]:
                        seen_nodes[f] = hop + 1
                        queue.append((f, hop + 1, "def-site"))
                for f in graph.referenced_by.get(node, ()):
                    if f not in seen_nodes or hop + 1 < seen_nodes[f]:
                        seen_nodes[f] = hop + 1
                        queue.append((f, hop + 1, "ref-by"))

    ranks: list[CandidateRank] = []
    for file, info in candidate_info.items():
        hop = int(info["best_hop"])
        edge_kind = str(info["best_edge_kind"])
        seeds_hit = len(info["seeds"])

        seed_term = 0.0
        matched_terms: list[str] = []
        if file in strong_seed_set:
            seed_term = 1.0
            matched_terms.append("seed-strong")
        elif file in soft_seeds:
            seed_term = 0.5
            matched_terms.append("seed-soft")

        mention_term = mention_boosts.get(file, 0.0)
        if mention_term >= 1.0:
            matched_terms.append("mention-path")
        elif mention_term > 0:
            matched_terms.append("mention-name")

        e_term = edge_term.get(edge_kind, 0.0)
        if edge_kind in ("import", "import-reverse"):
            matched_terms.append(f"graph-import-hop-{hop}")
        elif edge_kind in ("safe-ref", "def-site", "ref-by"):
            matched_terms.append(f"graph-safe-ref-hop-{hop}")
        elif edge_kind == "seed":
            matched_terms.append(f"seed-hop-{hop}")
        else:
            matched_terms.append(f"graph-edge-{edge_kind}-hop-{hop}")

        multi_term = 0.0
        if seeds_hit > 1:
            multi_term = float(seeds_hit - 1)
            matched_terms.append(f"graph-multi-seed-{seeds_hit}")

        score = (
            w_seed * seed_term
            + w_mention * mention_term
            + w_edge * e_term
            + w_distance * distance_term(hop)
            + w_multi * multi_term
        )

        # If the candidate itself is a seed hit (hop=0), it should outrank
        # candidates that are only reached through import/safe-ref edges.
        # This improves top-1 stability for benchmark tasks where the gold file
        # is directly selected by symbol/path seeds.
        if hop == 0 and seed_term > 0:
            # Only boost when the seed came from a strongly-shaped identifier
            # (e.g. CamelCase class names). This avoids letting keyword-like
            # tokens such as `load_config` or all-caps `DEBUG` dominate top-1.
            seed_syms = [
                sym
                for sym in mentioned_symbols
                if file in graph.symbol_to_files.get(sym, ())
            ]

            def _looks_like_camel_case(s: str) -> bool:
                return (
                    "_" not in s
                    and len(s) >= 6
                    and s[:1].isupper()
                    and any(ch.islower() for ch in s)
                    and any(ch.isupper() for ch in s)
                )

            if any(_looks_like_camel_case(sym) for sym in seed_syms):
                score += 25.0

        # Penalize hub modules like `__init__.py`.
        # They often get reached via many import/symbol paths and can steal top-1.
        # We only allow them to stay high when they are explicitly mentioned path seeds.
        # `mention_term` comes from issue-mentioned paths: 1.0 is the explicit-path case.
        if file.endswith("__init__.py") and mention_term < 1.0:
            score *= 0.25

        degree = degree_by_file.get(file, 0)
        is_hub = degree >= hub_degree_threshold and degree > 0
        if is_hub and seeds_hit <= 1 and mention_term <= 0:
            score *= 1 / max(1.0, float(degree))
            matched_terms.append("hub-suppressed")
        ranks.append(
            CandidateRank(
                file=file,
                score=score,
                matched_terms=tuple(dict.fromkeys(matched_terms)),
                hop=hop,
                strong_seed_support=len(info["strong_seed_ids"]),
                total_seed_support=seeds_hit,
                best_edge_kind=edge_kind,
                direct_path_seed_dependency=bool(info["direct_path_seed_dependency"]),
                has_traceable_link=bool(info["traceable_link"]),
                degree=degree,
                is_hub=is_hub,
                is_test_file=file.startswith("tests/") or "/tests/" in file or file.endswith("_test.py"),
            )
        )

    # Stable ordering: higher score, then lower hop, then path.
    ranks_sorted = sorted(ranks, key=lambda r: (-r.score, r.hop, r.file))
    return ranks_sorted[:limit]

