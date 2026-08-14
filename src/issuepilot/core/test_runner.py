from __future__ import annotations

import subprocess
import time
from pathlib import Path

from issuepilot.core.state import AgentState


def test_runner(state: AgentState) -> AgentState:
    if not state.test_command:
        state.test_passed = True
        state.test_stdout = "No test command configured; marked as passed for dummy pipeline."
        state.test_stderr = ""
        state.failing_tests = []
        state.test_duration_sec = 0.0
        state.status = "tested"
        return state

    repo = Path(state.repo_path)
    started = time.perf_counter()
    result = subprocess.run(
        state.test_command,
        shell=True,
        cwd=repo,
        text=True,
        capture_output=True,
        timeout=300,
    )
    state.test_duration_sec = round(time.perf_counter() - started, 3)
    state.test_passed = result.returncode == 0
    state.test_stdout = result.stdout
    state.test_stderr = result.stderr
    state.failing_tests = _extract_failing_tests(result.stdout + "\n" + result.stderr)
    state.status = "tested"
    if not state.test_passed:
        state.failure_type = "test_failure"
    return state


def _extract_failing_tests(output: str) -> list[str]:
    failures: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("FAILED "):
            failures.append(stripped)
    return failures[:20]
