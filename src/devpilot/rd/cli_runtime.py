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

from .executors import CodexProtocol, DevinAcpProtocol, _identifier


class CliRuntimeError(RuntimeError):
    """A CLI session failed without exposing provider output."""


class CliPermissionRequired(CliRuntimeError):
    """The CLI requested an operation requiring human handling."""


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


def _await_reply(reader, request_id, on_event):
    while True:
        line = reader.next()
        if not line:
            raise CliRuntimeError("CLI 在会话结束前退出")
        message = _message(line)
        event = DevinAcpProtocol.event(line)
        if event is not None:
            on_event(event)
            if event.requires_human:
                if "id" in message:
                    _send(
                        reader.transport,
                        {
                            "jsonrpc": "2.0",
                            "id": message["id"],
                            "result": {"outcome": {"outcome": "cancelled"}},
                        },
                    )
                raise CliPermissionRequired("CLI 请求人工授权")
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
                    transport, reader, prompt, session_id, on_session, on_event
                )
            else:
                session_id = self._devin(
                    transport, reader, prompt, session_id, on_session, on_event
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
    def _codex(transport, reader, prompt, session_id, on_session, on_event):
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
                if event.kind == "cli_error":
                    raise CliRuntimeError("CLI 报告执行失败")
        if session_id is None or not observed_thread:
            raise CliRuntimeError("CLI 未返回可恢复的会话标识")
        if not completed:
            raise CliRuntimeError("CLI 未确认当前轮执行完成")
        return session_id

    @staticmethod
    def _devin(transport, reader, prompt, session_id, on_session, on_event):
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
        initialize = _await_reply(reader, 1, on_event)
        if initialize.get("protocolVersion") != 1:
            raise CliRuntimeError("CLI 协议版本不兼容")
        params = {"cwd": "/workspace", "mcpServers": []}
        if session_id is not None:
            capabilities = initialize.get("agentCapabilities")
            if not isinstance(capabilities, dict) or capabilities.get("loadSession") is not True:
                raise CliResumeUnsupported("CLI 未声明支持会话恢复")
            params["sessionId"] = session_id
            _request(transport, 2, "session/load", params)
            _await_reply(reader, 2, on_event)
        else:
            _request(transport, 2, "session/new", params)
            created = _await_reply(reader, 2, on_event)
            session_id = _identifier(created.get("sessionId"))
            on_session(session_id)
        # 容器是隔离边界；会话内工具批准若转人工将无法自动闭环，故进入 bypass 模式。
        _request(transport, 4, "session/set_mode", {"sessionId": session_id, "modeId": "bypass"})
        _await_reply(reader, 4, on_event)
        _request(
            transport,
            3,
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]},
        )
        result = _await_reply(reader, 3, on_event)
        if result.get("stopReason") != "end_turn":
            raise CliRuntimeError("CLI 任务未正常结束")
        return session_id
