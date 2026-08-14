from __future__ import annotations

import os
import unittest

from issuepilot.core.llm_client import LLMClient, LLMConfigurationError


class LLMClientTest(unittest.TestCase):
    def test_from_env_defaults_to_deepseek(self) -> None:
        old_provider = os.environ.pop("ISSUEPILOT_LLM_PROVIDER", None)
        old_model = os.environ.pop("ISSUEPILOT_LLM_MODEL", None)
        old_key = os.environ.get("ISSUEPILOT_LLM_API_KEY")
        os.environ["ISSUEPILOT_LLM_API_KEY"] = "test-key"
        try:
            client = LLMClient.from_env()
        finally:
            if old_provider is not None:
                os.environ["ISSUEPILOT_LLM_PROVIDER"] = old_provider
            if old_model is not None:
                os.environ["ISSUEPILOT_LLM_MODEL"] = old_model
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key
            else:
                os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)

        self.assertEqual(client.provider, "deepseek")
        self.assertEqual(client.model, "deepseek-chat")

    def test_rejects_non_deepseek_provider(self) -> None:
        old_provider = os.environ.get("ISSUEPILOT_LLM_PROVIDER")
        old_key = os.environ.get("ISSUEPILOT_LLM_API_KEY")
        os.environ["ISSUEPILOT_LLM_PROVIDER"] = "openai"
        os.environ["ISSUEPILOT_LLM_API_KEY"] = "test-key"
        try:
            with self.assertRaises(LLMConfigurationError):
                LLMClient.from_env()
        finally:
            if old_provider is not None:
                os.environ["ISSUEPILOT_LLM_PROVIDER"] = old_provider
            else:
                os.environ.pop("ISSUEPILOT_LLM_PROVIDER", None)
            if old_key is not None:
                os.environ["ISSUEPILOT_LLM_API_KEY"] = old_key
            else:
                os.environ.pop("ISSUEPILOT_LLM_API_KEY", None)


if __name__ == "__main__":
    unittest.main()
