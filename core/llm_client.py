from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass


class LLMConfigurationError(RuntimeError):
    pass


class LLMTransportError(RuntimeError):
    pass


@dataclass
class LLMClient:
    provider: str
    model: str
    api_key: str
    base_url: str = "https://api.deepseek.com"
    timeout_sec: int = 60

    @classmethod
    def from_env(cls) -> "LLMClient":
        provider = os.environ.get("ISSUEPILOT_LLM_PROVIDER", "deepseek")
        model = os.environ.get("ISSUEPILOT_LLM_MODEL", "deepseek-chat")
        api_key = os.environ.get("ISSUEPILOT_LLM_API_KEY", "")
        base_url = os.environ.get("ISSUEPILOT_LLM_BASE_URL", "https://api.deepseek.com")
        if not model or not api_key:
            raise LLMConfigurationError(
                "LLM coder mode requires ISSUEPILOT_LLM_MODEL and ISSUEPILOT_LLM_API_KEY."
            )
        if provider != "deepseek":
            raise LLMConfigurationError("Only the DeepSeek provider is supported in this MVP.")
        return cls(provider=provider, model=model, api_key=api_key, base_url=base_url.rstrip("/"))

    def complete(self, prompt: str) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "You are the IssuePilot Coder Agent. Return strict JSON only.",
                },
                {"role": "user", "content": prompt},
            ],
            "temperature": 0,
        }
        request = urllib.request.Request(
            url=f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_sec) as response:
                body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise LLMTransportError(f"DeepSeek HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise LLMTransportError(f"DeepSeek request failed: {exc}") from exc

        try:
            data = json.loads(body)
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise LLMTransportError(f"Unexpected DeepSeek response shape: {body[:1000]}") from exc
