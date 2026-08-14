from __future__ import annotations

from collections import Counter
from typing import Any


def task_metrics(
    state_metrics: dict[str, Any], ground_truth_files: list[str], candidate_files: list[str]
) -> dict[str, Any]:
    ground_truth = set(ground_truth_files)
    candidates = set(candidate_files)
    root_cause_file = candidate_files[0] if candidate_files else None
    return {
        **state_metrics,
        "root_cause_file_hit": bool(ground_truth and ground_truth.intersection(candidates)),
        "top1_root_cause_correct": bool(root_cause_file and root_cause_file in ground_truth),
    }


def expected_outcome_matched(row: dict[str, Any]) -> bool:
    expected = str(row.get("expected_outcome") or "pass")
    if expected == "pass":
        return bool(row.get("success"))
    if expected == "fail":
        expected_failure = row.get("expected_failure_type")
        if expected_failure:
            return (not row.get("success")) and row.get("failure_type") == expected_failure
        return not row.get("success")
    return False


def aggregate_metrics(task_rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(task_rows)
    if total == 0:
        return {
            "task_count": 0,
            "failure_distribution": {},
        }

    failures = Counter(str(row.get("failure_type") or "none") for row in task_rows)
    return {
        "task_count": total,
        "patch_generation_rate": _rate(task_rows, "patch_generated"),
        "patch_apply_rate": _rate(task_rows, "patch_apply_ok"),
        "test_pass_rate": _rate(task_rows, "test_passed"),
        "review_pass_rate": _rate(task_rows, "review_passed"),
        "task_success_rate": _rate(task_rows, "success"),
        "expected_outcome_match_rate": round(
            sum(1 for row in task_rows if expected_outcome_matched(row)) / total,
            3,
        ),
        "root_cause_file_hit_rate": _rate(task_rows, "root_cause_file_hit"),
        "top1_root_cause_accuracy": _rate(task_rows, "top1_root_cause_correct"),
        "average_retry_count": round(sum(int(row.get("retry_count", 0)) for row in task_rows) / total, 3),
        "average_runtime_sec": round(sum(float(row.get("runtime_sec", 0.0)) for row in task_rows) / total, 3),
        "failure_distribution": dict(sorted(failures.items())),
        "by_difficulty": _grouped_metrics(task_rows, "difficulty"),
        "by_task_type": _grouped_metrics(task_rows, "task_type"),
        "by_source_kind": _grouped_metrics(task_rows, "source_kind"),
    }


def _rate(rows: list[dict[str, Any]], key: str) -> float:
    return round(sum(1 for row in rows if row.get(key)) / len(rows), 3)


def _grouped_metrics(rows: list[dict[str, Any]], group_key: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row.get(group_key) or "unknown"), []).append(row)

    grouped: dict[str, dict[str, Any]] = {}
    for key, group_rows in sorted(groups.items()):
        grouped[key] = {
            "task_count": len(group_rows),
            "task_success_rate": _rate(group_rows, "success"),
            "expected_outcome_match_rate": round(
                sum(1 for row in group_rows if expected_outcome_matched(row)) / len(group_rows),
                3,
            ),
            "patch_apply_rate": _rate(group_rows, "patch_apply_ok"),
            "test_pass_rate": _rate(group_rows, "test_passed"),
            "review_pass_rate": _rate(group_rows, "review_passed"),
            "root_cause_file_hit_rate": _rate(group_rows, "root_cause_file_hit"),
            "top1_root_cause_accuracy": _rate(group_rows, "top1_root_cause_correct"),
        }
    return grouped
