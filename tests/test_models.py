from __future__ import annotations

import os
import unittest
from unittest.mock import Mock, patch

from litellm import ModelResponse

from issuepilot.core.models import (
    LLMClient,
    LLMConfigurationError,
    LLMTransportError,
    ModelConfig,
    ModelUsage,
    UsageTrackingModel,
    build_model,
)


class ModelConfigTest(unittest.TestCase):
    def test_from_env_maps_legacy_deepseek_configuration(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ISSUEPILOT_LLM_API_KEY": "test-key",
                "ISSUEPILOT_LLM_MODEL": "deepseek-chat",
            },
            clear=True,
        ):
            config = ModelConfig.from_env()

        self.assertEqual(config.model_name, "deepseek/deepseek-chat")
        self.assertEqual(config.base_url, "https://api.deepseek.com")
        self.assertEqual(config.timeout_sec, 60)

    def test_from_env_accepts_any_litellm_model_name(self) -> None:
        with patch.dict(
            os.environ,
            {
                "ISSUEPILOT_LLM_API_KEY": "test-key",
                "ISSUEPILOT_LLM_MODEL": "openai/gpt-5-mini",
            },
            clear=True,
        ):
            config = ModelConfig.from_env()

        self.assertEqual(config.model_name, "openai/gpt-5-mini")
        self.assertIsNone(config.base_url)

    def test_from_env_requires_legacy_api_key(self) -> None:
        with patch.dict(os.environ, {"ISSUEPILOT_LLM_MODEL": "openai/gpt-5-mini"}, clear=True):
            with self.assertRaises(LLMConfigurationError):
                ModelConfig.from_env()


class ModelFactoryTest(unittest.TestCase):
    def test_build_model_maps_config_and_single_turn_class(self) -> None:
        config = self._config()
        fake_model = Mock()
        with patch("issuepilot.core.models._get_model", return_value=fake_model) as get_model_mock:
            model = build_model(config, single_turn=True)

        mini_config = get_model_mock.call_args.kwargs["config"]
        self.assertIs(model, fake_model)
        self.assertEqual(mini_config["model_name"], "openai/gpt-5-mini")
        self.assertEqual(mini_config["model_kwargs"]["api_key"], "test-key")
        self.assertEqual(
            mini_config["model_class"],
            "issuepilot.core.single_turn_model.SingleTurnLitellmModel",
        )

    def test_build_model_omits_single_turn_class_for_multi_turn_model(self) -> None:
        fake_model = Mock()
        with patch("issuepilot.core.models._get_model", return_value=fake_model) as get_model_mock:
            model = build_model(self._config())

        self.assertIs(model, fake_model)
        self.assertNotIn("model_class", get_model_mock.call_args.kwargs["config"])

    def test_build_model_merges_multi_turn_settings_without_overriding_credentials(self) -> None:
        settings = {
            "observation_template": "returncode={{ output.returncode }}",
            "model_kwargs": {"drop_params": True, "temperature": 0.8},
        }
        with patch("issuepilot.core.models._get_model", return_value=Mock()) as get_model_mock:
            build_model(self._config(), model_settings=settings)

        mini_config = get_model_mock.call_args.kwargs["config"]
        self.assertEqual(mini_config["observation_template"], "returncode={{ output.returncode }}")
        self.assertTrue(mini_config["model_kwargs"]["drop_params"])
        self.assertEqual(mini_config["model_kwargs"]["temperature"], 0)
        self.assertEqual(mini_config["model_kwargs"]["api_key"], "test-key")
        self.assertNotIn("api_key", settings["model_kwargs"])

    def test_usage_proxy_forwards_model_methods_and_attributes(self) -> None:
        fake_model = Mock()
        fake_model.config = {"model_name": "test"}
        fake_model.serialize.return_value = {"kind": "fake"}
        proxy = UsageTrackingModel(fake_model, ModelUsage())

        self.assertEqual(proxy.config, {"model_name": "test"})
        self.assertEqual(proxy.serialize(), {"kind": "fake"})
        fake_model.serialize.assert_called_once_with()

    def _config(self) -> ModelConfig:
        return ModelConfig(
            model_name="openai/gpt-5-mini",
            api_key="test-key",
            base_url=None,
            timeout_sec=60,
        )


class LLMClientTest(unittest.TestCase):
    def test_complete_reuses_model_and_accumulates_usage(self) -> None:
        fake_model = Mock()
        fake_model.query.side_effect = [
            {"content": "first", "extra": {"cost": 0.125}},
            {"content": "second", "extra": {"cost": 0.25}},
        ]
        client = LLMClient(self._config())

        with patch("issuepilot.core.models._get_model", return_value=fake_model) as get_model_mock:
            self.assertEqual(client.complete("one"), "first")
            self.assertEqual(client.complete("two"), "second")

        self.assertEqual(client.cost, 0.375)
        self.assertEqual(client.n_calls, 2)
        get_model_mock.assert_called_once()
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
        client = LLMClient(
            ModelConfig(
                model_name="deepseek/deepseek-chat",
                api_key="test-key",
                base_url="https://api.deepseek.com",
                timeout_sec=60,
            )
        )
        with (
            patch("litellm.completion", return_value=response) as completion_mock,
            patch("litellm.cost_calculator.completion_cost", return_value=0.01),
        ):
            content = client.complete("review this patch")

        self.assertEqual(content, '{"passed": true}')
        self.assertEqual(client.cost, 0.01)
        self.assertEqual(client.n_calls, 1)
        self.assertNotIn("tools", completion_mock.call_args.kwargs)

    def test_multi_turn_model_reuses_matching_settings_and_rejects_different_settings(self) -> None:
        client = LLMClient(self._config())
        fake_model = Mock()
        settings = {"observation_template": "one"}

        with patch("issuepilot.core.models._get_model", return_value=fake_model) as get_model_mock:
            self.assertIs(client.get_model(model_settings=settings), fake_model)
            self.assertIs(client.get_model(model_settings=settings), fake_model)
            with self.assertRaisesRegex(ValueError, "different model_settings"):
                client.get_model(model_settings={"observation_template": "two"})

        get_model_mock.assert_called_once()
        self.assertEqual(client.cost, 0.0)
        self.assertEqual(client.n_calls, 0)

    def test_complete_wraps_model_errors(self) -> None:
        fake_model = Mock()
        fake_model.query.side_effect = RuntimeError("transport failed")
        client = LLMClient(self._config())

        with patch("issuepilot.core.models._get_model", return_value=fake_model):
            with self.assertRaisesRegex(LLMTransportError, "transport failed"):
                client.complete("prompt")

        self.assertEqual(client.cost, 0.0)
        self.assertEqual(client.n_calls, 0)

    def test_lazy_client_caches_configuration_error(self) -> None:
        client = LLMClient()
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(LLMConfigurationError):
                client.complete("prompt")
            with self.assertRaises(LLMConfigurationError):
                client.complete("prompt")

        self.assertEqual(client.n_calls, 0)

    def _config(self) -> ModelConfig:
        return ModelConfig(
            model_name="openai/gpt-5-mini",
            api_key="test-key",
            base_url=None,
            timeout_sec=60,
        )


if __name__ == "__main__":
    unittest.main()
