from __future__ import annotations

import unittest

from issuepilot.agents.retrospector import analyze_failure
from issuepilot.core.state import AgentState


class RetrospectorTest(unittest.TestCase):
    def test_no_candidates_located(self) -> None:
        state = _failed_state()
        state.candidate_files = []

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "no_candidates_located")
        self.assertTrue(analysis.suggested_fix_direction)
        self.assertTrue(any("0 candidate" in e for e in analysis.evidence))

    def test_empty_patch(self) -> None:
        state = _failed_state()
        state.patch = ""

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "empty_patch")

    def test_patch_format_invalid(self) -> None:
        state = _failed_state()
        state.patch_apply_ok = False
        state.failure_type = "invalid_diff_format"
        state.patch_error_detail = "missing @@ hunk header"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "patch_format_invalid")
        self.assertIn("missing @@ hunk header", analysis.evidence)

    def test_patch_context_drift(self) -> None:
        state = _failed_state()
        state.patch_apply_ok = False
        state.failure_type = "apply_failed"
        state.patch_error_detail = "patch does not apply"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "patch_context_drift")

    def test_syntax_error(self) -> None:
        state = _failed_state()
        state.test_l1_syntax_ok = False
        state.test_l1_syntax_failures = ["app.py: SyntaxError: bad token"]

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "syntax_error")
        self.assertGreaterEqual(analysis.confidence, 0.8)

    def test_regression_introduced_takes_priority_over_pass(self) -> None:
        state = _failed_state()
        state.test_passed = True
        state.test_l3_regression_ran = True
        state.test_l3_regression_passed = False
        state.test_l3_failing_tests = ["tests/test_old.py::test_a"]

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "regression_introduced")
        self.assertTrue(any("test_old" in e for e in analysis.evidence))

    def test_assertion_mismatch_routes_to_coder(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.failing_tests = ["tests/test_x.py::test_bug"]
        state.test_stderr = "AssertionError: expected 42"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "assertion_mismatch")
        self.assertEqual(analysis.recommended_reentry_node, "Coder")
        self.assertIn("expected 42", analysis.failure_signature)
        self.assertIn("expected/actual", analysis.as_lesson())

    def test_attribute_error_routes_to_locator(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "AttributeError: 'URL' object has no attribute 'raw_path'"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "attribute_error")
        self.assertEqual(analysis.recommended_reentry_node, "Locator")
        self.assertTrue(any("missing attribute" in c.lower() for c in analysis.constraints))

    def test_name_error_routes_to_locator(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "NameError: name 'quote' is not defined"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "name_error")
        self.assertEqual(analysis.recommended_reentry_node, "Locator")

    def test_import_error_has_import_recovery(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "ImportError: cannot import name 'Markup' from 'jinja2'"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "import_error")
        self.assertEqual(analysis.recommended_reentry_node, "Coder")
        self.assertIn("import", analysis.recovery_action.lower())

    def test_type_error_has_signature_recovery(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "TypeError: quote() got an unexpected keyword argument 'safe'"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "type_error")
        self.assertIn("signature", analysis.suggested_fix_direction.lower())

    def test_collection_error_is_not_logic_failure(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "ERROR collecting tests/test_urlparse.py\nModuleNotFoundError: No module named 'trustme'"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "test_collection_error")
        self.assertIn("collection", analysis.failure_signature)

    def test_timeout_has_timeout_recovery(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.test_stderr = "subprocess.TimeoutExpired: command timed out after 60 seconds"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "timeout")
        self.assertTrue(any("increasing test limits" in c for c in analysis.constraints))

    def test_reviewer_block(self) -> None:
        state = _failed_state()
        state.test_passed = True
        state.review_passed = False
        state.review_reason = "diff touches unrelated code"

        analysis = analyze_failure(state)

        self.assertEqual(analysis.root_cause_category, "reviewer_block")
        self.assertIn("diff touches unrelated code", analysis.evidence)

    def test_recurrence_escalates_to_human_approval(self) -> None:
        state = _failed_state()
        state.test_passed = False
        state.failing_tests = ["tests/test_x.py::test_bug"]
        state.test_stderr = "AssertionError: expected 42"

        first = analyze_failure(state, prior_categories=[])
        repeat = analyze_failure(state, prior_categories=["assertion_mismatch"])

        self.assertFalse(first.requires_human_approval is True and first.confidence < 0.5)
        self.assertTrue(repeat.requires_human_approval)
        self.assertLess(repeat.confidence, first.confidence)

    def test_every_category_carries_a_direction(self) -> None:
        # Each analysis must give the next attempt something concrete to do.
        for mutate in (
            lambda s: setattr(s, "candidate_files", []),
            lambda s: setattr(s, "patch", ""),
            lambda s: (setattr(s, "patch_apply_ok", False), setattr(s, "failure_type", "apply_failed")),
            lambda s: (setattr(s, "test_l1_syntax_ok", False)),
            lambda s: (setattr(s, "test_passed", False)),
        ):
            state = _failed_state()
            mutate(state)
            analysis = analyze_failure(state)
            self.assertTrue(analysis.suggested_fix_direction.strip())
            self.assertTrue(analysis.recovery_action.strip())
            self.assertTrue(analysis.recommended_reentry_node.strip())
            self.assertTrue(analysis.evidence)


def _failed_state() -> AgentState:
    """A state that has reached the reviewer stage and is otherwise healthy.

    Individual tests break exactly one stage so the rule engine attributes that
    stage. Defaults here represent 'everything passed', so without mutation the
    classifier returns 'unknown'.
    """
    state = AgentState(
        issue_id="retro-test",
        issue_title="Fix the bug",
        issue_body="",
        repo_path=".",
        keywords=["bug", "fix"],
    )
    state.candidate_files = ["app.py"]
    state.patch = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-x = 1
+x = 2
"""
    state.patch_apply_ok = True
    state.test_l1_syntax_ok = True
    state.test_passed = True
    state.review_passed = True
    return state


if __name__ == "__main__":
    unittest.main()
