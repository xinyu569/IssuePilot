from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from issuepilot.core.models import ModelConfig
from issuepilot.core.state import AgentState

try:
    from issuepilot.core.mini_runner import MiniRunPolicy, run_mini
    from issuepilot.engines.mini_engine import MiniEngine
except ModuleNotFoundError:  # pragma: no cover
    # `localization.py` only needs `SwebenchInstance` and `load_instances`.
    # Other SWE-bench evaluation variants require `minisweagent` and are best-effort here.
    MiniRunPolicy = None  # type: ignore[assignment]
    run_mini = None  # type: ignore[assignment]
    MiniEngine = None  # type: ignore[assignment]

Variant = Literal["baseline", "locator", "reviewer", "full"]
FailureClass = Literal["process_error", "engine_exit", "baseline_error", "gate_rejected"]

VARIANT_POLICIES: dict[Variant, Any] = {}
if MiniRunPolicy is not None:  # pragma: no branch
    VARIANT_POLICIES = {
        "baseline": MiniRunPolicy(
            use_locator=False, use_reviewer=False, allow_retry=False, require_tests=False
        ),
        "locator": MiniRunPolicy(
            use_locator=True, use_reviewer=False, allow_retry=False, require_tests=False
        ),
        "reviewer": MiniRunPolicy(
            use_locator=True, use_reviewer=True, allow_retry=False, require_tests=False
        ),
        "full": MiniRunPolicy(use_locator=True, use_reviewer=True, allow_retry=True, require_tests=False),
    }
REDOABLE_FAILURES = frozenset({"process_error", "engine_exit", "baseline_error"})
_HF_REVISION = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class DatasetIdentity:
    name: str
    revision: str
    split: str
    source: Literal["huggingface", "local"]


@dataclass(frozen=True)
class SwebenchInstance:
    instance_id: str
    problem_statement: str
    image: str
    test_command: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunManifest:
    schema_version: int
    dataset: DatasetIdentity
    variant: Variant
    model_name: str
    prompt_sha256: str
    instance_ids: list[str]
    images: dict[str, str]
    max_cost_per_instance: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RunManifest:
        dataset = data.get("dataset")
        if not isinstance(dataset, Mapping):
            raise ValueError("SWE-bench manifest requires dataset identity metadata.")
        return cls(
            schema_version=int(data["schema_version"]),
            dataset=DatasetIdentity(**dataset),
            variant=str(data["variant"]),  # type: ignore[arg-type]
            model_name=str(data["model_name"]),
            prompt_sha256=str(data["prompt_sha256"]),
            instance_ids=[str(item) for item in data["instance_ids"]],
            images={str(key): str(value) for key, value in data["images"].items()},
            max_cost_per_instance=float(data["max_cost_per_instance"]),
        )


@dataclass
class InstanceResult:
    instance_id: str
    model_name_or_path: str
    model_patch: str
    variant: Variant
    status: str
    failure_class: str | None
    engine_exit_status: str
    model_cost: float
    model_calls: int
    agent_steps: int
    resolved: bool | None = None
    rejected_patch: str | None = None
    rejected_resolved: bool | None = None
    rejected_reason: str | None = None
    error: str | None = None
    trajectory: list[dict[str, Any]] = field(default_factory=list)

    def prediction(self, *, rejected: bool = False) -> dict[str, str] | None:
        patch = self.rejected_patch if rejected else self.model_patch
        if rejected and not patch:
            return None
        return {
            "instance_id": self.instance_id,
            "model_name_or_path": self.model_name_or_path,
            "model_patch": patch,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> InstanceResult:
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})


@dataclass(frozen=True)
class BatchRunOutcome:
    results: list[InstanceResult]
    stopped_reason: str | None
    remaining_pending: int


InstanceRunner = Callable[[SwebenchInstance, Variant, float], AgentState]


class ResultStore:
    """Persist per-instance truth and rebuild harness projections atomically."""

    def __init__(self, root: str | Path, manifest: RunManifest) -> None:
        self.root = Path(root)
        self.instances_dir = self.root / "instances"
        self.manifest_path = self.root / "manifest.json"
        self._thread_lock = threading.Lock()
        self.manifest = manifest
        self._cache: dict[str, InstanceResult] = {}
        self.instances_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_manifest(manifest)
        for instance_id in manifest.instance_ids:
            path = self._instance_path(instance_id)
            if path.exists():
                self._cache[instance_id] = InstanceResult.from_dict(
                    json.loads(path.read_text(encoding="utf-8"))
                )

    def _initialize_manifest(self, manifest: RunManifest) -> None:
        expected = manifest.to_dict()
        if self.manifest_path.exists():
            actual = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            if actual != expected:
                raise ValueError("Existing SWE-bench run manifest does not match this invocation.")
            return
        _atomic_json(self.manifest_path, expected)

    @classmethod
    def open(cls, root: str | Path) -> ResultStore:
        manifest_path = Path(root) / "manifest.json"
        if not manifest_path.exists():
            raise ValueError(f"No SWE-bench manifest found in {root}.")
        manifest = RunManifest.from_dict(json.loads(manifest_path.read_text(encoding="utf-8")))
        return cls(root, manifest)

    def load(self, instance_id: str) -> InstanceResult | None:
        return self._cache.get(instance_id)

    def completed(self) -> list[InstanceResult]:
        return [self._cache[instance_id] for instance_id in self.manifest.instance_ids if instance_id in self._cache]

    def save(self, result: InstanceResult) -> None:
        if result.instance_id not in self.manifest.instance_ids:
            raise ValueError(f"Instance {result.instance_id!r} is not in the run manifest.")
        with self._thread_lock:
            with _process_lock(self.root / ".results.lock"):
                _atomic_json(self._instance_path(result.instance_id), asdict(result))
                self._cache[result.instance_id] = result
                _atomic_json(
                    self._instance_path(result.instance_id).with_name("trajectory.json"),
                    result.trajectory,
                )
                rejected_path = self._instance_path(result.instance_id).with_name("rejected_attempt.json")
                if result.rejected_patch:
                    _atomic_json(
                        rejected_path,
                        {
                            "instance_id": result.instance_id,
                            "model_name_or_path": result.model_name_or_path,
                            "model_patch": result.rejected_patch,
                            "reason": result.rejected_reason,
                            "resolved": result.rejected_resolved,
                        },
                    )
                else:
                    rejected_path.unlink(missing_ok=True)
                self._rebuild_projections()

    def _rebuild_projections(self) -> None:
        results = self.completed()
        predictions = [item for result in results if (item := result.prediction()) is not None]
        rejected = [item for result in results if (item := result.prediction(rejected=True)) is not None]
        _atomic_json(self.root / "preds.json", {row["instance_id"]: row for row in predictions})
        _atomic_jsonl(self.root / "predictions.jsonl", predictions)
        _atomic_json(
            self.root / "preds_rejected.json",
            {row["instance_id"]: row for row in rejected},
        )
        _atomic_jsonl(self.root / "predictions_rejected.jsonl", rejected)
        _atomic_json(
            self.root / "status.json",
            {
                "completed": len(results),
                "total": len(self.manifest.instance_ids),
                "cost": round(sum(result.model_cost for result in results), 8),
                "calls": sum(result.model_calls for result in results),
            },
        )

    def _instance_path(self, instance_id: str) -> Path:
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", instance_id)
        suffix = _sha256(instance_id.encode("utf-8"))[:8]
        return self.instances_dir / f"{safe_id}-{suffix}" / "result.json"


class _process_lock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle: Any = None

    def __enter__(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+", encoding="utf-8")
        if os.name != "nt":
            import fcntl

            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX)

    def __exit__(self, *_args: object) -> None:
        if self.handle is not None:
            if os.name != "nt":
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


def resolve_image(record: Mapping[str, Any]) -> str:
    for key in ("image", "image_name", "docker_image"):
        value = str(record.get(key, "")).strip()
        if value:
            return value
    instance_id = str(record["instance_id"])
    normalized = instance_id.replace("__", "_1776_")
    return f"swebench/sweb.eval.x86_64.{normalized}:latest"


def load_instances(
    dataset: str,
    *,
    split: str,
    revision: str | None,
) -> tuple[DatasetIdentity, list[SwebenchInstance]]:
    path = Path(dataset)
    if path.is_file():
        raw = _load_local_records(path)
        identity = DatasetIdentity(
            name=str(path.resolve()),
            revision=_sha256(path.read_bytes()),
            split=split,
            source="local",
        )
    else:
        if revision is None or not _HF_REVISION.fullmatch(revision):
            raise ValueError("Remote datasets require an exact 40-character Hugging Face revision.")
        from datasets import load_dataset

        raw = [dict(item) for item in load_dataset(dataset, split=split, revision=revision)]
        identity = DatasetIdentity(dataset, revision, split, "huggingface")
    return identity, [_instance_from_record(record) for record in raw]


def build_manifest(
    identity: DatasetIdentity,
    instances: Iterable[SwebenchInstance],
    *,
    variant: Variant,
    model_name: str,
    max_cost_per_instance: float,
) -> RunManifest:
    selected = list(instances)
    if max_cost_per_instance <= 0:
        raise ValueError("max_cost_per_instance must be greater than zero.")
    instance_ids = [item.instance_id for item in selected]
    if not instance_ids:
        raise ValueError("At least one SWE-bench instance is required.")
    if len(instance_ids) != len(set(instance_ids)):
        raise ValueError("SWE-bench instance IDs must be unique.")
    prompt = _packaged_prompt_bytes()
    return RunManifest(
        schema_version=1,
        dataset=identity,
        variant=variant,
        model_name=model_name,
        prompt_sha256=_sha256(prompt),
        instance_ids=instance_ids,
        images={item.instance_id: item.image for item in selected},
        max_cost_per_instance=max_cost_per_instance,
    )


def run_batch(
    instances: list[SwebenchInstance],
    store: ResultStore,
    *,
    runner: InstanceRunner,
    workers: int = 1,
    max_total_cost: float | None = None,
    redo_failed: bool = False,
) -> BatchRunOutcome:
    if workers < 1:
        raise ValueError("workers must be at least one.")
    per_instance = store.manifest.max_cost_per_instance
    completed = {result.instance_id: result for result in store.completed()}
    spent = sum(result.model_cost for result in completed.values())
    pending = [
        instance
        for instance in instances
        if _should_run(completed.get(instance.instance_id), redo_failed=redo_failed)
    ]
    futures: dict[Future[InstanceResult], SwebenchInstance] = {}
    reserved = 0.0
    stopped_reason: str | None = None
    with ThreadPoolExecutor(max_workers=workers) as executor:
        while pending or futures:
            while pending and len(futures) < workers:
                if max_total_cost is not None and spent + reserved + per_instance > max_total_cost:
                    break
                instance = pending.pop(0)
                future = executor.submit(
                    _run_one,
                    instance,
                    store.manifest.variant,
                    store.manifest.model_name,
                    per_instance,
                    runner,
                )
                futures[future] = instance
                reserved += per_instance
            if not futures:
                if pending:
                    stopped_reason = "budget_limit"
                break
            done, _ = wait(futures, return_when=FIRST_COMPLETED)
            for future in done:
                futures.pop(future)
                reserved -= per_instance
                result = future.result()
                spent += result.model_cost
                store.save(result)
    outcome = BatchRunOutcome(store.completed(), stopped_reason, len(pending))
    _atomic_json(
        store.root / "run_status.json",
        {
            "stopped_reason": outcome.stopped_reason,
            "remaining_pending": outcome.remaining_pending,
            "completed": len(outcome.results),
            "total": len(store.manifest.instance_ids),
        },
    )
    return outcome


def default_instance_runner(instance: SwebenchInstance, variant: Variant, max_cost: float) -> AgentState:
    config = ModelConfig.from_env()
    engine = MiniEngine(
        config,
        environment="docker",
        environment_options={"image": instance.image, "forward_env": []},
        config_name="swebench.yaml",
    )
    state = AgentState(
        issue_id=instance.instance_id,
        issue_title=_problem_title(instance.problem_statement),
        issue_body=instance.problem_statement,
        repo_path="/testbed",
        workdir="/testbed",
        test_command=instance.test_command,
        reviewer_mode="llm" if VARIANT_POLICIES[variant].use_reviewer else "rule",
        max_retries=3 if VARIANT_POLICIES[variant].allow_retry else 1,
    )
    return run_mini(
        state,
        engine,
        max_cost=max_cost,
        policy=VARIANT_POLICIES[variant],
    )


def import_harness_results(
    store: ResultStore,
    results_path: str | Path,
    *,
    rejected: bool = False,
) -> None:
    verdicts = _load_verdicts(Path(results_path))
    completed = store.completed()
    expected = (
        {result.instance_id for result in completed if result.rejected_patch}
        if rejected
        else {result.instance_id for result in completed}
    )
    if set(verdicts) != expected:
        raise ValueError("Official harness result coverage does not match the prediction set.")
    for result in completed:
        if result.instance_id not in expected:
            continue
        if rejected:
            result.rejected_resolved = verdicts[result.instance_id]
        else:
            result.resolved = verdicts[result.instance_id]
        store.save(result)


def false_rejection_rate(results: Iterable[InstanceResult]) -> float | None:
    rejected = [result for result in results if result.rejected_patch]
    if not rejected:
        return None
    if any(result.rejected_resolved is None for result in rejected):
        return None
    return sum(result.rejected_resolved is True for result in rejected) / len(rejected)


def aggregate_ablation(stores: Mapping[Variant, ResultStore]) -> dict[str, Any]:
    if set(stores) != set(VARIANT_POLICIES):
        raise ValueError("Ablation aggregation requires baseline, locator, reviewer, and full runs.")
    manifests = [store.manifest for store in stores.values()]
    reference = manifests[0]
    for manifest in manifests[1:]:
        if (
            manifest.dataset != reference.dataset
            or manifest.model_name != reference.model_name
            or manifest.prompt_sha256 != reference.prompt_sha256
            or manifest.instance_ids != reference.instance_ids
        ):
            raise ValueError("Ablation manifests are not comparable.")
    output: dict[str, Any] = {}
    for variant, store in stores.items():
        results = store.completed()
        total = len(reference.instance_ids)
        scored = [result for result in results if result.resolved is not None]
        resolved_scored = sum(result.resolved is True for result in scored)
        scoring_complete = len(scored) == total
        rejected = [result for result in results if result.rejected_patch]
        rejected_scored = [result for result in rejected if result.rejected_resolved is not None]
        run_complete = len(results) == total
        output[variant] = {
            "resolved": resolved_scored if scoring_complete else None,
            "resolved_scored": resolved_scored,
            "total": total,
            "completed": len(results),
            "resolve_rate": resolved_scored / total if scoring_complete else None,
            "scored_coverage": _coverage(len(scored), total),
            "false_rejection_rate": (
                false_rejection_rate(results)
                if run_complete and len(rejected_scored) == len(rejected)
                else None
            ),
            "rejected_scored_coverage": _coverage(len(rejected_scored), len(rejected)),
            "model_cost": round(sum(result.model_cost for result in results), 8),
            "model_calls": sum(result.model_calls for result in results),
            "average_cost": (
                round(sum(result.model_cost for result in results) / len(results), 8) if results else None
            ),
            "average_steps": (
                round(sum(result.agent_steps for result in results) / len(results), 3) if results else None
            ),
        }
    return output


def _coverage(scored: int, total: int) -> dict[str, int | float | None]:
    return {
        "scored": scored,
        "total": total,
        "rate": scored / total if total else None,
    }


def _run_one(
    instance: SwebenchInstance,
    variant: Variant,
    model_name: str,
    max_cost: float,
    runner: InstanceRunner,
) -> InstanceResult:
    try:
        state = runner(instance, variant, max_cost)
    except Exception as exc:
        return InstanceResult(
            instance.instance_id,
            model_name,
            "",
            variant,
            "failed",
            "process_error",
            "",
            0.0,
            0,
            0,
            error=f"{type(exc).__name__}: {exc}",
        )
    rejected_attempt = next(
        (
            attempt
            for attempt in state.attempts
            if attempt.failure_type == "review_failed" and attempt.patch
        ),
        None,
    )
    rejected_patch = rejected_attempt.patch if rejected_attempt else None
    rejected_reason = rejected_attempt.review_reason if rejected_attempt else None
    failure_class = _classify_failure(state)
    publishable_patch = state.patch
    if VARIANT_POLICIES[variant].use_reviewer and not state.review_passed:
        publishable_patch = ""
    return InstanceResult(
        instance_id=instance.instance_id,
        model_name_or_path=model_name,
        model_patch=publishable_patch,
        variant=variant,
        status=state.status,
        failure_class=failure_class,
        engine_exit_status=state.engine_exit_status,
        model_cost=state.model_cost,
        model_calls=state.model_calls,
        agent_steps=sum(event.get("node") == "MiniAgentStep" for event in state.trajectory),
        rejected_patch=rejected_patch,
        rejected_reason=rejected_reason,
        error=state.patch_error_detail or None,
        trajectory=state.trajectory,
    )


def _classify_failure(state: AgentState) -> str | None:
    if state.failure_type == "baseline_error":
        return "baseline_error"
    if state.failure_type == "engine_exit":
        return "engine_exit"
    if state.failure_type == "review_failed":
        return "gate_rejected"
    return state.failure_type


def _problem_title(problem_statement: str) -> str:
    first_line = next((line.strip() for line in problem_statement.splitlines() if line.strip()), "")
    return first_line[:200] or "SWE-bench task"


def _should_run(result: InstanceResult | None, *, redo_failed: bool) -> bool:
    if result is None:
        return True
    return redo_failed and result.failure_class in REDOABLE_FAILURES


def _instance_from_record(record: Mapping[str, Any]) -> SwebenchInstance:
    instance_id = str(record["instance_id"])
    statement = str(record.get("problem_statement") or record.get("issue_body") or "")
    if not statement:
        raise ValueError(f"SWE-bench instance {instance_id!r} has no problem statement.")
    return SwebenchInstance(
        instance_id=instance_id,
        problem_statement=statement,
        image=resolve_image(record),
        test_command=str(record["test_command"]) if record.get("test_command") else None,
        metadata=dict(record),
    )


def _load_local_records(path: Path) -> list[dict[str, Any]]:
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = list(data.values())
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise ValueError("Local SWE-bench data must be a JSON list/dict or JSONL records.")
    return data


def _load_verdicts(path: Path) -> dict[str, bool]:
    if path.suffix == ".jsonl":
        records = _load_local_records(path)
        return _verdicts_from_records(records)
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("submitted_ids"), list):
        submitted = {str(item) for item in data["submitted_ids"]}
        resolved = {str(item) for item in data.get("resolved_ids", [])}
        if not resolved <= submitted:
            raise ValueError("Official harness report resolved_ids must be submitted IDs.")
        return {instance_id: instance_id in resolved for instance_id in submitted}
    if isinstance(data, dict) and all(
        isinstance(value, dict) and isinstance(value.get("resolved"), bool)
        for value in data.values()
    ):
        return {str(key): bool(value["resolved"]) for key, value in data.items()}
    records = list(data.values()) if isinstance(data, dict) else data
    if not isinstance(records, list):
        raise ValueError("Unsupported official harness result format.")
    return _verdicts_from_records(records)


def _verdicts_from_records(records: Iterable[Mapping[str, Any]]) -> dict[str, bool]:
    verdicts: dict[str, bool] = {}
    for record in records:
        if not isinstance(record, Mapping):
            raise ValueError("Harness result records must be mappings.")
        instance_id = str(record.get("instance_id") or record.get("id") or "")
        resolved = record.get("resolved")
        if not instance_id or not isinstance(resolved, bool):
            raise ValueError("Harness results require instance_id and boolean resolved fields.")
        verdicts[instance_id] = resolved
    return verdicts


def _packaged_prompt_bytes() -> bytes:
    from importlib.resources import files

    return files("issuepilot.config").joinpath("swebench.yaml").read_bytes()


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _atomic_json(path: Path, data: Any) -> None:
    _atomic_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _atomic_jsonl(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    _atomic_text(path, "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows))


def _atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run resumable IssuePilot SWE-bench ablations.")
    commands = parser.add_subparsers(dest="command", required=True)
    run_parser = commands.add_parser("run", help="Run or resume one ablation variant.")
    run_parser.add_argument("--dataset", default="SWE-bench/SWE-bench_Lite")
    run_parser.add_argument("--revision")
    run_parser.add_argument("--split", default="test")
    run_parser.add_argument("--variant", choices=sorted(VARIANT_POLICIES), required=True)
    run_parser.add_argument("--output", required=True)
    run_parser.add_argument("--workers", type=int, default=1)
    run_parser.add_argument("--instance-id", action="append", dest="instance_ids")
    run_parser.add_argument("--limit", type=int)
    run_parser.add_argument("--max-cost-per-instance", type=float, default=2.0)
    run_parser.add_argument("--max-total-cost", type=float)
    run_parser.add_argument("--confirm-budget", action="store_true")
    run_parser.add_argument("--redo-failed", action="store_true")
    import_parser = commands.add_parser("import-results", help="Import official harness verdicts.")
    import_parser.add_argument("--output", required=True)
    import_parser.add_argument("--results", required=True)
    import_parser.add_argument("--rejected", action="store_true")
    aggregate_parser = commands.add_parser("aggregate", help="Aggregate four comparable variants.")
    for variant in VARIANT_POLICIES:
        aggregate_parser.add_argument(f"--{variant}", required=True)
    args = parser.parse_args(argv)

    if args.command == "import-results":
        store = ResultStore.open(args.output)
        import_harness_results(store, args.results, rejected=args.rejected)
        return 0
    if args.command == "aggregate":
        stores = {variant: ResultStore.open(getattr(args, variant)) for variant in VARIANT_POLICIES}
        print(json.dumps(aggregate_ablation(stores), indent=2, ensure_ascii=False))
        return 0

    if args.max_cost_per_instance <= 0:
        parser.error("--max-cost-per-instance must be greater than zero.")
    if args.max_total_cost is not None and args.max_total_cost <= 0:
        parser.error("--max-total-cost must be greater than zero.")
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be greater than zero.")
    identity, instances = load_instances(args.dataset, split=args.split, revision=args.revision)
    if args.instance_ids:
        wanted = set(args.instance_ids)
        instances = [instance for instance in instances if instance.instance_id in wanted]
        found = {instance.instance_id for instance in instances}
        if found != wanted:
            parser.error(f"Unknown instance IDs: {', '.join(sorted(wanted - found))}")
    if args.limit is not None:
        instances = instances[: args.limit]
    if not instances:
        parser.error("No SWE-bench instances were selected.")
    estimate = len(instances) * args.max_cost_per_instance
    print(
        json.dumps(
            {
                "instances": len(instances),
                "worst_case_cost": estimate,
                "max_total_cost": args.max_total_cost,
                "variant": args.variant,
            },
            indent=2,
        )
    )
    if not args.confirm_budget:
        print("Budget preview only; pass --confirm-budget to start model-backed work.")
        return 0
    if args.max_total_cost is None:
        parser.error("--confirm-budget requires an explicit --max-total-cost safety ceiling.")
    config = ModelConfig.from_env()
    manifest = build_manifest(
        identity,
        instances,
        variant=args.variant,
        model_name=config.model_name,
        max_cost_per_instance=args.max_cost_per_instance,
    )
    store = ResultStore(args.output, manifest)
    outcome = run_batch(
        instances,
        store,
        runner=default_instance_runner,
        workers=args.workers,
        max_total_cost=args.max_total_cost,
        redo_failed=args.redo_failed,
    )
    print(
        json.dumps(
            {
                "completed": len(outcome.results),
                "remaining_pending": outcome.remaining_pending,
                "stopped_reason": outcome.stopped_reason,
                "output": str(Path(args.output).resolve()),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
