from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.llm_smoke_suite import run_llm_smoke_suite


class LLMSmokeSuiteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_suite_without_key_writes_aggregate_diagnostics(self) -> None:
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            report_dir = run_llm_smoke_suite(
                tasks_path="benchmark/tasks",
                reports_root=self.tmp_root / "reports",
                work_root=self.tmp_root / "work",
                task_ids=["answer-001", "parser-001"],
            )
        finally:
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key

        summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["task_count"], 2)
        self.assertEqual(summary["parse_failure_rate"], 1.0)
        self.assertEqual(summary["failure_distribution"], {"llm_configuration_error": 2})
        self.assertEqual(summary["patch_error_kind_distribution"], {})
        self.assertTrue((report_dir / "tasks.csv").exists())
        tasks_csv = (report_dir / "tasks.csv").read_text(encoding="utf-8")
        self.assertIn("patch_repair_enabled", tasks_csv)
        self.assertTrue((report_dir / "summary.md").exists())
        self.assertTrue((report_dir / "tasks" / "answer-001" / "report.md").exists())


if __name__ == "__main__":
    unittest.main()
