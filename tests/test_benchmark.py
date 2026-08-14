from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.ablation import run_ablation
from issuepilot.eval.benchmark import run_benchmark
from issuepilot.eval.task import load_task


class BenchmarkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_load_local_task_yaml(self) -> None:
        task = load_task("benchmark/tasks/answer-001.yaml")

        self.assertEqual(task.id, "answer-001")
        self.assertEqual(task.repo, "examples/answer-repo")
        self.assertEqual(task.ground_truth_files, ["app.py"])
        self.assertIn("Expected behavior", task.issue_body)
        self.assertNotIn("__PYTHON__", task.resolved_test_command() or "")

    def test_load_real_repo_snapshot_metadata(self) -> None:
        task = load_task("benchmark/tasks/requests-6628.yaml")

        self.assertEqual(task.source_kind, "real_repo_snapshot")
        self.assertEqual(task.source_issue_url, "https://github.com/psf/requests/issues/6628")
        self.assertEqual(task.source_pr_url, "https://github.com/psf/requests/pull/6629")
        self.assertEqual(task.ground_truth_files, ["requests/exceptions.py"])

    def test_run_benchmark_writes_aggregate_report(self) -> None:
        report_dir = run_benchmark(
            tasks_path="benchmark/tasks",
            reports_root=self.tmp_root / "reports",
            work_root=self.tmp_root / "work",
        )

        metrics = json.loads((report_dir / "metrics.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(metrics["task_count"], 8)
        self.assertLess(metrics["task_success_rate"], 1.0)
        self.assertGreater(metrics["task_success_rate"], 0.0)
        self.assertEqual(metrics["expected_outcome_match_rate"], 1.0)
        self.assertEqual(metrics["root_cause_file_hit_rate"], 1.0)
        self.assertEqual(metrics["top1_root_cause_accuracy"], 1.0)
        self.assertIn("easy", metrics["by_difficulty"])
        self.assertIn("medium", metrics["by_difficulty"])
        self.assertIn("hard", metrics["by_difficulty"])
        self.assertIn("bug_fix", metrics["by_task_type"])
        self.assertIn("feature", metrics["by_task_type"])
        self.assertIn("synthetic", metrics["by_source_kind"])
        self.assertIn("real_issue_adapted", metrics["by_source_kind"])
        self.assertIn("real_repo_snapshot", metrics["by_source_kind"])
        self.assertIn("test_failure", metrics["failure_distribution"])
        self.assertTrue((report_dir / "summary.md").exists())
        self.assertTrue((report_dir / "tasks.csv").exists())
        self.assertTrue((report_dir / "traces" / "answer-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "parser-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "config-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "slug-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "stats-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "hard-001.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "cpython-114310.trace.json").exists())
        self.assertTrue((report_dir / "traces" / "requests-6628.trace.json").exists())
        self.assertTrue((report_dir / "patches" / "answer-001.patch").exists())

    def test_run_ablation_compares_locator_modes(self) -> None:
        report_dir = run_ablation(
            tasks_path="benchmark/tasks",
            reports_root=self.tmp_root / "ablation_reports",
            work_root=self.tmp_root / "ablation_work",
        )

        metrics = json.loads((report_dir / "metrics.json").read_text(encoding="utf-8"))
        rows = {row["locator_mode"]: row for row in metrics["runs"]}
        self.assertEqual(set(rows), {"keyword_only", "keyword_symbol", "full"})
        self.assertLess(rows["keyword_only"]["top1_root_cause_accuracy"], rows["full"]["top1_root_cause_accuracy"])
        self.assertTrue((report_dir / "summary.md").exists())


if __name__ == "__main__":
    unittest.main()
