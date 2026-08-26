"""Retrospector: structured failure attribution for the feedback loop.

This is the difference between "retry on failure" and a real feedback loop.
On every failed attempt the runner asks the retrospector *why* it failed, and
gets back a structured ``FailureAnalysis`` with a root-cause category, concrete
evidence, and a concrete next-step direction. That analysis is:

  1. injected into the next coder attempt (in-run informed retry), and
  2. persisted to the failure memory (cross-run experience accumulation).

Design, consistent with the review card: the rule engine decides the category
and direction from hard signals in the state; any LLM prose is downgraded to
``advisory_notes``. The system *proposes* fixes for human review; it never
silently rewrites its own prompts.

The categories are deliberately blind-safe: at runtime the agent does not know
the ground-truth file, so we never claim "wrong file" from an oracle. We infer
only from signals the agent actually has (locator output, patch apply result,
L1/L2/L3 layered tests, reviewer verdict).
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from issuepilot.core.state import AgentState, infer_failure_type

# Root-cause taxonomy. Each is a category the agent can detect *blind* (without
# ground truth) and act on. Ordered roughly from earliest pipeline stage to last.
ROOT_CAUSES = (
    "no_candidates_located",  # locator returned nothing to work with
    "empty_patch",            # coder produced no diff
    "patch_format_invalid",   # diff is malformed (headers/hunks)
    "patch_context_drift",    # diff is valid but does not apply to the file
    "syntax_error",           # L1: patch introduces a syntax error
    # L2 target-test signatures. These are intentionally more specific than
    # "incomplete_fix": different signatures imply different recovery actions.
    "assertion_mismatch",
    "attribute_error",
    "name_error",
    "import_error",
    "type_error",
    "test_collection_error",
    "timeout",
    "unknown_test_failure",
    "regression_introduced",  # L2 passes but L3 regression breaks existing tests
    "reviewer_block",         # tests pass but reviewer rejects
    "unknown",
)


@dataclass
class FailureAnalysis:
    attempt_id: int
    failure_type: str | None
    root_cause_category: str
    failure_signature: str = ""
    evidence: list[str] = field(default_factory=list)
    suggested_fix_direction: str = ""
    recovery_action: str = ""
    recommended_reentry_node: str = "Coder"
    constraints: list[str] = field(default_factory=list)
    confidence: float = 0.0
    requires_human_approval: bool = False
    advisory_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def as_lesson(self) -> str:
        """One-line, prompt-injectable summary for the next attempt."""
        route = f"{self.recommended_reentry_node}: " if self.recommended_reentry_node else ""
        constraints = ""
        if self.constraints:
            constraints = " Constraints: " + "; ".join(self.constraints[:3])
        return (
            f"[attempt {self.attempt_id}] {self.root_cause_category}"
            f" ({self.failure_signature or 'no signature'}): "
            f"{route}{self.recovery_action or self.suggested_fix_direction}"
            f"{constraints}"
        )


def analyze_failure(state: AgentState, prior_categories: list[str] | None = None) -> FailureAnalysis:
    """Attribute the current failed attempt to a root cause with evidence.

    ``prior_categories`` are the categories of earlier attempts in this run; a
    category that recurs is escalated (lower confidence in an automatic fix,
    ``requires_human_approval=True``) because blind retrying is not working.
    """
    prior_categories = prior_categories or []
    attempt_id = state.retry_count + 1
    failure_type = infer_failure_type(state)
    evidence: list[str] = []

    (
        category,
        signature,
        direction,
        action,
        reentry_node,
        constraints,
        confidence,
    ) = _classify(state, evidence)

    recurred = prior_categories.count(category)
    requires_human = confidence < 0.5 or recurred >= 1
    if recurred >= 1:
        evidence.append(
            f"Category '{category}' already seen {recurred} time(s) this run; "
            f"blind retry is not converging."
        )
        # A repeated category is weaker evidence that another retry will help.
        confidence = round(max(0.2, confidence - 0.2 * recurred), 2)

    advisory_notes: list[str] = []
    if state.review_reason and category != "reviewer_block":
        advisory_notes.append(f"Reviewer note: {state.review_reason}")

    return FailureAnalysis(
        attempt_id=attempt_id,
        failure_type=failure_type,
        root_cause_category=category,
        failure_signature=signature,
        evidence=evidence,
        suggested_fix_direction=direction,
        recovery_action=action,
        recommended_reentry_node=reentry_node,
        constraints=constraints,
        confidence=confidence,
        requires_human_approval=requires_human,
        advisory_notes=advisory_notes,
    )


def _classify(state: AgentState, evidence: list[str]) -> tuple[str, str, str, str, str, list[str], float]:
    """Return a routed failure attribution.

    Evaluated in pipeline order so the *earliest* broken stage is attributed
    (a syntax error masks a test failure, etc.).
    """
    # --- Stage: localization -------------------------------------------------
    if not state.candidate_files:
        evidence.append("Locator returned 0 candidate files.")
        return (
            "no_candidates_located",
            "no_candidates",
            "Widen localization: add issue keywords/symbols or raise the "
            "candidate limit so the coder has a file to edit.",
            "Rerun localization with broader keywords, symbol extraction, and a larger candidate set.",
            "Locator",
            [
                "Do not ask the coder to patch without at least one concrete file.",
                "Prefer symbol names and traceback frames from the issue over generic words.",
            ],
            0.8,
        )

    # --- Stage: patch generation / apply ------------------------------------
    if not state.patch.strip():
        evidence.append("Coder produced an empty patch.")
        if state.coder_parse_error:
            evidence.append(f"Coder parse error: {state.coder_parse_error}")
        return (
            "empty_patch",
            state.coder_parse_error or "empty_diff",
            "Coder emitted no diff. Check that context chunks are non-empty "
            "and the coder output contract is being followed.",
            "Regenerate a minimal unified diff and obey the exact patch output contract.",
            "Coder",
            [
                "Return only a unified diff plus PR metadata in the expected format.",
                "If context is insufficient, edit the primary target instead of refusing silently.",
            ],
            0.7,
        )

    if not state.patch_apply_ok:
        detail = state.patch_error_detail or "Patch did not apply."
        evidence.append(detail)
        if state.failure_type == "invalid_diff_format":
            return (
                "patch_format_invalid",
                "invalid_unified_diff",
                "Regenerate the diff with valid unified-diff headers and "
                "correct @@ hunk line counts.",
                "Repair the patch format without changing the intended fix.",
                "Coder",
                [
                    "Use diff --git headers, ---/+++ paths, and valid @@ hunk ranges.",
                    "Keep the semantic edit as small as possible.",
                ],
                0.85,
            )
        return (
            "patch_context_drift",
            "context_lines_do_not_match",
            "Diff is well-formed but its context lines do not match the file. "
            "Regenerate the patch against the current file content.",
            "Regenerate the diff from the exact current file text, preferably inside the primary edit target.",
            "Coder",
            [
                "Do not invent surrounding code.",
                "Use the line ranges shown in PRIMARY EDIT TARGET or current context chunks.",
                "If the target is a definition, edit the definition body rather than a caller.",
            ],
            0.75,
        )

    # --- Stage: L1 syntax ----------------------------------------------------
    if not state.test_l1_syntax_ok:
        failures = "; ".join(state.test_l1_syntax_failures) or "py_compile failed."
        evidence.append(failures)
        return (
            "syntax_error",
            "py_compile_failed",
            "The patch compiles to invalid Python. Re-check the edited region "
            "for unbalanced delimiters or bad indentation.",
            "Fix only the syntax in the edited region, preserving the intended behavior change.",
            "Coder",
            [
                "Check indentation, parentheses, string quotes, and trailing commas.",
                "Do not broaden the patch while fixing syntax.",
            ],
            0.9,
        )

    # --- Stage: L3 regression (checked before L2 'pass' interpretation) ------
    if state.test_l3_regression_ran and state.test_passed and not state.test_l3_regression_passed:
        failing = ", ".join(state.test_l3_failing_tests) or "existing tests"
        evidence.append(f"Regression suite failed: {failing}")
        return (
            "regression_introduced",
            "pass_to_pass_regression",
            "The target test passes but the change broke existing tests. "
            "Narrow the edit so it does not alter unrelated behavior.",
            "Minimize the blast radius until FAIL_TO_PASS still passes and PASS_TO_PASS is restored.",
            "Coder",
            [
                "Preserve existing public behavior unless the issue explicitly requires changing it.",
                "Prefer a guard for the failing edge case over changing common-path semantics.",
            ],
            0.85,
        )

    # --- Stage: L2 target test ----------------------------------------------
    if not state.test_passed:
        if state.failing_tests:
            evidence.append("Failing target tests: " + ", ".join(state.failing_tests))
        snippet = (state.test_stderr or state.test_stdout or "").strip()
        if snippet:
            evidence.append("Test output: " + snippet[-400:])
        if not evidence:
            evidence.append("Target test failed (no captured tests/output).")
        return _classify_test_failure(state, evidence)

    # --- Stage: reviewer -----------------------------------------------------
    if not state.review_passed:
        reason = state.review_reason or "Reviewer rejected the patch."
        evidence.append(reason)
        return (
            "reviewer_block",
            "reviewer_rejected",
            f"Tests pass but the reviewer blocked the patch: {reason}. Address "
            "the reviewer's concern without breaking the passing test.",
            "Make a targeted reviewer-requested edit without regenerating the whole patch.",
            "Coder",
            [
                "Do not touch unrelated files while addressing review feedback.",
                "Keep all passing tests green.",
            ],
            0.6,
        )

    evidence.append("No failing stage detected by the rule engine.")
    return (
        "unknown",
        "unknown",
        "Could not attribute the failure to a known stage. Inspect the trace.",
        "Inspect the trace and captured outputs before retrying.",
        "Human",
        ["Do not spend another blind retry without a new signal."],
        0.3,
    )


def _classify_test_failure(state: AgentState, evidence: list[str]) -> tuple[str, str, str, str, str, list[str], float]:
    output = _combined_test_output(state)
    lower = output.lower()

    def routed(
        category: str,
        signature: str,
        direction: str,
        action: str,
        node: str,
        constraints: list[str],
        confidence: float,
    ) -> tuple[str, str, str, str, str, list[str], float]:
        return category, signature, direction, action, node, constraints, confidence

    if _looks_like_timeout(lower):
        return routed(
            "timeout",
            "target_test_timeout",
            "The target test timed out, which often means the patch introduced a loop, blocking I/O, or a slow path.",
            "Inspect the changed control flow for loops or blocking calls and add the narrowest termination condition.",
            "Coder",
            [
                "Do not mask the timeout by increasing test limits.",
                "Focus on changed loops, recursion, network, filesystem, and sleep calls.",
            ],
            0.75,
        )

    if _looks_like_collection_error(lower):
        return routed(
            "test_collection_error",
            "pytest_collection_or_import_setup_failed",
            "Tests failed during collection or setup before the target assertion ran.",
            "Fix import-time or collection-time breakage before changing business logic.",
            "Coder",
            [
                "Read the first collection error, not the final pytest summary.",
                "If collection fails because a symbol is missing, expand context around that symbol.",
            ],
            0.8,
        )

    missing_attr = _first_regex(output, r"AttributeError:\s*([^\n]+)")
    if missing_attr:
        return routed(
            "attribute_error",
            missing_attr,
            "The failing test references an attribute that the current patch did not provide or preserved incorrectly.",
            "Expand localization around the missing attribute and its defining class/module before patching again.",
            "Locator",
            [
                "Search for the missing attribute name and the receiver type/module.",
                "Do not patch a random caller until the defining symbol is located.",
            ],
            0.8,
        )

    missing_name = _first_regex(output, r"NameError:\s*([^\n]+)")
    if missing_name:
        return routed(
            "name_error",
            missing_name,
            "The patch or test path references a name that is not defined in this scope.",
            "Locate the missing name and add or correct the definition/import at the narrowest scope.",
            "Locator",
            [
                "Search for the missing name across the repo before inventing a new helper.",
                "If it should be imported, match the repository's existing import style.",
            ],
            0.78,
        )

    import_error = _first_regex(output, r"(?:ImportError|ModuleNotFoundError):\s*([^\n]+)")
    if import_error:
        return routed(
            "import_error",
            import_error,
            "The target test cannot import a dependency, module, or symbol required by the patch path.",
            "Fix the import path or expose the missing symbol without changing unrelated logic.",
            "Coder",
            [
                "Distinguish project import mistakes from missing optional third-party dependencies.",
                "Avoid adding heavyweight dependencies to mini repos unless the task requires them.",
            ],
            0.78,
        )

    type_error = _first_regex(output, r"TypeError:\s*([^\n]+)")
    if type_error:
        return routed(
            "type_error",
            type_error,
            "The patch changed or used a callable with the wrong signature or value type.",
            "Align the implementation with the existing call contract and preserve backwards-compatible arguments.",
            "Coder",
            [
                "Inspect the function signature and all call sites in the candidate file.",
                "Prefer adapting the callee contract over special-casing one caller when the issue names a behavior.",
            ],
            0.76,
        )

    assertion = _first_assertion_signature(output)
    if assertion:
        return routed(
            "assertion_mismatch",
            assertion,
            "The target assertion still observes the wrong value, so the logic "
            "is incomplete or aimed at the wrong path.",
            "Compare expected vs actual from the assertion and edit the implementation path that computes that value.",
            "Coder",
            [
                "Use the failing assertion's expected/actual values as the next edit target.",
                "If a primary definition target exists, prefer changing that definition over a call site.",
            ],
            0.68,
        )

    return routed(
        "unknown_test_failure",
        "target_test_failed_without_known_signature",
        "The target test failed, but the captured output did not match a known failure signature.",
        "Inspect the first failing test output and derive a more specific recovery action before broad retries.",
        "Human",
        [
            "Do not treat this as generic incomplete_fix.",
            "Improve stderr/stdout capture if the failure output is empty.",
        ],
        0.42,
    )


def _combined_test_output(state: AgentState) -> str:
    parts = [
        "\n".join(state.failing_tests),
        state.test_stderr,
        state.test_stdout,
    ]
    return "\n".join(part for part in parts if part).strip()


def _looks_like_timeout(lower_output: str) -> bool:
    return any(token in lower_output for token in ("timed out", "timeout", "timeoutexpired", "timeouterror"))


def _looks_like_collection_error(lower_output: str) -> bool:
    return any(
        token in lower_output
        for token in (
            "error collecting",
            "errors during collection",
            "import file mismatch",
            "collected 0 items /",
            "fixture ",
        )
    )


def _first_regex(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text, flags=re.IGNORECASE)
    if not match:
        return None
    return match.group(1).strip()[:240]


def _first_assertion_signature(text: str) -> str | None:
    match = re.search(r"AssertionError:\s*([^\n]+)", text)
    if match:
        return match.group(1).strip()[:240]
    match = re.search(r"assert\s+([^\n]+)", text)
    if match:
        return match.group(1).strip()[:240]
    return None
