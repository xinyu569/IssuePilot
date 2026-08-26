from __future__ import annotations

import unittest

from issuepilot.search.issue_symbols import extract_issue_symbols


class IssueSymbolsTest(unittest.TestCase):
    def test_backticked_function(self) -> None:
        syms = extract_issue_symbols(
            "Fix optional percent encoding behaviour",
            "`quote()` should re-encode an existing %.",
        )
        self.assertIn("quote", syms)
        self.assertEqual(syms[0], "quote")

    def test_dotted_path_prefers_last_segment(self) -> None:
        syms = extract_issue_symbols(
            "config crash",
            "`app.config.from_pyfile` raises UnicodeDecodeError on Python 3.",
        )
        self.assertEqual(syms[0], "from_pyfile")
        self.assertIn("config", syms)

    def test_traceback_frame(self) -> None:
        syms = extract_issue_symbols(
            "TypeError",
            'Traceback...\n  File "x.py", line 5, in get_source\n    ...',
        )
        self.assertIn("get_source", syms)

    def test_camelcase_class(self) -> None:
        syms = extract_issue_symbols("Markup error", "Markup.__init__ causes error")
        self.assertIn("Markup", syms)

    def test_grammar_words_and_keywords_filtered(self) -> None:
        syms = extract_issue_symbols(
            "The value is wrong",
            "When the function returns it should not fail.",
        )
        for noise in ("The", "the", "is", "when", "return", "not", "it", "should"):
            self.assertNotIn(noise, syms)

    def test_short_and_non_identifier_noise_filtered(self) -> None:
        syms = extract_issue_symbols("encoding", "`%2F` becomes `%252F`")
        self.assertNotIn("F", syms)

    def test_limit_respected(self) -> None:
        body = " ".join(f"`sym_{i}()`" for i in range(20))
        syms = extract_issue_symbols("many", body, limit=5)
        self.assertEqual(len(syms), 5)


if __name__ == "__main__":
    unittest.main()
