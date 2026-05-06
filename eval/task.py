from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class BenchmarkTask:
    id: str
    repo: str
    issue_title: str
    issue_body: str
    test_command: str | None = None
    patch_file: str | None = None
    base_commit: str | None = None
    source_issue_url: str | None = None
    source_pr_url: str | None = None
    source_repo_url: str | None = None
    source_kind: str = "synthetic"
    expected_outcome: str = "pass"
    expected_review_passed: bool | None = None
    expected_failure_type: str | None = None
    ground_truth_files: list[str] = field(default_factory=list)
    difficulty: str = "unknown"
    task_type: str = "unknown"
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "BenchmarkTask":
        return cls(
            id=str(data["id"]),
            repo=str(data["repo"]),
            issue_title=str(data["issue_title"]),
            issue_body=str(data.get("issue_body", "")),
            test_command=_optional_str(data.get("test_command")),
            patch_file=_optional_str(data.get("patch_file")),
            base_commit=_optional_str(data.get("base_commit")),
            source_issue_url=_optional_str(data.get("source_issue_url")),
            source_pr_url=_optional_str(data.get("source_pr_url")),
            source_repo_url=_optional_str(data.get("source_repo_url")),
            source_kind=str(data.get("source_kind", "synthetic")),
            expected_outcome=str(data.get("expected_outcome", "pass")),
            expected_review_passed=_optional_bool(data.get("expected_review_passed")),
            expected_failure_type=_optional_str(data.get("expected_failure_type")),
            ground_truth_files=[str(item) for item in data.get("ground_truth_files", [])],
            difficulty=str(data.get("difficulty", "unknown")),
            task_type=str(data.get("task_type", "unknown")),
            tags=[str(item) for item in data.get("tags", [])],
        )


def load_task(path: str | Path) -> BenchmarkTask:
    task_path = Path(path)
    return BenchmarkTask.from_mapping(_parse_simple_yaml(task_path.read_text(encoding="utf-8")))


def load_tasks(path: str | Path) -> list[BenchmarkTask]:
    root = Path(path)
    if root.is_file():
        return [load_task(root)]
    return [load_task(item) for item in sorted(root.glob("*.yaml"))]


def _optional_str(value: Any) -> str | None:
    if value is None or value == "null":
        return None
    return str(value)


def _optional_bool(value: Any) -> bool | None:
    if value is None or value == "null":
        return None
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"Expected boolean scalar, got: {value!r}")


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw_line = lines[index]
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            index += 1
            continue
        if raw_line.startswith(" "):
            raise ValueError(f"Unexpected indentation: {raw_line}")

        key, sep, raw_value = raw_line.partition(":")
        if not sep:
            raise ValueError(f"Invalid YAML line: {raw_line}")
        key = key.strip()
        raw_value = raw_value.strip()

        if raw_value == "|":
            block, index = _read_block(lines, index + 1)
            data[key] = block
            continue
        if raw_value == "":
            items, index = _read_list(lines, index + 1)
            data[key] = items
            continue

        data[key] = _parse_scalar(raw_value)
        index += 1
    return data


def _read_block(lines: list[str], index: int) -> tuple[str, int]:
    block_lines: list[str] = []
    while index < len(lines):
        line = lines[index]
        if line and not line.startswith(" "):
            break
        block_lines.append(line[2:] if line.startswith("  ") else line.lstrip())
        index += 1
    return "\n".join(block_lines).rstrip() + "\n", index


def _read_list(lines: list[str], index: int) -> tuple[list[str], int]:
    items: list[str] = []
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue
        if not line.startswith(" "):
            break
        if not stripped.startswith("- "):
            raise ValueError(f"Only simple YAML lists are supported: {line}")
        items.append(str(_parse_scalar(stripped[2:].strip())))
        index += 1
    return items, index


def _parse_scalar(value: str) -> Any:
    if value == "null":
        return None
    if value == "true":
        return True
    if value == "false":
        return False
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value
