from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

from issuepilot.integrations.github import (
    AllowedRepositories,
    GitHubIntegrationError,
    GitHubIssue,
    GitHubReader,
    IssueRef,
    parse_issue_url,
    prepare_repository,
)


class GitHubReaderTest(unittest.TestCase):
    def test_fetches_title_body_labels_without_comments(self) -> None:
        transport = _ReadOnlyTransport(
            {
                "/repos/openai/issuepilot/issues/12": {
                    "title": "Fix answer",
                    "body": "Expected behavior: return 42.",
                    "labels": [{"name": "issuepilot"}, {"name": "bug"}],
                    "html_url": "https://github.com/openai/issuepilot/issues/12",
                },
                "/repos/openai/issuepilot": {
                    "default_branch": "main",
                    "clone_url": "https://attacker.example/repository.git",
                },
            }
        )
        reader = GitHubReader(transport=transport, api_url="https://api.example.test")

        issue = reader.fetch_issue(
            "https://github.com/openai/issuepilot/issues/12",
            allowlist=AllowedRepositories(["openai/issuepilot"]),
        )

        self.assertEqual(issue.ref, IssueRef("openai", "issuepilot", 12))
        self.assertEqual(issue.labels, ("issuepilot", "bug"))
        self.assertEqual(issue.default_branch, "main")
        self.assertEqual(issue.clone_url, "https://github.com/openai/issuepilot.git")
        self.assertEqual(transport.methods, ["GET", "GET"])
        self.assertTrue(all("comments" not in path for path in transport.paths))

    def test_non_allowlisted_repository_is_rejected_before_http(self) -> None:
        transport = _ReadOnlyTransport({})
        reader = GitHubReader(transport=transport)

        with self.assertRaisesRegex(GitHubIntegrationError, "not allowlisted"):
            reader.fetch_issue(
                "https://github.com/other/repo/issues/1",
                allowlist=AllowedRepositories(["openai/issuepilot"]),
            )

        self.assertEqual(transport.methods, [])

    def test_issue_url_parser_is_strict(self) -> None:
        self.assertEqual(
            parse_issue_url("https://github.com/openai/issuepilot/issues/3"),
            IssueRef("openai", "issuepilot", 3),
        )
        for invalid in (
            "http://github.com/openai/issuepilot/issues/3",
            "https://example.com/openai/issuepilot/issues/3",
            "https://github.com/openai/issuepilot/pull/3",
            "https://github.com/openai/issuepilot/issues/3?token=x",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(GitHubIntegrationError):
                parse_issue_url(invalid)


class PrepareRepositoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.source = self.tmp_root / "source"
        self.source.mkdir(parents=True)
        self._git(self.source, "init", "-b", "main")
        (self.source / "app.py").write_text("answer = 41\n", encoding="utf-8")
        self._git(self.source, "add", "app.py")
        self._git(
            self.source,
            "-c",
            "user.email=test@example.test",
            "-c",
            "user.name=Test",
            "commit",
            "-m",
            "baseline",
        )

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_prepares_shallow_repository_and_records_base_sha(self) -> None:
        issue = GitHubIssue(
            ref=IssueRef("openai", "issuepilot", 1),
            title="Fix",
            body="Body",
            labels=(),
            html_url="https://github.com/openai/issuepilot/issues/1",
            default_branch="main",
            clone_url=str(self.source),
        )

        prepared = prepare_repository(issue, destination_root=self.tmp_root / "work")

        self.assertEqual((prepared.path / "app.py").read_text(encoding="utf-8"), "answer = 41\n")
        self.assertEqual(prepared.ref, "main")
        self.assertEqual(prepared.base_sha, self._git(prepared.path, "rev-parse", "HEAD"))

    def _git(self, cwd: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()


class _Response:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self.payload


class _ReadOnlyTransport:
    def __init__(self, payloads: dict[str, dict[str, Any]]) -> None:
        self.payloads = payloads
        self.methods: list[str] = []
        self.paths: list[str] = []

    def request(self, method: str, url: str, **_kwargs: Any) -> _Response:
        if method != "GET":
            raise AssertionError(f"Unexpected write request: {method} {url}")
        path = url.removeprefix("https://api.example.test")
        self.methods.append(method)
        self.paths.append(path)
        return _Response(self.payloads[path])


if __name__ == "__main__":
    unittest.main()
