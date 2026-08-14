from __future__ import annotations

import os
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from minisweagent import Model
else:
    Model = Any


class LLMConfigurationError(RuntimeError):
    pass


class LLMTransportError(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelConfig:
    model_name: str
    api_key: str
    base_url: str | None
    timeout_sec: int

    @classmethod
    def from_env(cls) -> ModelConfig:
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
        return cls(
            model_name=model_name,
            api_key=api_key,
            base_url=base_url.rstrip("/") if base_url else None,
            timeout_sec=_timeout_from_env(),
        )


@dataclass
class ModelUsage:
    cost: float = 0.0
    n_calls: int = 0

    def record(self, message: dict[str, Any]) -> None:
        self.cost += float(message.get("extra", {}).get("cost", 0.0))
        self.n_calls += 1


class UsageTrackingModel:
    """Transparent single-turn proxy that records successful model queries."""

    def __init__(self, model: Model, usage: ModelUsage) -> None:
        self._model = model
        self._usage = usage

    def query(self, messages: list[dict[str, str]], **kwargs: Any) -> dict:
        response = self._model.query(messages, **kwargs)
        self._usage.record(response)
        return response

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)


def build_model(
    config: ModelConfig,
    *,
    single_turn: bool = False,
    usage: ModelUsage | None = None,
    model_settings: Mapping[str, Any] | None = None,
) -> Model:
    mini_config = deepcopy(dict(model_settings or {}))
    configured_model_kwargs = mini_config.pop("model_kwargs", {})
    if not isinstance(configured_model_kwargs, dict):
        raise LLMConfigurationError("model_settings.model_kwargs must be a mapping.")
    model_kwargs: dict[str, Any] = configured_model_kwargs | {
        "api_key": config.api_key,
        "temperature": 0,
        "timeout": config.timeout_sec,
    }
    if config.base_url:
        model_kwargs["api_base"] = config.base_url

    mini_config["model_name"] = config.model_name
    mini_config["model_kwargs"] = model_kwargs
    if single_turn:
        mini_config["model_class"] = "issuepilot.core.single_turn_model.SingleTurnLitellmModel"

    try:
        model = _get_model(config=mini_config)
    except Exception as exc:
        raise LLMConfigurationError(f"Invalid LiteLLM model configuration: {exc}") from exc
    return UsageTrackingModel(model, usage) if usage is not None else model


class LLMClient:
    """Model owner scoped to one runner or engine execution.

    Do not reuse an instance across runs. In particular, a lazy configuration
    error is cached so every model request in the same run fails consistently.

    Single-turn calls are recorded in ``usage``. Multi-turn agents own their
    accounting through ``DefaultAgent.cost`` and ``DefaultAgent.n_calls`` and
    therefore receive an unwrapped model to avoid double counting.
    """

    def __init__(self, config: ModelConfig | None = None, *, usage: ModelUsage | None = None) -> None:
        self._config = config
        self._config_error: LLMConfigurationError | None = None
        self._usage = usage or ModelUsage()
        self._single_turn_model: Model | None = None
        self._multi_turn_model: Model | None = None
        self._multi_turn_settings: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> LLMClient:
        return cls(ModelConfig.from_env())

    @property
    def config(self) -> ModelConfig:
        if self._config_error is not None:
            raise self._config_error
        if self._config is None:
            try:
                self._config = ModelConfig.from_env()
            except LLMConfigurationError as exc:
                self._config_error = exc
                raise
        return self._config

    @property
    def usage(self) -> ModelUsage:
        return self._usage

    @property
    def cost(self) -> float:
        return self._usage.cost

    @property
    def n_calls(self) -> int:
        return self._usage.n_calls

    def get_model(
        self,
        *,
        single_turn: bool = False,
        model_settings: Mapping[str, Any] | None = None,
    ) -> Model:
        if single_turn:
            if model_settings:
                raise ValueError("model_settings are only supported for the multi-turn model.")
            if self._single_turn_model is None:
                self._single_turn_model = build_model(
                    self.config,
                    single_turn=True,
                    usage=self._usage,
                )
            return self._single_turn_model

        requested_settings = deepcopy(dict(model_settings or {}))
        if self._multi_turn_model is None:
            self._multi_turn_settings = requested_settings
            self._multi_turn_model = build_model(
                self.config,
                single_turn=False,
                model_settings=requested_settings,
            )
        elif requested_settings != self._multi_turn_settings:
            raise ValueError("The cached multi-turn model was built with different model_settings.")
        return self._multi_turn_model

    def complete(self, prompt: str) -> str:
        messages = [
            {"role": "system", "content": "You are an IssuePilot agent. Return strict JSON only."},
            {"role": "user", "content": prompt},
        ]
        try:
            response = self.get_model(single_turn=True).query(messages)
            content = response.get("content")
            if not isinstance(content, str):
                raise TypeError("LiteLLM response message does not contain string content.")
        except LLMConfigurationError:
            raise
        except Exception as exc:
            raise LLMTransportError(f"LiteLLM request failed: {exc}") from exc
        return content


def _get_model(*, config: dict[str, Any]) -> Model:
    os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")
    from minisweagent.models import get_model

    return get_model(config=config)


def _timeout_from_env() -> int:
    raw_timeout = os.environ.get("ISSUEPILOT_LLM_TIMEOUT_SEC", "60")
    try:
        timeout = int(raw_timeout)
    except ValueError as exc:
        raise LLMConfigurationError("ISSUEPILOT_LLM_TIMEOUT_SEC must be an integer.") from exc
    if timeout <= 0:
        raise LLMConfigurationError("ISSUEPILOT_LLM_TIMEOUT_SEC must be greater than zero.")
    return timeout
