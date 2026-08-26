from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

from issuepilot.search.file_access import FileAccess

SearchMode = Literal["keyword_only", "keyword_symbol", "full"]


@dataclass(order=True)
class SearchResult:
    sort_score: int = field(init=False, repr=False)
    file: str
    score: int
    matched_terms: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)
    preview: str = ""

    def __post_init__(self) -> None:
        self.sort_score = -self.score

    def to_context_chunk(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "start_line": 1,
            "end_line": min(80, self.preview.count("\n") + 1),
            "content": self.preview,
            "score": self.score,
            "matched_terms": self.matched_terms,
            "symbols": self.symbols,
        }


def hybrid_search(
    file_access: FileAccess,
    keywords: list[str],
    limit: int = 12,
    mode: SearchMode = "full",
    mentioned_paths: list[str] | None = None,
) -> list[SearchResult]:
    scored_results: dict[str, SearchResult] = {}
    content_by_file: dict[str, str] = {}
    normalized_keywords = _normalize_keywords(keywords)
    available_files = set(file_access.list_files())
    mention_boosts = _resolve_mentioned_paths(mentioned_paths or [], available_files)
    for rel in sorted(available_files):
        path = PurePosixPath(rel)
        content = file_access.read_text(rel)
        content_by_file[rel] = content
        symbols = _extract_symbols(path, content) if mode in ("keyword_symbol", "full") else []
        score, matched_terms = _score_document(
            rel,
            content,
            symbols,
            normalized_keywords,
            include_content=mode != "keyword_only",
        )
        if score <= 0 and rel not in mention_boosts:
            continue
        scored_results[rel] = SearchResult(
            file=rel,
            score=score,
            matched_terms=matched_terms,
            symbols=symbols[:20],
            preview="\n".join(content.splitlines()[:80]),
        )

    if mode == "full":
        _boost_import_neighbors(file_access, available_files, content_by_file, scored_results)

    # Applied after the neighbor pass so that a mentioned file outranks the files it imports.
    for rel, boost in mention_boosts.items():
        result = scored_results.get(rel)
        if result is None:
            continue
        result.score += boost
        result.sort_score = -result.score
        result.matched_terms.append("issue-mention")

    results = list(scored_results.values())
    return sorted(results)[:limit]


_PATH_MENTION_BOOST = 400
_NAME_MENTION_BOOST = 40
_MAX_NAME_MATCHES = 3


def _resolve_mentioned_paths(mentioned: list[str], available: set[str]) -> dict[str, int]:
    """Map paths named in the issue onto repository files, strongest match wins.

    A full path such as ``django/db/models/query.py`` outranks every keyword score, since an issue
    that spells out a path is nearly always pointing at the file to change. A bare file name is far
    weaker evidence and is ignored when it matches many files.
    """

    by_name: dict[str, list[str]] = {}
    for rel in available:
        by_name.setdefault(PurePosixPath(rel).name, []).append(rel)

    boosts: dict[str, int] = {}
    for raw in mentioned:
        cleaned = raw.strip().strip("/")
        if not cleaned:
            continue
        exact = [
            rel
            for rel in available
            if rel == cleaned or rel.endswith(f"/{cleaned}") or cleaned.endswith(f"/{rel}")
        ]
        if exact:
            weight = _PATH_MENTION_BOOST if "/" in cleaned else _NAME_MENTION_BOOST
            for rel in exact:
                boosts[rel] = max(boosts.get(rel, 0), weight)
            continue

        siblings = by_name.get(PurePosixPath(cleaned).name, [])
        if not siblings or len(siblings) > _MAX_NAME_MATCHES:
            continue
        for rel in siblings:
            boosts[rel] = max(boosts.get(rel, 0), _NAME_MENTION_BOOST)
    return boosts


def _normalize_keywords(keywords: list[str]) -> list[str]:
    seen: set[str] = set()
    normalized: list[str] = []
    for keyword in keywords:
        item = keyword.strip().lower()
        if not item or item in seen:
            continue
        seen.add(item)
        normalized.append(item)
    return normalized


def _extract_symbols(path: PurePosixPath, content: str) -> list[str]:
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


def _extract_local_imports(path: PurePosixPath, content: str) -> list[str]:
    if path.suffix != ".py":
        return []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []

    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module.split(".")[0])
    return imports


def _boost_import_neighbors(
    file_access: FileAccess,
    available_files: set[str],
    content_by_file: dict[str, str],
    scored_results: dict[str, SearchResult],
) -> None:
    for result in list(scored_results.values()):
        path = PurePosixPath(result.file)
        content = content_by_file.get(result.file, "")
        for module in _extract_local_imports(path, content):
            imported_file = f"{module}.py"
            if imported_file not in available_files or imported_file == result.file:
                continue

            imported_content = content_by_file.get(imported_file)
            if imported_content is None:
                imported_content = file_access.read_text(imported_file)
                content_by_file[imported_file] = imported_content
            imported_symbols = _extract_symbols(PurePosixPath(imported_file), imported_content)
            neighbor = scored_results.get(imported_file)
            if neighbor is None:
                neighbor = SearchResult(
                    file=imported_file,
                    score=0,
                    matched_terms=[],
                    symbols=imported_symbols[:20],
                    preview="\n".join(imported_content.splitlines()[:80]),
                )
                scored_results[imported_file] = neighbor
            neighbor.score += max(3, result.score)
            neighbor.sort_score = -neighbor.score
            if "import-neighbor" not in neighbor.matched_terms:
                neighbor.matched_terms.append("import-neighbor")


def _score_document(
    rel_path: str,
    content: str,
    symbols: list[str],
    keywords: list[str],
    include_content: bool = True,
) -> tuple[int, list[str]]:
    lowered_path = rel_path.lower()
    lowered_content = content.lower()
    lowered_symbols = {symbol.lower() for symbol in symbols}
    score = 0
    matched_terms: list[str] = []

    for keyword in keywords:
        term_score = 0
        if keyword in lowered_path:
            term_score += 5
        if keyword in lowered_symbols:
            term_score += 6
        if include_content:
            count = lowered_content.count(keyword)
            if count:
                term_score += min(count, 10)
        if term_score:
            score += term_score
            matched_terms.append(keyword)

    if rel_path.startswith("tests/") or "/tests/" in rel_path:
        score += 1
    return score, matched_terms
