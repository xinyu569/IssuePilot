from __future__ import annotations

import unittest

from issuepilot.agents.planner import planner
from issuepilot.core.state import AgentState


def _plan(title: str, body: str) -> AgentState:
    return planner(AgentState(issue_id="1", repo_path=".", issue_title=title, issue_body=body))


class MentionedPathTest(unittest.TestCase):
    def test_collects_repository_relative_path(self) -> None:
        state = _plan("Crash", "The bug lives in django/db/models/query.py somewhere.")

        self.assertEqual(state.mentioned_paths, ["django/db/models/query.py"])

    def test_collects_traceback_frame(self) -> None:
        body = '  File "/testbed/astropy/io/fits/card.py", line 553, in _format_value\n    raise ValueError'
        state = _plan("Traceback", body)

        self.assertIn("testbed/astropy/io/fits/card.py", state.mentioned_paths)

    def test_deduplicates_and_preserves_order(self) -> None:
        body = "see a/b.py then c.py then a/b.py again"
        state = _plan("Paths", body)

        self.assertEqual(state.mentioned_paths, ["a/b.py", "c.py"])

    def test_ignores_prose_without_python_paths(self) -> None:
        state = _plan("Slow", "Everything is slow when the cache is cold.")

        self.assertEqual(state.mentioned_paths, [])


class MentionedSymbolsTest(unittest.TestCase):
    def test_collects_traceback_frame_symbol(self) -> None:
        body = '  File "/testbed/astropy/io/fits/card.py", line 553, in _format_value\n    raise ValueError'
        state = _plan("Traceback", body)
        self.assertIn("_format_value", state.mentioned_symbols)

    def test_collects_backtick_camelcase_identifier(self) -> None:
        state = _plan("Backtick", "the query fails in `QuerySet` when evaluating results")
        self.assertIn("QuerySet", state.mentioned_symbols)

    def test_extracts_inline_def_name(self) -> None:
        state = _plan("Inline def", "in code: def parse_manifest(text): ...")
        self.assertIn("parse_manifest", state.mentioned_symbols)

    def test_ignores_titlecase_prose_without_identifiers(self) -> None:
        state = _plan("Slow", "Everything is slow when the Cache is cold.")
        self.assertEqual(state.mentioned_symbols, [])


if __name__ == "__main__":
    unittest.main()
