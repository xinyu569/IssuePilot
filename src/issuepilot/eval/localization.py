"""Score Planner + Locator against SWE-bench gold patches.

The gold ``patch`` field names the files a correct fix must touch, so file-level
localization can be measured exactly, with no model calls and no Docker. Repositories
are read from a host checkout at each instance's ``base_commit``.
"""

from __future__ import annotations

import argparse
import subprocess
import threading
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from issuepilot.agents.locator import locator
from issuepilot.agents.planner import planner
from issuepilot.core.state import AgentState
from issuepilot.eval.common import (
    atomic_json,
    atomic_jsonl,
    changed_files_from_patch,
    ratio,
    read_jsonl,
    wilson_interval,
)
from issuepilot.eval.swebench import SwebenchInstance, load_instances
from issuepilot.search.file_access import HostFileAccess, _is_text_path
from issuepilot.search.hybrid_search import hybrid_search

RANKS = (1, 3, 5, 10)
DIAGNOSTIC_RANKS = (5, 10, 20, 30, 50)


@dataclass(frozen=True)
class LocalizationCase:
    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    gold_files: list[str]


@dataclass
class LocalizationResult:
    instance_id: str
    gold_files: list[str]
    reachable_gold_files: list[str]
    candidates: list[str]
    keywords: list[str]
    first_hit_rank: int | None
    error: str | None = None


def build_cases(instances: Iterable[SwebenchInstance]) -> list[LocalizationCase]:
    cases: list[LocalizationCase] = []
    for instance in instances:
        record = instance.metadata
        gold_files = changed_files_from_patch(str(record.get("patch") or ""))
        repo = str(record.get("repo") or "")
        base_commit = str(record.get("base_commit") or "")
        if not gold_files or not repo or not base_commit:
            continue
        cases.append(
            LocalizationCase(
                instance_id=instance.instance_id,
                repo=repo,
                base_commit=base_commit,
                problem_statement=instance.problem_statement,
                gold_files=gold_files,
            )
        )
    if not cases:
        raise ValueError("No instance carried a gold patch, repo, and base_commit.")
    return cases


def repo_dir(repos_root: str | Path, repo: str) -> Path:
    return Path(repos_root) / repo.replace("/", "__")


def ensure_checkout(repos_root: str | Path, repo: str, base_commit: str, *, clone: bool = False) -> Path:
    target = repo_dir(repos_root, repo)
    if not (target / ".git").is_dir():
        if not clone:
            raise FileNotFoundError(
                f"{target} is not a git checkout. Clone it first or pass --clone: "
                f"git clone https://github.com/{repo}.git {target}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        _git(target.parent, "clone", "--quiet", f"https://github.com/{repo}.git", target.name)
    _git(target, "checkout", "--quiet", "--force", base_commit)
    _git(target, "clean", "-qxdf")
    return target


class GitIndexedFileAccess:
    """Host checkout reader that lists tracked files instead of walking the tree."""

    def __init__(self, repo_path: str | Path) -> None:
        self.repo_path = Path(repo_path)
        self._files: list[str] | None = None

    def list_files(self) -> list[str]:
        if self._files is None:
            listed = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=self.repo_path,
                check=True,
                capture_output=True,
            ).stdout.split(b"\0")
            self._files = sorted(
                path.decode("utf-8", errors="ignore")
                for path in listed
                if path and _is_text_path(path.decode("utf-8", errors="ignore"))
            )
        return list(self._files)

    def read_text(self, rel_path: str) -> str:
        return HostFileAccess(self.repo_path).read_text(rel_path)


def locate(case: LocalizationCase, repo_path: str | Path) -> LocalizationResult:
    root = Path(repo_path)
    access = GitIndexedFileAccess(root) if (root / ".git").exists() else HostFileAccess(root)
    reachable = sorted(set(case.gold_files) & set(access.list_files()))
    state = AgentState(
        issue_id=case.instance_id,
        issue_title="",
        issue_body=case.problem_statement,
        repo_path=str(repo_path),
    )
    planned = planner(state)
    strategy = getattr(planned, "_localization_strategy", "lite-gated")
    if strategy == "lite-mentions":
        results = hybrid_search(
            access,
            planned.keywords,
            limit=12,
            mode=planned.locator_mode,
            mentioned_paths=planned.mentioned_paths,
        )
        planned.candidate_files = [row.file for row in results]
    else:
        planned = locator(planned, file_access=access)
    gold = set(case.gold_files)
    first_hit = next((index + 1 for index, path in enumerate(planned.candidate_files) if path in gold), None)
    return LocalizationResult(
        instance_id=case.instance_id,
        gold_files=list(case.gold_files),
        reachable_gold_files=reachable,
        candidates=list(planned.candidate_files),
        keywords=list(planned.keywords),
        first_hit_rank=first_hit,
    )


def run_localization(
    cases: Sequence[LocalizationCase],
    repos_root: str | Path,
    output_dir: str | Path,
    *,
    clone: bool = False,
    workers: int = 1,
    resume: bool = True,
    locator_strategy: str = "lite-gated",
    candidate_limit: int = 12,
) -> list[LocalizationResult]:
    if workers < 1:
        raise ValueError("workers must be at least one.")
    root = Path(output_dir)
    results_path = root / "localization.jsonl"
    done = (
        {row["instance_id"]: LocalizationResult(**row) for row in read_jsonl(results_path)}
        if resume
        else {}
    )
    pending = [
        case
        for case in cases
        if case.instance_id not in done or done[case.instance_id].error
    ]

    def _run_case(case: LocalizationCase) -> LocalizationResult:
        lock = _checkout_lock(repos_root, case.repo)
        try:
            with lock:
                checkout = ensure_checkout(repos_root, case.repo, case.base_commit, clone=clone)
            return locate_with_strategy(
                case,
                checkout,
                locator_strategy=locator_strategy,
                candidate_limit=candidate_limit,
            )
        except (OSError, subprocess.CalledProcessError) as exc:
            return LocalizationResult(
                instance_id=case.instance_id,
                gold_files=list(case.gold_files),
                reachable_gold_files=[],
                candidates=[],
                keywords=[],
                first_hit_rank=None,
                error=f"{type(exc).__name__}: {exc}",
            )

    completed = dict(done)
    worker_count = min(workers, max(len(pending), 1))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = [executor.submit(_run_case, case) for case in pending]
        for future in as_completed(futures):
            result = future.result()
            completed[result.instance_id] = result
            ordered = [completed[case.instance_id] for case in cases if case.instance_id in completed]
            atomic_jsonl(results_path, [asdict(item) for item in ordered])
            atomic_json(
                root / "metrics.json",
                localization_metrics(ordered, ranks=_report_ranks(candidate_limit)),
            )

    ordered = [completed[case.instance_id] for case in cases if case.instance_id in completed]
    atomic_jsonl(results_path, [asdict(result) for result in ordered])
    atomic_json(
        root / "metrics.json",
        localization_metrics(ordered, ranks=_report_ranks(candidate_limit)),
    )
    return ordered


def _report_ranks(candidate_limit: int) -> tuple[int, ...]:
    ranks = sorted({*RANKS, *DIAGNOSTIC_RANKS})
    filtered = tuple(rank for rank in ranks if rank <= candidate_limit)
    return filtered or RANKS


def localization_metrics(
    results: Iterable[LocalizationResult],
    *,
    ranks: Sequence[int] | None = None,
) -> dict[str, Any]:
    everything = list(results)
    scored = [result for result in everything if result.error is None]
    reachable = [result for result in scored if result.reachable_gold_files]
    report_ranks = tuple(ranks or RANKS)
    metrics: dict[str, Any] = {
        "instances": len(everything),
        "scored": len(scored),
        "errors": len(everything) - len(scored),
        "unreachable_gold_only": len(scored) - len(reachable),
        "mean_reciprocal_rank": _mrr(reachable),
    }
    for rank in report_ranks:
        any_hit = sum(_any_hit(result, rank) for result in reachable)
        all_hit = sum(_all_hit(result, rank) for result in reachable)
        found = sum(len(set(result.reachable_gold_files) & set(result.candidates[:rank])) for result in reachable)
        total_gold = sum(len(result.reachable_gold_files) for result in reachable)
        metrics[f"any_hit@{rank}"] = ratio(any_hit, len(reachable))
        metrics[f"any_hit@{rank}_ci95"] = wilson_interval(any_hit, len(reachable))
        metrics[f"all_hit@{rank}"] = ratio(all_hit, len(reachable))
        metrics[f"file_recall@{rank}"] = ratio(found, total_gold)
    return metrics


def _any_hit(result: LocalizationResult, rank: int) -> bool:
    return bool(set(result.reachable_gold_files) & set(result.candidates[:rank]))


def _all_hit(result: LocalizationResult, rank: int) -> bool:
    return set(result.reachable_gold_files).issubset(set(result.candidates[:rank]))


def _mrr(results: Sequence[LocalizationResult]) -> float | None:
    if not results:
        return None
    return round(sum(1 / r.first_hit_rank for r in results if r.first_hit_rank) / len(results), 6)


def locate_with_strategy(
    case: LocalizationCase,
    repo_path: str | Path,
    *,
    locator_strategy: str,
    candidate_limit: int = 12,
) -> LocalizationResult:
    state = AgentState(
        issue_id=case.instance_id,
        issue_title="",
        issue_body=case.problem_statement,
        repo_path=str(repo_path),
    )
    setattr(state, "_localization_strategy", locator_strategy)
    planned = planner(state)
    setattr(planned, "_localization_strategy", locator_strategy)
    root = Path(repo_path)
    access = GitIndexedFileAccess(root) if (root / ".git").exists() else HostFileAccess(root)
    reachable = sorted(set(case.gold_files) & set(access.list_files()))
    if locator_strategy == "lite-mentions":
        results = hybrid_search(
            access,
            planned.keywords,
            limit=candidate_limit,
            mode=planned.locator_mode,
            mentioned_paths=planned.mentioned_paths,
        )
        planned.candidate_files = [row.file for row in results]
    else:
        planned = locator(planned, file_access=access)
    gold = set(case.gold_files)
    first_hit = next((index + 1 for index, path in enumerate(planned.candidate_files) if path in gold), None)
    return LocalizationResult(
        instance_id=case.instance_id,
        gold_files=list(case.gold_files),
        reachable_gold_files=reachable,
        candidates=list(planned.candidate_files),
        keywords=list(planned.keywords),
        first_hit_rank=first_hit,
    )


def _checkout_lock(repos_root: str | Path, repo: str) -> threading.Lock:
    key = (str(repos_root), repo)
    if not hasattr(_checkout_lock, "_locks"):
        _checkout_lock._locks = {}
        _checkout_lock._guard = threading.Lock()
    with _checkout_lock._guard:
        if key not in _checkout_lock._locks:
            _checkout_lock._locks[key] = threading.Lock()
        return _checkout_lock._locks[key]


def _git(cwd: str | Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
        timeout=1800,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure Locator file-level accuracy against SWE-bench gold patches.")
    parser.add_argument("--dataset", required=True, help="Hugging Face dataset name or a local JSON/JSONL file.")
    parser.add_argument("--split", default="test")
    parser.add_argument("--revision", default=None, help="Required 40-character commit SHA for remote datasets.")
    parser.add_argument("--repos-root", required=True, help="Directory holding one checkout per repository.")
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--clone", action="store_true", help="Clone repositories that are missing.")
    parser.add_argument("--workers", type=int, default=4, help="Repositories processed in parallel.")
    parser.add_argument("--redo", action="store_true", help="Ignore localization results already on disk.")
    parser.add_argument("--locator-strategy", choices=["lite-mentions", "lite-gated"], default="lite-gated")
    parser.add_argument(
        "--candidate-limit",
        type=int,
        default=12,
        help="How many lexical candidates to retain (mentions strategy only).",
    )
    args = parser.parse_args(argv)

    identity, instances = load_instances(args.dataset, split=args.split, revision=args.revision)
    cases = build_cases(instances)
    if args.limit is not None:
        cases = cases[: args.limit]

    results = run_localization(
        cases,
        args.repos_root,
        args.output,
        clone=args.clone,
        workers=args.workers,
        resume=not args.redo,
        locator_strategy=args.locator_strategy,
        candidate_limit=args.candidate_limit,
    )
    metrics = localization_metrics(results, ranks=_report_ranks(args.candidate_limit))
    atomic_json(
        Path(args.output) / "run.json",
        {"dataset": asdict(identity), "metrics": metrics},
    )
    print(f"dataset: {identity.name}@{identity.revision} [{identity.split}]")
    print(f"scored {metrics['scored']} instances ({metrics['errors']} errors)")
    for rank in _report_ranks(args.candidate_limit):
        print(
            f"any_hit@{rank}: {_percent(metrics[f'any_hit@{rank}'])}  "
            f"all_hit@{rank}: {_percent(metrics[f'all_hit@{rank}'])}  "
            f"file_recall@{rank}: {_percent(metrics[f'file_recall@{rank}'])}"
        )
    print(f"MRR: {metrics['mean_reciprocal_rank']}")
    return 0


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


if __name__ == "__main__":
    raise SystemExit(main())
