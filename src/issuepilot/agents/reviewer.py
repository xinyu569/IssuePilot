from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from issuepilot.agents.prompt_security import UNTRUSTED_INPUT_RULES, untrusted_block
from issuepilot.agents.reviewer_schema import ReviewerSchemaError, validate_reviewer_output
from issuepilot.core.models import LLMClient, LLMConfigurationError, LLMTransportError
from issuepilot.core.state import AgentState


def reviewer(
    state: AgentState,
    *,
    llm_client: LLMClient | None,
    require_tests: bool = True,
) -> AgentState:
    tests_satisfied = state.test_passed or not require_tests
    if state.reviewer_mode == "llm" and state.patch_apply_ok and tests_satisfied and state.changed_files:
        return _run_llm_reviewer(state, llm_client, require_tests=require_tests)
    return _run_rule_reviewer(state, require_tests=require_tests)


def _run_rule_reviewer(state: AgentState, *, require_tests: bool = True) -> AgentState:
    if not state.patch_apply_ok:
        output = _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="Patch did not apply.",
            evidence=state.patch_error_detail or state.test_stderr or "git apply rejected the patch.",
            failure_type=state.failure_type or "patch_error",
            retry_instruction="Generate a valid unified diff that applies cleanly.",
            risk_files=[],
        )
    elif require_tests and not state.test_passed:
        output = _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="Configured tests did not pass.",
            evidence=(
                state.test_stdout or state.test_stderr or "The configured test command returned a non-zero exit code."
            ),
            failure_type="test_failure",
            retry_instruction="Use the test output to repair the patch.",
            risk_files=state.changed_files,
        )
    elif not state.changed_files:
        output = _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="No files were changed, so the issue cannot be considered resolved.",
            evidence="The patch applied but changed_files is empty.",
            failure_type="review_failed",
            retry_instruction="Generate a patch that changes the files needed to satisfy the acceptance criteria.",
            risk_files=[],
        )
    else:
        reason = (
            "Patch application and tests passed. Semantic review is a placeholder in the MVP."
            if require_tests
            else "Patch application passed; no local test verdict was required for this evaluation gate."
        )
        evidence = (
            "patch_apply_ok and test_passed are both true."
            if require_tests
            else "patch_apply_ok is true; official harness scoring remains pending."
        )
        output = _build_output(
            passed=True,
            criteria=state.acceptance_criteria,
            reason=reason,
            evidence=evidence,
            failure_type="none",
            retry_instruction="",
            risk_files=state.changed_files,
        )

    output = validate_reviewer_output(output)
    state.reviewer_output = output
    state.review_passed = output["passed"]
    state.review_reason = _review_reason(output)
    state.retry_instruction = output["retry_instruction"]
    state.failure_type = None if output["failure_type"] == "none" else output["failure_type"]
    state.status = "reviewed"
    return state


def _run_llm_reviewer(
    state: AgentState,
    llm_client: LLMClient | None,
    *,
    require_tests: bool = True,
) -> AgentState:
    if llm_client is None:
        raise ValueError("llm_client is required when reviewer_mode is 'llm'.")
    try:
        raw_output = llm_client.complete(_build_llm_prompt(state, require_tests=require_tests))
        state.reviewer_raw_output = raw_output
        output = _parse_reviewer_output(raw_output)
        state.reviewer_parse_success = True
        state.reviewer_parse_error = None
    except (LLMConfigurationError, LLMTransportError, ReviewerSchemaError, json.JSONDecodeError) as exc:
        state.reviewer_parse_success = False
        state.reviewer_parse_error = f"{type(exc).__name__}: {exc}"
        output = _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="LLM Reviewer output could not be produced or validated.",
            evidence=state.reviewer_parse_error,
            failure_type="llm_configuration_error" if isinstance(exc, LLMConfigurationError) else "review_failed",
            retry_instruction="Re-run Reviewer after fixing LLM reviewer configuration or output schema.",
            risk_files=state.changed_files,
        )

    output = _enforce_fail_closed_gates(state, output, require_tests=require_tests)
    output = validate_reviewer_output(output)
    state.reviewer_output = output
    state.review_passed = output["passed"]
    state.review_reason = _review_reason(output)
    state.retry_instruction = output["retry_instruction"]
    state.failure_type = None if output["failure_type"] == "none" else output["failure_type"]
    state.status = "reviewed"
    return state


def _parse_reviewer_output(raw_output: str) -> dict[str, Any]:
    payload = _extract_json_payload(raw_output)
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ReviewerSchemaError("Reviewer output must be a JSON object.")
    return validate_reviewer_output(data)


def _extract_json_payload(raw_output: str) -> str:
    stripped = raw_output.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def _enforce_fail_closed_gates(
    state: AgentState,
    output: dict[str, Any],
    *,
    require_tests: bool = True,
) -> dict[str, Any]:
    if not state.patch_apply_ok:
        return _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="Patch did not apply.",
            evidence=state.patch_error_detail or "git apply rejected the patch.",
            failure_type=state.failure_type or "patch_error",
            retry_instruction="Generate a valid unified diff that applies cleanly.",
            risk_files=[],
        )
    if require_tests and not state.test_passed:
        return _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="Configured tests did not pass.",
            evidence=state.test_stdout or state.test_stderr or "The configured test command failed.",
            failure_type="test_failure",
            retry_instruction="Use the test output to repair the patch.",
            risk_files=state.changed_files,
        )
    if not state.changed_files:
        return _build_output(
            passed=False,
            criteria=state.acceptance_criteria,
            reason="No files were changed, so the issue cannot be considered resolved.",
            evidence="The patch applied but changed_files is empty.",
            failure_type="review_failed",
            retry_instruction="Generate a patch that changes files needed to satisfy the acceptance criteria.",
            risk_files=[],
        )
    return output


def _build_llm_prompt(state: AgentState, *, require_tests: bool = True) -> str:
    sections = [
        UNTRUSTED_INPUT_RULES,
        "",
        "Reviewer contract:",
        _load_reviewer_contract(),
    ]
    if not require_tests:
        sections.extend(
            [
                "",
                "Contract amendment (this overrides judgment rule 2):",
                "test_evidence_required is false. Local tests were not executed.",
                "test_passed=false and empty test output are expected and are not blocking.",
                "Judge the patch against the issue using only the patch, changed files, and issue text.",
                "Do not set passed=false or failure_type=test_failure merely because tests were not run.",
            ]
        )
    sections.extend(
        [
            "",
            untrusted_block("issue_title", state.issue_title),
            untrusted_block("issue_body", state.issue_body),
            untrusted_block("intent", state.intent),
            "Acceptance criteria:",
            untrusted_block("acceptance_criteria", "\n".join(f"- {item}" for item in state.acceptance_criteria)),
            "Context chunks:",
            untrusted_block(
                "context_chunks",
                "\n".join(
                    f"- {chunk.get('file')}: {chunk.get('content', '')[:1000]}" for chunk in state.context_chunks
                ),
            ),
            "Patch:",
            untrusted_block("patch", state.patch[:6000]),
            "Changed files:",
            untrusted_block("changed_files", "\n".join(f"- {item}" for item in state.changed_files)),
            f"patch_apply_ok: {state.patch_apply_ok}",
            untrusted_block("patch_error_detail", state.patch_error_detail or "N/A"),
            f"test_command: {state.test_command or 'N/A'}",
            f"test_evidence_required: {require_tests}",
            f"test_passed: {state.test_passed}",
            untrusted_block("test_stdout", state.test_stdout[-2000:] if state.test_stdout else "N/A"),
            untrusted_block("test_stderr", state.test_stderr[-2000:] if state.test_stderr else "N/A"),
            "Return the strict JSON object required by the Reviewer contract above.",
        ]
    )
    return "\n".join(sections)


def _load_reviewer_contract() -> str:
    return files("issuepilot.prompts").joinpath("reviewer.txt").read_text(encoding="utf-8").strip()


def _build_output(
    passed: bool,
    criteria: list[str],
    reason: str,
    evidence: str,
    failure_type: str,
    retry_instruction: str,
    risk_files: list[str],
) -> dict[str, object]:
    criteria_items = criteria or ["The implementation satisfies the issue description."]
    return {
        "passed": passed,
        "criteria_results": [
            {
                "criterion": criterion,
                "satisfied": passed,
                "evidence": evidence,
                "reason": reason,
            }
            for criterion in criteria_items
        ],
        "risk_files": risk_files,
        "blocking_issues": [] if passed else [reason],
        "failure_type": failure_type,
        "retry_instruction": retry_instruction,
    }


def _review_reason(output: dict[str, object]) -> str:
    blocking = output.get("blocking_issues")
    if isinstance(blocking, list) and blocking:
        return str(blocking[0])
    criteria = output.get("criteria_results")
    if isinstance(criteria, list) and criteria and isinstance(criteria[0], dict):
        return str(criteria[0].get("reason", ""))
    return ""
