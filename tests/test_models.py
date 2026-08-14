from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

from litellm import ModelResponse

from issuepilot.core.models import LLMClient, LLMConfigurationError, LLMTransportError


class LLMClientTest(unittest.TestCase):
    def test_from_env_maps_legacy_deepseek_configuration(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ISSUEPILOT_LLM_API_KEY": "test-key",
                "ISSUEPILOT_LLM_MODEL": "deepseek-chat",
            },
            clear=True,
        ):
            fake_model = Mock()
            with patch("issuepilot.core.models.get_model", return_value=fake_model) as get_model_mock:
                client = LLMClient.from_env()

        config = get_model_mock.call_args.kwargs["config"]
        self.assertEqual(client.provider, "deepseek")
        self.assertEqual(client.model, "deepseek/deepseek-chat")
        self.assertEqual(client.base_url, "https://api.deepseek.com")
        self.assertEqual(config["model_name"], "deepseek/deepseek-chat")
        self.assertEqual(config["model_kwargs"]["api_key"], "test-key")
        self.assertEqual(config["model_kwargs"]["api_base"], "https://api.deepseek.com")

    def test_from_env_accepts_any_litellm_model_name(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ISSUEPILOT_LLM_API_KEY": "test-key",
                "ISSUEPILOT_LLM_MODEL": "openai/gpt-5-mini",
            },
            clear=True,
        ):
            with patch("issuepilot.core.models.get_model", return_value=Mock()) as get_model_mock:
                client = LLMClient.from_env()

        config = get_model_mock.call_args.kwargs["config"]
        self.assertEqual(client.provider, "openai")
        self.assertEqual(client.model, "openai/gpt-5-mini")
        self.assertIsNone(client.base_url)
        self.assertNotIn("api_base", config["model_kwargs"])

    def test_complete_returns_content_and_accumulates_usage(self) -> None:
        fake_model = Mock()
        fake_model.query.side_effect = [
            {"content": "first", "extra": {"cost": 0.125}},
            {"content": "second", "extra": {"cost": 0.25}},
        ]
        client = LLMClient(
            provider="openai",
            model="openai/gpt-5-mini",
            api_key="test-key",
            base_url=None,
            timeout_sec=60,
            _model=fake_model,
        )

        self.assertEqual(client.complete("one"), "first")
        self.assertEqual(client.complete("two"), "second")

        self.assertEqual(client.cost, 0.375)
        self.assertEqual(client.n_calls, 2)
        messages = fake_model.query.call_args_list[0].args[0]
        self.assertEqual(messages[-1], {"role": "user", "content": "one"})

    def test_complete_uses_litellm_without_requiring_bash_action(self) -> None:
        response = ModelResponse(
            model="deepseek/deepseek-chat",
            choices=[
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"passed": true}'},
                }
            ],
        )
        with patch.dict(
            os.environ,
            {
                "ISSUEPILOT_LLM_API_KEY": "test-key",
                "ISSUEPILOT_LLM_MODEL": "deepseek-chat",
            },
            clear=True,
        ):
            with (
                patch("litellm.completion", return_value=response) as completion_mock,
                patch("litellm.cost_calculator.completion_cost", return_value=0.01),
            ):
                client = LLMClient.from_env()
                content = client.complete("review this patch")

        self.assertEqual(content, '{"passed": true}')
        self.assertEqual(client.cost, 0.01)
        self.assertEqual(client.n_calls, 1)
        self.assertNotIn("tools", completion_mock.call_args.kwargs)

    def test_complete_wraps_model_errors(self) -> None:
        fake_model = Mock()
        fake_model.query.side_effect = RuntimeError("transport failed")
        client = LLMClient(
            provider="openai",
            model="openai/gpt-5-mini",
            api_key="test-key",
            base_url=None,
            timeout_sec=60,
            _model=fake_model,
        )

        with self.assertRaisesRegex(LLMTransportError, "transport failed"):
            client.complete("prompt")

        self.assertEqual(client.cost, 0.0)
        self.assertEqual(client.n_calls, 0)

    def test_from_env_requires_legacy_api_key(self) -> None:
        with patch.dict(os.environ, {"ISSUEPILOT_LLM_MODEL": "openai/gpt-5-mini"}, clear=True):
            with self.assertRaises(LLMConfigurationError):
                LLMClient.from_env()


if __name__ == "__main__":
    unittest.main()
