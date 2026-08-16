from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

from minisweagent.models.test_models import DeterministicModel, make_output

from issuepilot.core.mini_runner import run_mini
from issuepilot.core.state import AgentState
from issuepilot.engines.mini_engine import MiniEngine

_SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"


class MiniRunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_root = Path.cwd() / ".tmp_tests" / self._testMethodName
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)
        self.repo = self.tmp_root / "repo"
        self.repo.mkdir(parents=True)
        self._git("init", "-b", "main")
        (self.repo / "app.py").write_text("def answer():\n    return 41\n", encoding="utf-8")
        self._git("add", "app.py")
        self._git("-c", "user.email=test@example.test", "-c", "user.name=Test", "commit", "-m", "baseline")

    def tearDown(self) -> None:
        if self.tmp_root.exists():
            shutil.rmtree(self.tmp_root)

    def test_runs_independent_verification_and_rule_gate(self) -> None:
        model = DeterministicModel(
            outputs=[
                make_output("implement", [{"command": _write_answer_and_patch(42)}], 0.1),
                make_output("submit", [{"command": _SUBMIT}], 0.2),
            ]
        )
        client = _FakeModelClient(model)
        engine = MiniEngine(llm_client=client)  # type: ignore[arg-type]

        final_state = run_mini(self._state(expected=42), engine)

        self.assertEqual(final_state.status, "success")
        self.assertEqual(final_state.engine_exit_status, "Submitted")
        self.assertTrue(final_state.patch_apply_ok)
        self.assertTrue(final_state.test_passed)
        self.assertTrue(final_state.review_passed)
        self.assertEqual(final_state.changed_files, ["app.py"])
        self.assertIsNotNone(final_state.test_evidence)
        self.assertTrue(final_state.test_evidence["patch_apply_ok"])  # type: ignore[index]
        self.assertEqual(final_state.model_calls, 2)
        self.assertAlmostEqual(final_state.model_cost, 0.3)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 42\n")

    def test_test_failure_feedback_continues_same_agent_session(self) -> None:
        model = DeterministicModel(
            outputs=[
                make_output("first attempt", [{"command": _write_answer_and_patch(42)}], 0.1),
                make_output("submit first", [{"command": _SUBMIT}], 0.1),
                make_output("repair", [{"command": _write_answer_and_patch(43)}], 0.1),
                make_output("submit repair", [{"command": _SUBMIT}], 0.1),
            ]
        )
        engine = MiniEngine(llm_client=_FakeModelClient(model))  # type: ignore[arg-type]

        final_state = run_mini(self._state(expected=43), engine)

        self.assertEqual(final_state.status, "success")
        self.assertEqual(final_state.retry_count, 1)
        self.assertEqual(len(final_state.attempts), 2)
        self.assertEqual(final_state.attempts[0].failure_type, "test_failure")
        self.assertEqual(final_state.model_calls, 4)
        self.assertEqual(len([event for event in final_state.trajectory if event["node"] == "MiniAgentStep"]), 4)
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def answer():\n    return 43\n")

    def test_non_submitted_exit_terminates_without_retry(self) -> None:
        model = DeterministicModel(
            outputs=[make_output("inspect", [{"command": "git status --short"}], 0.1)]
        )
        engine = MiniEngine(
            llm_client=_FakeModelClient(model),  # type: ignore[arg-type]
            agent_options={"step_limit": 1},
        )

        final_state = run_mini(self._state(expected=42), engine)

        self.assertEqual(final_state.status, "failed")
        self.assertEqual(final_state.failure_type, "engine_exit")
        self.assertEqual(final_state.engine_exit_status, "LimitsExceeded")
        self.assertEqual(final_state.retry_count, 0)
        self.assertEqual(len(final_state.attempts), 1)
        self.assertEqual(final_state.model_calls, 1)
        self.assertIsNone(final_state.test_evidence)

    def test_dirty_baseline_fails_before_model_call(self) -> None:
        (self.repo / "app.py").write_text("dirty\n", encoding="utf-8")
        client = _FakeModelClient(DeterministicModel(outputs=[]))
        engine = MiniEngine(llm_client=client)  # type: ignore[arg-type]

        final_state = run_mini(self._state(expected=42), engine)

        self.assertEqual(final_state.status, "failed")
        self.assertEqual(final_state.failure_type, "baseline_error")
        self.assertEqual(client.calls, 0)

    def _state(self, *, expected: int) -> AgentState:
        return AgentState(
            issue_id=f"mini-{expected}",
            issue_title=f"answer should return {expected}",
            issue_body=f"Expected behavior: answer() should return {expected}.",
            repo_path=str(self.repo),
            test_command=f'"{sys.executable}" -c "import app; assert app.answer() == {expected}"',
            reviewer_mode="rule",
            max_retries=2,
            report_dir=str(self.tmp_root / "report"),
        )

    def _git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            check=True,
        )
        return result.stdout.strip()


class _FakeModelClient:
    cost = 0.0
    n_calls = 0

    def __init__(self, model: DeterministicModel) -> None:
        self.model = model
        self.calls = 0

    def get_model(self, *, single_turn: bool, model_settings: dict[str, Any]) -> DeterministicModel:
        self.calls += 1
        return self.model


def _write_answer_and_patch(value: int) -> str:
    return f"printf 'def answer():\\n    return {value}\\n' > app.py && git diff > patch.txt"


if __name__ == "__main__":
    unittest.main()
