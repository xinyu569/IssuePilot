from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from issuepilot.eval.localization import (
    LocalizationCase,
    LocalizationResult,
    build_cases,
    ensure_checkout,
    localization_metrics,
    locate,
    main,
    repo_dir,
)
from issuepilot.eval.swebench import SwebenchInstance

GOLD_PATCH = """diff --git a/pkg/parser.py b/pkg/parser.py
--- a/pkg/parser.py
+++ b/pkg/parser.py
@@ -1 +1 @@
-old
+new
"""


def _result(instance_id: str, gold: list[str], candidates: list[str], **kwargs: object) -> LocalizationResult:
    first_hit = next((index + 1 for index, path in enumerate(candidates) if path in set(gold)), None)
    payload: dict = {
        "instance_id": instance_id,
        "gold_files": gold,
        "reachable_gold_files": gold,
        "candidates": candidates,
        "keywords": [],
        "first_hit_rank": first_hit,
        "error": None,
    }
    payload.update(kwargs)
    return LocalizationResult(**payload)


class CaseBuildingTest(unittest.TestCase):
    def test_cases_require_gold_patch_repo_and_base_commit(self) -> None:
        complete = SwebenchInstance(
            instance_id="a__a-1",
            problem_statement="parser breaks",
            image="image",
            test_command=None,
            metadata={"patch": GOLD_PATCH, "repo": "a/a", "base_commit": "abc123"},
        )
        missing = SwebenchInstance(
            instance_id="b__b-2",
            problem_statement="no gold",
            image="image",
            test_command=None,
            metadata={"repo": "b/b", "base_commit": "def456"},
        )
        cases = build_cases([complete, missing])
        self.assertEqual([case.instance_id for case in cases], ["a__a-1"])
        self.assertEqual(cases[0].gold_files, ["pkg/parser.py"])

    def test_no_usable_instance_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            build_cases([])


class LocateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        (self.repo / "pkg").mkdir(parents=True)
        (self.repo / "pkg" / "parser.py").write_text(
            "def parse_manifest(text):\n    return text.split()\n", encoding="utf-8"
        )
        (self.repo / "pkg" / "unrelated.py").write_text("def helper():\n    return 0\n", encoding="utf-8")
        (self.repo / "docs.rst").write_text("manifest parsing docs\n", encoding="utf-8")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_locator_ranks_the_gold_file_from_the_problem_statement(self) -> None:
        case = LocalizationCase(
            instance_id="a__a-1",
            repo="a/a",
            base_commit="abc123",
            problem_statement="parse_manifest in pkg/parser.py returns the wrong value",
            gold_files=["pkg/parser.py"],
        )
        result = locate(case, self.repo)
        self.assertEqual(result.reachable_gold_files, ["pkg/parser.py"])
        self.assertIn("pkg/parser.py", result.candidates)
        self.assertEqual(result.first_hit_rank, result.candidates.index("pkg/parser.py") + 1)
        self.assertIsNone(result.error)

    def test_gold_files_outside_the_searchable_extensions_are_reported_separately(self) -> None:
        case = LocalizationCase(
            instance_id="a__a-2",
            repo="a/a",
            base_commit="abc123",
            problem_statement="manifest docs are wrong",
            gold_files=["docs.rst"],
        )
        result = locate(case, self.repo)
        self.assertEqual(result.reachable_gold_files, [])
        metrics = localization_metrics([result])
        self.assertEqual(metrics["unreachable_gold_only"], 1)
        self.assertIsNone(metrics["any_hit@1"])


class MetricsTest(unittest.TestCase):
    def test_rank_metrics_separate_any_hit_all_hit_and_file_recall(self) -> None:
        results = [
            _result("1", ["a.py"], ["a.py", "b.py", "c.py"]),
            _result("2", ["a.py", "b.py"], ["z.py", "a.py", "y.py", "x.py", "b.py"]),
            _result("3", ["q.py"], ["z.py", "y.py", "x.py"]),
        ]
        metrics = localization_metrics(results)
        self.assertEqual(metrics["scored"], 3)
        self.assertAlmostEqual(metrics["any_hit@1"], 1 / 3, places=5)
        self.assertAlmostEqual(metrics["any_hit@5"], 2 / 3, places=5)
        self.assertAlmostEqual(metrics["all_hit@1"], 1 / 3, places=5)
        self.assertAlmostEqual(metrics["all_hit@3"], 1 / 3, places=5)
        self.assertAlmostEqual(metrics["all_hit@5"], 2 / 3, places=5)
        self.assertAlmostEqual(metrics["file_recall@3"], 2 / 4)
        self.assertAlmostEqual(metrics["mean_reciprocal_rank"], (1 + 1 / 2 + 0) / 3, places=5)

    def test_errors_are_excluded_from_rank_metrics(self) -> None:
        results = [_result("1", ["a.py"], ["a.py"]), _result("2", ["b.py"], [], error="boom")]
        metrics = localization_metrics(results)
        self.assertEqual(metrics["instances"], 2)
        self.assertEqual(metrics["scored"], 1)
        self.assertEqual(metrics["errors"], 1)
        self.assertEqual(metrics["any_hit@1"], 1.0)


class CheckoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repos_root = self.tmp_root / "repos"
        self.repos_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def _init_repo(self) -> tuple[Path, str]:
        target = repo_dir(self.repos_root, "a/a")
        target.mkdir(parents=True)
        run = lambda *args: subprocess.run(  # noqa: E731
            ["git", *args], cwd=target, check=True, capture_output=True, text=True
        )
        run("init", "-b", "main")
        run("config", "user.email", "test@example.com")
        run("config", "user.name", "Test")
        (target / "pkg.py").write_text("first\n", encoding="utf-8")
        run("add", "-A")
        run("commit", "-m", "first")
        base = run("rev-parse", "HEAD").stdout.strip()
        (target / "pkg.py").write_text("second\n", encoding="utf-8")
        run("add", "-A")
        run("commit", "-m", "second")
        return target, base

    def test_checkout_moves_the_worktree_to_the_base_commit(self) -> None:
        target, base = self._init_repo()
        checkout = ensure_checkout(self.repos_root, "a/a", base)
        self.assertEqual(checkout, target)
        self.assertEqual((target / "pkg.py").read_text(encoding="utf-8"), "first\n")

    def test_missing_checkout_explains_how_to_clone(self) -> None:
        with self.assertRaises(FileNotFoundError) as caught:
            ensure_checkout(self.repos_root, "b/b", "abc123")
        self.assertIn("git clone https://github.com/b/b.git", str(caught.exception))


class LocalizationCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repos_root = self.tmp_root / "repos"
        target = repo_dir(self.repos_root, "a/a")
        (target / "pkg").mkdir(parents=True)
        (target / "pkg" / "parser.py").write_text("def parse_manifest():\n    return 1\n", encoding="utf-8")
        run = lambda *args: subprocess.run(  # noqa: E731
            ["git", *args], cwd=target, check=True, capture_output=True, text=True
        )
        run("init", "-b", "main")
        run("config", "user.email", "test@example.com")
        run("config", "user.name", "Test")
        run("add", "-A")
        run("commit", "-m", "first")
        self.base = run("rev-parse", "HEAD").stdout.strip()
        self.dataset = self.tmp_root / "dataset.jsonl"
        self.dataset.write_text(
            json.dumps(
                {
                    "instance_id": "a__a-1",
                    "problem_statement": "parse_manifest in pkg/parser.py is wrong",
                    "patch": GOLD_PATCH,
                    "repo": "a/a",
                    "base_commit": self.base,
                }
            )
            + "\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_cli_scores_localization_without_any_model_call(self) -> None:
        output = self.tmp_root / "out"
        exit_code = main(
            [
                "--dataset",
                str(self.dataset),
                "--repos-root",
                str(self.repos_root),
                "--output",
                str(output),
            ]
        )
        self.assertEqual(exit_code, 0)
        metrics = json.loads((output / "metrics.json").read_text())
        self.assertEqual(metrics["scored"], 1)
        self.assertEqual(metrics["any_hit@1"], 1.0)
        rows = [json.loads(line) for line in (output / "localization.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["instance_id"], "a__a-1")
        self.assertEqual(rows[0]["reachable_gold_files"], ["pkg/parser.py"])


if __name__ == "__main__":
    unittest.main()
