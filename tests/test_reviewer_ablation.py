from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.reviewer_ablation import run_reviewer_ablation


class ReviewerAblationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_reviewer_ablation_writes_two_variants_without_key(self) -> None:
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            report_dir = run_reviewer_ablation(
                tasks_path="benchmark/tasks",
                reports_root=self.tmp_root / "reports",
                work_root=self.tmp_root / "work",
                task_ids=["answer-001"],
            )
        finally:
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key

        summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        variants = summary["variants"]
        self.assertEqual([row["variant"] for row in variants], ["reviewer_rule", "reviewer_llm"])
        self.assertEqual([row["reviewer_mode"] for row in variants], ["rule", "llm"])
        self.assertTrue((report_dir / "summary.md").exists())


if __name__ == "__main__":
    unittest.main()
