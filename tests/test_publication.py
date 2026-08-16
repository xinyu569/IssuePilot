from __future__ import annotations

import shutil
import subprocess
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from issuepilot.core.publication import (
    PublicationError,
    build_publication_draft,
    publish_draft,
    sanitize_for_github,
)
from issuepilot.core.state import AgentState
from issuepilot.integrations.github import GitHubIssue, IssueRef


class PublicationDraftTest(unittest.TestCase):
    def test_success_builds_pr_draft_without_writing(self) -> None:
        state = _successful_state(_patch())
        publisher = _RecordingPublisher()

        draft = build_publication_draft(_issue(), state)

        self.assertEqual(draft.kind, "pull_request")
        self.assertEqual(draft.changed_files, ("app.py",))
        self.assertTrue(draft.dry_run)
        self.assertIn("## Changed Files", draft.body)
        self.assertIn("## Trajectory", draft.body)
        self.assertEqual(publisher.write_count, 0)

    def test_failed_gate_builds_comment_draft_without_pr_metadata_or_writes(self) -> None:
        state = _successful_state(_patch())
        state.status = "review_failed"
        state.review_passed = False
        state.review_reason = "Reviewer rejected the change."
        publisher = _RecordingPublisher()

        draft = build_publication_draft(_issue(), state)

        self.assertEqual(draft.kind, "issue_comment")
        self.assertIsNone(draft.title)
        self.assertIsNone(draft.branch_name)
        self.assertIsNone(draft.patch_sha256)
        self.assertIn("No branch or pull request was created", draft.body)
        self.assertEqual(publisher.write_count, 0)

    def test_publication_security_failure_becomes_comment_draft(self) -> None:
        state = _successful_state(
            _patch().replace("app.py", ".github/workflows/agent.yml")
        )

        draft = build_publication_draft(_issue(), state)

        self.assertEqual(draft.kind, "issue_comment")
        self.assertIn("publication safety gate blocked", draft.body)
        self.assertIn("No branch or pull request was created", draft.body)

    def test_untrusted_github_text_is_neutralized_and_truncated(self) -> None:
        issue = replace(
            _issue(),
            title="Closes #123 @org/team <b>unsafe</b>\nsecond line",
        )
        state = _successful_state(_patch())
        state.pr_title = ""
        state.acceptance_criteria = [
            "Expected: Fixes #456 @org/team [click](https://example.test) <details>"
        ]

        draft = build_publication_draft(issue, state)

        self.assertEqual(draft.kind, "pull_request")
        self.assertIn("`Closes #123`", draft.title or "")
        self.assertIn("@\u200borg/team", draft.title or "")
        self.assertNotIn("\n", draft.title or "")
        self.assertIn("`Fixes #456`", draft.body)
        self.assertIn("@\u200borg/team", draft.body)
        self.assertIn("\\[click\\]", draft.body)
        self.assertIn("&lt;details&gt;", draft.body)
        self.assertEqual(sanitize_for_github("abcdefgh", max_length=5), "abcde")
        self.assertEqual(
            sanitize_for_github(draft.body),
            draft.body,
        )

    def test_failure_comment_neutralizes_reviewer_output(self) -> None:
        state = _successful_state(_patch())
        state.status = "review_failed"
        state.review_passed = False
        state.review_reason = "Closes #99 @org/team <img src=x> [click](https://example.test)"

        draft = build_publication_draft(_issue(), state)

        self.assertIn("`Closes #99`", draft.body)
        self.assertIn("@\u200borg/team", draft.body)
        self.assertIn("&lt;img src=x&gt;", draft.body)
        self.assertIn("\\[click\\]", draft.body)


class PublishDraftTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.remote = self.tmp_root / "remote.git"
        self.repo.mkdir(parents=True)
        self._git(self.repo, "init", "-b", "main")
        (self.repo / "app.py").write_text("answer = 41\n", encoding="utf-8")
        self._git(self.repo, "add", "app.py")
        self._git(
            self.repo,
            "-c",
            "user.email=test@example.test",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "baseline",
        )
        self.remote.mkdir(parents=True)
        self._git(self.remote, "init", "--bare")
        self._git(self.repo, "remote", "add", "origin", str(self.remote))

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_publishes_the_exact_validated_patch_from_a_clean_worktree(self) -> None:
        patch = _patch()
        draft = build_publication_draft(_issue(), _successful_state(patch))
        publisher = _RecordingPublisher()

        result = publish_draft(
            draft,
            issue=_issue(),
            publisher=publisher,
            repository=self.repo,
            patch=patch,
            git_token="test-token",
        )

        self.assertEqual(result.kind, "pull_request")
        self.assertEqual(result.branch_name, "issuepilot/issue-12")
        self.assertEqual(publisher.write_count, 1)
        self.assertEqual(publisher.last_title, draft.title)
        self.assertEqual(publisher.last_body, draft.body)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "answer = 42\n")
        remote_file = self._git(
            self.remote,
            "show",
            "refs/heads/issuepilot/issue-12:app.py",
        )
        self.assertEqual(remote_file, "answer = 42")

    def test_changed_patch_is_blocked_before_any_remote_write(self) -> None:
        draft = build_publication_draft(_issue(), _successful_state(_patch()))
        publisher = _RecordingPublisher()

        with self.assertRaisesRegex(PublicationError, "changed"):
            publish_draft(
                draft,
                issue=_issue(),
                publisher=publisher,
                repository=self.repo,
                patch=_patch().replace("42", "43"),
                git_token="test-token",
            )

        self.assertEqual(publisher.write_count, 0)
        self.assertEqual(self._git(self.repo, "branch", "--show-current"), "main")

    def test_invalid_branch_is_blocked_before_git_or_remote_writes(self) -> None:
        draft = replace(
            build_publication_draft(_issue(), _successful_state(_patch())),
            branch_name="--orphan=attacker",
        )
        publisher = _RecordingPublisher()

        with self.assertRaisesRegex(PublicationError, "branch"):
            publish_draft(
                draft,
                issue=_issue(),
                publisher=publisher,
                repository=self.repo,
                patch=_patch(),
                git_token="test-token",
            )

        self.assertEqual(publisher.write_count, 0)
        self.assertEqual(self._git(self.repo, "branch", "--show-current"), "main")

    def _git(self, cwd: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()


class _RecordingPublisher:
    def __init__(self) -> None:
        self.write_count = 0
        self.last_title: str | None = None
        self.last_body: str | None = None

    def create_pull_request(
        self,
        issue: GitHubIssue,
        *,
        head: str,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        self.write_count += 1
        self.last_title = title
        self.last_body = body
        return {"html_url": f"https://github.com/{issue.ref.full_name}/pull/1"}

    def create_issue_comment(self, issue: GitHubIssue, *, body: str) -> dict[str, Any]:
        self.write_count += 1
        self.last_body = body
        return {"html_url": f"{issue.html_url}#issuecomment-1"}


def _issue() -> GitHubIssue:
    return GitHubIssue(
        ref=IssueRef("openai", "issuepilot", 12),
        title="Fix answer",
        body="Return 42.",
        labels=("issuepilot",),
        html_url="https://github.com/openai/issuepilot/issues/12",
        default_branch="main",
        clone_url="https://github.com/openai/issuepilot.git",
    )


def _successful_state(patch: str) -> AgentState:
    return AgentState(
        issue_id="12",
        issue_title="Fix answer",
        issue_body="Return 42.",
        repo_path="/tmp/repo",
        patch=patch,
        patch_apply_ok=True,
        test_passed=True,
        review_passed=True,
        status="success",
        pr_title="Fix answer",
        acceptance_criteria=["The answer is 42."],
    )


def _patch() -> str:
    return (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-answer = 41\n"
        "+answer = 42\n"
    )


if __name__ == "__main__":
    unittest.main()
