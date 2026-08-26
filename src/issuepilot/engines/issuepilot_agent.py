from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime

try:
    from datetime import UTC  # Python 3.11+
except ImportError:  # pragma: no cover

    UTC = UTC  # type: ignore[misc]
from typing import Any

os.environ.setdefault("MSWEA_SILENT_STARTUP", "1")

from minisweagent.agents.default import DefaultAgent
from minisweagent.exceptions import FormatError, InterruptAgentFlow, Submitted

TraceCallback = Callable[[dict[str, Any]], None]


class IssuePilotAgent(DefaultAgent):
    """mini DefaultAgent with IssuePilot step tracing and same-session continuation.

    ``_loop`` intentionally mirrors mini-swe-agent 2.4's ``DefaultAgent.run``
    control flow, and ``run`` calls its private ``_render_template`` helper.
    Review both dependencies when upgrading mini-swe-agent.
    """

    def __init__(
        self,
        *args: Any,
        trajectory: list[dict[str, Any]] | None = None,
        trace_callback: TraceCallback | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.trajectory = trajectory if trajectory is not None else []
        self.trace_callback = trace_callback
        self._step_index = 0
        self._step_actions: list[dict[str, Any]] = []
        self._step_outputs: list[dict[str, Any]] = []

    def run(self, task: str = "", **kwargs: Any) -> dict:
        self.extra_template_vars |= {"task": task, **kwargs}
        self.messages = []
        self.trajectory.clear()
        self._step_index = 0
        self.add_messages(
            self.model.format_message(role="system", content=self._render_template(self.config.system_template)),
            self.model.format_message(role="user", content=self._render_template(self.config.instance_template)),
        )
        return self._loop()

    def continue_with(self, feedback: str) -> dict:
        if not self.messages:
            raise RuntimeError("Cannot continue an agent session before run().")
        if self.messages[-1].get("role") == "exit":
            self.messages.pop()
        self.add_messages(self.model.format_message(role="user", content=feedback))
        return self._loop()

    def step(self) -> list[dict]:
        self._step_index += 1
        self._step_actions = []
        self._step_outputs = []
        started_at = datetime.now(UTC).isoformat()
        started = time.perf_counter()
        error: str | None = None
        trace_cost = self.cost
        try:
            return super().step()
        except FormatError as exc:
            trace_cost += exc.messages[0].get("extra", {}).get("cost", 0.0)
            error = f"{type(exc).__name__}: {exc}"
            raise
        except InterruptAgentFlow:
            trace_cost = self.cost
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            event = {
                "node": "MiniAgentStep",
                "step": self._step_index,
                "started_at": started_at,
                "ended_at": datetime.now(UTC).isoformat(),
                "duration_sec": round(time.perf_counter() - started, 3),
                "commands": [str(action.get("command", "")) for action in self._step_actions],
                "returncodes": [output.get("returncode") for output in self._step_outputs],
                "cost": max(self.cost, trace_cost),
                "n_calls": self.n_calls,
                "error": error,
            }
            self.trajectory.append(event)
            if self.trace_callback is not None:
                self.trace_callback(dict(event))

    def execute_actions(self, message: dict) -> list[dict]:
        """Execute actions while retaining outputs for the IssuePilot trace."""

        self._step_actions = [dict(action) for action in message.get("extra", {}).get("actions", [])]
        outputs: list[dict[str, Any]] = []
        for action in self._step_actions:
            try:
                outputs.append(self.env.execute(action))
            except Submitted:
                outputs.append({"returncode": 0, "output": "", "exception_info": "", "submitted": True})
                self._step_outputs = outputs
                raise
            except Exception as exc:
                outputs.append(
                    {
                        "returncode": -1,
                        "output": "",
                        "exception_info": f"{type(exc).__name__}: {exc}",
                    }
                )
                self._step_outputs = outputs
                raise
        self._step_outputs = outputs
        return self.add_messages(*self.model.format_observation_messages(message, outputs, self.get_template_vars()))

    def _loop(self) -> dict:
        while True:
            try:
                self.step()
                self.n_consecutive_format_errors = 0
            except FormatError as exc:
                self.cost += exc.messages[0].get("extra", {}).get("cost", 0.0)
                self.n_consecutive_format_errors += 1
                if 0 < self.config.max_consecutive_format_errors <= self.n_consecutive_format_errors:
                    self.add_messages(
                        *exc.messages,
                        {
                            "role": "exit",
                            "content": "RepeatedFormatError",
                            "extra": {"exit_status": "RepeatedFormatError", "submission": ""},
                        },
                    )
                else:
                    self.add_messages(*exc.messages)
            except InterruptAgentFlow as exc:
                self.add_messages(*exc.messages)
            except Exception as exc:
                self.handle_uncaught_exception(exc)
                raise
            finally:
                self.save(self.config.output_path)
            if self.messages[-1].get("role") == "exit":
                break
        return self.messages[-1].get("extra", {})
