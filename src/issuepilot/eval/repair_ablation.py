from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.eval.llm_smoke_suite import run_llm_smoke_suite


def run_repair_ablation(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_repair_ablation",
    task_ids: list[str] | None = None,
    max_retries: int = 1,
) -> Path:
    run_dir = Path(reports_root) / f"repair_ablation_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for enabled in (False, True):
        label = "repair_on" if enabled else "repair_off"
        report_dir = run_llm_smoke_suite(
            tasks_path=tasks_path,
            reports_root=run_dir / label,
            work_root=Path(work_root) / label,
            task_ids=task_ids,
            max_retries=max_retries,
            patch_repair_enabled=enabled,
        )
        summary = _read_json(report_dir / "summary.json")
        rows.append(
            {
                "variant": label,
                "patch_repair_enabled": enabled,
                "report_dir": str(report_dir),
                **summary,
            }
        )

    _write_json(run_dir / "summary.json", {"variants": rows})
    (run_dir / "summary.md").write_text(_render_summary(rows), encoding="utf-8")
    return run_dir.resolve()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _render_summary(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# IssuePilot Patch Repair Ablation",
        "",
        "| Variant | Success | Apply | Tests | Repair Rate | Exact Contract | Report |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| `{row['variant']}` | `{row['success_rate']}` | `{row['patch_apply_rate']}` | "
            f"`{row['test_pass_rate']}` | `{row['patch_repair_rate']}` | "
            f"`{row['exact_contract_rate']}` | `{row['report_dir']}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare LLM smoke suite results with patch repair off vs on.")
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_repair_ablation")
    parser.add_argument("--task-ids", nargs="*", default=None)
    parser.add_argument("--max-retries", type=int, default=1)
    args = parser.parse_args(argv)

    report_dir = run_repair_ablation(
        tasks_path=args.tasks,
        reports_root=args.reports_root,
        work_root=args.work_root,
        task_ids=args.task_ids,
        max_retries=args.max_retries,
    )
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
