from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from issuepilot.engines import Engine, EngineInput, LegacyEngine


class LegacyEngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=self.repo, check=True, capture_output=True)
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_wraps_prepared_task_without_repeating_outer_nodes(self) -> None:
        patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42
"""
        engine: Engine = LegacyEngine(coder_mode="patch_file", input_patch=patch, max_retries=1)

        result = engine.run(self._task())

        self.assertEqual(result.exit_status, "success")
        self.assertEqual(result.patch, patch)
        self.assertEqual(result.cost, 0.0)
        self.assertEqual(result.n_calls, 0)
        self.assertEqual([event["node"] for event in result.trajectory], [
            "Coder",
            "PatchApplier",
            "TestRunner",
            "Reviewer",
        ])
        self.assertEqual(
            result.test_evidence,
            {
                "command": f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
                "passed": True,
                "stdout": "",
                "stderr": "",
                "failing_tests": [],
                "duration_sec": result.test_evidence["duration_sec"],  # type: ignore[index]
            },
        )

    def test_returns_no_test_evidence_when_patch_fails(self) -> None:
        engine = LegacyEngine(coder_mode="dummy", max_retries=1)

        result = engine.run(self._task())

        self.assertEqual(result.exit_status, "patch_error")
        self.assertIsNone(result.test_evidence)

    def _task(self) -> EngineInput:
        return EngineInput(
            issue_title="answer should return 42",
            issue_body="Expected behavior: answer() should return 42.",
            acceptance_criteria=["answer() returns 42"],
            context_chunks=[{"file": "app.py", "content": "def answer(): return 41"}],
            repo_path=str(self.repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
        )


if __name__ == "__main__":
    unittest.main()
