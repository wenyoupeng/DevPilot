"""Runtime-enforced budget accounting for tool-calling agents."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from devpilot.agents.runtime import ToolDispatcher


@dataclass(frozen=True)
class AgentBudget:
    """Hard resource limits for one bounded tool-calling session."""

    max_rounds: int
    max_tool_calls: int
    timeout_s: int | float
    tool_result_chars: int
    max_calls_per_turn: int

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any]) -> AgentBudget:
        """Build a typed budget from the legacy dictionary representation."""
        integers = {}
        for key in ("max_rounds", "max_tool_calls", "tool_result_chars", "max_calls_per_turn"):
            value = values[key]
            if type(value) is not int or value < 0:
                raise ValueError(f"Agent 预算 {key} 必须是非负整数")
            integers[key] = value
        timeout = values["timeout_s"]
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("Agent 预算 timeout_s 必须是非负有限数值")
        return cls(**integers, timeout_s=timeout)


def tool_error(code: str, message: str, retryable: bool = False) -> dict[str, Any]:
    """Structured error shape safe to return to a model as a tool response."""
    return {"error": {"code": code, "message": str(message)[:300], "retryable": retryable}}


class BoundedToolSession:
    """Enforce round, call-count, deadline and per-turn limits around a dispatcher.

    The session owns all mutable budget counters. Agents may adapt successful
    payloads into domain evidence through ``on_success``, but they cannot
    bypass the runtime counters or execute calls rejected by the budget gate.
    """

    def __init__(
        self,
        dispatcher: ToolDispatcher,
        budget: AgentBudget,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.dispatcher = dispatcher
        self.budget = budget
        self.clock = clock
        self.deadline = clock() + budget.timeout_s
        self.rounds = 0
        self.tool_calls = 0
        self.sequence = 0
        self.timeline: list[dict[str, Any]] = []

    def exhausted(self) -> str | None:
        """Return the first exhausted budget reason in stable priority order."""
        if self.clock() >= self.deadline:
            return "timeout"
        if self.rounds > self.budget.max_rounds:
            return "max_rounds"
        if self.tool_calls >= self.budget.max_tool_calls:
            return "max_tool_calls"
        return None

    def begin_round(self) -> str | None:
        """Count one model round and return whether the budget is already exhausted."""
        self.rounds += 1
        return self.exhausted()

    def dispatch_calls(
        self,
        tool_calls: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        *,
        emit_event: Callable[[dict[str, Any]], None] | None = None,
        on_success: Callable[[str, dict[str, Any], dict[str, Any]], None] | None = None,
        describe_result: Callable[[str, dict[str, Any], dict[str, Any]], str] | None = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        """Dispatch one OpenAI-compatible tool-call batch under hard budget limits."""
        for call in tool_calls[: self.budget.max_calls_per_turn]:
            if cancelled():
                raise ValueError("任务已取消")
            if self.tool_calls >= self.budget.max_tool_calls or self.clock() >= self.deadline:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(
                            tool_error("budget", "工具调用预算已用完，未执行"), ensure_ascii=False
                        ),
                    }
                )
                continue
            self.sequence += 1
            self.tool_calls += 1
            started = self.clock()
            execution = self.dispatcher.dispatch(
                call["name"], call["arguments"], self.budget.tool_result_chars
            )
            entry: dict[str, Any] = {
                "seq": self.sequence,
                "round": self.rounds,
                "tool": call["name"],
                "args": execution.arguments,
                "status": execution.status,
                "ms": round((self.clock() - started) * 1000),
            }
            if execution.error_code:
                entry["detail"] = execution.error_code
            elif describe_result is not None:
                entry["detail"] = describe_result(
                    call["name"], execution.arguments, execution.payload
                )
            self.timeline.append(entry)
            if emit_event is not None:
                emit_event(entry)
            if execution.status == "ok" and on_success is not None:
                on_success(call["name"], execution.arguments, execution.payload)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(execution.payload, ensure_ascii=False),
                }
            )
        for call in tool_calls[self.budget.max_calls_per_turn :]:
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(
                        tool_error("budget", "单轮工具调用超出上限，未执行"), ensure_ascii=False
                    ),
                }
            )
