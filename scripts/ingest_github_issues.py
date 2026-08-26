"""
Ingest real GitHub issues + merged fix PRs into IssuePilot benchmark tasks.

For each qualifying PR, generates:
  examples/{id}-mini/          -- affected files at base commit (pre-fix)
  benchmark/patches/{id}.diff  -- the fix diff
  benchmark/tasks/{id}.yaml    -- task definition (human_reviewed: false)

Usage:
    python scripts/ingest_github_issues.py [--dry-run] [--max N] [--repos OWNER/REPO ...]

Set GITHUB_TOKEN env var for higher API rate limits (5000/hr vs 60/hr).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests as http_lib

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TARGETS: list[dict[str, Any]] = [
    {"owner": "psf", "repo": "requests", "bug_labels": ["bug", "Bug"]},
    {"owner": "pallets", "repo": "click", "bug_labels": ["bug"]},
    {"owner": "pallets", "repo": "flask", "bug_labels": ["bug"]},
    {"owner": "pallets", "repo": "jinja", "bug_labels": ["bug"]},
    {"owner": "encode", "repo": "httpx", "bug_labels": ["bug"]},
    {"owner": "marshmallow-code", "repo": "marshmallow", "bug_labels": ["bug"]},
    {"owner": "python", "repo": "cpython", "bug_labels": ["type-bug"], "max_files": 3},
]

MAX_CHANGED_FILES = 5
MAX_DIFF_LINES = 300
MIN_ISSUE_BODY_LEN = 30

GITHUB_API = "https://api.github.com"

TEST_FILE_PATTERNS = [
    re.compile(r"test[_/]"),
    re.compile(r"_test\.py$"),
    re.compile(r"tests?\.py$"),
]


@dataclass
class Candidate:
    repo_owner: str
    repo_name: str
    issue_number: int
    issue_title: str
    issue_body: str
    pr_number: int
    pr_url: str
    issue_url: str
    base_sha: str
    changed_files: list[dict[str, str]] = field(default_factory=list)
    diff_text: str = ""
    new_test_files: list[str] = field(default_factory=list)
    all_test_files: list[str] = field(default_factory=list)
    reject_reason: str | None = None

    @property
    def task_id(self) -> str:
        return f"{self.repo_name}-{self.issue_number}"

    @property
    def full_repo(self) -> str:
        return f"{self.repo_owner}/{self.repo_name}"


class GitHubClient:
    def __init__(self, token: str | None = None):
        self.session = http_lib.Session()
        self.session.headers["Accept"] = "application/vnd.github+json"
        self.session.headers["X-GitHub-Api-Version"] = "2022-11-28"
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"
        self._remaining = 5000
        self._reset_at = 0.0

    def get(self, url: str, **kwargs: Any) -> http_lib.Response:
        self._wait_if_limited()
        resp = self.session.get(url, **kwargs)
        self._update_limits(resp)
        if resp.status_code == 403 and "rate limit" in resp.text.lower():
            wait = max(self._reset_at - time.time(), 5)
            print(f"  [rate-limited] waiting {wait:.0f}s ...")
            time.sleep(wait)
            return self.get(url, **kwargs)
        return resp

    def get_json(self, path: str, allow_404: bool = False, **kwargs: Any) -> Any:
        url = path if path.startswith("http") else f"{GITHUB_API}{path}"
        resp = self.get(url, **kwargs)
        if allow_404 and resp.status_code in (404, 410, 451):
            return None
        resp.raise_for_status()
        return resp.json()

    def get_text(self, path: str, accept: str = "text/plain", **kwargs: Any) -> str:
        url = path if path.startswith("http") else f"{GITHUB_API}{path}"
        headers = {"Accept": accept}
        resp = self.get(url, headers=headers, **kwargs)
        resp.raise_for_status()
        return resp.text

    def _wait_if_limited(self) -> None:
        if self._remaining < 5:
            wait = max(self._reset_at - time.time(), 5)
            print(f"  [rate-limit approaching] waiting {wait:.0f}s ...")
            time.sleep(wait)

    def _update_limits(self, resp: http_lib.Response) -> None:
        self._remaining = int(resp.headers.get("x-ratelimit-remaining", 5000))
        self._reset_at = float(resp.headers.get("x-ratelimit-reset", 0))


def is_test_file(path: str) -> bool:
    return any(p.search(path) for p in TEST_FILE_PATTERNS)


def find_linked_issue(gh: GitHubClient, owner: str, repo: str, pr: dict) -> int | None:
    body = (pr.get("body") or "")
    patterns = [
        r"(?:fix(?:es)?|close[sd]?|resolve[sd]?)\s+#(\d+)",
        r"(?:fix(?:es)?|close[sd]?|resolve[sd]?)\s+https?://github\.com/[^/]+/[^/]+/issues/(\d+)",
    ]
    for pat in patterns:
        m = re.search(pat, body, re.IGNORECASE)
        if m:
            return int(m.group(1))

    events = gh.get_json(f"/repos/{owner}/{repo}/issues/{pr['number']}/timeline",
                         allow_404=True, params={"per_page": 50})
    if not events:
        return None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == "cross-referenced":
            source = ev.get("source", {}).get("issue", {})
            source_repo = source.get("repository", {}).get("full_name", "")
            if (source.get("state") == "closed"
                    and not source.get("pull_request")
                    and source_repo == f"{owner}/{repo}"):
                return source["number"]
    return None


def find_closing_pr(gh: GitHubClient, owner: str, repo: str, issue_number: int) -> dict | None:
    events = gh.get_json(f"/repos/{owner}/{repo}/issues/{issue_number}/events",
                         allow_404=True)
    if not events:
        return None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == "closed" and ev.get("commit_id"):
            pr_search = gh.get_json(
                f"/search/issues",
                params={"q": f"repo:{owner}/{repo} is:pr is:merged {ev['commit_id']}"},
            )
            for item in (pr_search or {}).get("items", []):
                return gh.get_json(f"/repos/{owner}/{repo}/pulls/{item['number']}",
                                   allow_404=True)

    events = gh.get_json(f"/repos/{owner}/{repo}/issues/{issue_number}/timeline",
                         allow_404=True, params={"per_page": 50})
    if not events:
        return None
    for ev in events:
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == "cross-referenced":
            source = ev.get("source", {}).get("issue", {})
            if source.get("pull_request") and source.get("state") == "closed":
                pr_url = source["pull_request"].get("url")
                if pr_url:
                    pr_data = gh.get_json(pr_url, allow_404=True)
                    if pr_data and pr_data.get("merged_at"):
                        return pr_data
    return None


def _validate_pr_files(gh: GitHubClient, owner: str, repo: str, pr: dict,
                       max_files: int) -> list[dict] | None:
    files_data = gh.get_json(
        f"/repos/{owner}/{repo}/pulls/{pr['number']}/files", allow_404=True)
    if not files_data:
        return None
    if len(files_data) > max_files:
        return None
    if not any(f["filename"].endswith(".py") for f in files_data):
        return None
    total_changes = sum(f.get("changes", 0) for f in files_data)
    if total_changes > MAX_DIFF_LINES:
        return None
    return files_data


def _make_candidate(owner: str, repo: str, issue_num: int, issue_title: str,
                    issue_body: str, pr: dict, files_data: list[dict],
                    issue_url: str) -> Candidate:
    new_tests = [f["filename"] for f in files_data
                 if f["status"] == "added" and is_test_file(f["filename"])]
    all_tests = [f["filename"] for f in files_data
                 if is_test_file(f["filename"])]
    base_sha = pr.get("base", {}).get("sha", "")
    return Candidate(
        repo_owner=owner,
        repo_name=repo,
        issue_number=issue_num,
        issue_title=issue_title,
        issue_body=issue_body,
        pr_number=pr["number"],
        pr_url=pr["html_url"],
        issue_url=issue_url,
        base_sha=base_sha,
        changed_files=[
            {"filename": f["filename"], "status": f["status"],
             "additions": f.get("additions", 0), "deletions": f.get("deletions", 0)}
            for f in files_data
        ],
        new_test_files=new_tests,
        all_test_files=all_tests,
    )


def search_candidates(
    gh: GitHubClient, target: dict[str, Any], max_candidates: int
) -> list[Candidate]:
    owner = target["owner"]
    repo = target["repo"]
    max_files = target.get("max_files", MAX_CHANGED_FILES)
    bug_labels = target.get("bug_labels", ["bug"])
    candidates: list[Candidate] = []
    seen: set[int] = set()

    print(f"\n--- Searching {owner}/{repo} ---")

    # Strategy 1: issues labeled bug -> find closing PR
    for label in bug_labels:
        if len(candidates) >= max_candidates:
            break
        page = 1
        while len(candidates) < max_candidates and page <= 5:
            items = gh.get_json(
                f"/repos/{owner}/{repo}/issues",
                params={"state": "closed", "labels": label, "sort": "updated",
                        "direction": "desc", "per_page": 30, "page": page})
            if not items:
                break
            page += 1

            has_real_issues = False
            for item in items:
                if len(candidates) >= max_candidates:
                    break

                if item.get("pull_request"):
                    continue
                has_real_issues = True

                issue_num = item["number"]
                if issue_num in seen:
                    continue
                seen.add(issue_num)

                issue_body = item.get("body") or ""
                if len(issue_body) < MIN_ISSUE_BODY_LEN:
                    continue

                pr = find_closing_pr(gh, owner, repo, issue_num)
                if not pr or not pr.get("merged_at"):
                    continue

                files_data = _validate_pr_files(gh, owner, repo, pr, max_files)
                if not files_data:
                    continue

                cand = _make_candidate(owner, repo, issue_num,
                                       item.get("title", ""), issue_body,
                                       pr, files_data, item["html_url"])
                print(f"  + {cand.task_id}: PR#{pr['number']} ({len(files_data)} files, "
                      f"+{sum(f.get('additions',0) for f in files_data)}"
                      f"/-{sum(f.get('deletions',0) for f in files_data)})")
                candidates.append(cand)

            if not has_real_issues:
                break

    # Strategy 2: bug-labeled merged PRs (for repos that label PRs, not issues)
    if len(candidates) < max_candidates:
        for label in bug_labels:
            if len(candidates) >= max_candidates:
                break
            page = 1
            while len(candidates) < max_candidates and page <= 5:
                items = gh.get_json(
                    f"/repos/{owner}/{repo}/issues",
                    params={"state": "closed", "labels": label, "sort": "updated",
                            "direction": "desc", "per_page": 30, "page": page})
                if not items:
                    break
                page += 1

                for item in items:
                    if len(candidates) >= max_candidates:
                        break
                    if not item.get("pull_request"):
                        continue

                    pr_num = item["number"]
                    if pr_num in seen:
                        continue
                    seen.add(pr_num)

                    pr = gh.get_json(f"/repos/{owner}/{repo}/pulls/{pr_num}",
                                     allow_404=True)
                    if not pr or not pr.get("merged_at"):
                        continue

                    pr_body = pr.get("body") or ""
                    if len(pr_body) < MIN_ISSUE_BODY_LEN:
                        continue

                    files_data = _validate_pr_files(gh, owner, repo, pr, max_files)
                    if not files_data:
                        continue

                    cand = _make_candidate(owner, repo, pr_num,
                                           item.get("title", ""), pr_body,
                                           pr, files_data, item["html_url"])
                    cand.issue_url = item["html_url"]
                    print(f"  + {cand.task_id} (PR-as-issue): PR#{pr_num} "
                          f"({len(files_data)} files, "
                          f"+{sum(f.get('additions',0) for f in files_data)}"
                          f"/-{sum(f.get('deletions',0) for f in files_data)})")
                    candidates.append(cand)

    # Strategy 3: search for PRs mentioning "gh-NNNNN" (cpython style)
    if len(candidates) < max_candidates and owner == "python" and repo == "cpython":
        print("  Trying cpython gh-NNNNN PR search ...")
        page = 1
        while len(candidates) < max_candidates and page <= 3:
            prs = gh.get_json(
                f"/repos/{owner}/{repo}/pulls",
                params={"state": "closed", "sort": "updated", "direction": "desc",
                        "per_page": 30, "page": page})
            if not prs:
                break
            page += 1

            for pr in prs:
                if len(candidates) >= max_candidates:
                    break
                if not pr.get("merged_at"):
                    continue
                pr_num = pr["number"]
                if pr_num in seen:
                    continue
                seen.add(pr_num)

                pr_title = pr.get("title") or ""
                pr_body = pr.get("body") or ""

                issue_match = re.search(r"(?:gh-|#)(\d+)", pr_title)
                if not issue_match:
                    issue_match = re.search(r"(?:fixes|closes)\s+(?:gh-|#)(\d+)",
                                            pr_body, re.IGNORECASE)
                if not issue_match:
                    continue

                issue_num = int(issue_match.group(1))
                if issue_num in seen:
                    continue
                seen.add(issue_num)

                issue = gh.get_json(f"/repos/{owner}/{repo}/issues/{issue_num}",
                                    allow_404=True)
                if not issue:
                    continue

                issue_labels = {lbl["name"].lower() for lbl in issue.get("labels", [])}
                if not (issue_labels & {l.lower() for l in bug_labels}):
                    continue

                issue_body = issue.get("body") or ""
                if len(issue_body) < MIN_ISSUE_BODY_LEN:
                    continue

                full_pr = gh.get_json(f"/repos/{owner}/{repo}/pulls/{pr_num}",
                                      allow_404=True)
                if not full_pr:
                    continue

                files_data = _validate_pr_files(gh, owner, repo, full_pr, max_files)
                if not files_data:
                    continue

                cand = _make_candidate(owner, repo, issue_num,
                                       issue.get("title", ""), issue_body,
                                       full_pr, files_data, issue["html_url"])
                print(f"  + {cand.task_id}: PR#{pr_num} ({len(files_data)} files, "
                      f"+{sum(f.get('additions',0) for f in files_data)}"
                      f"/-{sum(f.get('deletions',0) for f in files_data)})")
                candidates.append(cand)

    print(f"  Found {len(candidates)} candidates for {owner}/{repo}")
    return candidates


def download_diff(gh: GitHubClient, cand: Candidate) -> str:
    diff = gh.get_text(
        f"/repos/{cand.repo_owner}/{cand.repo_name}/pulls/{cand.pr_number}",
        accept="application/vnd.github.v3.diff",
    )
    return diff


def download_file_at_ref(gh: GitHubClient, owner: str, repo: str, path: str, ref: str) -> bytes | None:
    url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/{path}"
    resp = gh.get(url, params={"ref": ref})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    if data.get("encoding") == "base64":
        return base64.b64decode(data["content"])
    return data.get("content", "").encode()


def collect_support_files(gh: GitHubClient, cand: Candidate) -> list[str]:
    """Find __init__.py and conftest.py in directories of changed files."""
    dirs: set[str] = set()
    for f in cand.changed_files:
        parent = str(Path(f["filename"]).parent)
        if parent != ".":
            dirs.add(parent)
            parts = Path(parent).parts
            for i in range(1, len(parts)):
                dirs.add(str(Path(*parts[:i])))

    support: list[str] = []
    for d in sorted(dirs):
        for name in ("__init__.py", "conftest.py"):
            fpath = f"{d}/{name}"
            already_changed = any(cf["filename"] == fpath for cf in cand.changed_files)
            if not already_changed:
                content = download_file_at_ref(
                    gh, cand.repo_owner, cand.repo_name, fpath, cand.base_sha
                )
                if content is not None:
                    support.append(fpath)
    return support


def build_mini_repo(gh: GitHubClient, cand: Candidate, dry_run: bool) -> Path:
    """Download changed files (at base commit) + support files into examples/{id}-mini/."""
    mini_dir = PROJECT_ROOT / "examples" / f"{cand.task_id}-mini"

    source_files = [f["filename"] for f in cand.changed_files if f["status"] != "added"]
    support_files = collect_support_files(gh, cand) if not dry_run else []
    all_files = source_files + support_files

    if dry_run:
        print(f"    [dry-run] Would create {mini_dir} with {len(source_files)} source files")
        return mini_dir

    mini_dir.mkdir(parents=True, exist_ok=True)

    for fpath in all_files:
        content = download_file_at_ref(
            gh, cand.repo_owner, cand.repo_name, fpath, cand.base_sha
        )
        if content is None:
            continue
        dest = mini_dir / fpath
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        print(f"    -> {fpath}")

    return mini_dir


def write_patch(cand: Candidate, diff: str, dry_run: bool) -> Path:
    patch_path = PROJECT_ROOT / "benchmark" / "patches" / f"{cand.task_id}.diff"
    if dry_run:
        print(f"    [dry-run] Would write patch to {patch_path} ({len(diff)} bytes)")
        return patch_path
    patch_path.parent.mkdir(parents=True, exist_ok=True)
    patch_path.write_text(diff, encoding="utf-8")
    return patch_path


def yaml_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def write_task_yaml(cand: Candidate, dry_run: bool) -> Path:
    task_path = PROJECT_ROOT / "benchmark" / "tasks" / f"{cand.task_id}.yaml"

    gt_files = [f["filename"] for f in cand.changed_files
                if not is_test_file(f["filename"])]
    oracle_files = cand.all_test_files

    body_clean = cand.issue_body.rstrip()

    lines = [
        f"id: {cand.task_id}",
        f"repo: examples/{cand.task_id}-mini",
        f"patch_file: benchmark/patches/{cand.task_id}.diff",
        f"base_commit: null",
        f"source_issue_url: {cand.issue_url}",
        f"source_pr_url: {cand.pr_url}",
        f"source_repo_url: https://github.com/{cand.full_repo}",
        f"source_kind: real_repo_snapshot",
        f'issue_title: "{yaml_escape(cand.issue_title)}"',
        f"issue_body: |",
    ]
    for line in body_clean.splitlines():
        lines.append(f"  {line}" if line.strip() else "")
    lines.append(f"test_command: null")
    lines.append(f"regression_test_command: null")

    lines.append("ground_truth_files:")
    for f in gt_files:
        lines.append(f"  - {f}")

    lines.append("ground_truth_source: pr_changed_files")
    lines.append("ground_truth_quality: unverified")
    lines.append("human_reviewed: false")

    lines.append("hint_files:")

    lines.append("oracle_test_files:")
    for f in oracle_files:
        lines.append(f"  - {f}")

    lines.append("difficulty: unknown")
    lines.append("task_type: bug_fix")
    lines.append("expected_outcome: pass")
    lines.append("tags:")
    lines.append(f"  - real-repo-snapshot")
    lines.append(f"  - {cand.repo_name}")
    lines.append(f"  - auto-ingested")

    content = "\n".join(lines) + "\n"

    if dry_run:
        print(f"    [dry-run] Would write task to {task_path}")
        return task_path

    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text(content, encoding="utf-8")
    return task_path


def write_candidate_json(cand: Candidate, dry_run: bool) -> Path:
    """Save raw metadata for human review."""
    out_dir = PROJECT_ROOT / "benchmark" / "candidates"
    out_path = out_dir / f"{cand.task_id}.json"
    data = {
        "task_id": cand.task_id,
        "repo": cand.full_repo,
        "issue_number": cand.issue_number,
        "issue_title": cand.issue_title,
        "issue_url": cand.issue_url,
        "pr_number": cand.pr_number,
        "pr_url": cand.pr_url,
        "base_sha": cand.base_sha,
        "changed_files": cand.changed_files,
        "new_test_files": cand.new_test_files,
        "all_test_files": cand.all_test_files,
        "quality_checklist": {
            "is_bug_fix_not_feature": None,
            "single_issue_not_combo": None,
            "no_large_unrelated_cleanup": None,
            "new_tests_represent_bug": None,
            "tests_not_flaky": None,
        },
        "reject_reason": cand.reject_reason,
    }
    if dry_run:
        return out_path
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


def check_existing(task_id: str) -> bool:
    return (PROJECT_ROOT / "benchmark" / "tasks" / f"{task_id}.yaml").exists()


def process_candidate(gh: GitHubClient, cand: Candidate, dry_run: bool) -> bool:
    if check_existing(cand.task_id):
        print(f"  [skip] {cand.task_id} already exists")
        return False

    print(f"\n  Processing {cand.task_id} ...")

    diff = "" if dry_run else download_diff(gh, cand)
    build_mini_repo(gh, cand, dry_run)
    write_patch(cand, diff, dry_run)
    write_task_yaml(cand, dry_run)
    write_candidate_json(cand, dry_run)
    print(f"  [done] {cand.task_id}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Search and filter only; don't download files")
    parser.add_argument("--max", type=int, default=8,
                        help="Max candidates per repo (default: 8)")
    parser.add_argument("--repos", nargs="*",
                        help="Limit to specific repos (e.g. psf/requests pallets/click)")
    parser.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"),
                        help="GitHub token (or set GITHUB_TOKEN env var)")
    args = parser.parse_args(argv)

    if not args.token:
        print("WARNING: No GITHUB_TOKEN set. Rate limit is 60 req/hr (very slow).")
        print("Set GITHUB_TOKEN env var or pass --token for 5000 req/hr.\n")

    gh = GitHubClient(args.token)

    targets = TARGETS
    if args.repos:
        allowed = set(args.repos)
        targets = [t for t in TARGETS if f"{t['owner']}/{t['repo']}" in allowed]
        if not targets:
            targets = [
                {"owner": r.split("/")[0], "repo": r.split("/")[1], "bug_labels": ["bug"]}
                for r in args.repos
            ]

    total_new = 0
    all_candidates: list[Candidate] = []

    for target in targets:
        candidates = search_candidates(gh, target, args.max)
        for cand in candidates:
            created = process_candidate(gh, cand, args.dry_run)
            if created:
                total_new += 1
            all_candidates.append(cand)

    print(f"\n=== Summary ===")
    print(f"Total candidates found: {len(all_candidates)}")
    print(f"New tasks created: {total_new}")
    if all_candidates:
        print(f"\nCandidates:")
        for c in all_candidates:
            status = "NEW" if not check_existing(c.task_id) or total_new > 0 else "exists"
            tests = f", {len(c.new_test_files)} new tests" if c.new_test_files else ", no new tests"
            print(f"  {c.task_id}: {c.issue_title[:60]}{tests} [{status}]")

    print(f"\nNext steps:")
    print(f"  1. Review candidates in benchmark/candidates/*.json")
    print(f"  2. For each: verify 5-point quality checklist")
    print(f"  3. Add test_command to each task yaml")
    print(f"  4. Test mini repo: cd examples/{{id}}-mini && python -c '...'")
    print(f"  5. Set human_reviewed: true when verified")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
