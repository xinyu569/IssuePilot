from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.eval.benchmark import run_benchmark

LOCATOR_MODES = ["keyword_only", "keyword_symbol", "full"]


def run_ablation(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_ablation",
) -> Path:
    root = Path(reports_root) / f"ablation_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    root.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for mode in LOCATOR_MODES:
        mode_report_dir = run_benchmark(
            tasks_path=tasks_path,
            reports_root=root,
            work_root=Path(work_root) / mode,
            locator_mode=mode,
        )
        metrics = _read_json(mode_report_dir / "metrics.json")
        rows.append(
            {
                "locator_mode": mode,
                "report_dir": str(mode_report_dir),
                "task_success_rate": metrics["task_success_rate"],
                "root_cause_file_hit_rate": metrics["root_cause_file_hit_rate"],
                "top1_root_cause_accuracy": metrics["top1_root_cause_accuracy"],
                "expected_outcome_match_rate": metrics["expected_outcome_match_rate"],
            }
        )

    _write_json(root / "metrics.json", {"runs": rows})
    (root / "summary.md").write_text(_render_summary(rows), encoding="utf-8")
    return root.resolve()


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _render_summary(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# IssuePilot Locator Ablation",
        "",
        "| Locator Mode | Task Success | Root Cause Hit | Top-1 Root Cause | Expected Outcome Match |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| `{row['locator_mode']}` | `{row['task_success_rate']}` | `{row['root_cause_file_hit_rate']}` | "
            f"`{row['top1_root_cause_accuracy']}` | `{row['expected_outcome_match_rate']}` |"
        )

    best = max(rows, key=lambda item: item["top1_root_cause_accuracy"]) if rows else None
    if best:
        lines.extend(
            [
                "",
                "## Notes",
                "",
                f"- Best top-1 root-cause accuracy: `{best['locator_mode']}` at `{best['top1_root_cause_accuracy']}`.",
                (
                    "- Patch files are fixed in this MVP benchmark, so locator ablation mainly evaluates "
                    "localization quality."
                ),
            ]
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run IssuePilot locator ablation experiments.")
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_ablation")
    args = parser.parse_args(argv)

    report_dir = run_ablation(args.tasks, args.reports_root, args.work_root)
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
