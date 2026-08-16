from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

import requests

_ISSUE_PATH = re.compile(
    r"^/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9_.-]{1,100})/issues/([1-9]\d*)/?$"
)


class GitHubIntegrationError(RuntimeError):
    pass


class HTTPResponse(Protocol):
    def raise_for_status(self) -> None: ...

    def json(self) -> Any: ...


class HTTPTransport(Protocol):
    def request(self, method: str, url: str, **kwargs: Any) -> HTTPResponse: ...


@dataclass(frozen=True)
class IssueRef:
    owner: str
    repo: str
    number: int

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


@dataclass(frozen=True)
class GitHubIssue:
    ref: IssueRef
    title: str
    body: str
    labels: tuple[str, ...]
    html_url: str
    default_branch: str
    clone_url: str


@dataclass(frozen=True)
class PreparedRepository:
    path: Path
    base_sha: str
    ref: str


class AllowedRepositories:
    def __init__(self, repositories: list[str] | tuple[str, ...]) -> None:
        normalized = {item.strip().lower() for item in repositories if item.strip()}
        if not normalized:
            raise GitHubIntegrationError("ISSUEPILOT_ALLOWED_REPOS must list at least one owner/repo.")
        if "*" in normalized:
            raise GitHubIntegrationError("Wildcard repository allowlists are not permitted.")
        self._repositories = normalized

    @classmethod
    def from_env(cls) -> AllowedRepositories:
        return cls(os.environ.get("ISSUEPILOT_ALLOWED_REPOS", "").split(","))

    def require(self, full_name: str) -> None:
        if full_name.lower() not in self._repositories:
            raise GitHubIntegrationError(f"Repository is not allowlisted: {full_name}")


class GitHubReader:
    """Unauthenticated, read-only GitHub API client for public repositories."""

    def __init__(self, transport: HTTPTransport | None = None, *, api_url: str = "https://api.github.com") -> None:
        self._transport = transport or requests.Session()
        self._api_url = api_url.rstrip("/")

    def fetch_issue(self, issue_url: str, *, allowlist: AllowedRepositories) -> GitHubIssue:
        ref = parse_issue_url(issue_url)
        allowlist.require(ref.full_name)
        issue = self._get_json(f"/repos/{ref.owner}/{ref.repo}/issues/{ref.number}")
        if "pull_request" in issue:
            raise GitHubIntegrationError("The supplied URL points to a pull request, not an issue.")
        repository = self._get_json(f"/repos/{ref.owner}/{ref.repo}")
        labels = tuple(
            str(item.get("name", ""))
            for item in issue.get("labels", [])
            if isinstance(item, dict) and item.get("name")
        )
        return GitHubIssue(
            ref=ref,
            title=str(issue.get("title", ""))[:500],
            body=str(issue.get("body") or "")[:30_000],
            labels=labels,
            html_url=str(issue.get("html_url") or issue_url),
            default_branch=str(repository.get("default_branch") or "main"),
            # Do not trust a mutable API field to choose the clone host. The
            # issue URL parser has already constrained owner/repo to GitHub.
            clone_url=f"https://github.com/{ref.full_name}.git",
        )

    def _get_json(self, path: str) -> dict[str, Any]:
        response = self._transport.request(
            "GET",
            f"{self._api_url}{path}",
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            timeout=30,
        )
        try:
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise GitHubIntegrationError(f"GitHub GET {path} failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise GitHubIntegrationError(f"GitHub GET {path} returned a non-object response.")
        return payload


class GitHubPublisher:
    """Write-only gateway instantiated only after the agent and safety gates finish."""

    def __init__(
        self,
        token: str,
        transport: HTTPTransport | None = None,
        *,
        api_url: str = "https://api.github.com",
    ) -> None:
        if not token:
            raise GitHubIntegrationError("GITHUB_TOKEN is required for publishing.")
        self._token = token
        self._transport = transport or requests.Session()
        self._api_url = api_url.rstrip("/")

    def create_pull_request(
        self,
        issue: GitHubIssue,
        *,
        head: str,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        return self._write_json(
            "POST",
            f"/repos/{issue.ref.owner}/{issue.ref.repo}/pulls",
            {"title": title, "body": body, "head": head, "base": issue.default_branch},
        )

    def create_issue_comment(self, issue: GitHubIssue, *, body: str) -> dict[str, Any]:
        return self._write_json(
            "POST",
            f"/repos/{issue.ref.owner}/{issue.ref.repo}/issues/{issue.ref.number}/comments",
            {"body": body},
        )

    def _write_json(self, method: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._transport.request(
            method,
            f"{self._api_url}{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self._token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json=payload,
            timeout=30,
        )
        try:
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise GitHubIntegrationError(f"GitHub {method} {path} failed: {exc}") from exc
        if not isinstance(data, dict):
            raise GitHubIntegrationError(f"GitHub {method} {path} returned a non-object response.")
        return data


def parse_issue_url(issue_url: str) -> IssueRef:
    parsed = urlparse(issue_url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com" or parsed.query or parsed.fragment:
        raise GitHubIntegrationError("Issue URL must be an https://github.com/{owner}/{repo}/issues/{number} URL.")
    match = _ISSUE_PATH.fullmatch(parsed.path)
    if match is None:
        raise GitHubIntegrationError("Issue URL must be an https://github.com/{owner}/{repo}/issues/{number} URL.")
    owner, repo, number = match.groups()
    return IssueRef(owner=owner, repo=repo, number=int(number))


def prepare_repository(
    issue: GitHubIssue,
    *,
    ref: str | None = None,
    destination_root: str | Path | None = None,
) -> PreparedRepository:
    root = (
        Path(destination_root)
        if destination_root is not None
        else Path(tempfile.mkdtemp(prefix="issuepilot-repository-"))
    )
    root.mkdir(parents=True, exist_ok=True)
    destination = root / "repo"
    if destination.exists():
        raise GitHubIntegrationError(f"Repository destination already exists: {destination}")
    resolved_ref = ref or issue.default_branch
    _run_git(
        [
            "clone",
            "--depth",
            "1",
            "--branch",
            resolved_ref,
            "--",
            issue.clone_url,
            str(destination),
        ]
    )
    base_sha = _run_git(["-C", str(destination), "rev-parse", "HEAD"]).strip()
    return PreparedRepository(path=destination.resolve(), base_sha=base_sha, ref=resolved_ref)


def _run_git(args: list[str]) -> str:
    result = subprocess.run(["git", *args], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise GitHubIntegrationError(f"git {' '.join(args[:3])} failed: {detail}")
    return result.stdout
