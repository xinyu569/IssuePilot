"""Execution engines for IssuePilot."""
from issuepilot.engines.base import Engine, EngineInput, EngineResult
from issuepilot.engines.legacy_engine import LegacyEngine

__all__ = ["Engine", "EngineInput", "EngineResult", "LegacyEngine"]
