from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")

from minisweagent import Model  # noqa: E402
from minisweagent.models import get_model  # noqa: E402
from minisweagent.models.litellm_textbased_model import LitellmTextbasedModel  # noqa: E402


class LLMConfigurationError(RuntimeError):
    pass


class LLMTransportError(RuntimeError):
    pass


class SingleTurnLitellmModel(LitellmTextbasedModel):
    """LiteLLM-backed mini model that returns text without requiring a bash action."""

    def _parse_actions(self, response: Any) -> list[dict]:
        return []


@dataclass
class LLMClient:
    provider: str
    model: str
    api_key: str
    base_url: str | None
    timeout_sec: int
    _model: Model = field(repr=False)
    cost: float = 0.0
    n_calls: int = 0

    @classmethod
    def from_env(cls) -> LLMClient:
        provider = os.environ.get("ISSUEPILOT_LLM_PROVIDER", "deepseek").strip()
        input_model = os.environ.get("ISSUEPILOT_LLM_MODEL", "deepseek-chat").strip()
        api_key = os.environ.get("ISSUEPILOT_LLM_API_KEY", "").strip()
        if not input_model or not api_key:
            raise LLMConfigurationError(
                "LLM mode requires ISSUEPILOT_LLM_MODEL and ISSUEPILOT_LLM_API_KEY."
            )

        model_name = input_model if "/" in input_model or not provider else f"{provider}/{input_model}"
        resolved_provider = model_name.split("/", 1)[0] if "/" in model_name else provider
        configured_base_url = os.environ.get("ISSUEPILOT_LLM_BASE_URL", "").strip()
        base_url = configured_base_url or ("https://api.deepseek.com" if resolved_provider == "deepseek" else None)
        timeout_sec = _timeout_from_env()

        model_kwargs: dict[str, Any] = {
            "api_key": api_key,
            "temperature": 0,
            "timeout": timeout_sec,
        }
        if base_url:
            model_kwargs["api_base"] = base_url.rstrip("/")

        config = {
            "model_name": model_name,
            "model_class": "issuepilot.core.models.SingleTurnLitellmModel",
            "model_kwargs": model_kwargs,
        }
        try:
            model = get_model(config=config)
        except Exception as exc:
            raise LLMConfigurationError(f"Invalid LiteLLM model configuration: {exc}") from exc

        return cls(
            provider=resolved_provider,
            model=model_name,
            api_key=api_key,
            base_url=base_url.rstrip("/") if base_url else None,
            timeout_sec=timeout_sec,
            _model=model,
        )

    def complete(self, prompt: str) -> str:
        messages = [
            {"role": "system", "content": "You are an IssuePilot agent. Return strict JSON only."},
            {"role": "user", "content": prompt},
        ]
        try:
            response = self._model.query(messages)
            content = response.get("content")
            if not isinstance(content, str):
                raise TypeError("LiteLLM response message does not contain string content.")
            response_cost = float(response.get("extra", {}).get("cost", 0.0))
        except Exception as exc:
            raise LLMTransportError(f"LiteLLM request failed: {exc}") from exc

        self.cost += response_cost
        self.n_calls += 1
        return content


def _timeout_from_env() -> int:
    raw_timeout = os.environ.get("ISSUEPILOT_LLM_TIMEOUT_SEC", "60")
    try:
        timeout = int(raw_timeout)
    except ValueError as exc:
        raise LLMConfigurationError("ISSUEPILOT_LLM_TIMEOUT_SEC must be an integer.") from exc
    if timeout <= 0:
        raise LLMConfigurationError("ISSUEPILOT_LLM_TIMEOUT_SEC must be greater than zero.")
    return timeout
