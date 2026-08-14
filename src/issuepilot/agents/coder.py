from __future__ import annotations

from importlib.resources import files

from issuepilot.agents.coder_parser import CoderResult, parse_coder_output
from issuepilot.agents.prompt_security import UNTRUSTED_INPUT_RULES, untrusted_block
from issuepilot.core.models import LLMClient, LLMConfigurationError, LLMTransportError
from issuepilot.core.state import AgentState


def coder(state: AgentState, *, llm_client: LLMClient | None) -> AgentState:
    if state.coder_mode == "patch_file":
        state.patch = state.input_patch or ""
        state.coder_parse_success = True
        state.coder_parse_error = None
        state.coder_parse_warning = None
        state.coder_contract_exact = True
        _apply_default_pr(state)
    elif state.coder_mode == "dummy":
        state.patch = ""
        state.coder_parse_success = True
        state.coder_parse_error = None
        state.coder_parse_warning = None
        state.coder_contract_exact = True
        _apply_default_pr(state)
    elif state.coder_mode == "llm":
        _run_llm_coder(state, llm_client)
    else:
        state.patch = ""
        _apply_default_pr(state)

    return state


def _apply_default_pr(state: AgentState) -> None:
    state.pr_title = f"Resolve: {state.issue_title}".strip()
    context_note = ""
    if state.root_cause_file:
        context_note = f"\n\nLikely touched area: `{state.root_cause_file}`."
    state.pr_body = (
        "## Summary\n"
        f"- {state.intent or 'Address the requested issue.'}\n"
        f"{context_note}\n\n"
        "## Tests\n"
        "- Run the configured IssuePilot test command.\n"
    )


def _run_llm_coder(state: AgentState, llm_client: LLMClient | None) -> None:
    if llm_client is None:
        raise ValueError("llm_client is required when coder_mode is 'llm'.")
    try:
        raw_output = llm_client.complete(_build_llm_prompt(state))
    except LLMConfigurationError as exc:
        state.patch = ""
        state.coder_parse_success = False
        state.coder_parse_error = str(exc)
        state.coder_parse_warning = None
        state.coder_contract_exact = False
        state.failure_type = "llm_configuration_error"
        state.patch_error_detail = str(exc)
        return
    except LLMTransportError as exc:
        state.patch = ""
        state.coder_parse_success = False
        state.coder_parse_error = str(exc)
        state.coder_parse_warning = None
        state.coder_contract_exact = False
        state.failure_type = "llm_transport_error"
        state.patch_error_detail = str(exc)
        return

    result = parse_coder_output(raw_output)
    _apply_coder_result(state, result)


def _apply_coder_result(state: AgentState, result: CoderResult) -> None:
    state.coder_raw_output = result.raw_output
    state.coder_parse_success = result.parse_success
    state.coder_parse_error = result.parse_error
    state.coder_parse_warning = result.parse_warning
    state.coder_contract_exact = result.contract_exact
    if not result.parse_success:
        state.patch = ""
        state.pr_title = f"Resolve: {state.issue_title}".strip()
        state.pr_body = "## Summary\n- LLM output could not be parsed.\n\n## Tests\n- Not run.\n"
        state.failure_type = "llm_parse_error"
        state.patch_error_detail = result.parse_error or "LLM output could not be parsed."
        return

    state.patch = result.patch
    state.pr_title = result.pr_title
    state.pr_body = result.pr_body


def _build_llm_prompt(state: AgentState) -> str:
    return "\n".join(
        [
            UNTRUSTED_INPUT_RULES,
            "",
            "Coder contract:",
            _load_coder_contract(),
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
            "Previous patch application error:",
            untrusted_block("patch_error_detail", state.patch_error_detail or "N/A"),
            "Previous test stdout:",
            untrusted_block("test_stdout", state.test_stdout[-2000:] if state.test_stdout else "N/A"),
            "Previous test stderr:",
            untrusted_block("test_stderr", state.test_stderr[-2000:] if state.test_stderr else "N/A"),
            "Previous reviewer output:",
            untrusted_block("reviewer_output", str(state.reviewer_output) if state.reviewer_output else "N/A"),
            "Previous retry instruction:",
            untrusted_block("retry_instruction", state.retry_instruction or "N/A"),
            "Return the strict JSON object required by the Coder contract above.",
        ]
    )


def _load_coder_contract() -> str:
    return files("issuepilot.prompts").joinpath("coder.txt").read_text(encoding="utf-8").strip()
