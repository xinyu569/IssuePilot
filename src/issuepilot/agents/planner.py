from __future__ import annotations

import re

from issuepilot.core.state import AgentState

_STOPWORDS = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "when",
    "from",
    "into",
    "should",
    "expected",
    "actual",
    "issue",
    "fails",
    "failure",
}


def planner(state: AgentState) -> AgentState:
    text = f"{state.issue_title}\n{state.issue_body}".strip()
    lowered = text.lower()

    if any(word in lowered for word in ("bug", "fix", "error", "fail", "regression", "incorrect")):
        state.task_type = "bug_fix"
    elif any(word in lowered for word in ("add", "support", "feature", "allow")):
        state.task_type = "feature"
    elif any(word in lowered for word in ("refactor", "cleanup", "rename")):
        state.task_type = "refactor"
    else:
        state.task_type = "unknown"

    state.intent = state.issue_title.strip() or text[:120] or "Resolve the requested issue."
    state.acceptance_criteria = _extract_acceptance_criteria(state.issue_body)
    state.keywords = _extract_keywords(text)
    state.mentioned_paths = _extract_mentioned_paths(text)
    state.mentioned_symbols = _extract_mentioned_symbols(text)
    state.status = "planned"
    return state


_PATH_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|pyx|pyi)\b")
_MAX_MENTIONED_PATHS = 20


def _extract_mentioned_paths(text: str) -> list[str]:
    """Collect Python source paths the issue names directly, such as traceback frames."""

    seen: set[str] = set()
    paths: list[str] = []
    for match in _PATH_PATTERN.finditer(text):
        candidate = match.group(0).strip("./")
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        paths.append(candidate)
        if len(paths) >= _MAX_MENTIONED_PATHS:
            break
    return paths


def _extract_acceptance_criteria(body: str) -> list[str]:
    criteria: list[str] = []
    for line in body.splitlines():
        cleaned = line.strip(" -\t")
        if not cleaned:
            continue
        if any(marker in cleaned.lower() for marker in ("expected", "should", "must", "acceptance")):
            criteria.append(cleaned)

    if criteria:
        return criteria[:5]
    return ["The implementation satisfies the issue description without regressing existing behavior."]


def _extract_keywords(text: str) -> list[str]:
    words = re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text)
    seen: set[str] = set()
    keywords: list[str] = []
    for word in words:
        normalized = word.lower()
        if normalized in _STOPWORDS or normalized in seen:
            continue
        seen.add(normalized)
        keywords.append(word)
        if len(keywords) >= 12:
            break
    return keywords


_SYMBOL_CANDIDATE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")

# Conservative identifier extraction:
#  - traceback frames: `File "...", line N, in <name>`
#  - inline/backtick code: `def <name>` / `class <name>` / `\`<name>\``
#  - remaining camelCase / snake_case tokens (len>=3)
def _extract_mentioned_symbols(text: str) -> list[str]:
    seen: set[str] = set()
    symbols: list[str] = []

    def _push(name: str) -> None:
        cleaned = name.strip()
        if not cleaned:
            return
        lowered = cleaned.lower()
        if lowered in _STOPWORDS:
            return
        if len(cleaned) < 3:
            return
        # Keep conservative identifier forms: either snake_case or CamelCase-ish.
        # Avoid matching normal Title Case prose like "Everything".
        has_underscore = "_" in cleaned
        has_mid_upper = any(ch.isupper() for ch in cleaned[1:])
        if not (has_underscore or has_mid_upper):
            return
        if lowered in seen:
            return
        seen.add(lowered)
        symbols.append(cleaned)

    # 1) traceback frames
    # Example line:
    #   File "/x/y.py", line 12, in foo_bar
    for line in text.splitlines():
        if "File " in line and ", line" in line and ", in " in line:
            # Take content after the final ", in ".
            if ", in " in line:
                candidate = line.rsplit(", in ", 1)[-1].strip()
                candidate = candidate.strip("<>").strip()
                if candidate:
                    _push(candidate)

    # 2) backtick code / inline identifiers
    for match in re.finditer(r"`([^`]+)`", text):
        inner = match.group(1)
        # Extract the first plausible identifier token.
        for token in _SYMBOL_CANDIDATE.findall(inner):
            _push(token)
            # Avoid taking everything inside a long code snippet.
            if len(symbols) >= 20:
                break

    # 3) explicit definitions in code blocks / inline code
    # Capture `def name` and `class Name` mentions.
    for match in re.finditer(r"\bdef\s+([A-Za-z_][A-Za-z0-9_]*)\b", text):
        _push(match.group(1))
    for match in re.finditer(r"\bclass\s+([A-Za-z_][A-Za-z0-9_]*)\b", text):
        _push(match.group(1))

    # 4) conservative remaining tokens
    for token in _SYMBOL_CANDIDATE.findall(text):
        _push(token)
        if len(symbols) >= 20:
            break

    return symbols
