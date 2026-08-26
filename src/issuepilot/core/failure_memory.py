"""Cross-run failure memory: the experience-accumulation half of the loop.

Each ``FailureAnalysis`` produced by the retrospector is appended to a durable
JSONL store. Two things read it back:

  * ``recall`` — at the start of a new run, surface lessons from prior failures
    on the same repo or overlapping keywords, so the agent does not repeat a
    mistake it (or a sibling task) already made.
  * ``write_prompt_suggestions`` — aggregate recurring root causes into a
    human-reviewed Markdown file. This is the deliberate boundary: the system
    *proposes* prompt changes; a human decides whether to adopt them. It does
    not self-modify.

JSONL (one record per line) is chosen over SQLite here so the memory is easy to
inspect, diff, and hand-edit during review — it is meant to be looked at.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_MEMORY_PATH = Path("reports") / "failure_memory.jsonl"


def record_failure(
    analysis: Any,
    *,
    issue_id: str,
    repo: str,
    keywords: Iterable[str] | None = None,
    memory_path: str | Path = DEFAULT_MEMORY_PATH,
) -> dict[str, Any]:
    """Append one failure analysis to the memory store. Returns the record."""
    record = {
        "ts": _now_iso(),
        "issue_id": issue_id,
        "repo": repo,
        "keywords": sorted({k.lower() for k in (keywords or []) if k}),
        "attempt_id": getattr(analysis, "attempt_id", None),
        "failure_type": getattr(analysis, "failure_type", None),
        "root_cause_category": getattr(analysis, "root_cause_category", "unknown"),
        "failure_signature": getattr(analysis, "failure_signature", ""),
        "suggested_fix_direction": getattr(analysis, "suggested_fix_direction", ""),
        "recovery_action": getattr(analysis, "recovery_action", ""),
        "recommended_reentry_node": getattr(analysis, "recommended_reentry_node", "Coder"),
        "constraints": list(getattr(analysis, "constraints", []) or []),
        "confidence": getattr(analysis, "confidence", 0.0),
        "requires_human_approval": getattr(analysis, "requires_human_approval", False),
    }
    path = Path(memory_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def load_memory(memory_path: str | Path = DEFAULT_MEMORY_PATH) -> list[dict[str, Any]]:
    path = Path(memory_path)
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def recall(
    *,
    repo: str,
    keywords: Iterable[str] | None = None,
    exclude_issue_id: str | None = None,
    limit: int = 3,
    memory_path: str | Path = DEFAULT_MEMORY_PATH,
) -> list[str]:
    """Return up to ``limit`` lesson lines relevant to an upcoming run.

    Relevance: same repo, or overlapping keywords. Most recent first. A lesson
    from the *same* issue is excluded so a run does not just echo its own
    history (that is the in-run loop's job, not cross-run memory).
    """
    kw = {k.lower() for k in (keywords or []) if k}
    scored: list[tuple[float, str]] = []
    for rec in load_memory(memory_path):
        if exclude_issue_id and rec.get("issue_id") == exclude_issue_id:
            continue
        rec_kw = set(rec.get("keywords", []))
        same_repo = bool(repo) and rec.get("repo") == repo
        overlap = len(kw & rec_kw)
        if not same_repo and overlap == 0:
            continue
        score = (2.0 if same_repo else 0.0) + overlap
        lesson = (
            f"On {rec.get('repo', '?')} a prior '{rec.get('root_cause_category')}' "
            f"failure was seen. Route to {rec.get('recommended_reentry_node', 'Coder')}: "
            f"{rec.get('recovery_action') or rec.get('suggested_fix_direction')}"
        )
        scored.append((score, lesson))
    # Preserve recency: load_memory is append-order, so later entries win ties.
    scored_sorted = sorted(scored, key=lambda item: item[0], reverse=True)
    seen: set[str] = set()
    lessons: list[str] = []
    for _, lesson in scored_sorted:
        if lesson in seen:
            continue
        seen.add(lesson)
        lessons.append(lesson)
        if len(lessons) >= limit:
            break
    return lessons


def write_prompt_suggestions(
    *,
    memory_path: str | Path = DEFAULT_MEMORY_PATH,
    out_path: str | Path = Path("reports") / "prompt_suggestions.md",
    min_occurrences: int = 2,
) -> Path:
    """Aggregate recurring root causes into a human-reviewed suggestions file.

    Only categories that recur at least ``min_occurrences`` times are surfaced —
    a one-off failure is noise; a pattern is a signal worth a prompt change.
    Nothing here is auto-applied.
    """
    records = load_memory(memory_path)
    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        by_category[rec.get("root_cause_category", "unknown")].append(rec)

    counts = Counter(rec.get("root_cause_category", "unknown") for rec in records)
    lines = [
        "# Prompt Improvement Suggestions (human review required)",
        "",
        "Auto-generated from `reports/failure_memory.jsonl` by the retrospector.",
        "These are PROPOSALS. The system does not self-modify its prompts — a",
        "human decides what, if anything, to adopt.",
        "",
        f"Total recorded failures: {len(records)}.",
        "",
    ]

    recurring = [(cat, n) for cat, n in counts.most_common() if n >= min_occurrences]
    if not recurring:
        lines.append("_No root cause has recurred often enough to suggest a change yet._")
    for category, n in recurring:
        examples = by_category[category]
        repos = sorted({e.get("repo", "?") for e in examples})
        direction = examples[-1].get("suggested_fix_direction", "")
        action = examples[-1].get("recovery_action") or direction
        reentry = examples[-1].get("recommended_reentry_node", "Coder")
        needs_human = any(e.get("requires_human_approval") for e in examples)
        lines.extend([
            f"## `{category}` — {n} occurrences",
            "",
            f"- Repos affected: {', '.join(repos)}",
            f"- Latest suggested direction: {direction}",
            f"- Latest recovery action: {action}",
            f"- Recommended re-entry node: `{reentry}`",
            f"- Flagged for human approval: {needs_human}",
            "- Proposed prompt change: review the coder/locator prompt for this "
            "failure mode and decide whether to add an explicit guardrail.",
            "",
        ])

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()
