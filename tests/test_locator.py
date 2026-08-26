from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from issuepilot.agents.locator import locator
from issuepilot.core.state import AgentState
from issuepilot.search.file_access import HostFileAccess
from issuepilot.search.hybrid_search import hybrid_search


class LocatorGraphGatingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path(tempfile.mkdtemp(prefix="issuepilot_locator_"))

        (self.tmp_root / "baseline_a.py").write_text(
            "def alpha():\n"
            "    return 'marker alpha marker'\n",
            encoding="utf-8",
        )
        (self.tmp_root / "baseline_b.py").write_text(
            "def beta():\n"
            "    return 'marker beta marker'\n",
            encoding="utf-8",
        )
        (self.tmp_root / "baseline_c.py").write_text("VALUE='marker'\n", encoding="utf-8")
        (self.tmp_root / "baseline_d.py").write_text("VALUE='marker marker'\n", encoding="utf-8")
        (self.tmp_root / "baseline_e.py").write_text("VALUE='marker marker marker'\n", encoding="utf-8")
        (self.tmp_root / "prod_target.py").write_text(
            "class UniqueTraceTarget:\n"
            "    pass\n",
            encoding="utf-8",
        )
        (self.tmp_root / "entry.py").write_text(
            "from prod_target import UniqueTraceTarget\n"
            "def run():\n"
            "    return UniqueTraceTarget()\n",
            encoding="utf-8",
        )
        (self.tmp_root / "tests").mkdir(parents=True, exist_ok=True)
        (self.tmp_root / "tests" / "test_focus.py").write_text(
            "def test_focus_marker():\n"
            "    assert 'marker'\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_root, ignore_errors=True)

    def _state(
        self,
        *,
        seed_symbols: list[str],
        keywords: list[str],
        mentioned_paths: list[str],
        issue_body: str = "",
    ) -> AgentState:
        state = AgentState(
            issue_id="loc-test",
            issue_title="",
            issue_body=issue_body,
            repo_path=str(self.tmp_root),
            locator_mode="full",
        )
        state.keywords = keywords
        state.mentioned_symbols = seed_symbols
        state.mentioned_paths = mentioned_paths
        return state

    def test_no_seed_returns_exact_baseline_order(self) -> None:
        state = self._state(seed_symbols=[], keywords=["marker"], mentioned_paths=[])
        baseline = hybrid_search(
            HostFileAccess(self.tmp_root),
            ["marker"],
            limit=12,
            mode="full",
            mentioned_paths=[],
        )
        result = locator(state, file_access=HostFileAccess(self.tmp_root))
        self.assertEqual(result.candidate_files, [row.file for row in baseline])

    def test_top5_stays_baseline_without_strong_graph_evidence(self) -> None:
        state = self._state(
            seed_symbols=["UniqueTraceTarget"],
            keywords=["marker"],
            mentioned_paths=[],
        )
        result = locator(state, file_access=HostFileAccess(self.tmp_root))
        baseline = hybrid_search(
            HostFileAccess(self.tmp_root),
            ["marker"],
            limit=12,
            mode="full",
            mentioned_paths=[],
        )
        baseline_non_test = [row.file for row in baseline if "tests/" not in row.file]
        self.assertEqual(result.candidate_files[:5], baseline_non_test[:5])

    def test_test_file_blocked_from_top5_without_explicit_request(self) -> None:
        state = self._state(
            seed_symbols=["test_focus_marker"],
            keywords=["marker"],
            mentioned_paths=[],
        )
        result = locator(state, file_access=HostFileAccess(self.tmp_root))
        self.assertNotIn("tests/test_focus.py", result.candidate_files[:5])

    def test_hub_suppression_blocks_weak_hub_promotion(self) -> None:
        (self.tmp_root / "hub.py").write_text("class Hub:\n    pass\n", encoding="utf-8")
        for index in range(20):
            (self.tmp_root / f"mod_{index}.py").write_text(
                "from hub import Hub\n"
                "def build():\n"
                "    return Hub()\n",
                encoding="utf-8",
            )
        state = self._state(seed_symbols=["Hub"], keywords=["marker"], mentioned_paths=[])
        result = locator(state, file_access=HostFileAccess(self.tmp_root))
        self.assertNotEqual(result.candidate_files[0], "hub.py")


if __name__ == "__main__":
    unittest.main()

