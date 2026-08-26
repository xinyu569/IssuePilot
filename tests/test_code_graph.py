from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from issuepilot.search.code_graph import (
    build_code_graph,
    expand_from_seeds,
    rank_candidates,
    resolve_seed_sets,
    resolve_seeds,
)
from issuepilot.search.file_access import HostFileAccess


class CodeGraphBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path(tempfile.mkdtemp(prefix="issuepilot_code_graph_"))
        (self.tmp_root / "a.py").write_text(
            "from b import Foo\n\n"
            "def run():\n"
            "    return Foo()\n",
            encoding="utf-8",
        )
        (self.tmp_root / "b.py").write_text(
            "class Foo:\n"
            "    pass\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def test_import_edges_connect_files(self) -> None:
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        self.assertIn("a.py", graph.files)
        self.assertIn("b.py", graph.files)
        self.assertIn("b.py", graph.imports.get("a.py", ()))

    def test_safe_ref_edges_connect_low_ambiguity_definitions(self) -> None:
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        self.assertIn("a.py", graph.safe_refs)
        # Minimal function-level nodes are encoded as `path.py::Symbol`.
        self.assertIn("b.py::Foo", graph.safe_refs["a.py"])

    def test_expand_from_seed_reaches_import_neighbors(self) -> None:
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        candidates = expand_from_seeds(graph, ["a.py"], hops=1, limit=5)
        self.assertIn("b.py", candidates)

    def test_resolve_seeds_from_symbol(self) -> None:
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        seeds = resolve_seeds(graph, mentioned_paths=[], mentioned_symbols=["Foo"])
        self.assertEqual(seeds, ["b.py"])

    def test_resolve_seed_sets_requires_high_confidence_for_strong_symbol_seed(self) -> None:
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        strong, weak = resolve_seed_sets(graph, mentioned_paths=[], mentioned_symbols=["Foo"])
        self.assertEqual(strong, ["b.py"])
        self.assertEqual(weak, [])

    def test_rank_candidates_marks_hubs_and_applies_suppression(self) -> None:
        (self.tmp_root / "hub.py").write_text("class Hub:\n    pass\n", encoding="utf-8")
        for index in range(20):
            (self.tmp_root / f"leaf_{index}.py").write_text(
                "from hub import Hub\n"
                "def use_hub():\n"
                "    return Hub()\n",
                encoding="utf-8",
            )
        graph = build_code_graph(HostFileAccess(self.tmp_root))
        ranks = rank_candidates(
            graph,
            seed_files=["leaf_0.py"],
            mentioned_paths=[],
            mentioned_symbols=["Hub"],
            hops=1,
            limit=20,
        )
        hub = next((row for row in ranks if row.file == "hub.py"), None)
        self.assertIsNotNone(hub)
        self.assertTrue(bool(hub and hub.is_hub))


if __name__ == "__main__":
    unittest.main()

