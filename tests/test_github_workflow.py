from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import Any

from issuepilot.core.github_workflow import (
    GitHubAnalysisArtifact,
    load_analysis_artifact,
    publish_analysis,
    run_github_analysis,
)
from issuepilot.core.state import AgentState
from issuepilot.integrations.github import (
    AllowedRepositories,
    GitHubIssue,
    GitHubReader,
    IssueRef,
    PreparedRepository,
)


class GitHubAnalysisTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_default_analysis_path_performs_get_requests_only(self) -> None:
        transport = _ReadOnlyTransport()
        runner = _SuccessfulRunner()

        outcome = run_github_analysis(
            _issue().html_url,
            reader=GitHubReader(transport=transport, api_url="https://api.example.test"),
            allowlist=AllowedRepositories(["openai/issuepilot"]),
            engine_builder=lambda _prepared: object(),  # type: ignore[arg-type,return-value]
            output_dir=self.tmp_root / "report",
            test_command="python -m pytest",
            max_cost=1.25,
            repository_preparer=self._prepare,
            state_runner=runner,  # type: ignore[arg-type]
        )

        self.assertEqual(transport.methods, ["GET", "GET"])
        self.assertTrue(all("comments" not in path for path in transport.paths))
        self.assertEqual(runner.max_cost, 1.25)
        self.assertEqual(outcome.artifact.draft.kind, "pull_request")
        self.assertEqual(outcome.artifact.patch, _patch())
        self.assertTrue(outcome.artifact_path.exists())
        self.assertEqual(load_analysis_artifact(outcome.artifact_path), outcome.artifact)

    def test_failed_gates_emit_comment_draft_without_pr_metadata(self) -> None:
        outcome = run_github_analysis(
            _issue().html_url,
            reader=GitHubReader(transport=_ReadOnlyTransport(), api_url="https://api.example.test"),
            allowlist=AllowedRepositories(["openai/issuepilot"]),
            engine_builder=lambda _prepared: object(),  # type: ignore[arg-type,return-value]
            output_dir=self.tmp_root / "report",
            test_command=None,
            repository_preparer=self._prepare,
            state_runner=_FailedRunner(),  # type: ignore[arg-type]
        )

        self.assertEqual(outcome.artifact.draft.kind, "issue_comment")
        self.assertIsNone(outcome.artifact.draft.branch_name)
        self.assertIsNone(outcome.artifact.draft.title)

    def _prepare(
        self,
        _issue_value: GitHubIssue,
        *,
        ref: str | None = None,
        destination_root: str | Path | None = None,
    ) -> PreparedRepository:
        return PreparedRepository(path=self.repo, base_sha="a" * 40, ref=ref or "main")


class PublishAnalysisTest(unittest.TestCase):
    def test_artifact_loader_ignores_clone_url_and_rejects_identity_mismatch(self) -> None:
        data = _artifact().to_dict()
        data["issue"]["clone_url"] = "https://attacker.example/repository.git"

        loaded = GitHubAnalysisArtifact.from_dict(data)

        self.assertEqual(loaded.issue.clone_url, "https://github.com/openai/issuepilot.git")
        data["issue"]["ref"]["owner"] = "other"
        with self.assertRaisesRegex(ValueError, "does not match"):
            GitHubAnalysisArtifact.from_dict(data)

    def test_artifact_loader_rejects_untrusted_branch_name(self) -> None:
        data = _artifact().to_dict()
        data["draft"]["branch_name"] = "--orphan=attacker"

        with self.assertRaisesRegex(ValueError, "branch name"):
            GitHubAnalysisArtifact.from_dict(data)

    def test_stale_base_is_rejected_before_any_write(self) -> None:
        publisher = _RecordingPublisher()
        artifact = _artifact()

        with self.assertRaisesRegex(ValueError, "base changed"):
            publish_analysis(
                artifact,
                publisher=publisher,
                git_token="test-token",
                repository_preparer=lambda *_args, **_kwargs: PreparedRepository(
                    path=Path("/tmp/not-used"),
                    base_sha="different",
                    ref="main",
                ),
            )

        self.assertEqual(publisher.write_count, 0)


class _SuccessfulRunner:
    def __init__(self) -> None:
        self.max_cost: float | None = None

    def __call__(self, state: AgentState, _engine: object, *, max_cost: float | None = None) -> AgentState:
        self.max_cost = max_cost
        state.acceptance_criteria = ["answer is 42"]
        state.patch = _patch()
        state.patch_apply_ok = True
        state.test_passed = True
        state.review_passed = True
        state.status = "success"
        return state


class _FailedRunner:
    def __call__(self, state: AgentState, _engine: object, *, max_cost: float | None = None) -> AgentState:
        state.status = "test_failure"
        state.failure_type = "test_failure"
        state.patch_error_detail = "Configured tests failed."
        return state


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _ReadOnlyTransport:
    def __init__(self) -> None:
        self.methods: list[str] = []
        self.paths: list[str] = []

    def request(self, method: str, url: str, **_kwargs: Any) -> _Response:
        if method != "GET":
            raise AssertionError(f"Unexpected write request: {method} {url}")
        path = url.removeprefix("https://api.example.test")
        self.methods.append(method)
        self.paths.append(path)
        if path.endswith("/issues/12"):
            return _Response(
                {
                    "title": "Fix answer",
                    "body": "Return 42.",
                    "labels": [{"name": "issuepilot"}],
                    "html_url": _issue().html_url,
                }
            )
        return _Response({"default_branch": "main"})


class _RecordingPublisher:
    def __init__(self) -> None:
        self.write_count = 0

    def create_pull_request(
        self,
        issue: GitHubIssue,
        *,
        head: str,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        self.write_count += 1
        return {"html_url": "https://github.com/openai/issuepilot/pull/1"}

    def create_issue_comment(self, issue: GitHubIssue, *, body: str) -> dict[str, Any]:
        self.write_count += 1
        return {"html_url": f"{issue.html_url}#issuecomment-1"}


def _artifact() -> GitHubAnalysisArtifact:
    state = AgentState(
        issue_id="12",
        issue_title="Fix answer",
        issue_body="Return 42.",
        repo_path="/tmp/repo",
        patch=_patch(),
        patch_apply_ok=True,
        test_passed=True,
        review_passed=True,
        status="success",
    )
    from issuepilot.core.publication import build_publication_draft

    return GitHubAnalysisArtifact(
        schema_version=1,
        issue=_issue(),
        base_sha="a" * 40,
        base_ref="main",
        patch=state.patch,
        draft=build_publication_draft(_issue(), state),
    )


def _issue() -> GitHubIssue:
    return GitHubIssue(
        ref=IssueRef("openai", "issuepilot", 12),
        title="Fix answer",
        body="Return 42.",
        labels=("issuepilot",),
        html_url="https://github.com/openai/issuepilot/issues/12",
        default_branch="main",
        clone_url="https://github.com/openai/issuepilot.git",
    )


def _patch() -> str:
    return (
        "diff --git a/app.py b/app.py\n"
        "--- a/app.py\n"
        "+++ b/app.py\n"
        "@@ -1 +1 @@\n"
        "-answer = 41\n"
        "+answer = 42\n"
    )


if __name__ == "__main__":
    unittest.main()
