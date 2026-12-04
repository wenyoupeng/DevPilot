"""RD-specific wiring for the shared node-worker runtime."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from devpilot.agents.node_worker import NodeWorker
from devpilot.agents.runtime import ExecutionContext, NodePause, NodeResult, SavedExecution

from .queue import LeaseQueue
from .storage import RdStore


class Worker(NodeWorker):
    """Node worker with the RD lease queue injected by the host package."""

    def __init__(
        self,
        store: RdStore,
        company: str,
        holder: str,
        *,
        lease_seconds: int,
        grace_seconds: int,
        heartbeat_seconds: float,
        authorize: Callable[[str, str, str], bool],
        handlers: Mapping[str, Callable[[ExecutionContext], NodeResult]],
        prepare: Callable[[dict, Any], None],
        suspend: Callable[[dict, Any], SavedExecution],
        reconcile: Callable[[dict], bool] | None = None,
        queue: LeaseQueue | None = None,
    ):
        super().__init__(
            store,
            queue or LeaseQueue(store),
            company,
            holder,
            lease_seconds=lease_seconds,
            grace_seconds=grace_seconds,
            heartbeat_seconds=heartbeat_seconds,
            authorize=authorize,
            handlers=handlers,
            prepare=prepare,
            suspend=suspend,
            reconcile=reconcile,
        )


__all__ = ["ExecutionContext", "NodePause", "NodeResult", "SavedExecution", "Worker"]
