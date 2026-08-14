from __future__ import annotations

from typing import Any

from minisweagent.models.litellm_textbased_model import LitellmTextbasedModel


class SingleTurnLitellmModel(LitellmTextbasedModel):
    """Return plain text for one-shot IssuePilot calls without requiring a bash action.

    This intentionally depends on mini-swe-agent's private
    ``LitellmTextbasedModel._parse_actions`` hook. Revalidate this adapter and its
    LiteLLM integration test whenever mini-swe-agent is upgraded.
    """

    def _parse_actions(self, response: Any) -> list[dict]:
        return []
