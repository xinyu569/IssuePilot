from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from issuepilot.eval.llm_smoke_suite import run_llm_smoke_suite


def run_reviewer_ablation(
    tasks_path: str | Path = "benchmark/tasks",
    reports_root: str | Path = "reports",
    work_root: str | Path = ".tmp_reviewer_ablation",
    task_ids: list[str] | None = None,
    max_retries: int = 1,
    patch_repair_enabled: bool = True,
) -> Path:
    run_dir = Path(reports_root) / f"reviewer_ablation_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for mode in ("rule", "llm"):
        label = f"reviewer_{mode}"
        report_dir = run_llm_smoke_suite(
            tasks_path=tasks_path,
            reports_root=run_dir / label,
            work_root=Path(work_root) / label,
            task_ids=task_ids,
            max_retries=max_retries,
            patch_repair_enabled=patch_repair_enabled,
            reviewer_mode=mode,  # type: ignore[arg-type]
        )
        summary = _read_json(report_dir / "summary.json")
        rows.append(
            {
                "variant": label,
                "reviewer_mode": mode,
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
        "# IssuePilot Reviewer Ablation",
        "",
        "| Variant | Success | Review Pass | Reviewer Parse | Apply | Tests | Report |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            f"| `{row['variant']}` | `{row['success_rate']}` | `{row['review_pass_rate']}` | "
            f"`{row['reviewer_parse_success_rate']}` | `{row['patch_apply_rate']}` | "
            f"`{row['test_pass_rate']}` | `{row['report_dir']}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare rule-based Reviewer vs LLM-backed Reviewer.")
    parser.add_argument("--tasks", default="benchmark/tasks")
    parser.add_argument("--reports-root", default="reports")
    parser.add_argument("--work-root", default=".tmp_reviewer_ablation")
    parser.add_argument("--task-ids", nargs="*", default=None)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--disable-patch-repair", action="store_true")
    args = parser.parse_args(argv)

    report_dir = run_reviewer_ablation(
        tasks_path=args.tasks,
        reports_root=args.reports_root,
        work_root=args.work_root,
        task_ids=args.task_ids,
        max_retries=args.max_retries,
        patch_repair_enabled=not args.disable_patch_repair,
    )
    print(json.dumps({"report_dir": str(report_dir)}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
