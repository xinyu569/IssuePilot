from __future__ import annotations

import json
import os
import shutil
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from issuepilot.core.state import AgentState, AttemptRecord
from issuepilot.eval.swebench import (
    REDOABLE_FAILURES,
    VARIANT_POLICIES,
    DatasetIdentity,
    InstanceResult,
    ResultStore,
    RunManifest,
    SwebenchInstance,
    _problem_title,
    aggregate_ablation,
    build_manifest,
    false_rejection_rate,
    import_harness_results,
    load_instances,
    main,
    resolve_image,
    run_batch,
)


class SwebenchDataTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_image_resolution_precedence_and_fallback(self) -> None:
        record = {
            "instance_id": "django__django-123",
            "image": "preferred",
            "image_name": "second",
            "docker_image": "third",
        }
        self.assertEqual(resolve_image(record), "preferred")
        del record["image"]
        self.assertEqual(resolve_image(record), "second")
        del record["image_name"]
        self.assertEqual(resolve_image(record), "third")
        del record["docker_image"]
        self.assertEqual(
            resolve_image(record),
            "swebench/sweb.eval.x86_64.django_1776_django-123:latest",
        )

    def test_local_dataset_identity_uses_file_hash(self) -> None:
        path = self.tmp_root / "fixture.jsonl"
        path.write_text(
            json.dumps(
                {
                    "instance_id": "owner__repo-1",
                    "problem_statement": "Fix it.",
                    "image": "example/image:tag",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        identity, instances = load_instances(str(path), split="test", revision=None)

        self.assertEqual(identity.source, "local")
        self.assertEqual(len(identity.revision), 64)
        self.assertEqual(instances[0].image, "example/image:tag")

    def test_remote_dataset_requires_exact_revision_before_loading(self) -> None:
        with self.assertRaisesRegex(ValueError, "40-character"):
            load_instances("SWE-bench/SWE-bench_Lite", split="test", revision="main")

    def test_all_variants_share_prompt_hash_and_only_change_policy(self) -> None:
        identity = DatasetIdentity("fixture", "a" * 64, "test", "local")
        instances = [_instance("one")]
        hashes = {
            build_manifest(
                identity,
                instances,
                variant=variant,
                model_name="test/model",
                max_cost_per_instance=1.0,
            ).prompt_sha256
            for variant in VARIANT_POLICIES
        }
        self.assertEqual(len(hashes), 1)
        self.assertFalse(VARIANT_POLICIES["baseline"].use_locator)
        self.assertFalse(VARIANT_POLICIES["locator"].use_reviewer)
        self.assertFalse(VARIANT_POLICIES["reviewer"].allow_retry)
        self.assertTrue(VARIANT_POLICIES["full"].allow_retry)
        self.assertFalse(VARIANT_POLICIES["full"].require_tests)

    def test_planner_title_uses_problem_statement_not_instance_id(self) -> None:
        self.assertEqual(
            _problem_title("\nFix queryset ordering when values are null.\nMore detail."),
            "Fix queryset ordering when values are null.",
        )


class ResultStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)
        self.manifest = _manifest(["one", "two"])

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_writes_exact_json_and_jsonl_projections(self) -> None:
        store = ResultStore(self.tmp_root, self.manifest)
        store.save(_result("one", patch="patch one", rejected="rejected one"))

        json_data = json.loads((self.tmp_root / "preds.json").read_text(encoding="utf-8"))
        jsonl_data = [
            json.loads(line)
            for line in (self.tmp_root / "predictions.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        rejected = [
            json.loads(line)
            for line in (self.tmp_root / "predictions_rejected.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        expected = {
            "instance_id": "one",
            "model_name_or_path": "test/model",
            "model_patch": "patch one",
        }
        self.assertEqual(json_data, {"one": expected})
        self.assertEqual(jsonl_data, [expected])
        self.assertEqual(rejected[0]["model_patch"], "rejected one")
        rejected_attempt = json.loads(
            store._instance_path("one").with_name("rejected_attempt.json").read_text(encoding="utf-8")
        )
        self.assertIsNone(rejected_attempt["resolved"])

    def test_concurrent_updates_preserve_results_and_isolate_usage(self) -> None:
        store = ResultStore(self.tmp_root, self.manifest)
        barrier = threading.Barrier(2)

        def save(instance_id: str, cost: float, calls: int) -> None:
            barrier.wait()
            store.save(_result(instance_id, patch=instance_id, cost=cost, calls=calls))

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda args: save(*args), [("one", 0.1, 1), ("two", 0.7, 4)]))

        results = {result.instance_id: result for result in store.completed()}
        self.assertEqual((results["one"].model_cost, results["one"].model_calls), (0.1, 1))
        self.assertEqual((results["two"].model_cost, results["two"].model_calls), (0.7, 4))
        status = json.loads((self.tmp_root / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["cost"], 0.8)
        self.assertEqual(status["calls"], 5)

    def test_projection_rebuild_uses_memory_cache_instead_of_rereading_results(self) -> None:
        store = ResultStore(self.tmp_root, self.manifest)

        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected reread")):
            store.save(_result("one", patch="patch"))

        self.assertEqual(store.completed()[0].instance_id, "one")

    def test_resume_rejects_manifest_drift(self) -> None:
        ResultStore(self.tmp_root, self.manifest)
        changed = _manifest(["one", "two"], model="other/model")
        with self.assertRaisesRegex(ValueError, "manifest"):
            ResultStore(self.tmp_root, changed)

    def test_open_round_trips_nested_manifest(self) -> None:
        ResultStore(self.tmp_root, self.manifest)
        reopened = ResultStore.open(self.tmp_root)
        self.assertEqual(reopened.manifest, self.manifest)

    def test_instance_paths_remain_distinct_after_sanitization(self) -> None:
        manifest = _manifest(["owner/repo", "owner_repo"])
        store = ResultStore(self.tmp_root / "collisions", manifest)
        self.assertNotEqual(store._instance_path("owner/repo"), store._instance_path("owner_repo"))


class BatchExecutionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_total_budget_stops_dispatching_new_instances(self) -> None:
        instances = [_instance("one"), _instance("two"), _instance("three")]
        store = ResultStore(self.tmp_root, _manifest([item.instance_id for item in instances], cost=1.0))
        calls: list[str] = []

        def runner(instance: SwebenchInstance, _variant: str, _limit: float) -> AgentState:
            calls.append(instance.instance_id)
            time.sleep(0.01)
            return _state(instance.instance_id, cost=1.0, calls=1)

        outcome = run_batch(instances, store, runner=runner, workers=2, max_total_cost=2.0)

        self.assertEqual(len(calls), 2)
        self.assertEqual(len(outcome.results), 2)
        self.assertEqual(outcome.stopped_reason, "budget_limit")
        self.assertEqual(outcome.remaining_pending, 1)
        status = json.loads((self.tmp_root / "run_status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["stopped_reason"], "budget_limit")

    def test_redo_failed_has_exact_failure_definition(self) -> None:
        self.assertEqual(REDOABLE_FAILURES, {"process_error", "engine_exit", "baseline_error"})
        instances = [_instance("baseline"), _instance("gate"), _instance("success")]
        store = ResultStore(self.tmp_root, _manifest([item.instance_id for item in instances]))
        store.save(_result("baseline", patch="", failure="baseline_error"))
        store.save(_result("gate", patch="gate", failure="gate_rejected"))
        store.save(_result("success", patch="ok", failure=None))
        called: list[str] = []

        def runner(instance: SwebenchInstance, _variant: str, _limit: float) -> AgentState:
            called.append(instance.instance_id)
            return _state(instance.instance_id)

        run_batch(instances, store, runner=runner, redo_failed=True)

        self.assertEqual(called, ["baseline"])

    def test_instance_exception_is_recorded_and_batch_continues(self) -> None:
        instances = [_instance("dirty"), _instance("clean")]
        store = ResultStore(self.tmp_root, _manifest([item.instance_id for item in instances]))

        def runner(instance: SwebenchInstance, _variant: str, _limit: float) -> AgentState:
            if instance.instance_id == "dirty":
                raise RuntimeError("dirty baseline")
            return _state(instance.instance_id)

        results = run_batch(instances, store, runner=runner).results

        by_id = {result.instance_id: result for result in results}
        self.assertEqual(by_id["dirty"].failure_class, "process_error")
        self.assertEqual(by_id["clean"].status, "success")

    def test_first_reviewer_rejection_is_found_after_an_earlier_patch_failure(self) -> None:
        store = ResultStore(self.tmp_root, _manifest(["one"], variant="full"))

        def runner(instance: SwebenchInstance, _variant: str, _limit: float) -> AgentState:
            state = _state(instance.instance_id, patch="fixed patch")
            state.attempts = [
                AttemptRecord(
                    attempt_id=1,
                    patch="invalid patch",
                    patch_apply_ok=False,
                    failure_type="patch_error",
                ),
                AttemptRecord(
                    attempt_id=2,
                    patch="rejected patch",
                    patch_apply_ok=True,
                    test_passed=True,
                    review_passed=False,
                    failure_type="review_failed",
                    review_reason="missing edge case",
                )
            ]
            return state

        result = run_batch([_instance("one")], store, runner=runner).results[0]

        self.assertEqual(result.model_patch, "fixed patch")
        self.assertEqual(result.rejected_patch, "rejected patch")
        self.assertEqual(result.rejected_reason, "missing edge case")

    def test_final_gate_rejection_is_empty_in_main_and_present_in_shadow(self) -> None:
        store = ResultStore(self.tmp_root, _manifest(["one"], variant="reviewer"))

        def runner(instance: SwebenchInstance, _variant: str, _limit: float) -> AgentState:
            state = _state(instance.instance_id, patch="blocked patch")
            state.status = "failed"
            state.failure_type = "review_failed"
            state.review_passed = False
            state.attempts = [
                AttemptRecord(
                    attempt_id=1,
                    patch="blocked patch",
                    patch_apply_ok=True,
                    test_passed=False,
                    review_passed=False,
                    failure_type="review_failed",
                    review_reason="semantic mismatch",
                )
            ]
            return state

        result = run_batch([_instance("one")], store, runner=runner).results[0]

        self.assertEqual(result.model_patch, "")
        main_prediction = json.loads((self.tmp_root / "predictions.jsonl").read_text(encoding="utf-8"))
        shadow_prediction = json.loads(
            (self.tmp_root / "predictions_rejected.jsonl").read_text(encoding="utf-8")
        )
        self.assertEqual(main_prediction["model_patch"], "")
        self.assertEqual(shadow_prediction["model_patch"], "blocked patch")


class OfficialScoringTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_false_rejection_rate_uses_rejected_predictions_as_denominator(self) -> None:
        results = [
            _result("one", patch="final", rejected="first", rejected_resolved=True),
            _result("two", patch="final", rejected="first", rejected_resolved=False),
            _result("three", patch="final"),
        ]
        self.assertEqual(false_rejection_rate(results), 0.5)

    def test_false_rejection_rate_is_null_on_incomplete_shadow_scoring(self) -> None:
        self.assertIsNone(false_rejection_rate([_result("one", patch="final", rejected="first")]))

    def test_official_import_requires_exact_prediction_coverage(self) -> None:
        store = ResultStore(self.tmp_root, _manifest(["one", "two"]))
        store.save(_result("one", patch="one"))
        store.save(_result("two", patch="two"))
        path = self.tmp_root / "official.jsonl"
        path.write_text(json.dumps({"instance_id": "one", "resolved": True}) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "coverage"):
            import_harness_results(store, path)

    def test_imports_official_run_report_resolved_ids(self) -> None:
        store = ResultStore(self.tmp_root, _manifest(["one", "two"]))
        store.save(_result("one", patch="one"))
        store.save(_result("two", patch="two"))
        path = self.tmp_root / "official-report.json"
        path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "submitted_ids": ["one", "two"],
                    "resolved_ids": ["one"],
                    "unresolved_ids": ["two"],
                }
            ),
            encoding="utf-8",
        )

        import_harness_results(store, path)

        results = {result.instance_id: result for result in store.completed()}
        self.assertTrue(results["one"].resolved)
        self.assertFalse(results["two"].resolved)

    def test_ablation_requires_comparable_complete_official_results(self) -> None:
        stores = {}
        for variant in VARIANT_POLICIES:
            root = self.tmp_root / variant
            store = ResultStore(root, _manifest(["one"], variant=variant))
            result = _result("one", patch="patch", variant=variant)
            result.resolved = variant == "full"
            store.save(result)
            stores[variant] = store

        summary = aggregate_ablation(stores)

        self.assertEqual(summary["full"]["resolve_rate"], 1.0)
        self.assertEqual(summary["baseline"]["resolve_rate"], 0.0)

    def test_partial_official_scoring_returns_null_rates_with_coverage(self) -> None:
        stores = {}
        for variant in VARIANT_POLICIES:
            root = self.tmp_root / f"partial-{variant}"
            store = ResultStore(root, _manifest(["one", "two"], variant=variant))
            result = _result("one", patch="patch", variant=variant)
            result.resolved = True
            result.rejected_patch = "rejected" if variant in {"reviewer", "full"} else None
            store.save(result)
            stores[variant] = store

        summary = aggregate_ablation(stores)

        self.assertIsNone(summary["full"]["resolve_rate"])
        self.assertIsNone(summary["full"]["false_rejection_rate"])
        self.assertEqual(summary["full"]["scored_coverage"], {"scored": 1, "total": 2, "rate": 0.5})


class SwebenchCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_budget_preview_does_not_require_model_credentials(self) -> None:
        dataset = self.tmp_root / "fixture.json"
        dataset.write_text(
            json.dumps(
                [
                    {
                        "instance_id": "one",
                        "problem_statement": "Fix it.",
                        "image": "image/one:latest",
                    }
                ]
            ),
            encoding="utf-8",
        )
        with patch.dict(
            os.environ,
            {"ISSUEPILOT_LLM_API_KEY": "", "ISSUEPILOT_LLM_MODEL": ""},
        ):
            exit_code = main(
                [
                    "run",
                    "--dataset",
                    str(dataset),
                    "--variant",
                    "baseline",
                    "--output",
                    str(self.tmp_root / "run"),
                ]
            )
        self.assertEqual(exit_code, 0)
        self.assertFalse((self.tmp_root / "run").exists())


def _instance(instance_id: str) -> SwebenchInstance:
    return SwebenchInstance(instance_id, "Fix the issue.", f"image/{instance_id}:latest")


def _manifest(
    instance_ids: list[str],
    *,
    variant: str = "baseline",
    model: str = "test/model",
    cost: float = 2.0,
) -> RunManifest:
    return RunManifest(
        schema_version=1,
        dataset=DatasetIdentity("fixture", "a" * 64, "test", "local"),
        variant=variant,  # type: ignore[arg-type]
        model_name=model,
        prompt_sha256="b" * 64,
        instance_ids=instance_ids,
        images={instance_id: f"image/{instance_id}:latest" for instance_id in instance_ids},
        max_cost_per_instance=cost,
    )


def _result(
    instance_id: str,
    *,
    patch: str,
    rejected: str | None = None,
    rejected_resolved: bool | None = None,
    failure: str | None = None,
    cost: float = 0.0,
    calls: int = 0,
    variant: str = "baseline",
) -> InstanceResult:
    return InstanceResult(
        instance_id=instance_id,
        model_name_or_path="test/model",
        model_patch=patch,
        variant=variant,  # type: ignore[arg-type]
        status="success" if failure is None else "failed",
        failure_class=failure,
        engine_exit_status="Submitted",
        model_cost=cost,
        model_calls=calls,
        agent_steps=calls,
        rejected_patch=rejected,
        rejected_resolved=rejected_resolved,
    )


def _state(
    instance_id: str,
    *,
    patch: str = "patch",
    cost: float = 0.0,
    calls: int = 0,
) -> AgentState:
    state = AgentState(instance_id, instance_id, "Fix it", "/testbed", workdir="/testbed")
    state.status = "success"
    state.patch = patch
    state.engine_exit_status = "Submitted"
    state.review_passed = True
    state.model_cost = cost
    state.model_calls = calls
    return state


if __name__ == "__main__":
    unittest.main()
