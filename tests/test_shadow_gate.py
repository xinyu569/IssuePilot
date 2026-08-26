from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path

from issuepilot.eval.common import changed_files_from_patch, wilson_interval
from issuepilot.eval.shadow_gate import (
    GateDecision,
    ShadowCase,
    _gate_state,
    build_cases,
    gate_metrics,
    judge_case,
    load_submission,
    main,
    run_shadow_gate,
)
from issuepilot.eval.swebench import SwebenchInstance

PATCH = """diff --git a/pkg/core.py b/pkg/core.py
--- a/pkg/core.py
+++ b/pkg/core.py
@@ -1,2 +1,2 @@
-value = 1
+value = 2
"""


def _instance(instance_id: str) -> SwebenchInstance:
    return SwebenchInstance(
        instance_id=instance_id,
        problem_statement=f"{instance_id} fails when value is wrong.",
        image="image",
        test_command=None,
        metadata={"instance_id": instance_id},
    )


def _decision(instance_id: str, *, passed: bool, resolved: bool, **kwargs: object) -> GateDecision:
    payload: dict = {
        "instance_id": instance_id,
        "review_passed": passed,
        "resolved": resolved,
        "review_reason": "",
        "failure_type": None,
        "parse_ok": True,
        "parse_error": None,
        "model_cost": 0.0,
        "model_calls": 1,
    }
    payload.update(kwargs)
    return GateDecision(**payload)


class SubmissionLoadingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.submission = self.tmp_root / "20240101_model"
        self.submission.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def _write_instance(self, instance_id: str, patch: str, report: object) -> None:
        instance_dir = self.submission / "logs" / instance_id
        instance_dir.mkdir(parents=True)
        (instance_dir / "patch.diff").write_text(patch, encoding="utf-8")
        (instance_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")
        (instance_dir / "test_output.txt").write_text("FAILED tests/test_core.py::test_value", encoding="utf-8")

    def test_reads_patches_and_official_verdicts_in_both_report_layouts(self) -> None:
        self._write_instance("a__a-1", PATCH, {"a__a-1": {"resolved": True}})
        self._write_instance("b__b-2", PATCH, {"resolved": False})
        records = load_submission(self.submission)
        self.assertEqual([record.instance_id for record in records], ["a__a-1", "b__b-2"])
        self.assertEqual([record.resolved for record in records], [True, False])

    def test_skips_instances_without_a_patch_or_report(self) -> None:
        self._write_instance("a__a-1", PATCH, {"resolved": True})
        self._write_instance("b__b-2", "   \n", {"resolved": True})
        empty = self.submission / "logs" / "c__c-3"
        empty.mkdir(parents=True)
        (empty / "patch.diff").write_text(PATCH, encoding="utf-8")
        self.assertEqual([record.instance_id for record in load_submission(self.submission)], ["a__a-1"])

    def test_missing_logs_directory_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            load_submission(self.tmp_root / "nope")

    def test_reads_all_preds_and_results_json_without_logs(self) -> None:
        bundle = self.tmp_root / "preds_only"
        (bundle / "results").mkdir(parents=True)
        (bundle / "all_preds.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"instance_id": "a__a-1", "model_name_or_path": "x", "model_patch": PATCH}),
                    json.dumps({"instance_id": "b__b-2", "model_name_or_path": "x", "model_patch": PATCH}),
                    json.dumps({"instance_id": "c__c-3", "model_name_or_path": "x", "model_patch": ""}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (bundle / "results" / "results.json").write_text(
            json.dumps({"resolved": ["a__a-1"], "applied": ["a__a-1", "b__b-2"]}),
            encoding="utf-8",
        )
        records = load_submission(bundle)
        self.assertEqual(
            [(record.instance_id, record.resolved) for record in records],
            [("a__a-1", True), ("b__b-2", False)],
        )

    def test_cases_join_submission_patches_to_dataset_statements(self) -> None:
        self._write_instance("a__a-1", PATCH, {"resolved": True})
        self._write_instance("unknown__x-9", PATCH, {"resolved": True})
        cases = build_cases(load_submission(self.submission), [_instance("a__a-1")])
        self.assertEqual([case.instance_id for case in cases], ["a__a-1"])
        self.assertEqual(cases[0].changed_files, ["pkg/core.py"])
        self.assertTrue(cases[0].resolved)


class GateEvidenceTest(unittest.TestCase):
    def test_gate_never_sees_a_local_test_verdict(self) -> None:
        case = ShadowCase("a__a-1", "statement", PATCH, ["pkg/core.py"], resolved=True)
        state = _gate_state(case, reviewer_mode="llm")
        self.assertFalse(state.test_passed)
        self.assertEqual(state.test_stdout, "")
        self.assertEqual(state.test_stderr, "")
        self.assertIsNone(state.test_command)
        self.assertTrue(state.patch_apply_ok)
        self.assertEqual(state.changed_files, ["pkg/core.py"])

    def test_rule_mode_needs_no_model_and_accepts_an_applied_patch(self) -> None:
        case = ShadowCase("a__a-1", "statement", PATCH, ["pkg/core.py"], resolved=True)
        decision = judge_case(case, reviewer_mode="rule", config=None)
        self.assertTrue(decision.review_passed)
        self.assertEqual(decision.model_calls, 0)
        self.assertTrue(decision.usable)


class GateMetricsTest(unittest.TestCase):
    def test_contingency_metrics_treat_rejection_as_the_positive_class(self) -> None:
        decisions = [
            _decision("1", passed=False, resolved=False),
            _decision("2", passed=False, resolved=False),
            _decision("3", passed=False, resolved=True),
            _decision("4", passed=True, resolved=False),
            _decision("5", passed=True, resolved=True),
            _decision("6", passed=True, resolved=True),
        ]
        metrics = gate_metrics(decisions)
        self.assertEqual(metrics["scored_cases"], 6)
        self.assertEqual((metrics["true_block"], metrics["false_rejection"]), (2, 1))
        self.assertEqual((metrics["missed_bad"], metrics["true_accept"]), (1, 2))
        self.assertAlmostEqual(metrics["false_rejection_rate"], 1 / 3, places=5)
        self.assertAlmostEqual(metrics["block_recall"], 2 / 3, places=5)
        self.assertAlmostEqual(metrics["resolve_rate_before_gate"], 0.5)
        self.assertAlmostEqual(metrics["accepted_precision"], 2 / 3, places=5)
        self.assertAlmostEqual(metrics["precision_lift"], 2 / 3 - 0.5, places=5)
        self.assertAlmostEqual(metrics["yield"], 0.5)

    def test_call_failures_are_excluded_rather_than_counted_as_rejections(self) -> None:
        decisions = [
            _decision("1", passed=True, resolved=True),
            _decision("2", passed=False, resolved=True, failure_type="llm_configuration_error"),
            _decision("3", passed=False, resolved=True, parse_ok=False, parse_error="boom"),
        ]
        metrics = gate_metrics(decisions)
        self.assertEqual(metrics["cases"], 3)
        self.assertEqual(metrics["scored_cases"], 1)
        self.assertEqual(metrics["gate_errors"], 2)
        self.assertIsNone(metrics["false_rejection_rate"])
        self.assertEqual(metrics["accepted_precision"], 1.0)

    def test_empty_input_reports_null_rates_instead_of_dividing_by_zero(self) -> None:
        metrics = gate_metrics([])
        self.assertEqual(metrics["scored_cases"], 0)
        self.assertIsNone(metrics["false_rejection_rate"])
        self.assertIsNone(metrics["accepted_precision"])
        self.assertIsNone(metrics["accepted_precision_ci95"])
        self.assertIsNone(metrics["precision_lift"])

    def test_wilson_interval_brackets_the_point_estimate(self) -> None:
        low, high = wilson_interval(8, 10)
        self.assertLess(low, 0.8)
        self.assertGreater(high, 0.8)
        self.assertGreaterEqual(low, 0.0)
        self.assertLessEqual(high, 1.0)
        self.assertIsNone(wilson_interval(0, 0))


class ShadowRunTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)
        self.cases = [
            ShadowCase(f"repo__repo-{index}", "statement", PATCH, ["pkg/core.py"], resolved=index % 2 == 0)
            for index in range(4)
        ]

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_run_persists_decisions_and_metrics_and_resumes(self) -> None:
        output = self.tmp_root / "out"
        first = run_shadow_gate(self.cases[:2], output, reviewer_mode="rule")
        self.assertEqual(len(first), 2)
        self.assertTrue((output / "decisions.jsonl").exists())
        self.assertEqual(json.loads((output / "metrics.json").read_text())["scored_cases"], 2)

        second = run_shadow_gate(self.cases, output, reviewer_mode="rule")
        self.assertEqual([decision.instance_id for decision in second], [case.instance_id for case in self.cases])
        self.assertEqual(json.loads((output / "metrics.json").read_text())["scored_cases"], 4)

    def test_workers_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            run_shadow_gate(self.cases, self.tmp_root / "out", reviewer_mode="rule", workers=0)


class ShadowGateCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)
        submission = self.tmp_root / "20240101_model" / "logs" / "a__a-1"
        submission.mkdir(parents=True)
        (submission / "patch.diff").write_text(PATCH, encoding="utf-8")
        (submission / "report.json").write_text(json.dumps({"a__a-1": {"resolved": True}}), encoding="utf-8")
        self.dataset = self.tmp_root / "dataset.jsonl"
        self.dataset.write_text(
            json.dumps({"instance_id": "a__a-1", "problem_statement": "value is wrong"}) + "\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def _argv(self, *extra: str) -> list[str]:
        return [
            "--submission",
            str(self.tmp_root / "20240101_model"),
            "--dataset",
            str(self.dataset),
            "--output",
            str(self.tmp_root / "out"),
            "--reviewer-mode",
            "rule",
            *extra,
        ]

    def test_estimate_only_does_not_write_results(self) -> None:
        self.assertEqual(main(self._argv("--estimate-only")), 0)
        self.assertFalse((self.tmp_root / "out").exists())

    def test_cli_writes_run_summary_with_dataset_identity(self) -> None:
        self.assertEqual(main(self._argv()), 0)
        run = json.loads((self.tmp_root / "out" / "run.json").read_text())
        self.assertEqual(run["reviewer_mode"], "rule")
        self.assertEqual(run["dataset"]["source"], "local")
        self.assertEqual(len(run["dataset"]["revision"]), 64)
        self.assertEqual(run["metrics"]["scored_cases"], 1)


class PatchParsingTest(unittest.TestCase):
    def test_changed_files_ignores_dev_null_and_deduplicates(self) -> None:
        patch = (
            "--- /dev/null\n"
            "+++ b/pkg/new.py\t2024-01-01\n"
            "--- a/pkg/core.py\n"
            "+++ b/pkg/core.py\n"
            "--- a/pkg/core.py\n"
            "+++ b/pkg/core.py\n"
        )
        self.assertEqual(changed_files_from_patch(patch), ["pkg/new.py", "pkg/core.py"])


if __name__ == "__main__":
    unittest.main()
