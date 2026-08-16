from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from issuepilot.core.github_workflow import GitHubAnalysisArtifact
from issuepilot.core.publication import PublicationResult, build_publication_draft
from issuepilot.core.state import AgentState
from issuepilot.integrations.github import GitHubIssue, IssueRef
from issuepilot.run.cli import (
    app,
    docker_environment_options,
    require_isolated_docker_credentials,
)


class GitHubCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.tmp_root.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_publish_is_dry_run_without_open_pr(self) -> None:
        artifact_path = self.tmp_root / "analysis.json"
        artifact_path.write_text(json.dumps(_artifact().to_dict()), encoding="utf-8")

        with patch("issuepilot.run.cli.GitHubPublisher") as publisher:
            result = CliRunner().invoke(app, ["publish", str(artifact_path)])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('"published": false', result.output)
        publisher.assert_not_called()

    def test_publish_logs_non_secret_intent_before_mocked_write(self) -> None:
        artifact = _artifact()
        artifact_path = self.tmp_root / "analysis.json"
        artifact_path.write_text(json.dumps(artifact.to_dict()), encoding="utf-8")

        with (
            patch.dict("os.environ", {"GITHUB_TOKEN": "test-token"}),
            patch("issuepilot.run.cli.GitHubPublisher"),
            patch(
                "issuepilot.run.cli.publish_analysis",
                return_value=PublicationResult(
                    kind="pull_request",
                    branch_name=artifact.draft.branch_name,
                    commit_sha="a" * 40,
                    remote_url="https://github.com/openai/issuepilot/pull/1",
                ),
            ) as publish,
        ):
            result = CliRunner().invoke(app, ["publish", str(artifact_path), "--open-pr"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('"event": "publication_intent"', result.output)
        self.assertIn('"changed_files":', result.output)
        self.assertIn(artifact.draft.patch_sha256 or "missing", result.output)
        self.assertNotIn("test-token", result.output)
        publish.assert_called_once()

    def test_docker_options_bind_repo_and_forward_no_credentials(self) -> None:
        options = docker_environment_options(self.tmp_root, image="python:3.12")

        self.assertEqual(options["cwd"], "/workspace")
        self.assertEqual(options["forward_env"], [])
        self.assertTrue(
            any(
                f"src={self.tmp_root.resolve()},dst=/workspace" in argument
                for argument in options["run_args"]
            )
        )

    def test_docker_options_reject_credentials(self) -> None:
        with self.assertRaisesRegex(ValueError, "GITHUB_TOKEN"):
            require_isolated_docker_credentials({"forward_env": ["GITHUB_TOKEN"]})
        with self.assertRaisesRegex(ValueError, "ISSUEPILOT_LLM_API_KEY"):
            require_isolated_docker_credentials({"env": {"ISSUEPILOT_LLM_API_KEY": "redacted"}})


def _artifact() -> GitHubAnalysisArtifact:
    issue = GitHubIssue(
        ref=IssueRef("openai", "issuepilot", 12),
        title="Fix answer",
        body="Return 42.",
        labels=("issuepilot",),
        html_url="https://github.com/openai/issuepilot/issues/12",
        default_branch="main",
        clone_url="https://github.com/openai/issuepilot.git",
    )
    patch_text = (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-answer = 41\n"
        "+answer = 42\n"
    )
    state = AgentState(
        issue_id="12",
        issue_title=issue.title,
        issue_body=issue.body,
        repo_path="/tmp/repo",
        patch=patch_text,
        patch_apply_ok=True,
        test_passed=True,
        review_passed=True,
        status="success",
    )
    return GitHubAnalysisArtifact(
        schema_version=1,
        issue=issue,
        base_sha="a" * 40,
        base_ref="main",
        patch=patch_text,
        draft=build_publication_draft(issue, state),
    )


if __name__ == "__main__":
    unittest.main()
