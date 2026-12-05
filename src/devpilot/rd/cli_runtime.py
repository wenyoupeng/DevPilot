"""Run local CLI sessions over a caller-owned, isolated process transport.

The transport owns the container and sensitive per-task session directory.
It supplies write(bytes), readline(), close_input(), wait(timeout), and
stop_and_confirm(). No authentication material is handled by this module.
"""

from __future__ import annotations

import json
import math
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .executors import CliEvent, CodexProtocol, DevinAcpProtocol, _identifier
from .tool_gateway import ToolGateway


class CliRuntimeError(RuntimeError):
    """A CLI session failed without exposing provider output."""


class CliPermissionRequired(CliRuntimeError):
    """The CLI requested an operation requiring human handling."""


class CliToolApprovalRequired(CliPermissionRequired):
    """A tool decision cannot be made automatically by the task policy."""

    def __init__(self, decision):
        super().__init__("工具调用需要人工审批")
        self.decision = decision


class CliResumeUnsupported(CliRuntimeError):
    """The current CLI does not advertise session reload support."""


class CliTransport(Protocol):
    def write(self, data: bytes) -> None: ...
    def readline(self, timeout: float) -> bytes | None: ...
    def close_input(self) -> None: ...
    def wait(self, timeout: float) -> int: ...
    def stop_and_confirm(self) -> None: ...


@dataclass(frozen=True)
class CliResult:
    session_id: str
    exit_code: int


class _Reader:
    def __init__(self, transport: CliTransport, deadline: float, authorize: Callable[[], None]):
        self.transport = transport
        self.deadline = deadline
        self.authorize = authorize

    def next(self):
        while True:
            self.authorize()
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise CliRuntimeError("CLI 执行超时")
            line = self.transport.readline(timeout=min(1.0, remaining))
            if line is None:
                continue
            if not isinstance(line, bytes) or len(line) > 256 * 1024:
                raise CliRuntimeError("CLI 输出格式无效")
            return line


def _message(line):
    try:
        value = json.loads(line)
    except (UnicodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _send(transport, payload):
    transport.write(
        (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    )


def _request(transport, request_id, method, params):
    _send(transport, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})


def _decision_event(decision):
    return CliEvent("tool_call_decision", decision.payload())


def _permission_option(params, kinds):
    options = params.get("options") if isinstance(params, dict) else None
    choices = (
        [option for option in options or () if isinstance(option, dict)]
        if isinstance(options, list)
        else []
    )
    for wanted in kinds:
        wanted = wanted.replace("-", "_")
        for option in choices:
            kind = str(option.get("kind", "")).replace("-", "_")
            option_id = str(option.get("optionId", "")).replace("-", "_")
            if kind == wanted or option_id == wanted:
                value = option.get("optionId")
                if isinstance(value, str) and value:
                    return value
    return None


def _cancel_permission(transport, message):
    if "id" in message:
        _send(
            transport,
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "result": {"outcome": {"outcome": "cancelled"}},
            },
        )


def _handle_permission(reader, message, gateway, on_event):
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    decision = gateway.assess_acp(params) if gateway is not None else None
    if decision is not None:
        on_event(_decision_event(decision))
        if decision.action == "allow":
            option = _permission_option(params, ("allow_once", "allow-once", "allow_always"))
            if option is not None:
                _send(
                    reader.transport,
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": option}},
                    },
                )
                return
        elif decision.action == "deny":
            option = _permission_option(params, ("reject_once", "reject-once", "reject_always"))
            if option is not None:
                _send(
                    reader.transport,
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": option}},
                    },
                )
                return
    _cancel_permission(reader.transport, message)
    if decision is not None and decision.action == "human":
        raise CliToolApprovalRequired(decision)
    raise CliPermissionRequired("CLI 请求人工授权")


def _inspect_activity(provider, line, event, gateway, on_event):
    if gateway is None or event.kind not in {"cli_tool", "cli_command"}:
        return
    decision = gateway.assess_activity(provider, line)
    if decision is None:
        return
    on_event(_decision_event(decision))
    if decision.action == "human":
        raise CliToolApprovalRequired(decision)
    if decision.action == "deny":
        raise CliRuntimeError(f"工具调用被策略拒绝：{decision.reason}")


def _await_reply(reader, request_id, on_event, gateway=None):
    while True:
        line = reader.next()
        if not line:
            raise CliRuntimeError("CLI 在会话结束前退出")
        message = _message(line)
        event = DevinAcpProtocol.event(line)
        if message.get("method") == "session/request_permission":
            if event is not None:
                on_event(event)
            _handle_permission(reader, message, gateway, on_event)
            continue
        if event is not None:
            on_event(event)
            _inspect_activity("devin", line, event, gateway, on_event)
        if message.get("id") == request_id and "method" not in message:
            if "error" in message or not isinstance(message.get("result"), dict):
                raise CliRuntimeError("CLI 会话请求失败")
            return message["result"]
        if "method" in message and "id" in message:
            _send(
                reader.transport,
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32601, "message": "Method not supported"},
                },
            )


def _session_mode(result):
    modes = result.get("modes") if isinstance(result, dict) else None
    available = modes.get("availableModes") if isinstance(modes, dict) else None
    if available is None:
        return "bypass"
    ids = {
        item.get("id")
        for item in available
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }
    if "bypass" not in ids:
        raise CliRuntimeError("CLI 不支持研发任务要求的 bypass 执行模式")
    return "bypass"


class CliRuntime:
    def run(
        self,
        provider: str,
        model: str,
        prompt: str,
        transport_factory,
        *,
        timeout_seconds: float,
        session_id: str | None = None,
        on_session=lambda session_id: None,
        on_event=lambda event: None,
        authorize=lambda: None,
        tool_gateway: ToolGateway | None = None,
    ) -> CliResult:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("CLI 任务内容不能为空")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("必须显式配置正的 CLI 执行超时")
        if session_id is not None:
            session_id = _identifier(session_id)
        if provider == "codex":
            arguments = CodexProtocol.arguments("codex", model, session_id=session_id)
        elif provider == "devin":
            arguments = DevinAcpProtocol.arguments("devin", model)
        else:
            raise ValueError("未知 CLI 执行器")
        authorize()
        transport = transport_factory(arguments)
        deadline = time.monotonic() + timeout_seconds
        reader = _Reader(transport, deadline, authorize)
        try:
            if provider == "codex":
                session_id = self._codex(
                    transport, reader, prompt, session_id, on_session, on_event, tool_gateway
                )
            else:
                session_id = self._devin(
                    transport, reader, prompt, session_id, on_session, on_event, tool_gateway
                )
            if provider == "devin":
                transport.close_input()
            exit_code = self._await_exit(transport, deadline, authorize)
            if exit_code != 0:
                raise CliRuntimeError("CLI 进程执行失败")
            return CliResult(session_id, exit_code)
        except BaseException:
            transport.stop_and_confirm()
            raise

    @staticmethod
    def _await_exit(transport, deadline, authorize):
        while True:
            authorize()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CliRuntimeError("CLI 执行超时")
            try:
                return transport.wait(min(1.0, remaining))
            except (TimeoutError, subprocess.TimeoutExpired):
                continue

    @staticmethod
    def _codex(transport, reader, prompt, session_id, on_session, on_event, gateway):
        transport.write(prompt.encode("utf-8"))
        transport.close_input()
        observed_thread = False
        completed = False
        while True:
            line = reader.next()
            if not line:
                break
            message = _message(line)
            if message.get("type") == "thread.started":
                observed = _identifier(message.get("thread_id"))
                if session_id is not None and observed != session_id:
                    raise CliRuntimeError("CLI 会话标识发生变化")
                if session_id is None:
                    session_id = observed
                    on_session(session_id)
                observed_thread = True
            elif message.get("type") == "turn.completed":
                if not observed_thread:
                    raise CliRuntimeError("CLI 未先确认会话标识")
                completed = True
            event = CodexProtocol.event(line)
            if event is not None:
                on_event(event)
                _inspect_activity("codex", line, event, gateway, on_event)
                if event.kind == "cli_error":
                    raise CliRuntimeError("CLI 报告执行失败")
        if session_id is None or not observed_thread:
            raise CliRuntimeError("CLI 未返回可恢复的会话标识")
        if not completed:
            raise CliRuntimeError("CLI 未确认当前轮执行完成")
        return session_id

    @staticmethod
    def _devin(transport, reader, prompt, session_id, on_session, on_event, gateway):
        _request(
            transport,
            1,
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "devpilot-rd", "version": "1"},
            },
        )
        initialize = _await_reply(reader, 1, on_event, gateway)
        if initialize.get("protocolVersion") != 1:
            raise CliRuntimeError("CLI 协议版本不兼容")
        params = {"cwd": "/workspace", "mcpServers": []}
        if session_id is not None:
            capabilities = initialize.get("agentCapabilities")
            if not isinstance(capabilities, dict) or capabilities.get("loadSession") is not True:
                raise CliResumeUnsupported("CLI 未声明支持会话恢复")
            params["sessionId"] = session_id
            _request(transport, 2, "session/load", params)
            session_result = _await_reply(reader, 2, on_event, gateway)
        else:
            _request(transport, 2, "session/new", params)
            session_result = _await_reply(reader, 2, on_event, gateway)
            session_id = _identifier(session_result.get("sessionId"))
            on_session(session_id)
        # 研发任务必须能写工作区；ask/plan 模式语义上禁止修改，不能当作
        # 权限询问机制。安全边界由容器隔离、Gateway 活动审计和受控交付收口。
        mode = _session_mode(session_result)
        _request(transport, 4, "session/set_mode", {"sessionId": session_id, "modeId": mode})
        _await_reply(reader, 4, on_event, gateway)
        _request(
            transport,
            3,
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
        )
        result = _await_reply(reader, 3, on_event, gateway)
        if result.get("stopReason") != "end_turn":
            raise CliRuntimeError("CLI 任务未正常结束")
        return session_id
