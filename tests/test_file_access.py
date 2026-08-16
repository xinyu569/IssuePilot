from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import Any

from minisweagent.environments.local import LocalEnvironment

from issuepilot.search.file_access import EnvFileAccess, HostFileAccess
from issuepilot.search.hybrid_search import hybrid_search


class FileAccessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        (self.repo / "pkg").mkdir(parents=True)
        (self.repo / ".git").mkdir()
        (self.repo / "main.py").write_text("from helper import answer\n", encoding="utf-8")
        (self.repo / "helper.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        (self.repo / "pkg" / "notes.md").write_text("answer behavior\n", encoding="utf-8")
        (self.repo / ".git" / "config").write_text("ignored", encoding="utf-8")
        (self.repo / "image.png").write_bytes(b"not text")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_host_and_environment_access_return_same_text_files(self) -> None:
        host = HostFileAccess(self.repo)
        environment = _CountingEnvironment(LocalEnvironment(cwd=str(self.repo)))
        remote = EnvFileAccess(environment, workdir=str(self.repo))

        self.assertEqual(remote.list_files(), host.list_files())
        for path in host.list_files():
            self.assertEqual(remote.read_text(path), host.read_text(path))
        self.assertEqual(environment.commands, 2)

    def test_environment_search_uses_constant_command_count(self) -> None:
        environment = _CountingEnvironment(LocalEnvironment(cwd=str(self.repo)))
        access = EnvFileAccess(environment, workdir=str(self.repo))

        results = hybrid_search(access, ["answer"])

        self.assertEqual(results[0].file, "helper.py")
        self.assertIn("import-neighbor", results[0].matched_terms)
        self.assertEqual(environment.commands, 2)

    def test_rejects_parent_path_traversal(self) -> None:
        access = HostFileAccess(self.repo)

        with self.assertRaisesRegex(ValueError, "cannot traverse"):
            access.read_text("../secret.txt")


class _CountingEnvironment:
    def __init__(self, environment: LocalEnvironment) -> None:
        self.environment = environment
        self.commands = 0

    def execute(self, action: dict, cwd: str = "") -> dict[str, Any]:
        self.commands += 1
        return self.environment.execute(action, cwd=cwd)


if __name__ == "__main__":
    unittest.main()
