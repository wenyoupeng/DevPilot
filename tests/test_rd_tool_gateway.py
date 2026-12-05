import json

from devpilot.rd.tool_gateway import ToolGateway


def decision(command, tools=(), operations=()):
    return ToolGateway(list(tools), list(operations)).assess_command(command)


def test_gateway_allows_only_whitelisted_executables():
    result = decision("python -m pytest", tools=["python"])
    assert result.action == "allow" and result.tool == "python"

    result = decision("python -m pytest && npm test", tools=["python"])
    assert result.action == "human" and result.tool == "npm"
    assert "白名单" in result.reason
    assert "npm test" not in repr(result.payload())


def test_common_readonly_commands_can_be_explicitly_whitelisted():
    for command in (
        "cat README.md",
        "ls docs",
        "grep -R TODO src",
        "find . -maxdepth 2 -type f",
        "head -20 README.md",
        "tail -20 README.md",
        "wc -l README.md",
        "sort README.md",
        "uniq README.md",
    ):
        result = decision(command, tools=[command.split()[0]])
        assert result.action == "allow", command


def test_readonly_whitelist_does_not_allow_hidden_mutating_command():
    result = decision("cat README.md && npm install", tools=["cat"])
    assert result.action == "human" and result.tool == "npm"


def test_gateway_parses_shell_wrappers_without_exposing_commands():
    result = decision('bash -lc "cd repo && python -m pytest"', tools=["python"])
    assert result.action == "allow"

    result = decision('bash -lc "python -m pytest; npm test"', tools=["python"])
    assert result.action == "human" and result.tool == "npm"
    assert "pytest" not in repr(result.payload())


def test_gateway_denies_external_git_side_effects_even_when_git_is_allowed():
    for command in ("git push origin main", "git -C repo push", "git fetch origin"):
        result = decision(command, tools=["git"])
        assert result.action == "deny", command
        assert result.tool == "git"
        assert "受控交付" in result.reason


def test_gateway_requires_explicit_operation_approval_once():
    first = decision("npm install", tools=["npm"])
    assert first.action == "human" and first.operation == "npm:install"

    approved = decision("npm install", tools=["npm"], operations=["npm:install"])
    assert approved.action == "allow"


def test_compound_command_reports_tool_that_owns_operation():
    result = decision("git status && npm install", tools=["git"])
    assert result.action == "human"
    assert result.tool == "npm"
    assert result.operation == "npm:install"


def test_operation_owner_is_reported_even_when_tool_is_already_allowed():
    result = decision("git status && npm install", tools=["git", "npm"])
    assert result.action == "human"
    assert result.tool == "npm"
    assert result.reason.startswith("依赖安装")


def test_safe_shell_builtins_do_not_require_executable_whitelist():
    for command in ("echo hello && pwd", "cd /workspace && pwd", "printf test"):
        result = decision(command)
        assert result.action == "allow", command
        assert result.tool == "shell"


def test_shell_builtin_does_not_hide_unauthorized_executable():
    result = decision("echo hello && npm test", tools=[])
    assert result.action == "human" and result.tool == "npm"


def test_gateway_fail_closed_for_unparseable_or_dynamic_shell():
    for command in (
        "python -m pytest &&",
        'eval "$RUN"',
        "bash -lc",
        "python -m pytest\nnpm test",
        "python -m pytest $(npm test)",
    ):
        result = decision(command, tools=["python", "eval", "bash"])
        assert result.action in {"human", "deny"}
        assert result.action != "allow"


def test_acp_workspace_tools_are_allowed_and_external_fetch_is_denied():
    gateway = ToolGateway([], [])
    read = gateway.assess_acp(
        {"toolCall": {"toolCallId": "call-1", "kind": "read", "name": "read_file"}}
    )
    assert read.action == "allow"

    fetch = gateway.assess_acp(
        {"toolCall": {"toolCallId": "call-2", "kind": "fetch", "name": "fetch_url"}}
    )
    assert fetch.action == "deny"


def test_acp_permission_can_use_remembered_tool_details_without_raw_payload_leak():
    gateway = ToolGateway(["python"], [])
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call-1",
        "kind": "execute",
        "name": "run_command",
        "rawInput": {"command": "python -m pytest"},
    }
    first = gateway.assess_activity(
        "devin",
        json.dumps({"method": "session/update", "params": {"update": update}}),
    )
    assert first is not None and first.action == "allow"

    permission = gateway.assess_acp({"toolCall": {"toolCallId": "call-1"}})
    assert permission.action == "allow"
    assert "pytest" not in repr(permission.payload())


def test_codex_activity_is_assessed_only_when_command_starts():
    gateway = ToolGateway([], [])
    ignored = gateway.assess_activity(
        "codex",
        json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "npm test"},
            }
        ),
    )
    assert ignored is None

    started = gateway.assess_activity(
        "codex",
        json.dumps(
            {
                "type": "item.started",
                "item": {"type": "command_execution", "command": "npm test"},
            }
        ),
    )
    assert started is not None and started.action == "human" and started.tool == "npm"
    assert "npm test" not in repr(started.payload())
