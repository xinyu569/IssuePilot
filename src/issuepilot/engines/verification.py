from __future__ import annotations

import base64
import os
import shlex
import time
import uuid
from typing import Any

os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")

from minisweagent import Environment


def verify_patch(
    environment: Environment,
    *,
    workdir: str,
    patch: str,
    test_command: str | None,
) -> dict[str, Any]:
    """Reapply an agent patch to a clean baseline and run tests in the same environment."""

    evidence: dict[str, Any] = {
        "patch_apply_ok": False,
        "test_command": test_command,
        "test_passed": False,
        "test_stdout": "",
        "test_stderr": "",
        "test_duration_sec": 0.0,
        "changed_files": [],
        "failure_type": None,
        "failure_detail": "",
        "steps": [],
    }
    if not patch.strip():
        evidence.update(failure_type="empty_patch", failure_detail="MiniEngine submitted an empty patch.")
        return evidence

    patch_path = f"/tmp/issuepilot-verify-{uuid.uuid4().hex}.patch"
    stash_created = False
    try:
        normalized_patch = patch if patch.endswith("\n") else f"{patch}\n"
        encoded_patch = base64.b64encode(normalized_patch.encode("utf-8")).decode("ascii")
        write_result = _execute(
            environment,
            workdir,
            f"printf %s {shlex.quote(encoded_patch)} | base64 -d > {shlex.quote(patch_path)}",
        )
        _record_step(evidence, "write_patch", write_result, command="<redacted patch payload>")
        if write_result["returncode"] != 0:
            return _fail(evidence, "patch_error", "Could not stage submitted patch for verification.")

        before_stash = _execute(environment, workdir, "git rev-parse -q --verify refs/stash || true")
        _record_step(evidence, "stash_before", before_stash)
        stash_result = _execute(
            environment,
            workdir,
            "git stash push --include-untracked --message issuepilot-verification",
        )
        _record_step(evidence, "stash_agent_changes", stash_result)
        if stash_result["returncode"] != 0:
            return _fail(evidence, "baseline_error", "Could not stash agent changes before verification.")

        after_stash = _execute(environment, workdir, "git rev-parse -q --verify refs/stash || true")
        _record_step(evidence, "stash_after", after_stash)
        stash_created = bool(after_stash["output"].strip()) and after_stash["output"].strip() != before_stash[
            "output"
        ].strip()
        if not stash_created:
            return _fail(evidence, "empty_patch", "Agent worktree contained no changes to verify.")

        baseline_status = _execute(environment, workdir, "git status --porcelain")
        _record_step(evidence, "baseline_status", baseline_status)
        if baseline_status["returncode"] != 0 or baseline_status["output"].strip():
            _restore_stash(environment, workdir, evidence)
            stash_created = False
            return _fail(evidence, "baseline_error", "Repository baseline was not clean after stashing changes.")

        apply_check = _execute(environment, workdir, f"git apply --check {shlex.quote(patch_path)}")
        _record_step(evidence, "patch_check", apply_check)
        if apply_check["returncode"] != 0:
            _restore_stash(environment, workdir, evidence)
            stash_created = False
            return _fail(evidence, "patch_error", apply_check["output"] or "git apply --check rejected the patch.")

        apply_result = _execute(environment, workdir, f"git apply {shlex.quote(patch_path)}")
        _record_step(evidence, "patch_apply", apply_result)
        if apply_result["returncode"] != 0:
            _restore_stash(environment, workdir, evidence)
            stash_created = False
            return _fail(evidence, "patch_error", apply_result["output"] or "git apply rejected the patch.")

        status_result = _execute(environment, workdir, "git status --porcelain")
        _record_step(evidence, "changed_files", status_result)
        changed_files = _parse_changed_files(status_result["output"])
        evidence["changed_files"] = changed_files
        if status_result["returncode"] != 0 or not changed_files:
            _restore_stash(environment, workdir, evidence, reset_applied=True)
            stash_created = False
            return _fail(evidence, "empty_patch", "Applied patch did not produce repository changes.")

        drop_result = _execute(environment, workdir, "git stash drop stash@{0}")
        _record_step(evidence, "drop_agent_stash", drop_result)
        if drop_result["returncode"] == 0:
            stash_created = False
        else:
            evidence["cleanup_warning"] = "Verified patch applied, but the temporary agent stash could not be dropped."

        evidence["patch_apply_ok"] = True
        if not test_command:
            evidence["test_passed"] = True
            evidence["test_stdout"] = "No test command configured; patch application was verified."
            return evidence

        started = time.perf_counter()
        test_result = _execute(environment, workdir, test_command)
        evidence["test_duration_sec"] = round(time.perf_counter() - started, 3)
        evidence["test_stdout"] = test_result["output"]
        _record_step(evidence, "tests", test_result)
        evidence["test_passed"] = test_result["returncode"] == 0
        if not evidence["test_passed"]:
            return _fail(evidence, "test_failure", test_result["output"] or "Configured tests failed.")
        return evidence
    finally:
        cleanup_result = _execute(environment, workdir, f"rm -f {shlex.quote(patch_path)}")
        _record_step(evidence, "remove_verification_patch", cleanup_result)
        if stash_created:
            evidence["cleanup_warning"] = (
                "Verification exited with the generated agent stash still present as stash@{0}."
            )


def check_clean_worktree(environment: Environment, *, workdir: str) -> tuple[bool, str]:
    result = _execute(environment, workdir, "git status --porcelain")
    if result["returncode"] != 0:
        return False, result["output"] or "Could not inspect repository status."
    if result["output"].strip():
        return False, "MiniEngine requires a clean repository baseline before running."
    return True, ""


def _execute(environment: Environment, workdir: str, command: str) -> dict[str, Any]:
    result = environment.execute({"command": command}, cwd=workdir)
    return {
        "command": command,
        "returncode": int(result.get("returncode", -1)),
        "output": str(result.get("output", "")),
        "exception_info": str(result.get("exception_info", "")),
    }


def _record_step(
    evidence: dict[str, Any],
    name: str,
    result: dict[str, Any],
    *,
    command: str | None = None,
) -> None:
    evidence["steps"].append(
        {
            "name": name,
            "command": command if command is not None else result["command"],
            "returncode": result["returncode"],
            "output": result["output"],
            "exception_info": result["exception_info"],
        }
    )


def _restore_stash(
    environment: Environment,
    workdir: str,
    evidence: dict[str, Any],
    *,
    reset_applied: bool = False,
) -> None:
    if reset_applied:
        reset_result = _execute(environment, workdir, "git reset --hard HEAD")
        _record_step(evidence, "reset_failed_verification", reset_result)
    restore_result = _execute(environment, workdir, "git stash pop --index stash@{0}")
    _record_step(evidence, "restore_agent_changes", restore_result)
    if restore_result["returncode"] != 0:
        evidence["cleanup_warning"] = "Could not restore agent changes from stash@{0}."


def _fail(evidence: dict[str, Any], failure_type: str, detail: str) -> dict[str, Any]:
    evidence["failure_type"] = failure_type
    evidence["failure_detail"] = detail.strip()
    return evidence


def _parse_changed_files(status_output: str) -> list[str]:
    files: list[str] = []
    for line in status_output.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path and path not in files:
            files.append(path.strip('"'))
    return files
