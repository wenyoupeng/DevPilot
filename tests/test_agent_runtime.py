import json
import logging
import threading

import pytest

from devpilot.agents.node_worker import NodeWorker, RuntimeLeaseQueue, RuntimeTaskStore
from devpilot.agents.runtime import (
    ConflictError as RuntimeConflictError,
)
from devpilot.agents.runtime import (
    ExecutionContext,
    NodePause,
    NodeResult,
    RuntimeProfile,
    SavedExecution,
    ToolExecutionResult,
)
from devpilot.agents.tool_loop import AgentBudget, BoundedToolSession
from devpilot.ai import worker as ai_worker
from devpilot.employees import worker as employees_worker
from devpilot.rd import ConflictError as RdConflictError
from devpilot.rd import LeaseQueue, RdStore
from devpilot.rd import worker as rd_worker


def test_rd_worker_uses_shared_runtime_contracts():
    assert rd_worker.NodeResult is NodeResult
    assert rd_worker.ExecutionContext is ExecutionContext
    assert rd_worker.SavedExecution is SavedExecution
    assert rd_worker.NodePause is NodePause


def test_node_pause_carries_sanitized_human_gate_metadata():
    pause = NodePause("tool_approval", {"tool": "npm", "reason": "不在白名单内"})
    result = NodeResult(pause_kind=pause.kind, evidence=pause.evidence)
    assert result.pause_kind == "tool_approval"
    assert result.evidence == {"tool": "npm", "reason": "不在白名单内"}
    assert not SavedExecution(checkpointed=True, stopped=False).stopped


def test_tool_execution_result_is_explicit_runtime_contract():
    result = ToolExecutionResult(
        payload={"error": {"code": "unknown_tool"}},
        status="rejected",
        arguments={},
        error_code="unknown_tool",
    )
    assert result.status == "rejected"
    assert result.error_code == "unknown_tool"
    assert result.arguments == {}


class _StubDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, name, arguments, limit):
        self.calls.append((name, arguments, limit))
        return ToolExecutionResult({"ok": True}, "ok", dict(arguments), None)


def _budget(**overrides):
    values = {
        "max_rounds": 3,
        "max_tool_calls": 2,
        "timeout_s": 60,
        "tool_result_chars": 100,
        "max_calls_per_turn": 2,
    }
    values.update(overrides)
    return values


def test_agent_budget_is_typed_and_validated():
    budget = AgentBudget.from_mapping(_budget(max_tool_calls=1))
    assert budget.max_tool_calls == 1
    assert budget.timeout_s == 60
    with pytest.raises(ValueError, match="max_tool_calls"):
        AgentBudget.from_mapping(_budget(max_tool_calls=-1))
    with pytest.raises(ValueError, match="timeout_s"):
        AgentBudget.from_mapping(_budget(timeout_s=float("inf")))


def test_bounded_tool_session_counts_rounds_before_exhaustion():
    session = BoundedToolSession(
        _StubDispatcher(), AgentBudget.from_mapping(_budget(max_rounds=1)), clock=lambda: 100.0
    )
    assert session.begin_round() is None
    assert session.begin_round() == "max_rounds"
    assert session.rounds == 2


def test_bounded_tool_session_blocks_over_budget_call_without_dispatching():
    dispatcher = _StubDispatcher()
    session = BoundedToolSession(
        dispatcher,
        AgentBudget.from_mapping(_budget(max_tool_calls=1)),
        clock=lambda: 100.0,
    )
    session.begin_round()
    messages = []
    session.dispatch_calls(
        [
            {"id": "c1", "name": "first", "arguments": {"x": 1}},
            {"id": "c2", "name": "second", "arguments": {"x": 2}},
        ],
        messages,
    )
    assert dispatcher.calls == [("first", {"x": 1}, 100)]
    assert session.tool_calls == 1
    assert len(session.timeline) == 1
    assert len(messages) == 2
    assert json.loads(messages[1]["content"])["error"]["code"] == "budget"


def test_heartbeat_failure_is_observable_and_marks_lease_lost(caplog):
    class BadQueue:
        def heartbeat(self, *args, **kwargs):
            raise RuntimeConflictError("lease lost")

    worker = NodeWorker(
        object(),
        BadQueue(),
        "personal",
        "worker",
        lease_seconds=10,
        grace_seconds=1,
        heartbeat_seconds=0.01,
        authorize=lambda company, actor, project: True,
        handlers={},
        prepare=lambda task, lease: None,
        suspend=lambda task, lease: SavedExecution(True, True),
    )
    done, lost = threading.Event(), threading.Event()
    with caplog.at_level(logging.WARNING):
        worker._heartbeat({"task_id": "task-1"}, done, lost, [None])
    assert lost.is_set()
    assert "节点租约心跳失败" in caplog.text
    assert "RuntimeConflictError" in caplog.text


def test_rd_adapters_satisfy_shared_node_worker_ports(tmp_path):
    store = RdStore(tmp_path / "rd")
    queue = LeaseQueue(store)
    assert isinstance(store, RuntimeTaskStore)
    assert isinstance(queue, RuntimeLeaseQueue)
    assert issubclass(rd_worker.Worker, NodeWorker)
    assert RdConflictError is RuntimeConflictError


def test_runtime_profiles_make_execution_boundaries_explicit():
    assert NodeWorker.profile is RuntimeProfile.DURABLE_NODE_WORKFLOW
    assert rd_worker.Worker.profile is RuntimeProfile.DURABLE_NODE_WORKFLOW
    assert ai_worker.RUNTIME_PROFILE is RuntimeProfile.SINGLE_PROCESS_JOB_WORKER
    assert employees_worker.RUNTIME_PROFILE is RuntimeProfile.SERIAL_BROWSER_WORKER
