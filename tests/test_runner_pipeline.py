from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from issuepilot.core.runner import run
from issuepilot.core.state import AgentState


class RunnerPipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root, onerror=_remove_readonly)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        self._git(self.repo, ["init", "-b", "main"])
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root, onerror=_remove_readonly)

    def test_hand_written_patch_reaches_success(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42
"""
        state = AgentState(
            issue_id="unit-success",
            issue_title="answer should return the expected value",
            issue_body="Expected behavior: answer() should return 42.",
            repo_path=str(self.repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
            input_patch=patch,
            coder_mode="patch_file",
        )

        final_state = run(state)

        self.assertEqual(final_state.status, "success")
        self.assertTrue(final_state.patch_apply_ok)
        self.assertTrue(final_state.test_passed)
        self.assertTrue(final_state.review_passed)
        self.assertEqual(final_state.reviewer_output["failure_type"], "none")
        self.assertEqual(final_state.changed_files, ["app.py"])
        self.assertIn("app.py", final_state.candidate_files)
        self.assertEqual(final_state.root_cause_file, "app.py")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 42\n")

        report_dir = Path(final_state.report_dir or "")
        self.assertTrue((report_dir / "trace.json").exists())
        self.assertTrue((report_dir / "report.md").exists())
        trace = json.loads((report_dir / "trace.json").read_text(encoding="utf-8"))
        self.assertEqual([event["node"] for event in trace], [
            "Planner",
            "Locator",
            "Coder",
            "PatchApplier",
            "TestRunner",
            "Reviewer",
            "Reporter",
        ])

    def test_noop_patch_fails_as_empty_patch(self) -> None:
        state = AgentState(
            issue_id="unit-noop",
            issue_title="answer should change",
            issue_body="Expected behavior: answer() should return 42.",
            repo_path=str(self.repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
            max_retries=1,
        )

        final_state = run(state)

        self.assertEqual(final_state.status, "patch_error")
        self.assertEqual(final_state.failure_type, "empty_patch")
        self.assertFalse(final_state.patch_apply_ok)
        self.assertFalse(final_state.test_passed)
        self.assertFalse(final_state.review_passed)
        self.assertEqual(final_state.patch_error_detail, "Coder produced an empty patch.")

    def test_success_can_write_dry_run_pr_artifact_for_git_repo(self) -> None:
        git_repo = self.tmp_root / "git_repo"
        git_repo.mkdir()
        self._git(git_repo, ["init", "-b", "main"])
        self._git(git_repo, ["config", "user.email", "issuepilot@example.test"])
        self._git(git_repo, ["config", "user.name", "IssuePilot Test"])
        (git_repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
        self._git(git_repo, ["add", "app.py"])
        self._git(git_repo, ["commit", "-m", "Initial commit"])
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42
"""
        state = AgentState(
            issue_id="artifact-test",
            issue_title="Fix answer",
            issue_body="Expected behavior: answer() should return 42.",
            repo_path=str(git_repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
            input_patch=patch,
            coder_mode="patch_file",
            max_retries=1,
            prepare_pr_artifact=True,
            pr_artifact_dry_run=True,
        )

        final_state = run(state)

        report_dir = Path(final_state.report_dir or "")
        artifact = json.loads((report_dir / "pr_artifact.json").read_text(encoding="utf-8"))
        self.assertEqual(final_state.status, "success")
        self.assertTrue((report_dir / "pr_artifact.md").exists())
        self.assertTrue(artifact["dry_run"])
        self.assertEqual(artifact["changed_files"], ["app.py"])
        self.assertEqual(self._git(git_repo, ["branch", "--show-current"]).strip(), "main")
        self.assertIn(" M app.py", self._git(git_repo, ["status", "--porcelain"]))

    def _git(self, repo: Path, args: list[str]) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=repo,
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
