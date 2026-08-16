from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class EngineInput:
    issue_title: str
    issue_body: str
    acceptance_criteria: list[str]
    context_chunks: list[dict[str, Any]]
    repo_path: str  # Host path used by outer-loop repository access.
    test_command: str | None
    workdir: str | None = None  # Working directory inside the selected environment.
    feedback: str | None = None


@dataclass
class EngineResult:
    patch: str
    exit_status: str
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    cost: float = 0.0
    n_calls: int = 0
    test_evidence: dict[str, Any] | None = None


class Engine(Protocol):
    def run(self, task: EngineInput) -> EngineResult: ...
