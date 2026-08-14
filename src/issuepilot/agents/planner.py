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
    state.status = "planned"
    return state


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
