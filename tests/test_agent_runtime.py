from devpilot.agents.runtime import (
    ExecutionContext,
    NodePause,
    NodeResult,
    SavedExecution,
    ToolExecutionResult,
)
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
