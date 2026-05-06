from __future__ import annotations

from typing import Any


ALLOWED_FAILURE_TYPES = {
    "none",
    "patch_error",
    "empty_patch",
    "invalid_diff_format",
    "apply_check_failed",
    "apply_failed",
    "changed_files_empty",
    "llm_configuration_error",
    "llm_transport_error",
    "llm_parse_error",
    "test_failure",
    "review_failed",
    "context_missing",
    "wrong_file",
    "unknown",
}


class ReviewerSchemaError(ValueError):
    pass


def validate_reviewer_output(data: dict[str, Any]) -> dict[str, Any]:
    _require_bool(data, "passed")
    _require_list(data, "criteria_results")
    _require_list(data, "risk_files")
    _require_list(data, "blocking_issues")
    _require_str(data, "failure_type")
    _require_str(data, "retry_instruction")

    if data["failure_type"] not in ALLOWED_FAILURE_TYPES:
        raise ReviewerSchemaError(f"Invalid failure_type: {data['failure_type']}")

    for index, item in enumerate(data["criteria_results"]):
        if not isinstance(item, dict):
            raise ReviewerSchemaError(f"criteria_results[{index}] must be an object")
        _require_str(item, "criterion", f"criteria_results[{index}]")
        _require_bool(item, "satisfied", f"criteria_results[{index}]")
        _require_str(item, "evidence", f"criteria_results[{index}]")
        _require_str(item, "reason", f"criteria_results[{index}]")

    for key in ("risk_files", "blocking_issues"):
        for index, item in enumerate(data[key]):
            if not isinstance(item, str):
                raise ReviewerSchemaError(f"{key}[{index}] must be a string")

    return data


def _require_bool(data: dict[str, Any], key: str, prefix: str = "reviewer_output") -> None:
    if key not in data or not isinstance(data[key], bool):
        raise ReviewerSchemaError(f"{prefix}.{key} must be a boolean")


def _require_str(data: dict[str, Any], key: str, prefix: str = "reviewer_output") -> None:
    if key not in data or not isinstance(data[key], str):
        raise ReviewerSchemaError(f"{prefix}.{key} must be a string")


def _require_list(data: dict[str, Any], key: str, prefix: str = "reviewer_output") -> None:
    if key not in data or not isinstance(data[key], list):
        raise ReviewerSchemaError(f"{prefix}.{key} must be a list")
