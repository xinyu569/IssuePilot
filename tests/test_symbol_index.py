from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from issuepilot.search.file_access import HostFileAccess
from issuepilot.search.hybrid_search import build_symbol_index, find_primary_targets

SAMPLE = '''\
import os


def top_level():
    return 1


class Config:
    def from_pyfile(self, name):
        # the body spans several lines
        with open(name) as fh:
            return fh.read()

    def helper(self):
        return 2


def quote(string, safe="/"):
    return string
'''


class SymbolIndexTest(unittest.TestCase):
    def test_index_records_functions_classes_methods(self) -> None:
        index = build_symbol_index(SAMPLE)
        self.assertIn("top_level", index)
        self.assertIn("Config", index)
        self.assertIn("from_pyfile", index)
        self.assertIn("quote", index)

    def test_method_qualname(self) -> None:
        index = build_symbol_index(SAMPLE)
        span = index["from_pyfile"][0]
        self.assertEqual(span.qualname, "Config.from_pyfile")
        self.assertEqual(span.kind, "def")

    def test_full_span_not_clipped(self) -> None:
        index = build_symbol_index(SAMPLE)
        span = index["from_pyfile"][0]
        self.assertGreater(span.end_line, span.start_line)

    def test_regex_fallback_on_syntax_error(self) -> None:
        broken = "def alpha():\n    return (\n\nclass Beta:\n    pass\n"
        index = build_symbol_index(broken)
        self.assertIn("alpha", index)
        self.assertIn("Beta", index)

    def test_find_primary_targets_prefers_named_definition(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(SAMPLE, encoding="utf-8")
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["mod.py"],
                file_scores={"mod.py": 20},
                issue_symbols=["quote"],
            )
            self.assertTrue(targets)
            self.assertEqual(targets[0].symbol, "quote")
            self.assertIn("def quote", targets[0].content)

    def test_find_primary_targets_returns_full_body(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(SAMPLE, encoding="utf-8")
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["mod.py"],
                file_scores={"mod.py": 5},
                issue_symbols=["from_pyfile"],
            )
            self.assertEqual(targets[0].symbol, "Config.from_pyfile")
            self.assertIn("with open(name)", targets[0].content)

    def test_body_keywords_surface_unnamed_definition(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(SAMPLE, encoding="utf-8")
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["mod.py"],
                file_scores={"mod.py": 5},
                issue_symbols=["something_unrelated"],
                keywords=["string", "safe"],
            )
            self.assertTrue(any(t.symbol == "quote" for t in targets))

    def test_test_files_excluded_from_primary_targets(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            (Path(tmp) / "tests" / "test_mod.py").write_text(
                "def test_quote_behaviour():\n    string = 1\n    safe = 2\n",
                encoding="utf-8",
            )
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["tests/test_mod.py"],
                file_scores={"tests/test_mod.py": 50},
                issue_symbols=["test_quote_behaviour"],
                keywords=["string", "safe"],
            )
            self.assertEqual(targets, [])

    def test_inheritance_propagates_to_base_class(self) -> None:
        source = (
            "class Base:\n"
            "    def behave(self):\n"
            "        return 1\n"
            "\n"
            "\n"
            "class Strict(Base):\n"
            "    pass\n"
        )
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(source, encoding="utf-8")
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["mod.py"],
                file_scores={"mod.py": 1},
                issue_symbols=["Strict"],
                keywords=[],
            )
            symbols = {t.symbol for t in targets}
            self.assertIn("Base", symbols)
            self.assertIn("Strict", symbols)

    def test_no_match_returns_empty(self) -> None:
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "mod.py").write_text(SAMPLE, encoding="utf-8")
            access = HostFileAccess(tmp)
            targets = find_primary_targets(
                access,
                ranked_files=["mod.py"],
                file_scores={"mod.py": 5},
                issue_symbols=["does_not_exist"],
            )
            self.assertEqual(targets, [])


if __name__ == "__main__":
    unittest.main()
