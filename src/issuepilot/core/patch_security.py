from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class SecretRule:
    name: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class SecretFinding:
    rule: str
    diff_line: int


class PatchSecurityError(RuntimeError):
    def __init__(self, message: str, *, findings: list[SecretFinding] | None = None) -> None:
        super().__init__(message)
        self.findings = findings or []


SECRET_RULES = (
    SecretRule("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    SecretRule("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,255}\b")),
    SecretRule("github-fine-grained-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{82,255}\b")),
    SecretRule("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    SecretRule("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    SecretRule("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    SecretRule("stripe-live-key", re.compile(r"\bsk_live_[A-Za-z0-9]{16,}\b")),
    SecretRule("google-api-key", re.compile(r"\bAIza[A-Za-z0-9_-]{35}\b")),
    SecretRule("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    SecretRule("pypi-token", re.compile(r"\bpypi-AgEIcH[A-Za-z0-9_-]{50,}\b")),
    SecretRule(
        "generic-secret-assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|client[_-]?secret|secret|token|password)\b\s*[:=]\s*[\"'][^\"'\s]{16,}[\"']"
        ),
    ),
)


def validate_patch_for_publication(patch: str) -> list[str]:
    if not patch.strip():
        raise PatchSecurityError("Cannot publish an empty patch.")
    if "GIT binary patch" in patch or "Binary files " in patch:
        raise PatchSecurityError("Binary patches are not supported for automated publication.")
    _validate_file_modes(patch)

    changed_files = _changed_files(patch)
    if not changed_files:
        raise PatchSecurityError("Patch does not contain any changed file headers.")
    _validate_file_headers(patch)
    findings: list[SecretFinding] = []
    for line_number, line in _added_lines(patch):
        for rule in SECRET_RULES:
            if rule.pattern.search(line):
                findings.append(SecretFinding(rule=rule.name, diff_line=line_number))
    if findings:
        summary = ", ".join(f"{finding.rule}@{finding.diff_line}" for finding in findings)
        raise PatchSecurityError(f"Potential secret detected in added patch lines: {summary}", findings=findings)
    return changed_files


def patch_sha256(patch: str) -> str:
    return hashlib.sha256(patch.encode("utf-8")).hexdigest()


def _changed_files(patch: str) -> list[str]:
    files: list[str] = []
    for line in patch.splitlines():
        if not line.startswith("diff --git "):
            continue
        try:
            parts = shlex.split(line[len("diff --git ") :])
        except ValueError as exc:
            raise PatchSecurityError(f"Malformed diff file header: {exc}") from exc
        if len(parts) != 2 or not parts[0].startswith("a/") or not parts[1].startswith("b/"):
            raise PatchSecurityError("Malformed diff file header.")
        _validate_path(parts[0][2:])
        path = parts[1][2:]
        _validate_path(path)
        if path not in files:
            files.append(path)
    return files


def _validate_file_headers(patch: str) -> None:
    header_count = 0
    saw_diff = False
    in_hunk = False
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            if saw_diff and header_count != 2:
                raise PatchSecurityError("Patch does not contain complete file headers.")
            saw_diff = True
            header_count = 0
            in_hunk = False
            continue
        if line.startswith("@@"):
            in_hunk = True
            continue
        if in_hunk or not (line.startswith("--- ") or line.startswith("+++ ")):
            continue
        header_count += 1
        try:
            parts = shlex.split(line[4:])
        except ValueError as exc:
            raise PatchSecurityError(f"Malformed patch file header: {exc}") from exc
        if len(parts) != 1:
            raise PatchSecurityError("Malformed patch file header.")
        value = parts[0]
        if value == "/dev/null":
            continue
        expected_prefix = "a/" if line.startswith("--- ") else "b/"
        if not value.startswith(expected_prefix):
            raise PatchSecurityError("Malformed patch file header.")
        _validate_path(value[2:])
    if not saw_diff or header_count != 2:
        raise PatchSecurityError("Patch does not contain complete file headers.")


def _validate_file_modes(patch: str) -> None:
    metadata = {line.strip() for line in patch.splitlines() if not line.startswith(("+", "-", " "))}
    if {"new file mode 120000", "new mode 120000"} & metadata or any(
        line.startswith("index ") and line.endswith(" 120000") for line in metadata
    ):
        raise PatchSecurityError("Symbolic-link patches are not supported for automated publication.")
    if {"new file mode 100755", "new mode 100755"} & metadata:
        raise PatchSecurityError("Executable file-mode changes require manual publication.")


def _validate_path(path_text: str) -> PurePosixPath:
    path = PurePosixPath(path_text)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise PatchSecurityError(f"Unsafe path in patch: {path_text}")
    if path.parts[:2] in {(".github", "workflows"), (".github", "actions")}:
        raise PatchSecurityError(
            "Automated publication cannot modify .github/workflows/ or .github/actions/."
        )
    return path


def _added_lines(patch: str):
    in_hunk = False
    for line_number, line in enumerate(patch.splitlines(), start=1):
        if line.startswith("@@"):
            in_hunk = True
            continue
        if line.startswith("diff --git "):
            in_hunk = False
            continue
        if in_hunk and line.startswith("+") and not line.startswith("+++"):
            yield line_number, line[1:]
