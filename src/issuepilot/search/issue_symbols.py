"""Extract candidate symbol names mentioned in an issue.

This is the first half of symbol-level localization: turn free-text issue prose
into a ranked list of identifier names that *might* be the fix target (a
function, method, or class). The names are only candidates — the locator
intersects them with the repository's actual definitions (see
``hybrid_search.build_symbol_index``), so a noise word that is not defined
anywhere is harmless. We therefore optimize for recall, not precision, and keep
the stoplist to grammar words + Python keywords rather than dropping domain
nouns that could legitimately be symbol names.

Signals, strongest first:
- backticked identifiers: ``quote()``, ``Markup``, ``app.config.from_pyfile``
  (for a dotted path the last segment — the called member — scores highest);
- traceback frames: ``File "...", line N, in <name>``;
- call patterns: ``name(``;
- CamelCase tokens (class-like).
"""
from __future__ import annotations

import keyword
import re

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_BACKTICK = re.compile(r"`([^`\n]+)`")
_TRACEBACK_IN = re.compile(r"\bin\s+([A-Za-z_]\w*)\b")
_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_CAMEL = re.compile(r"\b([A-Z][a-z]+[A-Za-z0-9]*)\b")

# Grammar words + Python keywords only. Deliberately NOT domain nouns like
# "value", "file", "test" — those can be real symbol names and the def-index
# intersection downstream filters anything that is not actually defined.
_STOPWORDS = set(keyword.kwlist) | {
    "a", "an", "the", "is", "are", "be", "been", "was", "were", "to", "of",
    "in", "on", "at", "for", "and", "or", "not", "if", "then", "this", "that",
    "it", "as", "with", "without", "should", "would", "will", "can", "could",
    "but", "so", "we", "you", "my", "your", "i", "by", "from", "into", "when",
    "which", "what", "has", "have", "had", "do", "does", "did", "no", "yes",
}


def extract_issue_symbols(title: str, body: str, limit: int = 8) -> list[str]:
    """Return up to ``limit`` candidate symbol names, ranked by signal strength."""
    text = f"{title}\n{body}"
    scores: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    counter = 0

    def add(name: str, weight: int) -> None:
        nonlocal counter
        if not _is_candidate(name):
            return
        if name not in first_seen:
            first_seen[name] = counter
            counter += 1
        scores[name] = scores.get(name, 0) + weight

    for match in _BACKTICK.finditer(text):
        span = match.group(1)
        tokens = _IDENT.findall(span)
        if "." in span and tokens:
            add(tokens[-1], 4)  # the member actually accessed/called
            for token in tokens[:-1]:
                add(token, 1)
        else:
            for token in tokens:
                add(token, 3)

    for match in _TRACEBACK_IN.finditer(text):
        add(match.group(1), 4)

    for match in _CALL.finditer(text):
        add(match.group(1), 2)

    for match in _CAMEL.finditer(text):
        add(match.group(1), 1)

    ranked = sorted(scores, key=lambda name: (-scores[name], first_seen[name]))
    return ranked[:limit]


def _is_candidate(name: str) -> bool:
    if len(name) < 2:
        return False
    if name.lower() in _STOPWORDS:
        return False
    return True
