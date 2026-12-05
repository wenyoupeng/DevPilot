import io
import json
import subprocess
from collections import deque

import pytest

from devpilot.rd.cli_runtime import (
    CliPermissionRequired,
    CliResumeUnsupported,
    CliRuntime,
    CliRuntimeError,
    CliToolApprovalRequired,
    _permission_option,
    _session_mode,
)
from devpilot.rd.docker_worker import _WireTap
from devpilot.rd.tool_gateway import ToolGateway


def encoded(value):
    return (json.dumps(value) + "\n").encode()


class Transport:
    def __init__(
        self,
        lines=(),
        *,
        acp=False,
        load=True,
        permission=False,
        modes=False,
        permission_command="python -m pytest",
    ):
        self.lines = deque(lines)
        self.acp = acp
        self.load = load
        self.permission = permission
        self.modes = modes
        self.permission_command = permission_command
        self.writes = []
        self.stopped = False
        self.closed = False

    def write(self, data):
        self.writes.append(data)
        if not self.acp:
            return
        request = json.loads(data)
        method = request.get("method")
        if method is None and self.permission and request.get("id") == 7:
            outcome = request.get("result", {}).get("outcome", {})
            if outcome.get("outcome") == "selected":
                self.lines.append(
                    encoded({"jsonrpc": "2.0", "id": 3, "result": {"stopReason": "end_turn"}})
                )
            return
        if method == "initialize":
            result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": self.load}}
        elif method == "session/new":
            result = {"sessionId": "session-123"}
            if self.modes:
                result["modes"] = {
                    "currentModeId": "accept-edits",
                    "availableModes": [
                        {"id": "accept-edits"},
                        {"id": "ask"},
                        {"id": "plan"},
                        {"id": "bypass"},
                    ],
                }
        elif method == "session/load" or method == "session/set_mode":
            result = {}
        elif method == "session/prompt":
            if self.permission:
                self.lines.append(
                    encoded(
                        {
                            "jsonrpc": "2.0",
                            "id": 7,
                            "method": "session/request_permission",
                            "params": {
                                "sessionId": "session-123",
                                "toolCall": {
                                    "toolCallId": "call-1",
                                    "kind": "execute",
                                    "name": "run_command",
                                    "rawInput": {"command": self.permission_command},
                                },
                                "options": [
                                    {"optionId": "allow-once", "kind": "allow_once"},
                                    {"optionId": "reject-once", "kind": "reject_once"},
                                ],
                            },
                        }
                    )
                )
                return
            self.lines.append(
                encoded(
                    {
                        "method": "session/update",
                        "params": {
                            "update": {
                                "sessionUpdate": "agent_thought_chunk",
                                "content": {"text": "sensitive"},
                            }
                        },
                    }
                )
            )
            self.lines.append(
                encoded(
                    {
                        "method": "session/update",
                        "params": {
                            "update": {
                                "sessionUpdate": "tool_call",
                                "status": "completed",
                                "title": "sensitive",
                            }
                        },
                    }
                )
            )
            result = {"stopReason": "end_turn"}
        else:
            return
        self.lines.append(encoded({"jsonrpc": "2.0", "id": request["id"], "result": result}))

    def readline(self, timeout):
        if self.lines:
            return self.lines.popleft()
        return b"" if not self.acp else None

    def close_input(self):
        self.closed = True

    def wait(self, timeout):
        return 0

    def stop_and_confirm(self):
        self.stopped = True


def test_bypass_mode_is_required_for_writable_rd_execution():
    assert _session_mode({}) == "bypass"
    assert _session_mode({"modes": {"availableModes": [{"id": "bypass"}]}}) == "bypass"
    with pytest.raises(CliRuntimeError, match="bypass"):
        _session_mode({"modes": {"availableModes": [{"id": "ask"}, {"id": "plan"}]}})


def test_permission_choice_prefers_once_over_always_for_least_privilege():
    params = {
        "options": [
            {"optionId": "allow-always", "kind": "allow_always"},
            {"optionId": "allow-once", "kind": "allow_once"},
        ]
    }
    assert _permission_option(params, ("allow_once", "allow-once", "allow_always")) == "allow-once"


def test_codex_execution_and_resume_keep_prompt_out_of_arguments():
    lines = [
        encoded({"type": "thread.started", "thread_id": "thread-123"}),
        encoded({"type": "item.completed", "item": {"type": "reasoning", "text": "hidden"}}),
        encoded(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "sensitive",
                    "status": "completed",
                },
            }
        ),
        encoded({"type": "turn.completed", "usage": {}}),
    ]
    transport = Transport(lines)
    args = []
    sessions = []
    events = []
    result = CliRuntime().run(
        "codex",
        "model",
        "secret prompt",
        lambda argv: args.extend(argv) or transport,
        timeout_seconds=5,
        on_session=sessions.append,
        on_event=events.append,
    )
    assert result.session_id == "thread-123" and sessions == ["thread-123"]
    assert transport.writes == [b"secret prompt"] and "secret prompt" not in args
    assert args[1:4] == ["exec", "--sandbox", "danger-full-access"]
    assert transport.closed and not transport.stopped
    assert [event.kind for event in events] == ["cli_command"]
    assert "sensitive" not in repr(events)

    resumed = Transport(lines)
    args = []
    result = CliRuntime().run(
        "codex",
        "model",
        "continue",
        lambda argv: args.extend(argv) or resumed,
        timeout_seconds=5,
        session_id="thread-123",
    )
    assert result.session_id == "thread-123" and "resume" in args and "thread-123" in args
    assert args[1:5] == ["exec", "--sandbox", "danger-full-access", "resume"]


@pytest.mark.parametrize(
    "lines, resumed",
    [
        ([{"type": "thread.started", "thread_id": "thread-123"}], None),
        ([{"type": "turn.completed", "usage": {}}], "thread-123"),
        (
            [
                {"type": "thread.started", "thread_id": "different"},
                {"type": "turn.completed", "usage": {}},
            ],
            "thread-123",
        ),
    ],
)
def test_codex_incomplete_or_mismatched_turn_cannot_succeed(lines, resumed):
    transport = Transport([encoded(line) for line in lines])
    with pytest.raises(CliRuntimeError):
        CliRuntime().run(
            "codex", "model", "work", lambda _: transport, timeout_seconds=5, session_id=resumed
        )
    assert transport.stopped


def test_codex_wait_rechecks_authorization_while_cli_exits():
    class SlowExit(Transport):
        def __init__(self):
            super().__init__(
                [
                    encoded({"type": "thread.started", "thread_id": "thread-123"}),
                    encoded({"type": "turn.completed", "usage": {}}),
                ]
            )
            self.wait_calls = 0

        def wait(self, timeout):
            self.wait_calls += 1
            if self.wait_calls < 3:
                raise subprocess.TimeoutExpired("docker", timeout)
            return 0

    transport = SlowExit()
    authorizations = []
    CliRuntime().run(
        "codex",
        "model",
        "work",
        lambda _: transport,
        timeout_seconds=5,
        authorize=lambda: authorizations.append(True),
    )
    assert transport.wait_calls == 3 and len(authorizations) >= 6


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1, 0, True])
def test_invalid_timeouts_are_rejected(value):
    with pytest.raises(ValueError):
        CliRuntime().run("codex", "model", "work", lambda _: Transport(), timeout_seconds=value)


def test_devin_new_load_and_filtered_tool_events():
    sessions = []
    events = []
    transport = Transport(acp=True)
    result = CliRuntime().run(
        "devin",
        "model",
        "work",
        lambda _: transport,
        timeout_seconds=5,
        on_session=sessions.append,
        on_event=events.append,
    )
    assert result.session_id == "session-123" and sessions == ["session-123"]
    assert [event.kind for event in events] == ["cli_tool"] and "sensitive" not in repr(events)
    assert [json.loads(data)["method"] for data in transport.writes] == [
        "initialize",
        "session/new",
        "session/set_mode",
        "session/prompt",
    ]
    resumed = Transport(acp=True)
    CliRuntime().run(
        "devin", "model", "continue", lambda _: resumed, timeout_seconds=5, session_id="session-123"
    )
    assert [json.loads(data)["method"] for data in resumed.writes] == [
        "initialize",
        "session/load",
        "session/set_mode",
        "session/prompt",
    ]


def test_devin_unsupported_resume_and_permission_stop_the_process():
    transport = Transport(acp=True, load=False)
    with pytest.raises(CliResumeUnsupported):
        CliRuntime().run(
            "devin", "model", "continue", lambda _: transport, timeout_seconds=5, session_id="old"
        )
    assert transport.stopped
    transport = Transport(acp=True, permission=True)
    events = []
    with pytest.raises(CliPermissionRequired):
        CliRuntime().run(
            "devin", "model", "work", lambda _: transport, timeout_seconds=5, on_event=events.append
        )
    assert transport.stopped and events[-1].requires_human
    assert json.loads(transport.writes[-1])["result"]["outcome"]["outcome"] == "cancelled"


def test_gateway_can_allow_protocol_permission_while_using_bypass_mode():
    transport = Transport(acp=True, permission=True, modes=True)
    events = []
    result = CliRuntime().run(
        "devin",
        "model",
        "work",
        lambda _: transport,
        timeout_seconds=5,
        on_event=events.append,
        tool_gateway=ToolGateway(["python"], []),
    )
    assert result.session_id == "session-123"
    responses = [json.loads(data) for data in transport.writes]
    set_mode = next(item for item in responses if item.get("method") == "session/set_mode")
    assert set_mode["params"]["modeId"] == "bypass"
    answer = next(item for item in responses if item.get("id") == 7 and "method" not in item)
    assert answer["result"]["outcome"] == {"outcome": "selected", "optionId": "allow-once"}
    decisions = [event for event in events if event.kind == "tool_call_decision"]
    assert decisions[0].payload["decision"] == "allow"
    assert "pytest" not in repr(decisions)


def test_gateway_permission_pause_carries_only_bounded_policy_metadata():
    transport = Transport(acp=True, permission=True, permission_command="npm test")
    events = []
    with pytest.raises(CliToolApprovalRequired) as error:
        CliRuntime().run(
            "devin",
            "model",
            "work",
            lambda _: transport,
            timeout_seconds=5,
            on_event=events.append,
            tool_gateway=ToolGateway(["python"], []),
        )
    assert error.value.decision.tool == "npm"
    assert error.value.decision.action == "human"
    assert transport.stopped
    assert json.loads(transport.writes[-1])["result"]["outcome"]["outcome"] == "cancelled"
    assert "npm test" not in repr(events)


def test_codex_denied_external_command_is_not_turned_into_approval_loop():
    lines = [
        encoded({"type": "thread.started", "thread_id": "t1"}),
        encoded(
            {
                "type": "item.started",
                "item": {"type": "command_execution", "command": "git push origin main"},
            }
        ),
    ]
    transport = Transport(lines)
    runtime = CliRuntime()
    gateway = ToolGateway(["git"])

    try:
        runtime.run(
            "codex", "model", "fix", lambda _: transport, timeout_seconds=5, tool_gateway=gateway
        )
        raise AssertionError("expected runtime error")
    except CliRuntimeError as error:
        assert not isinstance(error, CliToolApprovalRequired)
        assert "策略拒绝" in str(error)


def test_codex_unapproved_command_stops_as_early_as_protocol_allows():
    lines = [
        encoded({"type": "thread.started", "thread_id": "thread-123"}),
        encoded(
            {
                "type": "item.started",
                "item": {"type": "command_execution", "command": "npm test"},
            }
        ),
        encoded({"type": "turn.completed", "usage": {}}),
    ]
    transport = Transport(lines)
    events = []
    with pytest.raises(CliToolApprovalRequired) as error:
        CliRuntime().run(
            "codex",
            "model",
            "work",
            lambda _: transport,
            timeout_seconds=5,
            on_event=events.append,
            tool_gateway=ToolGateway(["python"], []),
        )
    assert error.value.decision.tool == "npm" and transport.stopped
    assert [event.kind for event in events if event.kind == "tool_call_decision"]
    assert "npm test" not in repr(events)


def test_invalid_or_failed_cli_output_does_not_expose_provider_data():
    transport = Transport([encoded({"type": "error", "message": "secret"})])
    with pytest.raises(CliRuntimeError) as error:
        CliRuntime().run("codex", "model", "work", lambda _: transport, timeout_seconds=5)
    assert "secret" not in str(error.value) and transport.stopped


def test_revoked_permission_stops_running_transport():
    transport = Transport([encoded({"type": "thread.started", "thread_id": "thread-123"})])
    calls = 0

    def authorize():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise PermissionError("revoked")

    with pytest.raises(PermissionError):
        CliRuntime().run(
            "codex", "model", "work", lambda _: transport, timeout_seconds=5, authorize=authorize
        )
    assert transport.stopped


def test_wire_tap_records_full_cli_conversation():
    stream = io.BytesIO()
    transport = _WireTap(Transport(acp=True), stream, {"task": "task-1", "attempt": "a-1"})
    result = CliRuntime().run(
        "devin", "model", "prompt-body", lambda _: transport, timeout_seconds=5
    )
    assert result.session_id == "session-123"
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert records[0]["dir"] == "meta" and records[0]["attempt"] == "a-1"
    sent = [json.loads(item["data"]) for item in records if item["dir"] == "out"]
    assert [item["method"] for item in sent] == [
        "initialize",
        "session/new",
        "session/set_mode",
        "session/prompt",
    ]
    assert sent[-1]["params"]["prompt"][0]["text"] == "prompt-body"
    received = [json.loads(item["data"]) for item in records if item["dir"] == "in"]
    assert any(item.get("result", {}).get("sessionId") == "session-123" for item in received)
    assert any(
        item.get("params", {}).get("update", {}).get("sessionUpdate") == "tool_call"
        for item in received
    )
    assert [item.get("op") for item in records if item["dir"] == "ctrl"] == ["close_input", "exit"]
