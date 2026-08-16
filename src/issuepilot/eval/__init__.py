"""Benchmark and evaluation utilities for IssuePilot."""

from __future__ import annotations

import os
from pathlib import Path


def isolate_mini_global_config() -> Path:
    """Point mini-swe-agent at an empty per-process config directory."""

    configured_root = os.environ.get("ISSUEPILOT_EVAL_MINI_CONFIG_ROOT")
    root = Path(configured_root) if configured_root else Path.cwd() / ".tmp_mini_config"
    process_dir = (root / str(os.getpid())).resolve()
    process_dir.mkdir(parents=True, exist_ok=True)
    os.environ["MSWEA_GLOBAL_CONFIG_DIR"] = str(process_dir)
    os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
    return process_dir


MINI_GLOBAL_CONFIG_DIR = isolate_mini_global_config()

__all__ = ["MINI_GLOBAL_CONFIG_DIR", "isolate_mini_global_config"]
