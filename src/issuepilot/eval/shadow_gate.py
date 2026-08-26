"""Score the Reviewer gate as a classifier over published SWE-bench submissions.

Every prediction in https://github.com/SWE-bench/experiments ships with the patch a
real system produced and the verdict the official harness gave it. Replaying the gate
over those pairs measures the gate itself at full dataset size, without running an
agent, a Docker image, or the harness.

The submission's ``test_output.txt`` is the harness running the FAIL_TO_PASS tests, so
it is the label. It is never read into the gate's evidence, and the gate runs with
``require_tests=False``, matching the SWE-bench variants that have no portable local
test command.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from issuepilot.agents.planner import planner
from issuepilot.agents.reviewer import reviewer
from issuepilot.core.models import LLMClient, ModelConfig
from issuepilot.core.state import AgentState, ReviewerMode
from issuepilot.eval.common import (
    atomic_json,
    atomic_jsonl,
    changed_files_from_patch,
    load_project_dotenv,
    ratio,
    read_jsonl,
    wilson_interval,
)
from issuepilot.eval.swebench import DatasetIdentity, SwebenchInstance, load_instances

GATE_ERROR_TYPES = frozenset({"llm_configuration_error"})


@dataclass(frozen=True)
class ShadowCase:
    instance_id: str
    problem_statement: str
    patch: str
    changed_files: list[str]
    resolved: bool


@dataclass
class GateDecision:
    instance_id: str
    review_passed: bool
    resolved: bool
    review_reason: str
    failure_type: str | None
    parse_ok: bool
    parse_error: str | None
    model_cost: float
    model_calls: int

    @property
    def usable(self) -> bool:
        """Whether this decision reflects a gate judgement rather than a call failure."""

        return self.parse_ok and self.failure_type not in GATE_ERROR_TYPES


@dataclass(frozen=True)
class SubmissionRecord:
    instance_id: str
    patch: str
    resolved: bool


def load_submission(submission_dir: str | Path) -> list[SubmissionRecord]:
    """Read patches and official verdicts out of one ``evaluation/<split>/<run>`` folder.

    Accepts the original ``logs/<id>/{patch.diff,report.json}`` layout, or the
    post-2024 layout that keeps ``all_preds.jsonl`` plus ``results/results.json``
    in git while the bulky logs live on S3.
    """

    root = Path(submission_dir)
    logs_dir = root / "logs"
    if logs_dir.is_dir():
        records = _records_from_logs(logs_dir)
        if records:
            return records
    preds_path = root / "all_preds.jsonl"
    results_path = root / "results" / "results.json"
    if preds_path.is_file() and results_path.is_file():
        records = _records_from_preds(preds_path, results_path)
        if records:
            return records
    raise ValueError(
        f"No scored predictions found under {root}. Expected logs/<id>/patch.diff "
        "or all_preds.jsonl plus results/results.json."
    )


def _records_from_logs(logs_dir: Path) -> list[SubmissionRecord]:
    records: list[SubmissionRecord] = []
    for instance_dir in sorted(path for path in logs_dir.iterdir() if path.is_dir()):
        patch_path = instance_dir / "patch.diff"
        report_path = instance_dir / "report.json"
        if not patch_path.exists() or not report_path.exists():
            continue
        patch = patch_path.read_text(encoding="utf-8", errors="ignore")
        if not patch.strip():
            continue
        report = json.loads(report_path.read_text(encoding="utf-8"))
        records.append(
            SubmissionRecord(
                instance_id=instance_dir.name,
                patch=patch,
                resolved=_resolved_from_report(report, instance_dir.name),
            )
        )
    return records


def _records_from_preds(preds_path: Path, results_path: Path) -> list[SubmissionRecord]:
    summary = json.loads(results_path.read_text(encoding="utf-8"))
    if not isinstance(summary, Mapping) or "resolved" not in summary:
        raise ValueError(f"{results_path} does not contain a resolved instance list.")
    resolved_ids = {str(item) for item in summary["resolved"]}
    records: list[SubmissionRecord] = []
    for line in preds_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        patch = str(row.get("model_patch") or "")
        if not patch.strip():
            continue
        instance_id = str(row["instance_id"])
        records.append(
            SubmissionRecord(
                instance_id=instance_id,
                patch=patch,
                resolved=instance_id in resolved_ids,
            )
        )
    return records


def build_cases(
    records: Iterable[SubmissionRecord],
    instances: Iterable[SwebenchInstance],
) -> list[ShadowCase]:
    statements = {instance.instance_id: instance.problem_statement for instance in instances}
    cases: list[ShadowCase] = []
    for record in records:
        statement = statements.get(record.instance_id)
        if not statement:
            continue
        changed = changed_files_from_patch(record.patch)
        if not changed:
            continue
        cases.append(
            ShadowCase(
                instance_id=record.instance_id,
                problem_statement=statement,
                patch=record.patch,
                changed_files=changed,
                resolved=record.resolved,
            )
        )
    if not cases:
        raise ValueError("No submission prediction matched an instance in the dataset.")
    return cases


def judge_case(case: ShadowCase, *, reviewer_mode: ReviewerMode, config: ModelConfig | None) -> GateDecision:
    client = LLMClient(config) if reviewer_mode == "llm" else None
    state = _gate_state(case, reviewer_mode=reviewer_mode)
    state = reviewer(state, llm_client=client, require_tests=False)
    return GateDecision(
        instance_id=case.instance_id,
        review_passed=state.review_passed,
        resolved=case.resolved,
        review_reason=state.review_reason,
        failure_type=state.failure_type,
        parse_ok=state.reviewer_parse_success,
        parse_error=state.reviewer_parse_error,
        model_cost=client.cost if client else 0.0,
        model_calls=client.n_calls if client else 0,
    )


def run_shadow_gate(
    cases: Sequence[ShadowCase],
    output_dir: str | Path,
    *,
    reviewer_mode: ReviewerMode = "llm",
    workers: int = 1,
    resume: bool = True,
) -> list[GateDecision]:
    if workers < 1:
        raise ValueError("workers must be at least one.")
    root = Path(output_dir)
    decisions_path = root / "decisions.jsonl"
    done = {row["instance_id"]: GateDecision(**row) for row in read_jsonl(decisions_path)} if resume else {}
    pending = [case for case in cases if case.instance_id not in done]
    config = ModelConfig.from_env() if reviewer_mode == "llm" and pending else None

    decisions = dict(done)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for decision in executor.map(
            lambda case: judge_case(case, reviewer_mode=reviewer_mode, config=config),
            pending,
        ):
            decisions[decision.instance_id] = decision
            atomic_jsonl(decisions_path, [asdict(item) for item in _ordered(cases, decisions)])

    ordered = _ordered(cases, decisions)
    atomic_json(root / "metrics.json", gate_metrics(ordered))
    return ordered


def _ordered(cases: Sequence[ShadowCase], decisions: Mapping[str, GateDecision]) -> list[GateDecision]:
    return [decisions[case.instance_id] for case in cases if case.instance_id in decisions]


def gate_metrics(decisions: Iterable[GateDecision]) -> dict[str, Any]:
    """Contingency metrics for the gate, treating "reject" as the positive prediction."""

    everything = list(decisions)
    usable = [decision for decision in everything if decision.usable]
    true_block = sum(not d.review_passed and not d.resolved for d in usable)
    false_rejection = sum(not d.review_passed and d.resolved for d in usable)
    missed_bad = sum(d.review_passed and not d.resolved for d in usable)
    true_accept = sum(d.review_passed and d.resolved for d in usable)
    accepted = true_accept + missed_bad
    rejected = true_block + false_rejection
    resolved_total = true_accept + false_rejection
    return {
        "cases": len(everything),
        "scored_cases": len(usable),
        "gate_errors": len(everything) - len(usable),
        "resolved": resolved_total,
        "resolve_rate_before_gate": ratio(resolved_total, len(usable)),
        "accepted": accepted,
        "rejected": rejected,
        "true_block": true_block,
        "false_rejection": false_rejection,
        "missed_bad": missed_bad,
        "true_accept": true_accept,
        "false_rejection_rate": ratio(false_rejection, rejected),
        "block_recall": ratio(true_block, true_block + missed_bad),
        "accepted_precision": ratio(true_accept, accepted),
        "accepted_precision_ci95": wilson_interval(true_accept, accepted),
        "precision_lift": _lift(ratio(true_accept, accepted), ratio(resolved_total, len(usable))),
        "yield": ratio(accepted, len(usable)),
        "model_cost": round(sum(d.model_cost for d in everything), 8),
        "model_calls": sum(d.model_calls for d in everything),
    }


def _lift(after: float | None, before: float | None) -> float | None:
    if after is None or before is None:
        return None
    return round(after - before, 6)


def _gate_state(case: ShadowCase, *, reviewer_mode: ReviewerMode) -> AgentState:
    state = AgentState(
        issue_id=case.instance_id,
        issue_title="",
        issue_body=case.problem_statement,
        repo_path="/testbed",
        reviewer_mode=reviewer_mode,
    )
    state = planner(state)
    state.patch = case.patch
    state.changed_files = list(case.changed_files)
    state.patch_apply_ok = True
    state.test_passed = False
    return state


def _resolved_from_report(report: Any, instance_id: str) -> bool:
    payload = report
    if isinstance(report, Mapping) and instance_id in report:
        payload = report[instance_id]
    if not isinstance(payload, Mapping):
        raise ValueError(f"Unrecognised report.json layout for {instance_id}.")
    return bool(payload.get("resolved", False))


def _summary_lines(metrics: Mapping[str, Any], identity: DatasetIdentity, submission: str) -> list[str]:
    return [
        f"submission: {submission}",
        f"dataset: {identity.name}@{identity.revision} [{identity.split}]",
        f"scored cases: {metrics['scored_cases']} (gate errors excluded: {metrics['gate_errors']})",
        f"resolve rate before gate: {_percent(metrics['resolve_rate_before_gate'])}",
        f"accepted precision after gate: {_percent(metrics['accepted_precision'])} "
        f"ci95 {metrics['accepted_precision_ci95']}",
        f"precision lift: {_percent(metrics['precision_lift'])}",
        f"yield (kept share): {_percent(metrics['yield'])}",
        f"false rejection rate: {_percent(metrics['false_rejection_rate'])}",
        f"block recall: {_percent(metrics['block_recall'])}",
        f"model cost: {metrics['model_cost']} over {metrics['model_calls']} calls",
    ]


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score the Reviewer gate against published SWE-bench predictions.")
    parser.add_argument("--submission", required=True, help="Path to evaluation/<split>/<date>_<model>.")
    parser.add_argument("--dataset", required=True, help="Hugging Face dataset name or a local JSON/JSONL file.")
    parser.add_argument("--split", default="test")
    parser.add_argument("--revision", default=None, help="Required 40-character commit SHA for remote datasets.")
    parser.add_argument("--output", required=True)
    parser.add_argument("--reviewer-mode", choices=["llm", "rule"], default="llm")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--limit", type=int, default=None, help="Score only the first N matched cases.")
    parser.add_argument("--redo", action="store_true", help="Ignore decisions already on disk.")
    parser.add_argument("--estimate-only", action="store_true", help="Report the case count and exit.")
    args = parser.parse_args(argv)
    load_project_dotenv()

    identity, instances = load_instances(args.dataset, split=args.split, revision=args.revision)
    cases = build_cases(load_submission(args.submission), instances)
    if args.limit is not None:
        cases = cases[: args.limit]

    if args.estimate_only:
        print(f"{len(cases)} cases matched; {args.reviewer_mode} mode issues one model call per case.")
        return 0

    decisions = run_shadow_gate(
        cases,
        args.output,
        reviewer_mode=args.reviewer_mode,
        workers=args.workers,
        resume=not args.redo,
    )
    metrics = gate_metrics(decisions)
    atomic_json(
        Path(args.output) / "run.json",
        {
            "submission": str(args.submission),
            "dataset": asdict(identity),
            "reviewer_mode": args.reviewer_mode,
            "metrics": metrics,
        },
    )
    print("\n".join(_summary_lines(metrics, identity, str(args.submission))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
