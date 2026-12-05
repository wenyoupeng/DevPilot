"""Fail-closed tool policy for coding-agent CLI sessions.

The gateway only returns bounded policy metadata.  Raw commands and tool
payloads are inspected in memory for a decision, but never copied into the
returned audit payload.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from typing import Any, cast

CANONICAL_TOOLS = frozenset(
    {
        "git",
        "python",
        "python3",
        "node",
        "npm",
        "dotnet",
        "cat",
        "ls",
        "grep",
        "find",
        "head",
        "tail",
        "wc",
        "sort",
        "uniq",
    }
)
_SAFE_WORKSPACE_KINDS = frozenset({"read", "edit", "search", "move", "delete", "think"})
_EXTERNAL_KINDS = frozenset({"fetch", "switch_mode"})
_EXECUTE_NAMES = frozenset({"bash", "shell", "run_command", "execute", "terminal", "command"})
_SHELLS = frozenset({"sh", "bash", "dash", "zsh"})
_SHELL_BUILTINS = frozenset(
    {
        "cd",
        "echo",
        "printf",
        "pwd",
        "test",
        "true",
        "false",
        "export",
        "set",
        "unset",
        "umask",
        "readonly",
        "shift",
    }
)
_SHELL_UNSAFE_BUILTINS = frozenset({"eval", "exec", "source", "."})
_CONTROL_TOKENS = frozenset({";", "&", "|", "&&", "||"})
_REDIRECT = re.compile(r"(?:\d+)?(?:>>?|<(?:<)?)")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_GIT_EXTERNAL = frozenset({"push", "fetch", "pull", "clone", "remote", "submodule"})
_NPM_EXTERNAL = frozenset({"publish", "unpublish", "deprecate", "owner", "token"})


@dataclass(frozen=True)
class ToolDecision:
    action: str
    tool: str
    kind: str
    reason: str
    operation: str = ""

    def payload(self) -> dict[str, str]:
        result = {
            "decision": self.action,
            "tool": self.tool,
            "kind": self.kind,
            "reason": self.reason,
        }
        if self.operation:
            result["operation"] = self.operation
        return result


def _basename(value: str) -> str:
    return os.path.basename(value).lower()


def _split_shell(command: str) -> list[str] | None:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return None


def _segments(tokens: list[str]) -> list[list[str]]:
    result: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in _CONTROL_TOKENS:
            if current:
                result.append(current)
                current = []
            continue
        current.append(token)
    if current:
        result.append(current)
    return result


def _strip_redirections(segment: list[str]) -> list[str]:
    result: list[str] = []
    skip = False
    for token in segment:
        if skip:
            skip = False
            continue
        if _REDIRECT.fullmatch(token):
            skip = token not in {"<<", "0<"}
            continue
        result.append(token)
    return result


def _shell_script(tokens: list[str]) -> str | None:
    for index, part in enumerate(tokens[:-1]):
        if part == "-c" or (part.startswith("-") and "c" in part[1:]):
            return tokens[index + 1]
    return None


def _command_tokens(command: Any) -> tuple[list[str], bool]:
    if isinstance(command, (list, tuple)) and all(isinstance(item, str) for item in command):
        return list(command), False
    if not isinstance(command, str):
        return [], True
    # 换行、命令替换和 here-doc 都可能隐藏第二段执行语义。宁可误转人工，
    # 也不能只检查第一个可见命令就放行。
    if any(marker in command for marker in ("\n", "\r", "$(", "`", "<<")):
        return [], True
    tokens = _split_shell(command) or []
    if not tokens and command.strip():
        return [], True
    return tokens, False


def _command_uses(command: Any, depth: int = 0) -> tuple[list[tuple[str, list[str]]], bool, bool]:
    if depth > 3:
        return [], True, False
    tokens, invalid = _command_tokens(command)
    if invalid:
        return [], True, False
    uses: list[tuple[str, list[str]]] = []
    unknown = bool(tokens and tokens[-1] in _CONTROL_TOKENS)
    saw_builtin = False
    for raw_segment in _segments(tokens):
        segment = _strip_redirections(raw_segment)
        while segment and _ASSIGNMENT.fullmatch(segment[0]):
            segment = segment[1:]
        if not segment:
            continue
        executable = _basename(segment[0])
        if executable in _SHELL_UNSAFE_BUILTINS:
            unknown = True
            continue
        if executable in _SHELL_BUILTINS:
            saw_builtin = True
            continue
        if executable in _SHELLS:
            script = _shell_script(segment)
            if script is None:
                unknown = True
                continue
            nested, nested_unknown, nested_builtin = _command_uses(script, depth + 1)
            uses.extend(nested)
            unknown = unknown or nested_unknown
            saw_builtin = saw_builtin or nested_builtin
            continue
        uses.append((executable, segment))
    return uses, unknown, saw_builtin


def _raw_command(value: Any, depth: int = 0) -> Any:
    if depth > 4 or value is None:
        return None
    if isinstance(value, str) or (
        isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value)
    ):
        return value
    if not isinstance(value, dict):
        return None
    for key in ("command", "cmd", "script"):
        found = _raw_command(value.get(key), depth + 1)
        if found is not None:
            return found
    program = value.get("program")
    args = value.get("args")
    if (
        isinstance(program, str)
        and isinstance(args, list)
        and all(isinstance(x, str) for x in args)
    ):
        return [program, *args]
    for key in ("input", "params", "arguments"):
        found = _raw_command(value.get(key), depth + 1)
        if found is not None:
            return found
    return None


def _real_arguments(tokens: list[str]) -> set[str]:
    # 宁可把参数名误判为子命令，也不允许通过 `git -C repo push` 这类
    # 选项包装漏掉外部副作用；误判只会转人工，不会自动放行。
    return {token.lower() for token in tokens[1:] if not token.startswith("-")}


def _blocked_reason(uses: list[tuple[str, list[str]]]) -> str | None:
    for executable, tokens in uses:
        arguments = _real_arguments(tokens)
        if executable == "git" and arguments & _GIT_EXTERNAL:
            return "Git 网络/远端操作由受控交付节点执行，研发 Agent 不能直接调用"
        if executable == "npm" and arguments & _NPM_EXTERNAL:
            return "npm 发布和凭据操作属于外部副作用，已禁止"
        if executable == "dotnet" and arguments & {"nuget", "tool"}:
            return "dotnet 全局工具或 NuGet 凭据操作需要平台级能力，已禁止"
    return None


def _approval_operation(uses: list[tuple[str, list[str]]]) -> tuple[str, str, str] | None:
    for executable, tokens in uses:
        arguments = _real_arguments(tokens)
        if executable == "npm":
            if arguments & {"install", "i"}:
                return "npm:install", "依赖安装会改变环境并可能访问网络，需要人工审批", "npm"
            if arguments & {"exec", "dlx"}:
                return "npm:exec", "远程包执行会改变环境并可能访问网络，需要人工审批", "npm"
        if executable == "dotnet":
            if "restore" in arguments:
                return "dotnet:restore", "依赖恢复会改变环境并可能访问网络，需要人工审批", "dotnet"
            if arguments & {"add", "remove"}:
                return "dotnet:project-change", "项目引用变更需要人工审批", "dotnet"
    return None


class ToolGateway:
    def __init__(
        self,
        allowed_tools: list[str] | tuple[str, ...] | None,
        approved_operations: list[str] | tuple[str, ...] | None = None,
    ):
        values = allowed_tools or []
        operations = approved_operations or []
        if not isinstance(values, (list, tuple)) or not all(isinstance(x, str) for x in values):
            raise ValueError("工具授权必须是字符串列表")
        if not isinstance(operations, (list, tuple)) or not all(
            isinstance(x, str) for x in operations
        ):
            raise ValueError("工具操作审批必须是字符串列表")
        self.allowed = {item for item in values if item in CANONICAL_TOOLS}
        self.approved_operations = set(operations)
        self._acp_tools: dict[str, dict[str, Any]] = {}

    def assess_command(self, command: Any, *, fallback_tool: str = "execute") -> ToolDecision:
        uses, unknown, saw_builtin = _command_uses(command)
        if unknown:
            return ToolDecision(
                "human", fallback_tool, "execute", "无法可靠识别命令，已按失败关闭处理"
            )
        if not uses:
            if saw_builtin:
                return ToolDecision("allow", "shell", "execute", "命令只包含安全 shell 内建")
            return ToolDecision(
                "human", fallback_tool, "execute", "无法可靠识别命令，已按失败关闭处理"
            )
        blocked = _blocked_reason(uses)
        if blocked is not None:
            return ToolDecision("deny", uses[0][0], "execute", blocked)
        approval = _approval_operation(uses)
        operation = approval[0] if approval else ""
        missing = sorted({executable for executable, _ in uses if executable not in self.allowed})
        approval_tool = approval[2] if approval else ""
        if missing:
            tool = approval_tool if approval_tool in missing else missing[0]
            return ToolDecision("human", tool, "execute", "命令工具不在当前任务白名单内", operation)
        if approval is not None and operation not in self.approved_operations:
            return ToolDecision("human", approval_tool, "execute", approval[1], operation)
        return ToolDecision("allow", uses[0][0], "execute", "命令工具在当前任务白名单内", operation)

    def remember_acp_tool(self, update: dict[str, Any]) -> None:
        ident = update.get("toolCallId")
        if not isinstance(ident, str) or not _IDENTIFIER.fullmatch(ident):
            return
        current = self._acp_tools.setdefault(ident, {})
        for key in ("kind", "name", "rawInput"):
            if update.get(key) is not None:
                current[key] = update[key]

    def _acp_update(self, params: dict[str, Any]) -> dict[str, Any]:
        update: dict[str, Any] = {}
        candidate = params.get("toolCall")
        if not isinstance(candidate, dict):
            subject = params.get("subject")
            if isinstance(subject, dict):
                candidate = subject.get("toolCall")
        if not isinstance(candidate, dict):
            candidate = params.get("update")
        if isinstance(candidate, dict):
            update = cast(dict[str, Any], candidate)
        self.remember_acp_tool(update)
        ident = update.get("toolCallId")
        remembered = self._acp_tools.get(ident, {}) if isinstance(ident, str) else {}
        return {**remembered, **{key: value for key, value in update.items() if value is not None}}

    def assess_acp(self, params: dict[str, Any]) -> ToolDecision:
        update = self._acp_update(params if isinstance(params, dict) else {})
        kind_value = update.get("kind")
        kind = kind_value if isinstance(kind_value, str) else "other"
        name_value = update.get("name")
        name = name_value if isinstance(name_value, str) else kind
        if kind in _SAFE_WORKSPACE_KINDS:
            return ToolDecision("allow", name, kind, "工作区内读写由容器和 Git 快照隔离")
        if kind in _EXTERNAL_KINDS:
            return ToolDecision("deny", name, kind, "外部网络或模式切换不属于研发任务受控能力")
        command = _raw_command(update.get("rawInput"))
        if kind == "execute" or name in _EXECUTE_NAMES or command is not None:
            return self.assess_command(command, fallback_tool=name)
        return ToolDecision("human", name, kind, "未注册的工具类型需要人工审批")

    def assess_activity(self, provider: str, line: bytes | str) -> ToolDecision | None:
        import json

        try:
            message = json.loads(line)
        except (TypeError, UnicodeError, ValueError):
            return None
        if provider == "devin":
            params = message.get("params") if isinstance(message, dict) else None
            update = params.get("update") if isinstance(params, dict) else None
            if not isinstance(update, dict) or update.get("sessionUpdate") != "tool_call":
                return None
            decision = self.assess_acp({"update": update})
        elif provider == "codex":
            if not isinstance(message, dict) or message.get("type") != "item.started":
                return None
            item = message.get("item")
            if not isinstance(item, dict) or item.get("type") != "command_execution":
                return None
            decision = self.assess_command(item.get("command"), fallback_tool="command_execution")
        else:
            return None
        if decision.kind != "execute":
            return None
        return decision
