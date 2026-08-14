from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass
class CoderResult:
    patch: str
    pr_title: str
    pr_body: str
    raw_output: str
    parse_success: bool
    parse_error: str | None = None
    parse_warning: str | None = None
    contract_exact: bool = False


def parse_coder_output(raw_output: str) -> CoderResult:
    payload = _extract_json_payload(raw_output)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        return CoderResult(
            patch="",
            pr_title="",
            pr_body="",
            raw_output=raw_output,
            parse_success=False,
            parse_error=f"JSONDecodeError: {exc}",
        )

    if not isinstance(data, dict):
        return _schema_error(raw_output, "Coder output must be a JSON object.")

    for key in ("patch", "pr_title", "pr_body"):
        if key not in data or not isinstance(data[key], str):
            fallback = _changes_diff_fallback(raw_output, data)
            if fallback:
                return fallback
            return _schema_error(raw_output, f"Coder output field '{key}' must be a string.")

    return CoderResult(
        patch=data["patch"],
        pr_title=data["pr_title"],
        pr_body=data["pr_body"],
        raw_output=raw_output,
        parse_success=True,
        parse_error=None,
        contract_exact=True,
    )


def _changes_diff_fallback(raw_output: str, data: dict[str, Any]) -> CoderResult | None:
    changes = data.get("changes")
    if not isinstance(changes, list):
        return None

    patch_parts: list[str] = []
    changed_files: list[str] = []
    for change in changes:
        if not isinstance(change, dict):
            return None
        diff = change.get("diff")
        if not isinstance(diff, str) or not diff.strip():
            return None
        file_path = change.get("file")
        if file_path is not None and not isinstance(file_path, str):
            return None
        normalized_diff = _normalize_diff(diff, file_path)
        if not normalized_diff:
            return None
        patch_parts.append(normalized_diff)
        inferred_path = file_path or _infer_path_from_unified_diff(normalized_diff)
        if inferred_path:
            changed_files.append(inferred_path.replace("\\", "/").lstrip("/"))

    if not patch_parts:
        return None

    unique_changed_files = _dedupe_preserving_order(changed_files)
    pr_title = data["pr_title"] if isinstance(data.get("pr_title"), str) else _fallback_pr_title(unique_changed_files)
    pr_body = data["pr_body"] if isinstance(data.get("pr_body"), str) else _fallback_pr_body(unique_changed_files)

    return CoderResult(
        patch="\n".join(patch_parts).rstrip() + "\n",
        pr_title=pr_title,
        pr_body=pr_body,
        raw_output=raw_output,
        parse_success=True,
        parse_error=None,
        parse_warning="Recovered patch from non-contract changes[].diff output.",
        contract_exact=False,
    )


def _normalize_diff(diff: str, file_path: str | None) -> str | None:
    stripped = diff.strip()
    if "diff --git " in stripped:
        return stripped

    inferred_path = file_path or _infer_path_from_unified_diff(stripped)
    if not inferred_path:
        return None
    safe_path = inferred_path.replace("\\", "/").lstrip("/")
    if not safe_path or safe_path.startswith(".."):
        return None
    return f"diff --git a/{safe_path} b/{safe_path}\n{stripped}"


def _infer_path_from_unified_diff(diff: str) -> str | None:
    old_match = re.search(r"^---\s+(?:a/)?([^\s]+)", diff, flags=re.MULTILINE)
    new_match = re.search(r"^\+\+\+\s+(?:b/)?([^\s]+)", diff, flags=re.MULTILINE)
    for match in (new_match, old_match):
        if not match:
            continue
        path = match.group(1)
        if path != "/dev/null":
            return path
    return None


def _dedupe_preserving_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def _fallback_pr_title(changed_files: list[str]) -> str:
    if len(changed_files) == 1:
        return f"Update {changed_files[0]}"
    if len(changed_files) > 1:
        return f"Update {len(changed_files)} files"
    return "Apply generated code changes"


def _fallback_pr_body(changed_files: list[str]) -> str:
    summary = "- Apply generated code changes."
    if len(changed_files) == 1:
        summary = f"- Update `{changed_files[0]}`."
    elif len(changed_files) > 1:
        file_list = ", ".join(f"`{path}`" for path in changed_files[:3])
        if len(changed_files) > 3:
            file_list += f", and {len(changed_files) - 3} more"
        summary = f"- Update {file_list}."
    return f"## Summary\n{summary}\n\n## Tests\n- Run the configured IssuePilot test command.\n"


def _schema_error(raw_output: str, message: str) -> CoderResult:
    return CoderResult(
        patch="",
        pr_title="",
        pr_body="",
        raw_output=raw_output,
        parse_success=False,
        parse_error=message,
    )


def _extract_json_payload(raw_output: str) -> str:
    stripped = raw_output.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped
