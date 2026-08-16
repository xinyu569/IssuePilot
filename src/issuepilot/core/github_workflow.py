from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, cast

from issuepilot.core.mini_runner import run_mini
from issuepilot.core.publication import (
    PublicationDraft,
    PublicationError,
    PublicationKind,
    PublicationResult,
    Publisher,
    build_publication_draft,
    publish_draft,
    validate_publication_branch,
    write_publication_draft,
)
from issuepilot.core.state import AgentState
from issuepilot.engines.mini_engine import MiniEngine
from issuepilot.integrations.github import (
    AllowedRepositories,
    GitHubIssue,
    GitHubReader,
    IssueRef,
    PreparedRepository,
    parse_issue_url,
    prepare_repository,
)

EnvironmentKind = Literal["local", "docker"]


class RepositoryPreparer(Protocol):
    def __call__(
        self,
        issue: GitHubIssue,
        *,
        ref: str | None = None,
        destination_root: str | Path | None = None,
    ) -> PreparedRepository: ...


class EngineBuilder(Protocol):
    def __call__(self, prepared: PreparedRepository) -> MiniEngine: ...


class StateRunner(Protocol):
    def __call__(
        self,
        state: AgentState,
        engine: MiniEngine,
        *,
        max_cost: float | None = None,
    ) -> AgentState: ...


@dataclass(frozen=True)
class GitHubAnalysisArtifact:
    schema_version: int
    issue: GitHubIssue
    base_sha: str
    base_ref: str
    patch: str
    draft: PublicationDraft

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "issue": {
                "ref": asdict(self.issue.ref),
                "title": self.issue.title,
                "body": self.issue.body,
                "labels": list(self.issue.labels),
                "html_url": self.issue.html_url,
                "default_branch": self.issue.default_branch,
                "clone_url": self.issue.clone_url,
            },
            "base_sha": self.base_sha,
            "base_ref": self.base_ref,
            "patch": self.patch,
            "draft": asdict(self.draft),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> GitHubAnalysisArtifact:
        if data.get("schema_version") != 1:
            raise ValueError("Unsupported GitHub analysis artifact schema version.")
        issue_data = _mapping(data, "issue")
        ref_data = _mapping(issue_data, "ref")
        draft_data = _mapping(data, "draft")
        ref = IssueRef(
            owner=str(ref_data["owner"]),
            repo=str(ref_data["repo"]),
            number=int(ref_data["number"]),
        )
        html_url = str(issue_data["html_url"])
        if parse_issue_url(html_url) != ref:
            raise ValueError("GitHub analysis artifact issue URL does not match its repository metadata.")
        issue = GitHubIssue(
            ref=ref,
            title=str(issue_data["title"]),
            body=str(issue_data["body"]),
            labels=tuple(str(item) for item in issue_data.get("labels", [])),
            html_url=html_url,
            default_branch=str(issue_data["default_branch"]),
            clone_url=f"https://github.com/{ref.full_name}.git",
        )
        kind_value = str(draft_data["kind"])
        if kind_value not in {"pull_request", "issue_comment"}:
            raise ValueError("GitHub analysis artifact contains an invalid publication kind.")
        kind = cast(PublicationKind, kind_value)
        draft = PublicationDraft(
            kind=kind,
            issue_url=str(draft_data["issue_url"]),
            title=str(draft_data["title"]) if draft_data.get("title") is not None else None,
            body=str(draft_data["body"]),
            branch_name=(
                str(draft_data["branch_name"]) if draft_data.get("branch_name") is not None else None
            ),
            patch_sha256=(
                str(draft_data["patch_sha256"])
                if draft_data.get("patch_sha256") is not None
                else None
            ),
            changed_files=tuple(str(item) for item in draft_data.get("changed_files", [])),
            dry_run=bool(draft_data.get("dry_run", True)),
        )
        if kind == "pull_request":
            if draft.branch_name is None:
                raise ValueError("Pull request artifact is missing its branch name.")
            try:
                validate_publication_branch(draft.branch_name)
            except PublicationError as exc:
                raise ValueError("GitHub analysis artifact contains an invalid branch name.") from exc
        elif any(value is not None for value in (draft.title, draft.branch_name, draft.patch_sha256)):
            raise ValueError("Issue comment artifact cannot contain pull request metadata.")
        base_sha = str(data["base_sha"])
        if not re.fullmatch(r"[0-9a-fA-F]{40,64}", base_sha):
            raise ValueError("GitHub analysis artifact contains an invalid base SHA.")
        return cls(
            schema_version=1,
            issue=issue,
            base_sha=base_sha,
            base_ref=str(data["base_ref"]),
            patch=str(data.get("patch", "")),
            draft=draft,
        )


@dataclass(frozen=True)
class GitHubAnalysisOutcome:
    state: AgentState
    artifact: GitHubAnalysisArtifact
    artifact_path: Path


def run_github_analysis(
    issue_url: str,
    *,
    reader: GitHubReader,
    allowlist: AllowedRepositories,
    engine_builder: EngineBuilder,
    output_dir: str | Path,
    test_command: str | None,
    environment: EnvironmentKind = "docker",
    max_cost: float = 3.0,
    max_retries: int = 3,
    reviewer_mode: Literal["rule", "llm"] = "llm",
    ref: str | None = None,
    repository_preparer: RepositoryPreparer = prepare_repository,
    state_runner: StateRunner = run_mini,
) -> GitHubAnalysisOutcome:
    """Analyze one allowlisted public issue without invoking a write gateway."""

    issue = reader.fetch_issue(issue_url, allowlist=allowlist)
    prepared = repository_preparer(issue, ref=ref)
    engine = engine_builder(prepared)
    destination = Path(output_dir).resolve()
    state = AgentState(
        issue_id=f"{issue.ref.owner}-{issue.ref.repo}-{issue.ref.number}",
        issue_title=issue.title,
        issue_body=issue.body,
        repo_path=str(prepared.path),
        workdir="/workspace" if environment == "docker" else None,
        base_commit=prepared.base_sha,
        test_command=test_command,
        reviewer_mode=reviewer_mode,
        max_retries=max_retries,
        report_dir=str(destination),
    )
    state = state_runner(state, engine, max_cost=max_cost)
    draft = build_publication_draft(issue, state)
    artifact = GitHubAnalysisArtifact(
        schema_version=1,
        issue=issue,
        base_sha=prepared.base_sha,
        base_ref=prepared.ref,
        patch=state.patch,
        draft=draft,
    )
    destination.mkdir(parents=True, exist_ok=True)
    artifact_path = destination / "github_analysis.json"
    artifact_path.write_text(
        json.dumps(artifact.to_dict(), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    write_publication_draft(destination / "publication_draft.json", draft)
    return GitHubAnalysisOutcome(state=state, artifact=artifact, artifact_path=artifact_path)


def load_analysis_artifact(path: str | Path) -> GitHubAnalysisArtifact:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("GitHub analysis artifact must be a JSON object.")
    return GitHubAnalysisArtifact.from_dict(data)


def publish_analysis(
    artifact: GitHubAnalysisArtifact,
    *,
    publisher: Publisher,
    git_token: str,
    destination_root: str | Path | None = None,
    repository_preparer: RepositoryPreparer = prepare_repository,
) -> PublicationResult:
    """Publish a completed artifact in a fresh worktree outside the agent."""

    if artifact.draft.kind == "issue_comment":
        return publish_draft(
            artifact.draft,
            issue=artifact.issue,
            publisher=publisher,
            repository=".",
            patch=artifact.patch,
            git_token=git_token,
        )

    prepared = repository_preparer(
        artifact.issue,
        ref=artifact.base_ref,
        destination_root=destination_root,
    )
    if prepared.base_sha != artifact.base_sha:
        raise ValueError("Repository base changed after analysis; refusing to publish a stale patch.")
    return publish_draft(
        artifact.draft,
        issue=artifact.issue,
        publisher=publisher,
        repository=prepared.path,
        patch=artifact.patch,
        git_token=git_token,
    )


def _mapping(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"GitHub analysis artifact field '{key}' must be an object.")
    return value
