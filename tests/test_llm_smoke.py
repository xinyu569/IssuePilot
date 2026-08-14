from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.llm_smoke import run_llm_smoke


class LLMSmokeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_smoke_without_key_writes_diagnostic_report(self) -> None:
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            report_dir = run_llm_smoke(
                task_path="benchmark/tasks/answer-001.yaml",
                reports_root=self.tmp_root / "reports",
                work_root=self.tmp_root / "work",
            )
        finally:
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key

        summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["failure_type"], "llm_configuration_error")
        self.assertFalse(summary["coder_parse_success"])
        self.assertTrue((report_dir / "summary.md").exists())
        self.assertTrue(Path(summary["report_dir"]).exists())


if __name__ == "__main__":
    unittest.main()
