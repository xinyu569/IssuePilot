from __future__ import annotations

import unittest

from issuepilot.search.file_access import HostFileAccess
from issuepilot.search.hybrid_search import hybrid_search


class HybridSearchTest(unittest.TestCase):
    def test_import_neighbor_can_rank_above_entrypoint(self) -> None:
        results = hybrid_search(
            HostFileAccess("examples/config-repo"),
            ["load_config", "DEBUG", "false", "enabled", "string", "disable", "debug"],
        )

        self.assertGreaterEqual(len(results), 2)
        self.assertEqual(results[0].file, "env_reader.py")
        self.assertEqual(results[1].file, "config_loader.py")
        self.assertIn("import-neighbor", results[0].matched_terms)

    def test_keyword_only_does_not_follow_import_neighbor(self) -> None:
        results = hybrid_search(
            HostFileAccess("examples/config-repo"),
            ["load_config", "DEBUG", "false", "enabled", "string", "disable", "debug"],
            mode="keyword_only",
        )

        self.assertTrue(all("import-neighbor" not in result.matched_terms for result in results))


if __name__ == "__main__":
    unittest.main()
