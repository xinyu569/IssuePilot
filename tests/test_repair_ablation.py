from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.repair_ablation import run_repair_ablation


class RepairAblationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_repair_ablation_writes_two_variants_without_key(self) -> None:
        old_key = os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)
        try:
            report_dir = run_repair_ablation(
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
        self.assertEqual([row["variant"] for row in variants], ["repair_off", "repair_on"])
        self.assertFalse(variants[0]["patch_repair_enabled"])
        self.assertTrue(variants[1]["patch_repair_enabled"])
        self.assertTrue((report_dir / "summary.md").exists())


if __name__ == "__main__":
    unittest.main()
