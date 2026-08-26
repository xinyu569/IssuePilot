from __future__ import annotations

import shutil
import unittest
from pathlib import Path

from issuepilot.agents.retrospector import FailureAnalysis
from issuepilot.core.failure_memory import (
    load_memory,
    recall,
    record_failure,
    write_prompt_suggestions,
)


class FailureMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True)
        self.mem = self.tmp / "failure_memory.jsonl"

    def tearDown(self) -> None:
        if self.tmp.exists():
            shutil.rmtree(self.tmp)

    def test_record_and_load_roundtrip(self) -> None:
        record_failure(
            _analysis("incomplete_fix"),
            issue_id="httpx-1",
            repo="examples/httpx-mini",
            keywords=["url", "encode"],
            memory_path=self.mem,
        )
        records = load_memory(self.mem)

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["root_cause_category"], "incomplete_fix")
        self.assertEqual(records[0]["repo"], "examples/httpx-mini")
        self.assertEqual(records[0]["keywords"], ["encode", "url"])

    def test_recall_matches_by_keyword_overlap(self) -> None:
        record_failure(
            _analysis("incomplete_fix", direction="re-read the failing assertion"),
            issue_id="httpx-1", repo="repo-a", keywords=["url", "encode"],
            memory_path=self.mem,
        )
        record_failure(
            _analysis("syntax_error"),
            issue_id="other-9", repo="repo-z", keywords=["totally", "unrelated"],
            memory_path=self.mem,
        )

        lessons = recall(repo="repo-b", keywords=["encode", "quote"], memory_path=self.mem)

        self.assertEqual(len(lessons), 1)
        self.assertIn("incomplete_fix", lessons[0])
        self.assertIn("re-read the failing assertion", lessons[0])

    def test_recall_matches_by_same_repo(self) -> None:
        record_failure(
            _analysis("patch_context_drift"),
            issue_id="run-1", repo="repo-a", keywords=["x"],
            memory_path=self.mem,
        )

        lessons = recall(repo="repo-a", keywords=["nothing", "in", "common"], memory_path=self.mem)

        self.assertEqual(len(lessons), 1)
        self.assertIn("patch_context_drift", lessons[0])

    def test_recall_returns_nothing_without_overlap(self) -> None:
        record_failure(
            _analysis("syntax_error"),
            issue_id="run-1", repo="repo-a", keywords=["alpha"],
            memory_path=self.mem,
        )

        lessons = recall(repo="repo-b", keywords=["beta"], memory_path=self.mem)

        self.assertEqual(lessons, [])

    def test_prompt_suggestions_only_surfaces_recurring(self) -> None:
        for _ in range(3):
            record_failure(_analysis("incomplete_fix"), issue_id="a", repo="r", keywords=["k"], memory_path=self.mem)
        record_failure(_analysis("syntax_error"), issue_id="b", repo="r", keywords=["k"], memory_path=self.mem)

        out = self.tmp / "prompt_suggestions.md"
        write_prompt_suggestions(memory_path=self.mem, out_path=out, min_occurrences=2)
        text = out.read_text(encoding="utf-8")

        self.assertIn("`incomplete_fix` — 3 occurrences", text)
        # syntax_error occurred once -> below threshold -> not surfaced
        self.assertNotIn("`syntax_error`", text)
        self.assertIn("does not self-modify", text)


def _analysis(category: str, direction: str = "do the thing") -> FailureAnalysis:
    return FailureAnalysis(
        attempt_id=1,
        failure_type="test_failure",
        root_cause_category=category,
        evidence=["evidence"],
        suggested_fix_direction=direction,
        confidence=0.55,
        requires_human_approval=False,
    )


if __name__ == "__main__":
    unittest.main()
