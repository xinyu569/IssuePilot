from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

SearchMode = Literal["keyword_only", "keyword_symbol", "full"]


_TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".txt",
}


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
    repo_path: str | Path,
    keywords: list[str],
    limit: int = 12,
    mode: SearchMode = "full",
) -> list[SearchResult]:
    repo = Path(repo_path)
    if not repo.exists():
        return []

    scored_results: dict[str, SearchResult] = {}
    normalized_keywords = _normalize_keywords(keywords)
    for path in _iter_text_files(repo):
        rel = path.relative_to(repo).as_posix()
        content = _read_text(path)
        symbols = _extract_symbols(path, content) if mode in ("keyword_symbol", "full") else []
        score, matched_terms = _score_document(
            rel,
            content,
            symbols,
            normalized_keywords,
            include_content=mode != "keyword_only",
        )
        if score <= 0:
            continue
        scored_results[rel] = SearchResult(
            file=rel,
            score=score,
            matched_terms=matched_terms,
            symbols=symbols[:20],
            preview="\n".join(content.splitlines()[:80]),
        )

    if mode == "full":
        _boost_import_neighbors(repo, scored_results)
    results = list(scored_results.values())
    return sorted(results)[:limit]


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


def _iter_text_files(repo: Path):
    ignored = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "reports", ".tmp_tests"}
    for path in repo.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(repo).parts
        if any(part in ignored for part in rel_parts):
            continue
        if path.suffix.lower() in _TEXT_EXTENSIONS:
            yield path


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _extract_symbols(path: Path, content: str) -> list[str]:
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


def _extract_local_imports(path: Path, content: str) -> list[str]:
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


def _boost_import_neighbors(repo: Path, scored_results: dict[str, SearchResult]) -> None:
    for result in list(scored_results.values()):
        path = repo / result.file
        content = _read_text(path)
        for module in _extract_local_imports(path, content):
            imported_file = f"{module}.py"
            imported_path = repo / imported_file
            if not imported_path.exists() or imported_file == result.file:
                continue

            imported_content = _read_text(imported_path)
            imported_symbols = _extract_symbols(imported_path, imported_content)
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
