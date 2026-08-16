from __future__ import annotations

import unittest
from pathlib import Path

import yaml


class IssuePilotActionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(".github/workflows/issuepilot.yml")
        self.text = self.path.read_text(encoding="utf-8")
        self.workflow = yaml.load(self.text, Loader=yaml.BaseLoader)

    def test_trigger_is_only_issue_labeled(self) -> None:
        self.assertEqual(self.workflow["on"], {"issues": {"types": ["labeled"]}})
        self.assertNotIn("pull_request_target", self.text)
        self.assertNotIn("issue_comment:", self.text)

    def test_analysis_job_has_read_only_permission_and_no_github_token(self) -> None:
        analyze = self.workflow["jobs"]["analyze"]

        self.assertEqual(analyze["permissions"], {"contents": "read"})
        self.assertEqual(self.workflow["permissions"], {})
        analyze_text = yaml.safe_dump(analyze)
        self.assertNotIn("GITHUB_TOKEN", analyze_text)
        self.assertNotIn("--open-pr", analyze_text)
        checkout = analyze["steps"][0]
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        validation_steps = [
            step for step in analyze["steps"] if step.get("name") == "Validate IssuePilot configuration"
        ]
        self.assertEqual(len(validation_steps), 1)
        self.assertIn("ISSUEPILOT_DOCKER_IMAGE variable is required", validation_steps[0]["run"])
        self.assertIn("ISSUEPILOT_TEST_COMMAND variable is required", validation_steps[0]["run"])

    def test_publish_job_is_opt_in_and_owns_only_required_write_permissions(self) -> None:
        publish = self.workflow["jobs"]["publish"]

        self.assertIn("ISSUEPILOT_OPEN_PR", publish["if"])
        self.assertEqual(
            publish["permissions"],
            {"contents": "write", "pull-requests": "write", "issues": "write"},
        )
        publish_text = yaml.safe_dump(publish)
        self.assertIn("GITHUB_TOKEN", publish_text)
        self.assertIn("--open-pr", publish_text)
        checkout = publish["steps"][0]
        self.assertEqual(checkout["with"]["persist-credentials"], "false")


if __name__ == "__main__":
    unittest.main()
