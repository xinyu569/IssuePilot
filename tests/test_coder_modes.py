from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from issuepilot.core.runner import run
from issuepilot.core.state import AgentState


class CoderModeTest(unittest.TestCase):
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

    def test_patch_file_mode_uses_input_patch(self) -> None:
        state = self._state(coder_mode="patch_file")
        state.input_patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
 def answer():
-    return 41
+    return 42
"""

        final_state = run(state)

        self.assertEqual(final_state.status, "success")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 42\n")

    def test_dummy_mode_produces_empty_patch(self) -> None:
        state = self._state(coder_mode="dummy")

        final_state = run(state)

        self.assertEqual(final_state.status, "patch_error")
        self.assertEqual(final_state.failure_type, "empty_patch")

    def test_llm_mode_without_configuration_is_diagnostic(self) -> None:
        old_provider = os.environ.pop("ISSUEPILOT_LLM_PROVIDER", None)
        old_model = os.environ.pop("ISSUEPILOT_LLM_MODEL", None)
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            state = self._state(coder_mode="llm")

            final_state = run(state)

            self.assertEqual(final_state.status, "patch_error")
            self.assertEqual(final_state.failure_type, "llm_configuration_error")
            self.assertIn("ISSUEPILOT_LLM_MODEL", final_state.patch_error_detail)
        finally:
            if old_provider is not None:
                os.environ["ISSUEPILOT_LLM_PROVIDER"] = old_provider
            if old_model is not None:
                os.environ["ISSUEPILOT_LLM_MODEL"] = old_model
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key

    def _state(self, coder_mode: str) -> AgentState:
        return AgentState(
            issue_id=f"coder-{coder_mode}",
            issue_title="answer should return 42",
            issue_body="Expected behavior: answer() should return 42.",
            repo_path=str(self.repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == 42"',
            max_retries=1,
            coder_mode=coder_mode,  # type: ignore[arg-type]
        )


if __name__ == "__main__":
    unittest.main()
