from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from issuepilot.core.patch_security import (
    PatchSecurityError,
    patch_sha256,
    validate_patch_for_publication,
)
from issuepilot.core.state import AgentState
from issuepilot.integrations.github import GitHubIssue

PublicationKind = Literal["pull_request", "issue_comment"]

_BRANCH_NAME = re.compile(r"^issuepilot/issue-[1-9]\d*$")
_CLOSING_KEYWORD = re.compile(
    r"(?<!`)\b(?:clos(?:e[sd]?|ing)|fix(?:e[sd]|ing)?|resolv(?:e[sd]?|ing))\s+#\d+(?!`)",
    re.IGNORECASE,
)
_MENTION = re.compile(r"@(?=[A-Za-z0-9])")


class PublicationError(RuntimeError):
    pass


class Publisher(Protocol):
    def create_pull_request(
        self,
        issue: GitHubIssue,
        *,
        head: str,
        title: str,
        body: str,
    ) -> dict[str, Any]: ...

    def create_issue_comment(self, issue: GitHubIssue, *, body: str) -> dict[str, Any]: ...


@dataclass(frozen=True)
class PublicationDraft:
    kind: PublicationKind
    issue_url: str
    title: str | None
    body: str
    branch_name: str | None
    patch_sha256: str | None
    changed_files: tuple[str, ...]
    dry_run: bool = True


@dataclass(frozen=True)
class PublicationResult:
    kind: PublicationKind
    branch_name: str | None
    commit_sha: str | None
    remote_url: str | None


def build_publication_draft(issue: GitHubIssue, state: AgentState) -> PublicationDraft:
    if state.status == "success" and state.patch_apply_ok and state.test_passed and state.review_passed:
        try:
            changed_files = tuple(validate_patch_for_publication(state.patch))
        except PatchSecurityError as exc:
            return PublicationDraft(
                kind="issue_comment",
                issue_url=issue.html_url,
                title=None,
                body=_publication_blocked_comment(state, str(exc)),
                branch_name=None,
                patch_sha256=None,
                changed_files=(),
            )
        branch_name = validate_publication_branch(f"issuepilot/issue-{issue.ref.number}")
        return PublicationDraft(
            kind="pull_request",
            issue_url=issue.html_url,
            title=sanitize_for_github(
                state.pr_title or f"IssuePilot fix for #{issue.ref.number}: {issue.title}",
                max_length=240,
                single_line=True,
            ),
            body=_pull_request_body(issue, state, changed_files),
            branch_name=branch_name,
            patch_sha256=patch_sha256(state.patch),
            changed_files=changed_files,
        )
    return PublicationDraft(
        kind="issue_comment",
        issue_url=issue.html_url,
        title=None,
        body=_failure_comment(state),
        branch_name=None,
        patch_sha256=None,
        changed_files=(),
    )


def write_publication_draft(path: str | Path, draft: PublicationDraft) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(asdict(draft), indent=2, ensure_ascii=False), encoding="utf-8")


def publish_draft(
    draft: PublicationDraft,
    *,
    issue: GitHubIssue,
    publisher: Publisher,
    repository: str | Path,
    patch: str,
    git_token: str,
) -> PublicationResult:
    """Perform remote writes after every dry-run gate has passed."""

    if draft.kind == "issue_comment":
        response = publisher.create_issue_comment(
            issue,
            body=sanitize_for_github(draft.body, max_length=60_000),
        )
        return PublicationResult(
            kind=draft.kind,
            branch_name=None,
            commit_sha=None,
            remote_url=_optional_url(response),
        )

    if not draft.branch_name or not draft.title:
        raise PublicationError("Pull request draft is missing branch or title metadata.")
    branch_name = validate_publication_branch(draft.branch_name)
    title = sanitize_for_github(draft.title, max_length=240, single_line=True)
    body = sanitize_for_github(draft.body, max_length=60_000)
    if not git_token:
        raise PublicationError("GITHUB_TOKEN is required for publishing.")
    changed_files = validate_patch_for_publication(patch)
    if patch_sha256(patch) != draft.patch_sha256:
        raise PublicationError("Patch content changed after the publication draft was created.")

    repo = Path(repository).resolve()
    _require_clean_repository(repo)
    _run_git(repo, ["switch", f"--create={branch_name}", "--"])
    _run_git(repo, ["apply", "--check", "-"], input_text=_normalized_patch(patch))
    _run_git(repo, ["apply", "-"], input_text=_normalized_patch(patch))
    _run_git(repo, ["add", "--", *changed_files])
    _run_git(
        repo,
        [
            "-c",
            "user.name=IssuePilot",
            "-c",
            "user.email=issuepilot@users.noreply.github.com",
            "commit",
            "-m",
            title,
        ],
    )
    commit_sha = _run_git(repo, ["rev-parse", "HEAD"]).strip()
    _push_branch(repo, branch_name, git_token)
    response = publisher.create_pull_request(
        issue,
        head=branch_name,
        title=title,
        body=body,
    )
    return PublicationResult(
        kind=draft.kind,
        branch_name=branch_name,
        commit_sha=commit_sha,
        remote_url=_optional_url(response),
    )


def _require_clean_repository(repo: Path) -> None:
    if not repo.exists():
        raise PublicationError(f"Publication repository does not exist: {repo}")
    status = _run_git(repo, ["status", "--porcelain"])
    if status.strip():
        raise PublicationError("Publication requires a clean repository worktree.")


def _push_branch(repo: Path, branch_name: str, token: str) -> None:
    with tempfile.TemporaryDirectory(prefix="issuepilot-askpass-") as temp_dir:
        askpass = Path(temp_dir) / "askpass.sh"
        askpass.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            "  *Username*) printf '%s\\n' 'x-access-token' ;;\n"
            "  *) printf '%s\\n' \"$ISSUEPILOT_GIT_TOKEN\" ;;\n"
            "esac\n",
            encoding="utf-8",
        )
        askpass.chmod(0o700)
        environment = os.environ.copy()
        environment.update(
            {
                "GIT_ASKPASS": str(askpass),
                "GIT_TERMINAL_PROMPT": "0",
                "ISSUEPILOT_GIT_TOKEN": token,
            }
        )
        _run_git(
            repo,
            ["push", "origin", f"HEAD:refs/heads/{branch_name}"],
            environment=environment,
        )


def _run_git(
    repo: Path,
    args: list[str],
    *,
    input_text: str | None = None,
    environment: dict[str, str] | None = None,
) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise PublicationError(f"git {args[0]} failed: {detail}")
    return result.stdout


def _normalized_patch(patch: str) -> str:
    return patch if patch.endswith("\n") else f"{patch}\n"


def _pull_request_body(
    issue: GitHubIssue,
    state: AgentState,
    changed_files: tuple[str, ...],
) -> str:
    lines = [
        "## Summary",
        "",
        f"Automated fix for #{issue.ref.number}.",
        "",
        "## Acceptance Criteria",
        "",
    ]
    lines.extend(
        f"- [x] {_escape_untrusted_markdown(criterion)}"
        for criterion in state.acceptance_criteria
    )
    lines.extend(
        [
            "",
            "## Changed Files",
            "",
        ]
    )
    lines.extend(f"- `{_escape_code_span(path)}`" for path in changed_files)
    lines.extend(
        [
            "",
            "## Verification",
            "",
            f"- Patch independently applied: `{state.patch_apply_ok}`",
            f"- Configured tests passed: `{state.test_passed}`",
            f"- Reviewer gate passed: `{state.review_passed}`",
            f"- Model cost: `${state.model_cost:.6f}`",
            "",
            "## Trajectory",
            "",
            f"- Recorded events: `{len(state.trajectory)}`",
            f"- Model calls: `{state.model_calls}`",
            "",
            "Generated by IssuePilot. Review before merging.",
        ]
    )
    return sanitize_for_github("\n".join(lines) + "\n", max_length=60_000)


def _failure_comment(state: AgentState) -> str:
    reason = state.review_reason or state.patch_error_detail or state.failure_type or "Unknown failure."
    body = (
        "IssuePilot could not produce a publishable fix.\n\n"
        f"- Status: `{state.status}`\n"
        f"- Failure type: `{state.failure_type or 'unknown'}`\n"
        f"- Reason: {_escape_untrusted_markdown(reason)}\n"
        f"- Model cost: `${state.model_cost:.6f}`\n\n"
        "No branch or pull request was created.\n"
    )
    return sanitize_for_github(body, max_length=60_000)


def _publication_blocked_comment(state: AgentState, reason: str) -> str:
    body = (
        "IssuePilot produced a candidate fix, but the publication safety gate blocked it.\n\n"
        f"- Reason: {_escape_untrusted_markdown(reason)}\n"
        f"- Model cost: `${state.model_cost:.6f}`\n\n"
        "No branch or pull request was created.\n"
    )
    return sanitize_for_github(body, max_length=60_000)


def sanitize_for_github(
    text: str,
    *,
    max_length: int = 60_000,
    single_line: bool = False,
) -> str:
    """Neutralize GitHub side effects in externally visible generated text."""

    if max_length <= 0:
        raise ValueError("max_length must be greater than zero.")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = "".join(
        character
        for character in normalized
        if character in {"\n", "\t"} or ord(character) >= 32
    )
    if single_line:
        normalized = " ".join(normalized.split())
    normalized = html.escape(html.unescape(normalized), quote=False)
    normalized = _CLOSING_KEYWORD.sub(lambda match: f"`{match.group(0)}`", normalized)
    normalized = _MENTION.sub("@\u200b", normalized)
    if len(normalized) <= max_length:
        return normalized
    suffix = "… [truncated]"
    if max_length <= len(suffix):
        return normalized[:max_length]
    return normalized[: max_length - len(suffix)].rstrip() + suffix


def validate_publication_branch(branch_name: str) -> str:
    if not _BRANCH_NAME.fullmatch(branch_name):
        raise PublicationError("Publication branch must match issuepilot/issue-{number}.")
    return branch_name


def _escape_untrusted_markdown(text: str) -> str:
    single_line = " ".join(text.replace("\r", "\n").splitlines())
    return re.sub(r"([\\`*_\[\]!])", r"\\\1", single_line)


def _escape_code_span(text: str) -> str:
    return " ".join(text.replace("`", "\\`").replace("\r", "\n").splitlines())


def _optional_url(response: dict[str, Any]) -> str | None:
    value = response.get("html_url")
    return str(value) if value else None
