from __future__ import annotations

import base64
import io
import os
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")

try:
    # Optional dependency: needed only for Env-backed file access.
    from minisweagent import Environment  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    Environment = None  # type: ignore[assignment]

_IGNORED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    "reports",
    ".tmp_tests",
}
_TEXT_EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".md",
    ".toml",
    ".yaml",
    ".yml",
    ".json",
    ".txt",
}


class FileAccess(Protocol):
    def list_files(self) -> list[str]: ...

    def read_text(self, rel_path: str) -> str: ...


class FileAccessError(RuntimeError):
    pass


class HostFileAccess:
    def __init__(self, repo_path: str | Path) -> None:
        self.repo_path = Path(repo_path)

    def list_files(self) -> list[str]:
        if not self.repo_path.exists():
            return []
        files: list[str] = []
        for path in self.repo_path.rglob("*"):
            if path.is_file():
                rel_path = path.relative_to(self.repo_path).as_posix()
                if _is_text_path(rel_path):
                    files.append(rel_path)
        return sorted(files)

    def read_text(self, rel_path: str) -> str:
        safe_path = _validate_rel_path(rel_path)
        try:
            return (self.repo_path / safe_path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""


class EnvFileAccess:
    """Read an environment repository with one listing and one bulk tar transfer."""

    def __init__(self, environment: Environment, *, workdir: str = "") -> None:
        if Environment is None:
            raise ModuleNotFoundError(
                "minisweagent is required for EnvFileAccess, but it is not installed in this environment."
            )
        self.environment = environment
        self.workdir = workdir
        self._files: list[str] | None = None
        self._content: dict[str, str] | None = None

    def list_files(self) -> list[str]:
        if self._files is None:
            result = self.environment.execute(
                {"command": _find_command("-print")},
                cwd=self.workdir,
            )
            _require_success(result, "list repository files")
            files = (_normalize_find_path(line) for line in str(result.get("output", "")).splitlines())
            self._files = sorted(path for path in files if path and _is_text_path(path))
        return list(self._files)

    def read_text(self, rel_path: str) -> str:
        safe_path = _validate_rel_path(rel_path).as_posix()
        if self._content is None:
            self._load_content()
        return self._content.get(safe_path, "")

    def _load_content(self) -> None:
        files = self.list_files()
        if not files:
            self._content = {}
            return
        result = self.environment.execute(
            {"command": f"{_find_command('-print0')} | tar --null -T - -cf - | base64"},
            cwd=self.workdir,
        )
        _require_success(result, "read repository files")
        try:
            archive = base64.b64decode(str(result.get("output", "")), validate=False)
            self._content = _read_tar_text(archive, set(files))
        except (ValueError, tarfile.TarError) as exc:
            raise FileAccessError(f"Could not decode repository file archive: {exc}") from exc


def _read_tar_text(archive: bytes, expected_files: set[str]) -> dict[str, str]:
    content: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as handle:
        for member in handle.getmembers():
            name = _normalize_find_path(member.name)
            if not member.isfile() or name not in expected_files:
                continue
            extracted = handle.extractfile(member)
            if extracted is not None:
                content[name] = extracted.read().decode("utf-8", errors="ignore")
    return content


def _require_success(result: dict[str, Any], operation: str) -> None:
    if result.get("returncode") == 0:
        return
    detail = result.get("exception_info") or result.get("output") or "unknown environment error"
    raise FileAccessError(f"Could not {operation}: {detail}")


def _normalize_find_path(path: str) -> str:
    return path.removeprefix("./")


def _validate_rel_path(rel_path: str) -> PurePosixPath:
    path = PurePosixPath(rel_path)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Repository path must be relative and cannot traverse parents: {rel_path}")
    return path


def _is_text_path(rel_path: str) -> bool:
    path = PurePosixPath(rel_path)
    return not any(part in _IGNORED_PARTS for part in path.parts) and path.suffix.lower() in _TEXT_EXTENSIONS


def _find_command(print_action: str) -> str:
    names = " -o ".join(f"-name '*{extension}'" for extension in sorted(_TEXT_EXTENSIONS))
    ignored = " ".join(
        f"! -path './{part}/*' ! -path '*/{part}/*'" for part in sorted(_IGNORED_PARTS)
    )
    return f"find . -type f \\( {names} \\) {ignored} {print_action}"
