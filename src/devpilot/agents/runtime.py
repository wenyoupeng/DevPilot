"""Shared runtime contracts for agents that execute resumable work.

The runtime contract is deliberately small: a node handler receives an
execution context, returns a node result, and may request a human gate by
raising NodePause.  Concrete agents plug in their own transport, storage and
model adapters; lifecycle semantics stay shared.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True)
class NodeResult:
    """Result of one resumable runtime node.

    ``pause_kind`` means the node cannot safely continue autonomously.  The
    runtime must checkpoint and stop before asking a human; evidence carries
    only sanitized metadata suitable for the run ledger.
    """

    status: str = "succeeded"
    outcome: str | None = None
    error: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)
    pause_kind: str | None = None


@dataclass(frozen=True)
class ExecutionContext:
    """Control-plane context supplied by the runtime to a node handler."""

    task: dict
    attempt: dict
    lease: dict
    progress: Callable[[str, dict], None]
    authorize: Callable[[], None]
    stop_requested: Callable[[], bool]


@dataclass(frozen=True)
class SavedExecution:
    """Checkpoint proof returned by an execution host before lease release."""

    checkpointed: bool
    stopped: bool


class ConflictError(ValueError):
    """A control-plane state transition conflicts with current durable state."""


class RuntimeProfile(StrEnum):
    """Execution semantics a worker can honestly provide.

    These profiles prevent "unified runtime" from becoming a false promise:
    only checkpointable node workflows may claim durable handoff semantics.
    """

    DURABLE_NODE_WORKFLOW = "durable_node_workflow"
    SINGLE_PROCESS_JOB_WORKER = "single_process_job_worker"
    SERIAL_BROWSER_WORKER = "serial_browser_worker"


ToolExecutionStatus = Literal["ok", "error", "rejected"]


@dataclass(frozen=True)
class ToolExecutionResult:
    """Sanitized result returned by a data-plane tool executor."""

    payload: dict[str, Any]
    status: ToolExecutionStatus
    arguments: dict[str, Any]
    error_code: str | None = None


@runtime_checkable
class ToolDispatcher(Protocol):
    """Port through which an agent runtime invokes a governed tool executor."""

    def dispatch(self, name: str, arguments: Any, limit: int) -> ToolExecutionResult:
        """Validate, authorize, execute and shape one tool call."""


class NodePause(Exception):
    """Request a human gate after the runtime checkpoints and stops safely."""

    def __init__(self, kind: str, evidence: dict[str, Any]):
        super().__init__(kind)
        self.kind = kind
        self.evidence = evidence
