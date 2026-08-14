from __future__ import annotations

import difflib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from issuepilot.core.state import AgentState


def patch_applier(state: AgentState) -> AgentState:
    patch = state.patch.strip()
    if not patch:
        state.patch_apply_ok = False
        state.changed_files = []
        if state.failure_type in {"llm_configuration_error", "llm_transport_error", "llm_parse_error"}:
            state.patch_error_detail = state.patch_error_detail or "LLM coder mode is not configured."
        else:
            state.failure_type = "empty_patch"
            state.patch_error_detail = "Coder produced an empty patch."
        state.status = "patch_error"
        return state

    format_error = _validate_unified_diff(patch)
    if format_error:
        state.patch_apply_ok = False
        state.changed_files = []
        state.failure_type = "invalid_diff_format"
        state.patch_error_detail = format_error
        state.status = "patch_error"
        return state

    changed_files = _parse_changed_files(patch)
    if not changed_files:
        state.patch_apply_ok = False
        state.changed_files = []
        state.failure_type = "changed_files_empty"
        state.patch_error_detail = "Patch has diff headers but no changed target files."
        state.status = "patch_error"
        return state

    repo = Path(state.repo_path)
    if not repo.exists():
        state.patch_apply_ok = False
        state.changed_files = []
        state.failure_type = "apply_check_failed"
        state.status = "patch_error"
        state.patch_error_detail = f"Repository path does not exist: {state.repo_path}"
        state.test_stderr = state.patch_error_detail
        return state

    if state.patch_repair_enabled:
        normalized_patch = _ensure_final_newline(state.patch)
        if normalized_patch != state.patch:
            state.patch = normalized_patch
            _record_repair(state, "final_newline", "Added missing final newline to patch text.")

    check = _git_apply_check(repo, state.patch)
    if state.patch_repair_enabled and check.returncode != 0:
        repaired_patch = _repair_hunk_counts(state.patch)
        if repaired_patch != state.patch:
            repaired_check = _git_apply_check(repo, repaired_patch)
            if repaired_check.returncode == 0:
                state.patch = repaired_patch
                _record_repair(
                    state,
                    "hunk_count",
                    "Recomputed unified diff hunk line counts after git apply reported a corrupt patch.",
                )
                check = repaired_check

    if state.patch_repair_enabled and check.returncode != 0:
        fuzzy_result = _try_unique_deleted_line_apply(repo, state.patch)
        if fuzzy_result:
            state.patch = fuzzy_result.patch
            state.patch_apply_ok = True
            _record_repair(
                state,
                "unique_deleted_line_fuzzy",
                "Applied patch with unique deleted-line fuzzy matching and regenerated unified diff.",
            )
            state.changed_files = fuzzy_result.changed_files
            state.failure_type = None
            state.patch_error_detail = ""
            state.status = "patched"
            state.test_stderr = ""
            return state

        state.patch_apply_ok = False
        state.changed_files = []
        state.failure_type = "apply_check_failed"
        state.status = "patch_error"
        state.patch_error_detail = check.stderr.decode("utf-8", errors="replace").strip()
        state.test_stderr = state.patch_error_detail
        return state

    applied = subprocess.run(
        ["git", "apply", "-"],
        input=state.patch.encode("utf-8"),
        cwd=repo,
        capture_output=True,
        timeout=60,
    )
    state.patch_apply_ok = applied.returncode == 0
    state.changed_files = changed_files if state.patch_apply_ok else []
    state.failure_type = None if state.patch_apply_ok else "apply_failed"
    state.patch_error_detail = "" if state.patch_apply_ok else applied.stderr.decode("utf-8", errors="replace").strip()
    state.status = "patched" if state.patch_apply_ok else "patch_error"
    if applied.stderr:
        state.test_stderr = applied.stderr.decode("utf-8", errors="replace")
    return state


def _git_apply_check(repo: Path, patch: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "apply", "--check", "-"],
        input=patch.encode("utf-8"),
        cwd=repo,
        capture_output=True,
        timeout=60,
    )


def _ensure_final_newline(patch: str) -> str:
    return patch if patch.endswith("\n") else patch + "\n"


def _append_repair_warning(existing: str | None, warning: str) -> str:
    if not existing:
        return warning
    return f"{existing} {warning}"


def _record_repair(state: AgentState, repair_type: str, warning: str) -> None:
    state.patch_repair_applied = True
    if repair_type not in state.patch_repair_types:
        state.patch_repair_types.append(repair_type)
    state.patch_repair_warning = _append_repair_warning(state.patch_repair_warning, warning)


def _repair_hunk_counts(patch: str) -> str:
    lines = patch.splitlines()
    repaired: list[str] = []
    index = 0
    changed = False
    while index < len(lines):
        line = lines[index]
        if not line.startswith("@@"):
            repaired.append(line)
            index += 1
            continue

        hunk_start = index + 1
        hunk_end = hunk_start
        while hunk_end < len(lines) and not lines[hunk_end].startswith(("diff --git ", "@@")):
            hunk_end += 1

        hunk_lines = lines[hunk_start:hunk_end]
        new_header = _repair_hunk_header(line, hunk_lines)
        changed = changed or new_header != line
        repaired.append(new_header)
        repaired.extend(hunk_lines)
        index = hunk_end

    repaired_patch = "\n".join(repaired)
    if patch.endswith("\n"):
        repaired_patch += "\n"
    return repaired_patch if changed else patch


def _repair_hunk_header(header: str, hunk_lines: list[str]) -> str:
    pattern = (
        r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? "
        r"\+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@(?P<section>.*)$"
    )
    match = re.match(pattern, header)
    if not match:
        return header

    old_count = 0
    new_count = 0
    for line in hunk_lines:
        if line.startswith("\\"):
            continue
        if line.startswith("+"):
            new_count += 1
        elif line.startswith("-"):
            old_count += 1
        else:
            old_count += 1
            new_count += 1

    old_range = _format_range(match.group("old_start"), old_count)
    new_range = _format_range(match.group("new_start"), new_count)
    return f"@@ -{old_range} +{new_range} @@{match.group('section')}"


def _format_range(start: str, count: int) -> str:
    if count == 1:
        return start
    return f"{start},{count}"


@dataclass
class _FilePatch:
    path: str
    hunks: list[list[str]]


@dataclass
class _FuzzyApplyResult:
    patch: str
    changed_files: list[str]


def _try_unique_deleted_line_apply(repo: Path, patch: str) -> _FuzzyApplyResult | None:
    file_patches = _parse_file_patches(patch)
    if not file_patches:
        return None

    originals: dict[str, str] = {}
    updated: dict[str, str] = {}
    for file_patch in file_patches:
        target = (repo / file_patch.path).resolve()
        try:
            target.relative_to(repo.resolve())
        except ValueError:
            return None
        if not target.exists() or not target.is_file():
            return None

        original_text = target.read_text(encoding="utf-8")
        new_text = _apply_hunks_by_unique_deleted_lines(original_text, file_patch.hunks)
        if new_text is None or new_text == original_text:
            return None
        originals[file_patch.path] = original_text
        updated[file_patch.path] = new_text

    for path, text in updated.items():
        (repo / path).write_text(text, encoding="utf-8")

    regenerated = _render_unified_diff(originals, updated)
    if not regenerated.strip():
        return None
    return _FuzzyApplyResult(patch=regenerated, changed_files=list(updated.keys()))


def _parse_file_patches(patch: str) -> list[_FilePatch]:
    lines = patch.splitlines()
    file_patches: list[_FilePatch] = []
    index = 0
    current_path: str | None = None
    current_hunks: list[list[str]] = []
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            if current_path and current_hunks:
                file_patches.append(_FilePatch(path=current_path, hunks=current_hunks))
            current_path = _path_from_diff_git(line)
            current_hunks = []
            index += 1
            continue
        if line.startswith("@@"):
            hunk_start = index + 1
            hunk_end = hunk_start
            while hunk_end < len(lines) and not lines[hunk_end].startswith(("diff --git ", "@@")):
                hunk_end += 1
            current_hunks.append(lines[hunk_start:hunk_end])
            index = hunk_end
            continue
        index += 1
    if current_path and current_hunks:
        file_patches.append(_FilePatch(path=current_path, hunks=current_hunks))
    return file_patches


def _path_from_diff_git(line: str) -> str | None:
    parts = line.split()
    if len(parts) < 4:
        return None
    path = parts[3]
    if path.startswith("b/"):
        path = path[2:]
    if not path or path.startswith("..") or Path(path).is_absolute():
        return None
    return path


def _apply_hunks_by_unique_deleted_lines(original_text: str, hunks: list[list[str]]) -> str | None:
    lines = original_text.splitlines()
    final_newline = original_text.endswith("\n")
    for hunk in hunks:
        deleted = [line[1:] for line in hunk if line.startswith("-")]
        added = [line[1:] for line in hunk if line.startswith("+")]
        if not deleted:
            return None
        match_index = _unique_sequence_index(lines, deleted)
        if match_index is None:
            return None
        lines = lines[:match_index] + added + lines[match_index + len(deleted) :]

    text = "\n".join(lines)
    if final_newline:
        text += "\n"
    return text


def _unique_sequence_index(lines: list[str], sequence: list[str]) -> int | None:
    matches: list[int] = []
    width = len(sequence)
    if width == 0 or width > len(lines):
        return None
    for index in range(0, len(lines) - width + 1):
        if lines[index : index + width] == sequence:
            matches.append(index)
            if len(matches) > 1:
                return None
    return matches[0] if len(matches) == 1 else None


def _render_unified_diff(originals: dict[str, str], updated: dict[str, str]) -> str:
    parts: list[str] = []
    for path, original_text in originals.items():
        updated_text = updated[path]
        diff_lines = list(
            difflib.unified_diff(
                original_text.splitlines(),
                updated_text.splitlines(),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
            )
        )
        if not diff_lines:
            continue
        parts.append(f"diff --git a/{path} b/{path}")
        parts.extend(diff_lines)
    return "\n".join(parts).rstrip() + "\n"


def _validate_unified_diff(patch: str) -> str | None:
    lines = patch.splitlines()
    if not any(line.startswith("diff --git ") for line in lines):
        return "Patch is missing a diff --git header."
    if not any(line.startswith("--- ") for line in lines):
        return "Patch is missing an old-file --- header."
    if not any(line.startswith("+++ ") for line in lines):
        return "Patch is missing a new-file +++ header."
    if not any(line.startswith("@@") for line in lines):
        return "Patch is missing a unified diff hunk header."
    return None


def _parse_changed_files(patch: str) -> list[str]:
    files: list[str] = []
    for line in patch.splitlines():
        if not line.startswith("+++ "):
            continue
        path = line[4:].strip()
        if path == "/dev/null":
            continue
        if path.startswith("b/"):
            path = path[2:]
        files.append(path)
    return files
