from __future__ import annotations

import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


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

    def resolved_test_command(self) -> str | None:
        if self.test_command is None:
            return None
        if os.name == "nt":
            python_executable = subprocess.list2cmdline([sys.executable])
        else:
            python_executable = shlex.quote(sys.executable)
        return self.test_command.replace("__PYTHON__", python_executable)

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> BenchmarkTask:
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
    data = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Benchmark task must be a YAML mapping: {task_path}")
    return BenchmarkTask.from_mapping(data)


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
