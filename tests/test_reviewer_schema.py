from __future__ import annotations

import unittest

from issuepilot.agents.reviewer_schema import ReviewerSchemaError, validate_reviewer_output


class ReviewerSchemaTest(unittest.TestCase):
    def test_valid_reviewer_output_passes(self) -> None:
        output = {
            "passed": False,
            "criteria_results": [
                {
                    "criterion": "Tests should pass",
                    "satisfied": False,
                    "evidence": "test failed",
                    "reason": "Configured tests failed",
                }
            ],
            "risk_files": ["app.py"],
            "blocking_issues": ["Configured tests failed"],
            "failure_type": "test_failure",
            "retry_instruction": "Fix the failing test.",
        }

        self.assertIs(validate_reviewer_output(output), output)

    def test_invalid_failure_type_fails(self) -> None:
        output = {
            "passed": False,
            "criteria_results": [],
            "risk_files": [],
            "blocking_issues": [],
            "failure_type": "surprise",
            "retry_instruction": "",
        }

        with self.assertRaises(ReviewerSchemaError):
            validate_reviewer_output(output)


if __name__ == "__main__":
    unittest.main()
