from __future__ import annotations

import json
from copy import deepcopy
from importlib.resources import files
from typing import Any, Literal

import yaml
from minisweagent import Environment
from minisweagent.environments import get_environment

from issuepilot.agents.prompt_security import UNTRUSTED_INPUT_RULES, untrusted_block
from issuepilot.core.models import LLMClient, ModelConfig
from issuepilot.engines.base import EngineInput, EngineResult
from issuepilot.engines.issuepilot_agent import IssuePilotAgent, TraceCallback
from issuepilot.engines.verification import verify_patch

EnvironmentKind = Literal["local", "docker"]


class MiniEngine:
    """Run mini-swe-agent's inner loop while retaining a resumable session.

    Multi-turn accounting has one source of truth: ``IssuePilotAgent.cost`` and
    ``IssuePilotAgent.n_calls``. Its model is intentionally not wrapped by
    ``UsageTrackingModel``.
    """

    def __init__(
        self,
        model_config: ModelConfig | None = None,
        *,
        llm_client: LLMClient | None = None,
        environment: EnvironmentKind = "local",
        environment_options: dict[str, Any] | None = None,
        agent_options: dict[str, Any] | None = None,
        config_name: str = "agent.yaml",
        trace_callback: TraceCallback | None = None,
    ) -> None:
        if environment not in {"local", "docker"}:
            raise ValueError(f"Unsupported environment: {environment}")
        self._model_client = llm_client if llm_client is not None else LLMClient(model_config)
        self._environment_kind = environment
        self._environment_options = deepcopy(environment_options or {})
        self._agent_options = deepcopy(agent_options or {})
        self._config_name = config_name
        self._trace_callback = trace_callback
        self._agent: IssuePilotAgent | None = None
        self._environment: Environment | None = None
        self._active_workdir: str | None = None
        self._prepared_location: tuple[str, str | None] | None = None
        self._session_key: tuple[Any, ...] | None = None

    def run(self, task: EngineInput) -> EngineResult:
        if task.feedback is not None:
            return self._continue(task)

        if self._agent is not None:
            self.close()
        try:
            return self._start(task)
        except BaseException:
            self.close()
            raise

    def _start(self, task: EngineInput) -> EngineResult:
        config = _load_agent_config(self._config_name)
        environment = self._ensure_environment(task.repo_path, task.workdir, config["environment"])
        model = self._model_client.get_model(single_turn=False, model_settings=config["model"])
        agent_config = deepcopy(config["agent"])
        agent_config.update(self._agent_options)
        trajectory: list[dict[str, Any]] = []
        self._agent = IssuePilotAgent(
            model,
            environment,
            trajectory=trajectory,
            trace_callback=self._trace_callback,
            **agent_config,
        )
        self._session_key = _session_key(task)
        outcome = self._agent.run(
            _task_prompt(task),
            acceptance_criteria=untrusted_block(
                "acceptance_criteria",
                "\n".join(f"- {criterion}" for criterion in task.acceptance_criteria),
            ),
            candidate_files=untrusted_block("candidate_files", _candidate_files(task.context_chunks)),
            context_chunks=untrusted_block(
                "context_chunks",
                json.dumps(task.context_chunks, ensure_ascii=False, indent=2),
            ),
            test_command=untrusted_block("test_command", task.test_command or "No test command supplied."),
        )
        return self._result(outcome)

    def prepare_environment(self, repo_path: str, *, workdir: str | None = None) -> Environment:
        """Create the environment before Locator so EnvFileAccess can share it."""

        self.close()
        environment_config = _load_agent_config(self._config_name)["environment"]
        return self._ensure_environment(repo_path, workdir, environment_config)

    @property
    def environment(self) -> Environment:
        if self._environment is None:
            raise RuntimeError("MiniEngine environment has not been prepared.")
        return self._environment

    @property
    def workdir(self) -> str:
        if self._active_workdir is None:
            raise RuntimeError("MiniEngine environment has not been prepared.")
        return self._active_workdir

    @property
    def environment_kind(self) -> EnvironmentKind:
        return self._environment_kind

    @property
    def model_client(self) -> LLMClient:
        return self._model_client

    def set_cost_limit(self, cost_limit: float) -> None:
        """Limit cumulative inner-agent cost for this engine session.

        The outer runner subtracts single-turn Reviewer usage before setting
        this value, so ``IssuePilotAgent.cost`` remains the multi-turn source
        of truth without double counting.
        """

        if cost_limit <= 0:
            raise ValueError("MiniEngine cost_limit must be greater than zero.")
        self._agent_options["cost_limit"] = cost_limit
        if self._agent is not None:
            self._agent.config.cost_limit = cost_limit

    def close(self) -> None:
        if self._environment is not None:
            cleanup = getattr(self._environment, "cleanup", None)
            if callable(cleanup):
                cleanup()
        self._agent = None
        self._environment = None
        self._active_workdir = None
        self._prepared_location = None
        self._session_key = None

    def verify(self, task: EngineInput, result: EngineResult) -> EngineResult:
        """Attach independent patch/test evidence from the active environment."""

        if result.exit_status != "Submitted":
            raise ValueError("Only a Submitted MiniEngine result can be verified.")
        if self._session_key != _session_key(task):
            raise ValueError("Verification input does not match the active MiniEngine session.")
        result.test_evidence = verify_patch(
            self.environment,
            workdir=self.workdir,
            patch=result.patch,
            test_command=task.test_command,
        )
        return result

    def __enter__(self) -> MiniEngine:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _continue(self, task: EngineInput) -> EngineResult:
        if self._agent is None or self._session_key is None:
            raise RuntimeError("Cannot continue MiniEngine before its initial run.")
        if _session_key(task) != self._session_key:
            raise ValueError("Continuation input does not match the active MiniEngine session.")
        outcome = self._agent.continue_with(untrusted_block("review_feedback", task.feedback))
        return self._result(outcome)

    def _result(self, outcome: dict[str, Any]) -> EngineResult:
        if self._agent is None:
            raise RuntimeError("MiniEngine has no active agent.")
        return EngineResult(
            patch=str(outcome.get("submission", "")),
            exit_status=str(outcome.get("exit_status", "")),
            trajectory=deepcopy(self._agent.trajectory),
            cost=self._agent.cost,
            n_calls=self._agent.n_calls,
            test_evidence=None,
        )

    def _ensure_environment(
        self,
        repo_path: str,
        workdir: str | None,
        base_config: dict[str, Any],
    ) -> Environment:
        location = (repo_path, workdir)
        if self._environment is not None:
            if self._prepared_location != location:
                raise ValueError("Prepared MiniEngine environment does not match EngineInput paths.")
            return self._environment

        environment_config = deepcopy(base_config)
        environment_config.update(self._environment_options)
        environment_config["environment_class"] = self._environment_kind
        if "cwd" not in self._environment_options:
            environment_config["cwd"] = workdir or (
                "/testbed" if self._environment_kind == "docker" else repo_path
            )
        if self._environment_kind == "docker" and not environment_config.get("image"):
            raise ValueError("Docker environment requires environment_options['image'].")

        self._environment = get_environment(environment_config)
        self._active_workdir = str(environment_config["cwd"])
        self._prepared_location = location
        return self._environment


def _load_agent_config(config_name: str = "agent.yaml") -> dict[str, dict[str, Any]]:
    if not config_name.endswith(".yaml") or "/" in config_name or "\\" in config_name:
        raise ValueError("MiniEngine config_name must name a packaged YAML file.")
    content = files("issuepilot.config").joinpath(config_name).read_text(encoding="utf-8")
    config = yaml.safe_load(content)
    required_sections = ("agent", "environment", "model")
    if not isinstance(config, dict) or not all(isinstance(config.get(key), dict) for key in required_sections):
        raise ValueError("IssuePilot agent config must define agent, environment, and model mappings.")
    return config


def _task_prompt(task: EngineInput) -> str:
    return "\n\n".join(
        [
            UNTRUSTED_INPUT_RULES,
            untrusted_block("issue_title", task.issue_title),
            untrusted_block("issue_body", task.issue_body),
        ]
    )


def _candidate_files(context_chunks: list[dict[str, Any]]) -> str:
    candidates = dict.fromkeys(str(chunk.get("file", "")) for chunk in context_chunks if chunk.get("file"))
    return "\n".join(f"- {candidate}" for candidate in candidates) or "- None supplied"


def _session_key(task: EngineInput) -> tuple[Any, ...]:
    return (
        task.issue_title,
        task.issue_body,
        tuple(task.acceptance_criteria),
        json.dumps(task.context_chunks, ensure_ascii=False, sort_keys=True),
        task.repo_path,
        task.workdir,
        task.test_command,
    )
