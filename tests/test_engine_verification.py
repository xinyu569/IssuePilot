from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from minisweagent.environments.local import LocalEnvironment

from issuepilot.engines.verification import check_clean_worktree, verify_patch


class EngineVerificationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        self._git("init", "-b", "main")
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
        self._git("add", "app.py")
        self._git("-c", "user.email=test@example.test", "-c", "user.name=Test", "commit", "-m", "baseline")
        self.environment = LocalEnvironment(cwd=str(self.repo))

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_reapplies_patch_to_clean_baseline_and_runs_tests(self) -> None:
        patch = self._agent_patch(42)

        evidence = verify_patch(
            self.environment,
            workdir=str(self.repo),
            patch=patch,
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
        )

        self.assertTrue(evidence["patch_apply_ok"])
        self.assertTrue(evidence["test_passed"])
        self.assertEqual(evidence["changed_files"], ["app.py"])
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 42\n")
        self.assertEqual(self._git("stash", "list"), "")
        self.assertNotIn("first patch", str(evidence))

    def test_failed_tests_leave_verified_patch_for_agent_continuation(self) -> None:
        patch = self._agent_patch(42)

        evidence = verify_patch(
            self.environment,
            workdir=str(self.repo),
            patch=patch,
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 43"',
        )

        self.assertTrue(evidence["patch_apply_ok"])
        self.assertFalse(evidence["test_passed"])
        self.assertEqual(evidence["failure_type"], "test_failure")
        self.assertIn("return 42", (self.repo / "app.py").read_text(encoding="utf-8"))
        self.assertEqual(self._git("stash", "list"), "")

    def test_rejected_patch_restores_agent_changes(self) -> None:
        self._agent_patch(42)
        invalid_patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 99
+    return 42
"""

        evidence = verify_patch(
            self.environment,
            workdir=str(self.repo),
            patch=invalid_patch,
            test_command=None,
        )

        self.assertFalse(evidence["patch_apply_ok"])
        self.assertEqual(evidence["failure_type"], "patch_error")
        self.assertIn("return 42", (self.repo / "app.py").read_text(encoding="utf-8"))
        self.assertEqual(self._git("stash", "list"), "")

    def test_clean_baseline_check_rejects_existing_changes(self) -> None:
        clean, detail = check_clean_worktree(self.environment, workdir=str(self.repo))
        self.assertTrue(clean)
        self.assertEqual(detail, "")

        (self.repo / "app.py").write_text("dirty\n", encoding="utf-8")
        clean, detail = check_clean_worktree(self.environment, workdir=str(self.repo))
        self.assertFalse(clean)
        self.assertIn("clean repository baseline", detail)

    def _agent_patch(self, value: int) -> str:
        (self.repo / "app.py").write_text(f"def answer():\n    return {value}\n", encoding="utf-8")
        return self._git("diff")

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()


if __name__ == "__main__":
    unittest.main()
