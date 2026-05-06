from __future__ import annotations

import json
import argparse
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


class GitWorkspaceError(RuntimeError):
    pass


@dataclass
class PRArtifact:
    branch_name: str
    commit_sha: str | None
    commit_message: str
    pr_title: str
    pr_body: str
    changed_files: list[str]
    dry_run: bool


def create_pr_ready_branch(
    repo_path: str | Path,
    issue_id: str,
    pr_title: str,
    pr_body: str,
    changed_files: list[str],
    *,
    dry_run: bool = False,
) -> PRArtifact:
    repo = Path(repo_path).resolve()
    _ensure_git_repo(repo)
    safe_changed_files = _validate_changed_files(repo, changed_files)
    if not safe_changed_files:
        raise GitWorkspaceError("Cannot create PR artifact without changed files.")

    changed_status = _changed_status(repo)
    if not changed_status:
        raise GitWorkspaceError("Cannot create PR artifact because the git worktree has no changes.")

    branch_name = _branch_name(issue_id, pr_title)
    commit_message = _commit_message(pr_title, issue_id)
    commit_sha: str | None = None

    if not dry_run:
        _run_git(repo, ["switch", "-c", branch_name])
        _run_git(repo, ["add", "--", *safe_changed_files])
        _run_git(repo, ["commit", "-m", commit_message])
        commit_sha = _run_git(repo, ["rev-parse", "HEAD"]).strip()

    return PRArtifact(
        branch_name=branch_name,
        commit_sha=commit_sha,
        commit_message=commit_message,
        pr_title=pr_title,
        pr_body=pr_body,
        changed_files=safe_changed_files,
        dry_run=dry_run,
    )


def write_pr_artifact(path: str | Path, artifact: PRArtifact) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(asdict(artifact), indent=2, ensure_ascii=False), encoding="utf-8")


def render_pr_artifact_markdown(artifact: PRArtifact) -> str:
    lines = [
        f"# {artifact.pr_title}",
        "",
        f"- Branch: `{artifact.branch_name}`",
        f"- Commit: `{artifact.commit_sha or 'not created'}`",
        f"- Dry run: `{artifact.dry_run}`",
        "",
        "## Changed Files",
        "",
    ]
    lines.extend(f"- `{path}`" for path in artifact.changed_files)
    lines.extend(["", "## PR Body", "", artifact.pr_body.strip()])
    return "\n".join(lines).strip() + "\n"


def _ensure_git_repo(repo: Path) -> None:
    if not repo.exists():
        raise GitWorkspaceError(f"Repository path does not exist: {repo}")
    result = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0 or result.stdout.strip() != "true":
        raise GitWorkspaceError(f"Repository is not a git worktree: {repo}")


def _validate_changed_files(repo: Path, changed_files: list[str]) -> list[str]:
    safe_files: list[str] = []
    for path_text in changed_files:
        path = Path(path_text)
        if path.is_absolute() or ".." in path.parts:
            raise GitWorkspaceError(f"Unsafe changed file path: {path_text}")
        resolved = (repo / path).resolve()
        try:
            resolved.relative_to(repo)
        except ValueError as exc:
            raise GitWorkspaceError(f"Changed file escapes repository: {path_text}") from exc
        safe_files.append(path.as_posix())
    return safe_files


def _changed_status(repo: Path) -> list[str]:
    output = _run_git(repo, ["status", "--porcelain"])
    return [line for line in output.splitlines() if line.strip()]


def _branch_name(issue_id: str, pr_title: str) -> str:
    base = f"issuepilot/{issue_id}-{pr_title}".lower()
    base = re.sub(r"[^a-z0-9/_-]+", "-", base)
    base = re.sub(r"-+", "-", base).strip("-/")
    return base[:80] or "issuepilot/update"


def _commit_message(pr_title: str, issue_id: str) -> str:
    title = pr_title.strip() or f"Resolve {issue_id}"
    return f"{title}\n\nIssuePilot-Id: {issue_id}"


def _run_git(repo: Path, args: list[str]) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise GitWorkspaceError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a local PR-ready branch artifact from a modified git repo.")
    parser.add_argument("--repo-path", required=True)
    parser.add_argument("--issue-id", required=True)
    parser.add_argument("--pr-title", required=True)
    parser.add_argument("--pr-body-file", required=True)
    parser.add_argument("--changed-files", nargs="+", required=True)
    parser.add_argument("--artifact-out", required=True)
    parser.add_argument("--markdown-out", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    pr_body = Path(args.pr_body_file).read_text(encoding="utf-8")
    artifact = create_pr_ready_branch(
        repo_path=args.repo_path,
        issue_id=args.issue_id,
        pr_title=args.pr_title,
        pr_body=pr_body,
        changed_files=args.changed_files,
        dry_run=args.dry_run,
    )
    write_pr_artifact(args.artifact_out, artifact)
    if args.markdown_out:
        markdown_path = Path(args.markdown_out)
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown_path.write_text(render_pr_artifact_markdown(artifact), encoding="utf-8")
    print(json.dumps(asdict(artifact), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
