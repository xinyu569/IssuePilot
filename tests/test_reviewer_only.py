from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.reviewer_only import run_reviewer_only_eval


class ReviewerOnlyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_reviewer_only_without_key_shows_llm_fail_closed(self) -> None:
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            report_dir = run_reviewer_only_eval(
                tasks_path="benchmark/tasks",
                reports_root=self.tmp_root / "reports",
                work_root=self.tmp_root / "work",
                task_ids=["answer-001"],
                reviewer_modes=["rule", "llm"],
            )
        finally:
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key

        summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["by_reviewer_mode"]["rule"]["review_pass_rate"], 1.0)
        self.assertEqual(summary["by_reviewer_mode"]["llm"]["review_pass_rate"], 0.0)
        self.assertEqual(summary["by_reviewer_mode"]["llm"]["failure_distribution"], {"llm_configuration_error": 1})
        self.assertTrue((report_dir / "tasks.csv").exists())
        self.assertTrue((report_dir / "summary.md").exists())

    def test_negative_reviewer_case_tracks_expected_review_result(self) -> None:
        report_dir = run_reviewer_only_eval(
            tasks_path="benchmark/reviewer_negative",
            reports_root=self.tmp_root / "reports",
            work_root=self.tmp_root / "work",
            task_ids=["semantic-comment-001"],
            reviewer_modes=["rule"],
        )

        summary = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
        rows = (report_dir / "tasks.csv").read_text(encoding="utf-8")

        self.assertEqual(summary["by_reviewer_mode"]["rule"]["review_pass_rate"], 1.0)
        self.assertEqual(summary["by_reviewer_mode"]["rule"]["expected_review_match_rate"], 0.0)
        self.assertIn("semantic-comment-001", rows)
        self.assertIn("False", rows)


if __name__ == "__main__":
    unittest.main()
