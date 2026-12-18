"""Shared node-worker orchestration for agents with durable leases and checkpoints."""

# The orchestrator is storage-agnostic: concrete agents provide a task-store
# adapter, a lease queue and node handlers.  The runtime owns heartbeat,
# authorization re-checks, checkpoint-before-release and quarantine recovery.

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol, cast, runtime_checkable

from devpilot.agents.runtime import (
    ConflictError,
    ExecutionContext,
    NodePause,
    NodeResult,
    RuntimeProfile,
    SavedExecution,
)

LOG = logging.getLogger(__name__)


@runtime_checkable
class RuntimeTaskStore(Protocol):
    """Durable control-plane operations required by the shared node worker."""

    def task(self, company: str, task_id: str) -> dict[str, Any]: ...

    def task_status(self, company: str, task_id: str) -> str: ...

    def interrupt_running_attempts(
        self, company: str, task_id: str, reason: str, *, lease: Any = None
    ) -> int: ...

    def begin_attempt(
        self,
        company: str,
        task_id: str,
        *,
        node: str | None = None,
        trigger: str = "initial",
        auth_check: Callable[[str, str, str], bool] | None = None,
        code_sha: str | None = None,
        image_digest: str | None = None,
        executor_version: str | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> dict[str, Any]: ...

    def authorize_attempt(
        self,
        company: str,
        task_id: str,
        attempt_id: str,
        *,
        auth_check: Callable[[str, str, str], bool] | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> bool: ...

    def record_event(
        self,
        company: str,
        task_id: str,
        kind: str,
        payload: Any,
        *,
        node: str | None = None,
        attempt_id: str | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> int: ...

    def finish_attempt(
        self,
        company: str,
        task_id: str,
        attempt_id: str,
        *,
        status: str,
        error: str = "",
        result: Any = None,
        outcome: str | None = None,
        process_stopped: bool = False,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> dict[str, Any]: ...

    def request_human(
        self,
        company: str,
        task_id: str,
        *,
        kind: str,
        context: Any,
        return_node: str | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> dict[str, Any]: ...

    def pause_attempt(
        self,
        company: str,
        task_id: str,
        attempt_id: str,
        *,
        kind: str,
        context: Any,
        return_node: str | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> dict[str, Any]: ...


@runtime_checkable
class RuntimeLeaseQueue(Protocol):
    """Durable lease operations required by the shared node worker."""

    def claim_next(
        self,
        company: str,
        holder: str,
        *,
        lease_seconds: int | None = None,
        grace_seconds: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None: ...

    def quarantined(self, company: str) -> list[dict[str, Any]]: ...

    def reconcile(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        process_stopped: bool = False,
        workspace_reconciled: bool = False,
        stopped: bool | None = None,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def heartbeat(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        lease_seconds: int | None = None,
        grace_seconds: int | None = None,
        progress: bool = False,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def checkpoint(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def confirm_exit(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]: ...

    def release(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        checkpointed: bool = False,
        stopped: bool = False,
        checkpoint: bool | None = None,
        process_stopped: bool | None = None,
        now: float | None = None,
    ) -> dict[str, Any]: ...


class NodeWorker:
    """Drive resumable agent nodes in a process separate from the web application."""

    profile = RuntimeProfile.DURABLE_NODE_WORKFLOW

    def __init__(
        self,
        store: RuntimeTaskStore,
        queue: RuntimeLeaseQueue,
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
    ):
        if (
            not math.isfinite(heartbeat_seconds)
            or not math.isfinite(lease_seconds)
            or not 0 < heartbeat_seconds < lease_seconds
        ):
            raise ValueError("Worker 心跳间隔必须大于零且小于租约期限")
        self.store = store
        self.queue = queue
        self.company = company
        self.holder = holder
        self.lease_seconds = lease_seconds
        self.grace_seconds = grace_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.authorize = authorize
        self.handlers = handlers
        self.prepare = prepare
        self.suspend = suspend
        self.reconcile = reconcile

    def run(
        self,
        stop: threading.Event,
        *,
        idle_wait: float,
        maintenance: Callable[[], None] | None = None,
    ) -> None:
        if not math.isfinite(idle_wait) or idle_wait <= 0:
            raise ValueError("Worker 队列检查间隔必须大于零")
        while not stop.is_set():
            processed = self.run_once(stop)
            self.reconcile_quarantined()
            if maintenance is not None and not stop.is_set():
                maintenance()
            if not processed:
                stop.wait(idle_wait)

    def reconcile_quarantined(self) -> None:
        """Release quarantined leases the execution host confirms as fully stopped."""
        if self.reconcile is None:
            return
        try:
            pending = self.queue.quarantined(self.company)
        except Exception:
            LOG.warning("节点 Worker 查询隔离租约失败", exc_info=True)
            return
        for lease in pending:
            task_id = lease.get("task_id")
            try:
                if not self.reconcile(lease):
                    continue
                self.queue.reconcile(lease, process_stopped=True, workspace_reconciled=True)
                LOG.warning(
                    "隔离租约已自动重协调 task=%s token=%s", task_id, lease.get("fencing_token")
                )
            except (ConflictError, KeyError):
                LOG.info("租约状态已变化，等待下轮重协调，任务 %s", task_id)
            except Exception:
                LOG.warning("隔离租约重协调失败 task=%s", task_id, exc_info=True)

    def run_once(self, stop: threading.Event | None = None) -> str | None:
        lease = self.queue.claim_next(
            self.company,
            self.holder,
            lease_seconds=self.lease_seconds,
            grace_seconds=self.grace_seconds,
        )
        if lease is None:
            return None
        stop = stop or threading.Event()
        done, lost = threading.Event(), threading.Event()
        deadline = [None]
        heartbeat = threading.Thread(
            target=self._heartbeat, args=(lease, done, lost, deadline), daemon=True
        )
        heartbeat.start()
        task_id = cast(str, lease["task_id"])
        try:
            first = True
            while not stop.is_set() and not lost.is_set():
                task = self.store.task(self.company, task_id)["task"]
                if task["status"] not in {"queued", "running", "cancelling"}:
                    break
                outcome = self._run_node(task, lease, stop, lost, deadline, prepare=first)
                if outcome == "released" or outcome == "held":
                    return task_id
                if outcome == "stop":
                    break
                first = False
            if not lost.is_set():
                task = self.store.task(self.company, task_id)["task"]
                saved = self.suspend(task, lease)
                if saved.checkpointed and saved.stopped:
                    self._release(lease)
                else:
                    self.store.record_event(
                        self.company,
                        task_id,
                        "checkpoint_blocked",
                        {"message": "现场尚未可靠保存或退出未经确认，保留并发名额"},
                        lease=lease,
                    )
        except ConflictError as conflict:
            # A control-plane conflict (state machine rejection, stale revision,
            # lease race) is never a silent event: left unrecorded it surfaces
            # only as a lease-expiry cycle that hides the actual cause.
            LOG.warning("任务控制面冲突，任务 %s：%s", task_id, conflict, exc_info=True)
            self._interrupt_orphans(task_id, lease, f"控制面冲突：{conflict}")
        except Exception:
            # No user input or secret-bearing subprocess details in shared logs.
            LOG.error("节点 Worker 未能完成处理，等待租约恢复，任务 %s", task_id, exc_info=True)
            self._interrupt_orphans(task_id, lease, "节点 Worker 异常退出，尝试已中断")
        finally:
            done.set()
            heartbeat.join()
        return task_id

    def _interrupt_orphans(self, task_id: str, lease: Any, reason: str) -> None:
        """Best-effort closure of running attempts the worker is abandoning.

        The interrupt itself may fail when the conflict that brought us here
        already invalidated the lease; the post-expiry fencing path remains
        the backstop in that case.
        """
        try:
            interrupted = self.store.interrupt_running_attempts(
                self.company, task_id, reason, lease=lease
            )
            if interrupted:
                LOG.warning("已中断 %d 个被放弃的运行中尝试，任务 %s", interrupted, task_id)
        except Exception:
            LOG.warning("运行中尝试中断失败，等待租约过期围栏兜底，任务 %s", task_id, exc_info=True)

    def _heartbeat(self, lease, done, lost, deadline):
        while not done.wait(self.heartbeat_seconds):
            expires = deadline[0]
            if expires is not None and time.monotonic() >= expires:
                # A non-cooperative host cannot be declared stopped. Stop
                # renewing so the lease expires into quarantine, retaining capacity.
                return
            try:
                self.queue.heartbeat(
                    lease, lease_seconds=self.lease_seconds, grace_seconds=self.grace_seconds
                )
            except Exception as error:
                LOG.warning(
                    "节点租约心跳失败 task=%s error_type=%s",
                    lease.get("task_id"),
                    type(error).__name__,
                    exc_info=True,
                )
                lost.set()
                return

    def _release(self, lease):
        self.queue.checkpoint(lease)
        self.queue.confirm_exit(lease)
        self.queue.release(lease, checkpointed=True, stopped=True)

    def _complete_node(self, task, lease, attempt, result, expired, lost, infrastructure_failure):
        task_id = task["id"]
        if lost.is_set():
            return "held"
        if expired and result.status != "cancelled":
            result = NodeResult(status="failed", outcome="timeout", error="当前尝试无执行进展")
        if result.outcome == "timeout" or result.status == "cancelled" or infrastructure_failure:
            return self._finish_terminal(task, lease, attempt, result, infrastructure_failure)
        if result.pause_kind:
            return self._pause_node(task, lease, attempt, result)
        self.store.finish_attempt(
            self.company,
            task_id,
            attempt["id"],
            status=result.status,
            outcome=result.outcome,
            error=result.error,
            result=result.evidence,
            lease=lease,
        )
        return "continue"

    def _invoke_handler(self, handler, context, prepare, task, lease, authorize, cancelling, lost):
        infrastructure_failure = False
        try:
            authorize()
            if prepare:
                self.prepare(task, lease)
                authorize()
            result = handler(context)
        except PermissionError:
            result = NodeResult(
                pause_kind="authorization_revoked",
                evidence={"message": "执行中的授权发生变化，等待人工处理"},
            )
        except TimeoutError:
            result = NodeResult(status="failed", outcome="timeout", error="当前尝试执行超时")
        except ConflictError:
            if lost.is_set() or not cancelling():
                raise
            result = NodeResult(status="cancelled", error="用户请求取消")
        except NodePause as pause:
            result = NodeResult(pause_kind=pause.kind, evidence=pause.evidence)
        except Exception as error:
            infrastructure_failure = True
            LOG.warning(
                "节点执行异常 task=%s node=%s error_type=%s",
                task["id"],
                task["current_node"],
                type(error).__name__,
                exc_info=True,
            )
            result = NodeResult(
                status="failed",
                outcome="infrastructure_failure",
                error=f"节点执行异常（{type(error).__name__}），已保留现场",
            )
        return result, infrastructure_failure

    def _unavailable_node(self, task, lease, node):
        task_id = task["id"]
        if node == "cleanup":
            return "stop"
        saved = self.suspend(task, lease)
        if not saved.checkpointed or not saved.stopped:
            self.store.record_event(
                self.company,
                task_id,
                "checkpoint_blocked",
                {"message": "无法保存现场或确认退出，暂不释放执行名额"},
                lease=lease,
            )
            return "held"
        self.store.request_human(
            self.company,
            task_id,
            kind="execution_unavailable",
            context={"message": "当前环境未配置此节点的执行能力"},
            lease=lease,
        )
        self._release(lease)
        return "released"

    def _finish_terminal(self, task, lease, attempt, result, infrastructure_failure):
        task_id = task["id"]
        saved = self.suspend(task, lease)
        if not saved.checkpointed or not saved.stopped:
            self.store.record_event(
                self.company,
                task_id,
                "checkpoint_blocked",
                {"message": "无法保存现场或确认退出，暂不释放执行名额"},
                lease=lease,
            )
            return "held"
        self.store.finish_attempt(
            self.company,
            task_id,
            attempt["id"],
            status=result.status,
            outcome=result.outcome,
            error=result.error,
            process_stopped=True,
            lease=lease,
        )
        if result.status == "cancelled":
            return "continue"
        self._release(lease)
        return "released"

    def _pause_node(self, task, lease, attempt, result):
        task_id = task["id"]
        saved = self.suspend(task, lease)
        if not saved.checkpointed or not saved.stopped:
            self.store.record_event(
                self.company,
                task_id,
                "checkpoint_blocked",
                {"message": "无法保存现场或确认退出，暂不释放执行名额"},
                lease=lease,
            )
            return "held"
        self.store.pause_attempt(
            self.company,
            task_id,
            attempt["id"],
            lease=lease,
            kind=result.pause_kind,
            context=result.evidence,
        )
        self._release(lease)
        return "released"

    def _run_node(self, task, lease, stop, lost, deadline, *, prepare):
        task_id, node = task["id"], task["current_node"]
        handler = self.handlers.get(node)
        if handler is None:
            return self._unavailable_node(task, lease, node)
        try:
            attempt = self.store.begin_attempt(
                self.company, task_id, node=node, auth_check=self.authorize, lease=lease
            )
        except (ConflictError, PermissionError) as blocked:
            # A refused begin must be visible: the blocking state (orphaned
            # attempt, missing configuration, revoked authorization) otherwise
            # surfaces only as a lease-expiry cycle with no recorded cause.
            LOG.warning("节点尝试无法开始 task=%s node=%s：%s", task_id, node, blocked)
            try:
                self.store.record_event(
                    self.company,
                    task_id,
                    "attempt_begin_blocked",
                    {"message": str(blocked), "node": node},
                    node=node,
                    lease=lease,
                )
            except Exception:
                LOG.warning("节点尝试阻塞事件落库失败 task=%s", task_id, exc_info=True)
            return "stop"

        platform = attempt["config"].get("platform") or {}
        idle_seconds = platform.get("idle_timeout_seconds")
        deadline[0] = None if idle_seconds is None else time.monotonic() + idle_seconds

        def timed_out():
            expires = deadline[0]
            return expires is not None and time.monotonic() >= expires

        def cancelling():
            if node == "cleanup":
                return False
            return self.store.task_status(self.company, task_id) == "cancelling"

        def stop_requested():
            return stop.is_set() or lost.is_set() or timed_out() or cancelling()

        def authorize():
            if lost.is_set() or stop.is_set():
                raise ConflictError("Worker 已停止或租约失效")
            if timed_out():
                raise TimeoutError("当前尝试无执行进展")
            self.store.authorize_attempt(
                self.company, task_id, attempt["id"], lease=lease, auth_check=self.authorize
            )

        def progress(kind, payload):
            authorize()
            self.store.record_event(
                self.company,
                task_id,
                kind,
                payload,
                node=node,
                attempt_id=attempt["id"],
                lease=lease,
            )
            self.queue.heartbeat(
                lease,
                lease_seconds=self.lease_seconds,
                grace_seconds=self.grace_seconds,
                progress=True,
            )
            deadline[0] = None if idle_seconds is None else time.monotonic() + idle_seconds

        context = ExecutionContext(task, attempt, lease, progress, authorize, stop_requested)
        result, infrastructure_failure = self._invoke_handler(
            handler, context, prepare, task, lease, authorize, cancelling, lost
        )
        expired = timed_out()
        deadline[0] = None
        return self._complete_node(
            task, lease, attempt, result, expired, lost, infrastructure_failure
        )
