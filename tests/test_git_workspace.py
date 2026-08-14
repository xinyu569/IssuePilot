from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import unittest
from pathlib import Path

from issuepilot.core.git_workspace import (
    GitWorkspaceError,
    create_pr_ready_branch,
    main,
    render_pr_artifact_markdown,
    write_pr_artifact,
)


class GitWorkspaceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root, onerror=_remove_readonly)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        self._git(["init", "-b", "main"])
        self._git(["config", "user.email", "issuepilot@example.test"])
        self._git(["config", "user.name", "IssuePilot Test"])
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
        self._git(["add", "app.py"])
        self._git(["commit", "-m", "Initial commit"])
        (self.repo / "app.py").write_text("def answer():\n    return 42\n", encoding="utf-8")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root, onerror=_remove_readonly)

    def test_create_pr_ready_branch_commits_changes(self) -> None:
        artifact = create_pr_ready_branch(
            self.repo,
            issue_id="answer-001",
            pr_title="Fix answer",
            pr_body="## Summary\n- Return 42.",
            changed_files=["app.py"],
        )

        branch = self._git(["branch", "--show-current"]).strip()
        status = self._git(["status", "--porcelain"]).strip()

        self.assertEqual(branch, artifact.branch_name)
        self.assertTrue(artifact.branch_name.startswith("issuepilot/answer-001-fix-answer"))
        self.assertIsNotNone(artifact.commit_sha)
        self.assertEqual(status, "")
        self.assertIn("IssuePilot-Id: answer-001", self._git(["log", "-1", "--pretty=%B"]))

    def test_dry_run_returns_artifact_without_commit(self) -> None:
        artifact = create_pr_ready_branch(
            self.repo,
            issue_id="answer-001",
            pr_title="Fix answer",
            pr_body="## Summary\n- Return 42.",
            changed_files=["app.py"],
            dry_run=True,
        )

        self.assertTrue(artifact.dry_run)
        self.assertIsNone(artifact.commit_sha)
        self.assertEqual(self._git(["branch", "--show-current"]).strip(), "main")
        self.assertIn("app.py", self._git(["status", "--porcelain"]))

    def test_write_pr_artifact_outputs_json_and_markdown_is_readable(self) -> None:
        artifact = create_pr_ready_branch(
            self.repo,
            issue_id="answer-001",
            pr_title="Fix answer",
            pr_body="## Summary\n- Return 42.",
            changed_files=["app.py"],
            dry_run=True,
        )
        output = self.tmp_root / "pr_artifact.json"

        write_pr_artifact(output, artifact)
        markdown = render_pr_artifact_markdown(artifact)

        data = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(data["pr_title"], "Fix answer")
        self.assertIn("## Changed Files", markdown)

    def test_non_git_repo_is_rejected(self) -> None:
        plain = self.tmp_root / "plain"
        plain.mkdir()

        with self.assertRaises(GitWorkspaceError):
            create_pr_ready_branch(plain, "x", "Title", "Body", ["app.py"])

    def test_parent_directory_changed_file_is_rejected(self) -> None:
        with self.assertRaises(GitWorkspaceError):
            create_pr_ready_branch(self.repo, "x", "Title", "Body", ["../outside.py"])

    def test_cli_writes_dry_run_artifacts(self) -> None:
        pr_body = self.tmp_root / "pr_body.md"
        artifact_out = self.tmp_root / "out" / "pr_artifact.json"
        markdown_out = self.tmp_root / "out" / "pr_artifact.md"
        pr_body.write_text("## Summary\n- Return 42.", encoding="utf-8")

        with contextlib.redirect_stdout(io.StringIO()):
            exit_code = main(
                [
                    "--repo-path",
                    str(self.repo),
                    "--issue-id",
                    "answer-001",
                    "--pr-title",
                    "Fix answer",
                    "--pr-body-file",
                    str(pr_body),
                    "--changed-files",
                    "app.py",
                    "--artifact-out",
                    str(artifact_out),
                    "--markdown-out",
                    str(markdown_out),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertTrue(artifact_out.exists())
        self.assertTrue(markdown_out.exists())
        self.assertTrue(json.loads(artifact_out.read_text(encoding="utf-8"))["dry_run"])

    def _git(self, args: list[str]) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if result.returncode != 0:
            self.fail(f"git {' '.join(args)} failed: {result.stderr or result.stdout}")
        return result.stdout

def _remove_readonly(function, path, _exc_info) -> None:  # type: ignore[no-untyped-def]
    os.chmod(path, stat.S_IWRITE)
    function(path)


if __name__ == "__main__":
    unittest.main()
