"""Protocol adapters for task-local Codex and Devin sessions.

The host supplies transport and session isolation after its policies are configured.
Only bounded structured metadata crosses from the CLI stream into the task timeline.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_IDENTIFIER = re.compile(r"[A-Za-z0-9._:/-]{1,128}\Z")
_STATUSES = frozenset({"pending", "in_progress", "completed", "failed", "declined", "cancelled"})
_CODEX_ACTIVITY = {
    "command_execution": "command",
    "mcp_tool_call": "tool",
    "file_change": "file_change",
}
_CODEX_EVENTS = frozenset({"item.started", "item.updated", "item.completed"})


@dataclass(frozen=True)
class CliEvent:
    kind: str
    payload: dict
    progress: bool = False
    requires_human: bool = False


def _identifier(value):
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value) or value.startswith("-"):
        raise ValueError("CLI 标识无效")
    return value


def _object(line):
    if not isinstance(line, (str, bytes)) or len(line) > 256 * 1024:
        return {}
    try:
        parsed = json.loads(line)
    except (UnicodeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _metadata(item):
    payload = {}
    status = item.get("status")
    if isinstance(status, str) and status in _STATUSES:
        payload["status"] = status
    exit_code = item.get("exit_code")
    if type(exit_code) is int:
        payload["exit_code"] = exit_code
    return payload


class CodexProtocol:
    @staticmethod
    def arguments(binary: str, model: str, *, session_id: str | None = None) -> list[str]:
        model = _identifier(model)
        model_args = [] if model == "default" else ["--model", model]
        # 任务容器本身就是隔离边界（非 root、无 capability、纯内网），codex 内部再用
        # bwrap 建 userns 在受限容器里不可用，故按容器内全权限模式运行。
        if session_id is None:
            return [
                binary,
                "exec",
                "--sandbox",
                "danger-full-access",
                "--json",
                *model_args,
                "--ignore-user-config",
                "-",
            ]
        return [
            binary,
            "exec",
            "--sandbox",
            "danger-full-access",
            "resume",
            "--json",
            *model_args,
            "--ignore-user-config",
            _identifier(session_id),
            "-",
        ]

    @staticmethod
    def event(line) -> CliEvent | None:
        message = _object(line)
        kind = message.get("type")
        if kind in ("error", "turn.failed"):
            return CliEvent("cli_error", {"provider": "codex"})
        item = message.get("item")
        if not isinstance(kind, str) or kind not in _CODEX_EVENTS or not isinstance(item, dict):
            return None
        item_type = item.get("type")
        activity = _CODEX_ACTIVITY.get(item_type) if isinstance(item_type, str) else None
        if activity is None:
            return None
        payload = {"provider": "codex", "phase": kind.partition(".")[2], **_metadata(item)}
        return CliEvent("cli_" + activity, payload, progress=True)


class DevinAcpProtocol:
    @staticmethod
    def arguments(binary: str, model: str) -> list[str]:
        model = _identifier(model)
        return [binary, "acp"] if model == "default" else [binary, "acp", "--model", model]

    @staticmethod
    def event(line) -> CliEvent | None:
        message = _object(line)
        if message.get("method") == "session/request_permission":
            return CliEvent("cli_permission_requested", {"provider": "devin"}, requires_human=True)
        if message.get("method") != "session/update":
            return None
        params = message.get("params")
        if not isinstance(params, dict) or not isinstance(params.get("update"), dict):
            return None
        update = params["update"]
        kind = update.get("sessionUpdate")
        if kind not in ("tool_call", "tool_call_update"):
            return None
        return CliEvent("cli_tool", {"provider": "devin", **_metadata(update)}, progress=True)
