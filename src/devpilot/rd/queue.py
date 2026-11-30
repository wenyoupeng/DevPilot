"""阶段 C：研发任务的 SQLite 调度、租约和 fencing。

队列只负责持久化调度协议，不启动执行器、Docker、Git 或工作区进程。
所有 claim/recovery/heartbeat/release 操作都在 ``RdStore._tx`` 的
``BEGIN IMMEDIATE`` 中完成，因此全局和员工并发额度在同一事务内判断。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any, cast

from .storage import ConflictError, RdStore, _lease_token, _loads

HELD_LEASE_STATUSES = ("active", "cancelling", "quarantined")
LIVE_LEASE_STATUSES = ("active", "cancelling")


def _positive_seconds(value: Any, label: str, *, allow_zero: bool = False) -> int:
    if type(value) is not int or (value < 0 if allow_zero else value < 1):
        raise ValueError(f"{label}必须是明确的正整数")
    return value


def _handle_value(handle: Any, name: str, default: Any = None) -> Any:
    if isinstance(handle, dict):
        return handle.get(name, default)
    return getattr(handle, name, default)


class LeaseQueue:
    """Atomic task claimant and durable lease state machine.

    ``clock`` exists solely for deterministic local tests.  A real runner must
    configure lease durations in platform settings or pass explicit values;
    this class never supplies production timeout defaults.
    """

    def __init__(self, store: RdStore, *, clock: Callable[[], float] | None = None):
        self.store = store
        self.clock = clock or time.time
        # Keep direct store calls made by a worker on the same clock used by
        # queue recovery/heartbeats (especially useful for deterministic
        # protocol tests).
        self.store._lease_clock = self.clock

    def _settings(self, db: sqlite3.Connection, company: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
        ).fetchone()
        if row is None:
            raise ConflictError("平台配置不存在，不能领取真实执行任务")
        return cast(sqlite3.Row, row)

    def _timers(
        self,
        db: sqlite3.Connection,
        company: str,
        lease_seconds: int | None,
        grace_seconds: int | None,
    ) -> tuple[int, int]:
        settings = self._settings(db, company)
        duration = (
            lease_seconds if lease_seconds is not None else settings["lease_duration_seconds"]
        )
        grace = grace_seconds if grace_seconds is not None else settings["lease_grace_seconds"]
        if duration is None or grace is None:
            raise ConflictError("租约时长和隔离宽限期必须由配置或测试调用显式提供")
        return (
            _positive_seconds(duration, "lease_duration_seconds"),
            _positive_seconds(grace, "lease_grace_seconds", allow_zero=True),
        )

    @staticmethod
    def _lease_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return RdStore._lease_dict(row)

    @staticmethod
    def _lease_result(
        db: sqlite3.Connection, row: sqlite3.Row | None, company: str
    ) -> dict[str, Any]:
        result = RdStore._lease_dict(row) or {}
        if result:
            task = db.execute(
                "SELECT t.employee_id,t.current_node,e.project_id FROM rd_tasks t JOIN rd_employees e ON e.id=t.employee_id WHERE t.id=?",
                (result["task_id"],),
            ).fetchone()
            result.update(
                {
                    "company": company,
                    "holder": result["holder"],
                    "employee_id": task["employee_id"] if task else None,
                    "project_id": task["project_id"] if task else None,
                    "current_node": task["current_node"] if task else None,
                    "token": result["fencing_token"],
                    "lease_token": result["fencing_token"],
                }
            )
        return result

    @staticmethod
    def _record_history(
        db: sqlite3.Connection,
        task_id: str,
        holder: str,
        token: int,
        status: str,
        now: float,
        reason: str = "",
    ) -> None:
        db.execute(
            "INSERT INTO rd_lease_history(task_id,holder,fencing_token,status,reason,at) VALUES(?,?,?,?,?,?)",
            (task_id, holder, token, status, reason, now),
        )

    def _quarantine_expired_tx(
        self, db: sqlite3.Connection, *, company: str | None, now: float
    ) -> list[dict[str, Any]]:
        query = """
            SELECT l.*,t.company,t.status AS task_status,t.current_node
            FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id
            WHERE l.status IN ('active','cancelling')
              AND l.lease_until IS NOT NULL AND l.lease_until<=?
        """
        args: list[Any] = [now]
        if company is not None:
            query += " AND t.company=?"
            args.append(company)
        rows = db.execute(query, args).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            reason = "lease_expired"
            db.execute(
                "UPDATE rd_leases SET status='quarantined',quarantine_reason=? WHERE task_id=? AND fencing_token=? AND status IN ('active','cancelling')",
                (reason, row["task_id"], row["fencing_token"]),
            )
            self._record_history(
                db, row["task_id"], row["holder"], row["fencing_token"], "quarantined", now, reason
            )
            self.store._event(
                db,
                row["task_id"],
                "lease_quarantined",
                {"holder": row["holder"], "fencing_token": row["fencing_token"], "reason": reason},
                node=row["current_node"],
                lease_token=row["fencing_token"],
            )
            current = db.execute(
                "SELECT * FROM rd_leases WHERE task_id=?", (row["task_id"],)
            ).fetchone()
            result.append(self._lease_dict(current) or {})
        return result

    @staticmethod
    def _capacity(db: sqlite3.Connection, company: str, employee_id: str) -> tuple[int, int]:
        global_count = int(
            db.execute(
                "SELECT COUNT(*) FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id WHERE t.company=? AND l.status IN ('active','cancelling','quarantined')",
                (company,),
            ).fetchone()[0]
        )
        employee_count = int(
            db.execute(
                "SELECT COUNT(*) FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id WHERE t.company=? AND t.employee_id=? AND l.status IN ('active','cancelling','quarantined')",
                (company, employee_id),
            ).fetchone()[0]
        )
        return global_count, employee_count

    def claim_next(
        self,
        company: str,
        holder: str,
        *,
        lease_seconds: int | None = None,
        grace_seconds: int | None = None,
        now: float | None = None,
    ) -> dict[str, Any] | None:
        """Claim the oldest eligible queued task, atomically.

        Quarantined leases remain counted.  A caller must explicitly
        reconcile the old process/workspace before capacity is released.
        """
        if not isinstance(company, str) or not company.strip():
            raise ValueError("公司标识无效")
        if not isinstance(holder, str) or not holder.strip() or len(holder) > 128:
            raise ValueError("租约持有者无效")
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            settings = db.execute(
                "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
            ).fetchone()
            if settings is None or settings["global_concurrency"] is None:
                return None
            duration, grace = self._timers(db, company, lease_seconds, grace_seconds)
            self._quarantine_expired_tx(db, company=company, now=current)
            global_limit = settings["global_concurrency"]
            if global_limit is None or int(global_limit) < 1:
                raise ConflictError("global_concurrency未配置")
            candidates = db.execute(
                """
                SELECT t.*,e.concurrency_limit,e.project_id
                FROM rd_tasks t JOIN rd_employees e ON e.id=t.employee_id
                WHERE t.company=?
                  AND ((t.status='queued') OR (t.status='cancelling' AND t.current_node='cleanup'))
                  AND t.current_node!='human'
                  AND NOT EXISTS (SELECT 1 FROM rd_human_tasks h WHERE h.task_id=t.id AND h.status='open')
                ORDER BY t.created,t.id
                """,
                (company,),
            ).fetchall()
            selected = None
            for candidate in candidates:
                if (
                    candidate["concurrency_limit"] is None
                    or int(candidate["concurrency_limit"]) < 1
                ):
                    continue
                employee_row = self.store._employee_row(db, company, candidate["employee_id"])
                missing = (
                    []
                    if candidate["current_node"] == "cleanup"
                    else self.store._missing_configuration(
                        db,
                        company,
                        employee_row,
                        _loads(candidate["overrides_json"], {}),
                    )
                )
                if missing:
                    # A partial settings save can invalidate an already
                    # queued task.  Persist the same visible block used by
                    # Stage B instead of silently holding a lease forever.
                    reason = "缺少配置：" + ", ".join(missing)
                    db.execute(
                        "UPDATE rd_tasks SET status='waiting_info',blocked_reason=?,updated=? WHERE id=? AND status IN ('queued','cancelling')",
                        (reason, current, candidate["id"]),
                    )
                    db.execute(
                        "UPDATE rd_nodes SET status='waiting_info',updated=? WHERE task_id=? AND node=?",
                        (current, candidate["id"], candidate["current_node"]),
                    )
                    self.store._event(
                        db,
                        candidate["id"],
                        "dispatch_blocked_missing_config",
                        {"node": candidate["current_node"], "missing": missing},
                        node=candidate["current_node"],
                    )
                    continue
                # A released row is historical and does not hold capacity;
                # active/cancelling/quarantined rows are filtered explicitly.
                global_count, employee_count = self._capacity(db, company, candidate["employee_id"])
                if global_count >= int(global_limit) or employee_count >= int(
                    candidate["concurrency_limit"]
                ):
                    continue
                existing = db.execute(
                    "SELECT * FROM rd_leases WHERE task_id=?", (candidate["id"],)
                ).fetchone()
                if existing is not None and existing["status"] in HELD_LEASE_STATUSES:
                    continue
                selected = (candidate, existing)
                break
            if selected is None:
                return None
            task, existing = selected
            previous_token = int(
                db.execute(
                    "SELECT COALESCE(MAX(fencing_token),0) FROM rd_lease_history WHERE task_id=?",
                    (task["id"],),
                ).fetchone()[0]
            )
            if existing is not None:
                previous_token = max(previous_token, int(existing["fencing_token"]))
            token = previous_token + 1
            lease_until = current + duration
            grace_until = lease_until + grace
            if existing is None:
                db.execute(
                    "INSERT INTO rd_leases(task_id,holder,fencing_token,heartbeat_at,progress_at,status,lease_until,grace_until,quarantine_reason,checkpoint_confirmed,exit_confirmed,released_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        task["id"],
                        holder,
                        token,
                        current,
                        current,
                        "active",
                        lease_until,
                        grace_until,
                        None,
                        0,
                        0,
                        None,
                        current,
                    ),
                )
            else:
                db.execute(
                    """
                    UPDATE rd_leases
                    SET holder=?,fencing_token=?,heartbeat_at=?,progress_at=?,status='active',
                        lease_until=?,grace_until=?,quarantine_reason=NULL,
                        checkpoint_confirmed=0,exit_confirmed=0,released_at=NULL
                    WHERE task_id=? AND status='released'
                    """,
                    (holder, token, current, current, lease_until, grace_until, task["id"]),
                )
                if db.execute("SELECT changes()").fetchone()[0] != 1:
                    raise ConflictError("任务租约状态已变化，请重试")
            self._record_history(db, task["id"], holder, token, "claimed", current)
            claim_status = (
                "cancelling"
                if task["status"] == "cancelling" and task["current_node"] == "cleanup"
                else "running"
            )
            db.execute(
                "UPDATE rd_tasks SET status=?,updated=? WHERE id=? AND status IN ('queued','cancelling')",
                (claim_status, current, task["id"]),
            )
            self.store._event(
                db,
                task["id"],
                "lease_claimed",
                {
                    "holder": holder,
                    "fencing_token": token,
                    "lease_until": lease_until,
                    "grace_until": grace_until,
                },
                node=task["current_node"],
                lease_token=token,
            )
            row = db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task["id"],)).fetchone()
            result = self._lease_result(db, row, company)
            result["project_id"] = task["project_id"]
            return result

    claim = claim_next

    def recover_expired(
        self, company: str | None = None, *, now: float | None = None
    ) -> list[dict[str, Any]]:
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            return self._quarantine_expired_tx(db, company=company, now=current)

    recover = recover_expired

    def quarantined(self, company: str) -> list[dict[str, Any]]:
        """List leases still holding capacity while awaiting reconciliation."""
        with self.store._db() as db:
            rows = db.execute(
                "SELECT l.* FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id WHERE t.company=? AND l.status='quarantined' ORDER BY l.created_at",
                (company,),
            ).fetchall()
            return [self._lease_result(db, row, company) for row in rows]

    def _resolve_handle(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
    ) -> tuple[str, str, str, int]:
        if isinstance(lease_or_company, str):
            company = lease_or_company
            if task_id is None or holder is None:
                raise ValueError("租约任务、持有者和令牌不能为空")
            token = _lease_token(fencing_token)
        else:
            company = _handle_value(lease_or_company, "company")
            task_id = task_id or _handle_value(lease_or_company, "task_id")
            holder = holder or _handle_value(lease_or_company, "holder")
            token = _lease_token(fencing_token if fencing_token is not None else lease_or_company)
        if not isinstance(company, str) or not company:
            raise ValueError("租约公司不能为空")
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("租约任务不能为空")
        if not isinstance(holder, str) or not holder:
            raise ValueError("租约持有者不能为空")
        if token is None:
            raise ValueError("租约围栏令牌不能为空")
        return company, task_id, holder, token

    def _live_lease_tx(
        self,
        db: sqlite3.Connection,
        company: str,
        task_id: str,
        holder: str,
        token: int,
        now: float,
    ) -> sqlite3.Row:
        row = db.execute(
            "SELECT l.*,t.company FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id WHERE l.task_id=? AND t.company=?",
            (task_id, company),
        ).fetchone()
        if row is None:
            raise KeyError("租约不存在")
        if row["holder"] != holder or int(row["fencing_token"]) != token:
            raise ConflictError("租约围栏令牌或持有者已失效")
        if row["status"] not in LIVE_LEASE_STATUSES:
            raise ConflictError("租约已隔离或释放")
        if row["lease_until"] is not None and float(row["lease_until"]) <= now:
            raise ConflictError("租约已过期，需先隔离并重协调")
        return cast(sqlite3.Row, row)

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
    ) -> dict[str, Any]:
        company, task_id, holder, token = self._resolve_handle(
            lease_or_company, task_id, holder, fencing_token
        )
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            self._live_lease_tx(db, company, task_id, holder, token, current)
            duration, grace = self._timers(db, company, lease_seconds, grace_seconds)
            lease_until = current + duration
            grace_until = lease_until + grace
            if progress:
                db.execute(
                    "UPDATE rd_leases SET heartbeat_at=?,progress_at=?,lease_until=?,grace_until=? WHERE task_id=? AND fencing_token=?",
                    (current, current, lease_until, grace_until, task_id, token),
                )
            else:
                db.execute(
                    "UPDATE rd_leases SET heartbeat_at=?,lease_until=?,grace_until=? WHERE task_id=? AND fencing_token=?",
                    (current, lease_until, grace_until, task_id, token),
                )
            # Heartbeats are liveness writes, not user-visible progress
            # events.  Progress has its own timestamp and is only changed
            # when the runner explicitly reports progress.
            updated = db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone()
            return self._lease_result(db, updated, company)

    def checkpoint(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        company, task_id, holder, token = self._resolve_handle(
            lease_or_company, task_id, holder, fencing_token
        )
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            self._live_lease_tx(db, company, task_id, holder, token, current)
            db.execute(
                "UPDATE rd_leases SET checkpoint_confirmed=1 WHERE task_id=? AND fencing_token=?",
                (task_id, token),
            )
            self.store._event(
                db,
                task_id,
                "lease_checkpoint_confirmed",
                {"holder": holder, "fencing_token": token},
                lease_token=token,
            )
            return self._lease_result(
                db,
                db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone(),
                company,
            )

    mark_checkpoint = checkpoint
    checkpoint_durable = checkpoint

    def confirm_exit(
        self,
        lease_or_company: Any,
        task_id: str | None = None,
        holder: str | None = None,
        fencing_token: int | None = None,
        *,
        now: float | None = None,
    ) -> dict[str, Any]:
        company, task_id, holder, token = self._resolve_handle(
            lease_or_company, task_id, holder, fencing_token
        )
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            self._live_lease_tx(db, company, task_id, holder, token, current)
            db.execute(
                "UPDATE rd_leases SET exit_confirmed=1 WHERE task_id=? AND fencing_token=?",
                (task_id, token),
            )
            self.store._event(
                db,
                task_id,
                "lease_exit_confirmed",
                {"holder": holder, "fencing_token": token},
                lease_token=token,
            )
            return self._lease_result(
                db,
                db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone(),
                company,
            )

    mark_exit = confirm_exit
    process_exit = confirm_exit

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
    ) -> dict[str, Any]:
        if checkpoint is not None:
            checkpointed = checkpoint
        if process_stopped is not None:
            stopped = process_stopped
        if checkpointed is not True or stopped is not True:
            raise ConflictError("释放租约前必须显式确认检查点持久化和进程退出")
        company, task_id, holder, token = self._resolve_handle(
            lease_or_company, task_id, holder, fencing_token
        )
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            row = self._live_lease_tx(db, company, task_id, holder, token, current)
            if not bool(row["checkpoint_confirmed"]) or not bool(row["exit_confirmed"]):
                raise ConflictError("释放租约前必须完成checkpoint和进程退出确认")
            if db.execute(
                "SELECT 1 FROM rd_attempts WHERE task_id=? AND status='running'", (task_id,)
            ).fetchone():
                raise ConflictError("仍有运行中的尝试，不能释放租约")
            db.execute(
                "UPDATE rd_leases SET status='released',released_at=? WHERE task_id=? AND fencing_token=?",
                (current, task_id, token),
            )
            self._record_history(db, task_id, holder, token, "released", current)
            self.store._event(
                db,
                task_id,
                "lease_released",
                {"holder": holder, "fencing_token": token},
                node=None,
                lease_token=token,
            )
            return self._lease_result(
                db,
                db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone(),
                company,
            )

    release_lease = release
    finish = release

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
    ) -> dict[str, Any]:
        if stopped is not None:
            process_stopped = stopped
        if process_stopped is not True or workspace_reconciled is not True:
            raise ConflictError("隔离租约必须确认旧进程已停止且工作区已重协调")
        company, task_id, holder, token = self._resolve_handle(
            lease_or_company, task_id, holder, fencing_token
        )
        current = self.clock() if now is None else now
        with self.store._tx() as db:
            row = db.execute(
                """
                SELECT l.task_id AS lease_task_id,l.holder AS lease_holder,
                       l.fencing_token AS lease_fencing_token,l.status AS lease_status,
                       l.quarantine_reason,l.checkpoint_confirmed,l.exit_confirmed,
                       t.*
                FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id
                WHERE l.task_id=? AND t.company=?
                """,
                (task_id, company),
            ).fetchone()
            if row is None:
                raise KeyError("租约不存在")
            if row["lease_holder"] != holder or int(row["lease_fencing_token"]) != token:
                raise ConflictError("租约围栏令牌或持有者已失效")
            if row["lease_status"] != "quarantined":
                raise ConflictError("只有隔离租约才能重协调")
            running = db.execute(
                "SELECT * FROM rd_attempts WHERE task_id=? AND status='running'", (task_id,)
            ).fetchall()
            for attempt in running:
                db.execute(
                    "UPDATE rd_attempts SET status='failed',finished=?,error=? WHERE id=? AND status='running'",
                    (current, "租约过期后经确认已停止", attempt["id"]),
                )
                self.store._event(
                    db,
                    task_id,
                    "attempt_fenced",
                    {"attempt_id": attempt["id"], "reason": "lease_expired_reconciled"},
                    node=attempt["node"],
                    attempt_id=attempt["id"],
                    lease_token=token,
                )
                db.execute(
                    "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node=?",
                    (current, task_id, attempt["node"]),
                )
            terminal = row["terminal_status"]
            open_human = db.execute(
                "SELECT * FROM rd_human_tasks WHERE task_id=? AND status='open' ORDER BY created DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            next_node = row["current_node"]
            next_status = "queued"
            reason = "租约已重协调，等待重新领取"
            if open_human is not None:
                # A pre-existing manual pause is never silently resumed by a
                # lease recovery.  Keep its waiting status and human cursor,
                # even when a terminal cleanup intent is already recorded.
                next_node = "human"
                next_status = (
                    row["status"]
                    if row["status"] in {"waiting_approval", "waiting_user", "waiting_info"}
                    else "waiting_approval"
                )
                reason = "租约已重协调，保留待处理人工单"
            elif row["status"] in {"succeeded", "failed", "cancelled"}:
                next_status = row["status"]
                reason = row["blocked_reason"]
            elif terminal:
                # Cancellation/rejection intent is durable and wins over any
                # late worker result; only cleanup may be reclaimed.
                next_node = "cleanup"
                next_status = "cancelling"
                reason = "租约已重协调，等待清理"
                db.execute(
                    "UPDATE rd_nodes SET status='queued',updated=? WHERE task_id=? AND node='cleanup'",
                    (current, task_id),
                )
            elif any(attempt["node"] in {"delivery", "knowledge"} for attempt in running):
                # These nodes may have external side effects.  A blind retry
                # could duplicate delivery/knowledge writes, so require an
                # explicit human reconciliation decision.
                side_effect_attempt = next(
                    attempt for attempt in running if attempt["node"] in {"delivery", "knowledge"}
                )
                next_node = "human"
                next_status = "waiting_approval"
                reason = "租约恢复涉及外部副作用，等待人工核对"
                self.store._open_human(
                    db,
                    task_id,
                    side_effect_attempt["node"],
                    "reconcile_required",
                    side_effect_attempt["node"],
                    current,
                    {"reason": reason, "attempt_id": side_effect_attempt["id"]},
                    lease_token=token,
                )
            elif next_node == "human":
                next_status = "waiting_approval"
                reason = "人工处理游标缺少待办，需人工核对"
            else:
                managed_retry = None
                if (
                    running
                    and row["source"] == "requirement"
                    and next_node in {"validate", "repository", "environment", "execute", "checks"}
                ):
                    from .requirements import consume_infra_retry

                    managed_retry = consume_infra_retry(db, task_id, current)
                if managed_retry is False:
                    reason = "基础设施重试次数已用尽"
                    self.store._open_human(
                        db,
                        task_id,
                        next_node,
                        "retry_exhausted",
                        next_node,
                        current,
                        {"message": reason},
                        lease_token=token,
                    )
                    next_node, next_status = "human", "waiting_approval"
                else:
                    db.execute(
                        "UPDATE rd_nodes SET status='queued',updated=? WHERE task_id=? AND node=?",
                        (current, task_id, next_node),
                    )
            db.execute(
                "UPDATE rd_tasks SET status=?,current_node=?,blocked_reason=?,updated=? WHERE id=?",
                (next_status, next_node, reason, current, task_id),
            )
            db.execute(
                "UPDATE rd_leases SET status='released',released_at=?,quarantine_reason='reconciled' WHERE task_id=? AND fencing_token=?",
                (current, task_id, token),
            )
            self._record_history(
                db,
                task_id,
                holder,
                token,
                "reconciled",
                current,
                "process_stopped_and_workspace_reconciled",
            )
            self.store._event(
                db,
                task_id,
                "lease_reconciled",
                {"holder": holder, "fencing_token": token, "node": next_node},
                node=next_node,
                lease_token=token,
            )
            return self._lease_result(
                db,
                db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone(),
                company,
            )

    reconcile_expired = reconcile
    recover_quarantine = reconcile

    def _store_args(self, lease: Any) -> tuple[str, str, int]:
        company = _handle_value(lease, "company")
        task_id = _handle_value(lease, "task_id")
        token = _lease_token(lease)
        if not company or not task_id or token is None:
            raise ValueError("租约句柄不完整")
        return company, task_id, token

    def begin_attempt(self, lease: Any, **kwargs: Any) -> dict[str, Any]:
        company, task_id, token = self._store_args(lease)
        kwargs.setdefault("lease_token", token)
        return self.store.begin_attempt(company, task_id, **kwargs)

    def finish_attempt(self, lease: Any, attempt_id: str, **kwargs: Any) -> dict[str, Any]:
        company, task_id, token = self._store_args(lease)
        kwargs.setdefault("lease_token", token)
        return self.store.finish_attempt(company, task_id, attempt_id, **kwargs)

    finish_attempt_for_lease = finish_attempt

    def record_event(self, lease: Any, kind: str, payload: Any, **kwargs: Any) -> int:
        company, task_id, token = self._store_args(lease)
        kwargs.setdefault("lease_token", token)
        return self.store.record_event(company, task_id, kind, payload, **kwargs)

    def request_human(self, lease: Any, **kwargs: Any) -> dict[str, Any]:
        company, task_id, token = self._store_args(lease)
        kwargs.setdefault("lease_token", token)
        return self.store.request_human(company, task_id, **kwargs)

    def pause_attempt(self, lease: Any, attempt_id: str, **kwargs: Any) -> dict[str, Any]:
        company, task_id, token = self._store_args(lease)
        kwargs.setdefault("lease_token", token)
        return self.store.pause_attempt(company, task_id, attempt_id, **kwargs)

    def lease(self, company: str, task_id: str) -> dict[str, Any]:
        with self.store._db() as db:
            row = db.execute(
                "SELECT l.* FROM rd_leases l JOIN rd_tasks t ON t.id=l.task_id WHERE l.task_id=? AND t.company=?",
                (task_id, company),
            ).fetchone()
            if row is None:
                raise KeyError("租约不存在")
            return self._lease_result(db, row, company)

    def authorize_attempt(
        self, lease_or_company: Any, attempt_id: str, *, auth_check: Any = None
    ) -> bool:
        """Worker-facing live authorization wrapper."""
        company = _handle_value(lease_or_company, "company")
        task_id = _handle_value(lease_or_company, "task_id")
        token = _lease_token(lease_or_company)
        if not company or not task_id or token is None:
            raise ValueError("租约句柄不完整")
        return self.store.authorize_attempt(
            company, task_id, attempt_id, auth_check=auth_check, lease_token=token
        )


RdQueue = LeaseQueue
Queue = LeaseQueue


__all__ = ["LeaseQueue", "Queue", "RdQueue"]
