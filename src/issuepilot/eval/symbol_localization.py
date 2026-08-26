"""Symbol-level localization scoring (uses the gold patch, for metrics only).

File-level Recall@K asks "did we find the right file?". This asks the harder,
more honest question: "did we point at the right *symbol* — the function/class
the gold patch actually edits?". The agent never sees any of this; it is computed
after the run from the gold patch + the pre-patch source.
"""
from __future__ import annotations

import re
from pathlib import Path

from issuepilot.search.hybrid_search import build_symbol_index

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


def _is_test(path: str) -> bool:
    norm = path.replace("\\", "/").lower()
    return "test" in norm or norm.startswith("tests/")


def parse_old_ranges(patch_text: str) -> dict[str, list[tuple[int, int]]]:
    """Per-file old-side (pre-patch) line ranges touched by the patch."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    for line in patch_text.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            path = path[2:] if path.startswith("b/") else path
            current = None if path == "/dev/null" else path
        elif line.startswith("@@") and current:
            match = _HUNK.match(line)
            if match:
                start = int(match.group(1))
                count = int(match.group(2) or "1")
                ranges.setdefault(current, []).append((start, start + max(count, 1) - 1))
    return ranges


def gold_edited_symbols(repo_root: str | Path, patch_text: str) -> list[tuple[str, str, int, int]]:
    """Return (file, qualname, start_line, end_line) for each gold-edited symbol."""
    repo = Path(repo_root)
    out: list[tuple[str, str, int, int]] = []
    for file, ranges in parse_old_ranges(patch_text).items():
        if not file.endswith(".py") or _is_test(file):
            continue
        src = repo / file
        if not src.exists():
            continue
        content = src.read_text(encoding="utf-8", errors="ignore")
        spans = [span for spans in build_symbol_index(content).values() for span in spans]
        for rstart, rend in ranges:
            enclosing = [s for s in spans if s.start_line <= rstart and s.end_line >= rend]
            if enclosing:
                inner = min(enclosing, key=lambda s: s.end_line - s.start_line)
                out.append((file, inner.qualname, inner.start_line, inner.end_line))
            else:
                overlaps = [s for s in spans if not (s.end_line < rstart or s.start_line > rend)]
                if overlaps:
                    out.extend((file, s.qualname, s.start_line, s.end_line) for s in overlaps)
                else:
                    out.append((file, "<module>", rstart, rend))
    return out


def symbol_located(predicted_targets: list[dict], gold_symbols: list[tuple[str, str, int, int]]) -> bool:
    """True if any predicted target overlaps a gold-edited symbol span (same file)."""
    for target in predicted_targets:
        tfile = target.get("file")
        tstart = target.get("start_line")
        tend = target.get("end_line")
        if tfile is None or tstart is None or tend is None:
            continue
        for gfile, _qual, gstart, gend in gold_symbols:
            if tfile == gfile and not (tend < gstart or tstart > gend):
                return True
    return False
