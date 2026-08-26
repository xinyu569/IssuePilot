from __future__ import annotations

import ast
import re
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


@dataclass
class DefSpan:
    name: str
    kind: str  # "def" | "class"
    start_line: int
    end_line: int
    qualname: str


@dataclass
class PrimaryTarget:
    """A definition the issue points at — the coder's primary edit target."""

    file: str
    symbol: str  # qualname, e.g. "Config.from_pyfile"
    kind: str
    start_line: int
    end_line: int
    content: str
    score: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "symbol": self.symbol,
            "kind": self.kind,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "content": self.content,
            "score": self.score,
        }


def build_symbol_index(content: str) -> dict[str, list[DefSpan]]:
    """Map each defined name to its definition span(s).

    Keyed by bare name (so an issue mentioning ``from_pyfile`` matches
    ``Config.from_pyfile``); the full qualname is kept on the span. Falls back to
    a line-regex when the source does not parse.
    """
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return _regex_symbol_index(content)

    index: dict[str, list[DefSpan]] = {}

    def visit(node: ast.AST, stack: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                kind = "class" if isinstance(child, ast.ClassDef) else "def"
                qualname = ".".join(stack + [child.name])
                end_line = getattr(child, "end_lineno", None) or child.lineno
                index.setdefault(child.name, []).append(
                    DefSpan(child.name, kind, child.lineno, end_line, qualname)
                )
                visit(child, stack + [child.name])
            else:
                visit(child, stack)

    visit(tree, [])
    return index


def _regex_symbol_index(content: str) -> dict[str, list[DefSpan]]:
    index: dict[str, list[DefSpan]] = {}
    pattern = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
    for lineno, line in enumerate(content.splitlines(), start=1):
        match = pattern.match(line)
        if match:
            kind = "class" if match.group(1) == "class" else "def"
            name = match.group(2)
            index.setdefault(name, []).append(DefSpan(name, kind, lineno, lineno, name))
    return index


_NAME_MATCH_BONUS = 8
_BODY_KW_WEIGHT = 3
_BODY_KW_CAP = 6
_SPECIFIC_NAME_BONUS = 2
_DUNDER_PENALTY = 2
_MIN_BODY_KW = 2
_INHERIT_BONUS_BY_DEPTH = (0, 6, 4)


def _is_camelish(name: str) -> bool:
    return any(ch.isupper() for ch in name)


def _is_test_path(rel: str) -> bool:
    norm = rel.replace("\\", "/").lower()
    return "test" in norm or norm.startswith("tests/")


def _class_bases(content: str) -> dict[str, list[str]]:
    """Map each class name to the names of its base classes (best-effort)."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return {}
    bases: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            names: list[str] = []
            for base in node.bases:
                if isinstance(base, ast.Name):
                    names.append(base.id)
                elif isinstance(base, ast.Attribute):
                    names.append(base.attr)
            bases[node.name] = names
    return bases


def find_primary_targets(
    file_access: FileAccess,
    ranked_files: list[str],
    file_scores: dict[str, int],
    issue_symbols: list[str],
    keywords: list[str] | None = None,
    limit: int = 4,
    fallback_window: int = 40,
    max_inherit_depth: int = 2,
) -> list[PrimaryTarget]:
    """Rank definitions in the ranked files as candidate edit targets.

    Reads through ``FileAccess`` so Docker / host / git-indexed backends share
    the same symbol ranking path used by the new Locator.
    """
    issue_syms = set(issue_symbols)
    body_kw = sorted({k.lower() for k in (keywords or []) if len(k) >= 3})

    span_records: list[tuple[str, DefSpan, str]] = []
    class_index: dict[str, list[tuple[str, DefSpan, str]]] = {}
    class_bases: dict[tuple[str, str], list[str]] = {}
    for rel in ranked_files:
        if not rel.endswith(".py") or _is_test_path(rel):
            continue
        try:
            content = file_access.read_text(rel)
        except (OSError, FileNotFoundError, KeyError, ValueError):
            continue
        lines = content.splitlines()
        for name, spans in build_symbol_index(content).items():
            for span in spans:
                end = (
                    span.end_line
                    if span.end_line > span.start_line
                    else min(len(lines), span.start_line + fallback_window)
                )
                body = "\n".join(lines[span.start_line - 1 : end])
                record = (
                    rel,
                    DefSpan(span.name, span.kind, span.start_line, end, span.qualname),
                    body,
                )
                span_records.append(record)
                if span.kind == "class":
                    class_index.setdefault(name, []).append(record)
        for cname, base_names in _class_bases(content).items():
            class_bases[(rel, cname)] = base_names

    def _score(rel: str, span: DefSpan, body: str, name_hit: bool) -> int:
        distinct = min(sum(1 for kw in body_kw if kw in body.lower()), _BODY_KW_CAP)
        score = file_scores.get(rel, 0) + _BODY_KW_WEIGHT * distinct
        if name_hit:
            score += _NAME_MATCH_BONUS
        if len(span.name) >= 8 and ("_" in span.name or _is_camelish(span.name)):
            score += _SPECIFIC_NAME_BONUS
        if span.name.startswith("_") and not name_hit:
            score -= _DUNDER_PENALTY
        return score

    targets: dict[tuple[str, int], PrimaryTarget] = {}
    for rel, span, body in span_records:
        name_hit = span.name in issue_syms
        distinct = min(sum(1 for kw in body_kw if kw in body.lower()), _BODY_KW_CAP)
        if not name_hit and distinct < _MIN_BODY_KW:
            continue
        targets[(rel, span.start_line)] = PrimaryTarget(
            file=rel,
            symbol=span.qualname,
            kind=span.kind,
            start_line=span.start_line,
            end_line=span.end_line,
            content=body,
            score=_score(rel, span, body, name_hit),
        )

    for symbol in issue_syms:
        frontier = [(rel, symbol, 0) for rel, _span, _body in class_index.get(symbol, [])]
        visited: set[tuple[str, str]] = set()
        while frontier:
            rel, cname, depth = frontier.pop()
            if depth >= max_inherit_depth:
                continue
            for base in class_bases.get((rel, cname), []):
                for brel, bspan, bbody in class_index.get(base, []):
                    bonus = _INHERIT_BONUS_BY_DEPTH[min(depth + 1, len(_INHERIT_BONUS_BY_DEPTH) - 1)]
                    key = (brel, bspan.start_line)
                    if key in targets:
                        targets[key].score += bonus
                    else:
                        targets[key] = PrimaryTarget(
                            file=brel,
                            symbol=bspan.qualname,
                            kind=bspan.kind,
                            start_line=bspan.start_line,
                            end_line=bspan.end_line,
                            content=bbody,
                            score=_score(brel, bspan, bbody, False) + bonus,
                        )
                    if (brel, base) not in visited:
                        visited.add((brel, base))
                        frontier.append((brel, base, depth + 1))

    return sorted(targets.values(), key=lambda target: -target.score)[:limit]
