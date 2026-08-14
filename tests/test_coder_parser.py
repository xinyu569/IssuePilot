from __future__ import annotations

import unittest

from issuepilot.agents.coder_parser import parse_coder_output


class CoderParserTest(unittest.TestCase):
    def test_parse_plain_json(self) -> None:
        result = parse_coder_output(
            '{"patch":"diff --git a/a b/a\\n","pr_title":"Fix thing","pr_body":"## Summary\\n- Fix"}'
        )

        self.assertTrue(result.parse_success)
        self.assertEqual(result.pr_title, "Fix thing")
        self.assertIn("diff --git", result.patch)

    def test_parse_fenced_json(self) -> None:
        result = parse_coder_output(
            '```json\n{"patch":"p","pr_title":"t","pr_body":"b"}\n```'
        )

        self.assertTrue(result.parse_success)
        self.assertEqual(result.patch, "p")

    def test_bad_json_fails(self) -> None:
        result = parse_coder_output("not json")

        self.assertFalse(result.parse_success)
        self.assertIn("JSONDecodeError", result.parse_error or "")

    def test_missing_required_field_fails(self) -> None:
        result = parse_coder_output('{"patch":"p","pr_title":"t"}')

        self.assertFalse(result.parse_success)
        self.assertIn("pr_body", result.parse_error or "")

    def test_changes_diff_fallback_adds_git_header(self) -> None:
        result = parse_coder_output(
            """{
  "changes": [
    {
      "file": "app.py",
      "change_type": "modify",
      "diff": "--- a/app.py\\n+++ b/app.py\\n@@ -1,2 +1,2 @@\\n def answer():\\n-    return 41\\n+    return 42\\n"
    }
  ]
}"""
        )

        self.assertTrue(result.parse_success)
        self.assertIsNone(result.parse_error)
        self.assertIn("changes[].diff", result.parse_warning or "")
        self.assertTrue(result.patch.startswith("diff --git a/app.py b/app.py\n"))
        self.assertIn("--- a/app.py", result.patch)
        self.assertEqual(result.pr_title, "Update app.py")
        self.assertIn("`app.py`", result.pr_body)

    def test_changes_diff_fallback_preserves_existing_contract_fields(self) -> None:
        result = parse_coder_output(
            '{"pr_title":"Fix answer","pr_body":"## Summary\\n- Fix answer","changes":['
            '{"diff":"diff --git a/app.py b/app.py\\n--- a/app.py\\n+++ b/app.py\\n'
            '@@ -1 +1 @@\\n-41\\n+42\\n"}]}'
        )

        self.assertTrue(result.parse_success)
        self.assertEqual(result.pr_title, "Fix answer")
        self.assertEqual(result.pr_body, "## Summary\n- Fix answer")


if __name__ == "__main__":
    unittest.main()
