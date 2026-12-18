"""研发组阶段 B 的 SQLite 存储与协议状态机。

这里的状态迁移只记录和校验协议，不启动进程、访问 Docker、调用 Git 或写入目标业务库。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

from devpilot.agents.runtime import ConflictError

from .tool_gateway import CANONICAL_TOOLS

NODE_NAMES = (
    "validate",
    "repository",
    "environment",
    "execute",
    "checks",
    "human",
    "delivery",
    "knowledge",
    "cleanup",
)

NODE_STATUSES = {
    "not_started",
    "queued",
    "running",
    "waiting_approval",
    "waiting_user",
    "waiting_info",
    "succeeded",
    "failed",
    "cancelling",
    "cancelled",
    "skipped",
}

TASK_STATUSES = NODE_STATUSES
SCHEMA_VERSION = 14

EMPLOYEE_FIELDS = (
    "project_id",
    "memory",
    "prompt",
    "baseline_branch",
    "executor",
    "model",
    "tools",
    "skills",
    "check_commands",
    "rework_limit",
    "concurrency_limit",
)
PLATFORM_FIELDS = (
    "global_concurrency",
    "idle_timeout_seconds",
    "retry_limit",
    "retention_days",
    "allowed_executors",
    "allowed_models",
    "allowed_tools",
    "allowed_skills",
    "node_retry_limits",
    # Stage C runner leases are opt-in.  They intentionally have no default
    # so that an operator cannot accidentally enable a real runner with an
    # implicit timeout policy.
    "lease_duration_seconds",
    "lease_grace_seconds",
)
LIST_FIELDS = {
    "tools",
    "skills",
    "check_commands",
    "allowed_executors",
    "allowed_models",
    "allowed_tools",
    "allowed_skills",
}
INT_FIELDS = {
    "rework_limit",
    "concurrency_limit",
    "global_concurrency",
    "idle_timeout_seconds",
    "retry_limit",
    "retention_days",
    "lease_duration_seconds",
    "lease_grace_seconds",
}
OVERRIDE_FIELDS = {"executor", "model", "tools", "skills", "rework_limit"}


def _now() -> float:
    return time.time()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _maybe_json(value: Any) -> str | None:
    return None if value is None else _json(value)


def _loads(value: str | None, fallback: Any = None) -> Any:
    if value is None:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("数据库中的 JSON 配置无效") from exc


def memory_content_hash(text: str) -> str:
    normalized = "\n".join(line.strip() for line in str(text).strip().splitlines() if line.strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _identifier(value: Any, label: str = "标识") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", value):
        raise ValueError(f"{label}格式无效")
    return value


def _text(value: Any, label: str, *, required: bool = True, limit: int = 200_000) -> str:
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > limit:
        raise ValueError(f"{label}格式无效")
    if any(ord(char) < 32 and char not in "\n\r\t" for char in value):
        raise ValueError(f"{label}包含控制字符")
    return value


def _nonnegative_int(value: Any, label: str) -> int:
    if type(value) is not int or not 0 <= value <= 2**63 - 1:
        raise ValueError(f"{label}须为 SQLite 整数范围内的非负数")
    return value


def _executor(value: Any) -> str:
    name = _text(value, "执行器").strip().lower()
    if name not in {"codex", "devin"}:
        raise ValueError("执行器须为 Codex 或 Devin")
    return name


def _list(value: Any, label: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{label}必须是字符串数组")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 512:
            raise ValueError(f"{label}包含无效项")
        if any(ord(char) < 32 for char in item):
            raise ValueError(f"{label}包含控制字符")
        if item not in result:
            result.append(item)
    return result


def _node_limits(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        raise ValueError("node_retry_limits必须是对象")
    result: dict[str, int] = {}
    for node, limit in value.items():
        if node not in NODE_NAMES:
            raise ValueError("node_retry_limits包含未知节点")
        result[node] = _nonnegative_int(limit, f"{node}重试次数")
    return result


def _safe_actor(actor: Any) -> str:
    if not isinstance(actor, str) or not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}", actor):
        raise ValueError("操作人标识无效")
    return actor


def _lease_token(value: Any) -> int | None:
    """Extract a fencing token from the queue's dict/object handle."""
    if value is None:
        return None
    if type(value) is int:
        return value
    if isinstance(value, dict):
        value = value.get("fencing_token", value.get("lease_token"))
    else:
        value = getattr(value, "fencing_token", getattr(value, "lease_token", None))
    if type(value) is not int or value < 1:
        raise ValueError("租约围栏令牌无效")
    return value


class RdStore:
    """研发组业务 SQLite。

    `root` 只决定研发组自己的数据库目录。默认值来自 `KB_RD_ROOT`，不使用任何生产路径。
    """

    def __init__(self, root: str | os.PathLike[str] | None = None):
        self.root = Path(root or os.environ.get("KB_RD_ROOT", "rd-state"))
        if self.root.is_symlink():
            raise ValueError("研发组数据库目录不能是符号链接")
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "rd.sqlite3"
        if self.path.is_symlink():
            raise ValueError("研发组数据库不能是符号链接")
        # LeaseQueue may replace this with a deterministic test clock.  The
        # default remains wall-clock time for real workers.
        self._lease_clock: Callable[[], float] = _now
        self._migrate()

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _migrate(self) -> None:
        with self._db() as db:
            version = int(db.execute("PRAGMA user_version").fetchone()[0])
            if version > SCHEMA_VERSION:
                raise ValueError("研发组数据库版本高于当前程序")
            steps = (
                self._migrate_v1,
                self._migrate_v2,
                self._migrate_v3,
                self._migrate_v4,
                self._migrate_v5,
                self._migrate_v6,
                self._migrate_v7,
                self._migrate_v8,
                self._migrate_v9,
                self._migrate_v10,
                self._migrate_v11,
                self._migrate_v12,
                self._migrate_v13,
                self._migrate_v14,
            )
            for step, migration in enumerate(steps, start=1):
                if version < step:
                    migration(db)

    def _migrate_v1(self, db) -> None:
        db.execute("BEGIN IMMEDIATE")
        schema = """
            CREATE TABLE IF NOT EXISTS rd_employees (
                id TEXT PRIMARY KEY,
                company TEXT NOT NULL,
                project_id TEXT NOT NULL,
                memory TEXT,
                prompt TEXT,
                baseline_branch TEXT,
                executor TEXT,
                model TEXT,
                tools_json TEXT,
                skills_json TEXT,
                check_commands_json TEXT,
                rework_limit INTEGER,
                concurrency_limit INTEGER,
                config_version INTEGER NOT NULL,
                created REAL NOT NULL,
                updated REAL NOT NULL,
                UNIQUE(company, project_id)
            );
            CREATE TABLE IF NOT EXISTS rd_platform_settings (
                company TEXT PRIMARY KEY,
                global_concurrency INTEGER,
                idle_timeout_seconds INTEGER,
                retry_limit INTEGER,
                retention_days INTEGER,
                allowed_executors_json TEXT,
                allowed_models_json TEXT,
                allowed_tools_json TEXT,
                allowed_skills_json TEXT,
                node_retry_limits_json TEXT,
                lease_duration_seconds INTEGER,
                lease_grace_seconds INTEGER,
                config_version INTEGER NOT NULL,
                updated REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rd_config_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                scope TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                config_json TEXT NOT NULL,
                created REAL NOT NULL,
                UNIQUE(company, scope, scope_id, version)
            );
            CREATE TABLE IF NOT EXISTS rd_tasks (
                id TEXT PRIMARY KEY,
                company TEXT NOT NULL,
                employee_id TEXT NOT NULL REFERENCES rd_employees(id),
                actor TEXT NOT NULL,
                requirements TEXT NOT NULL,
                acceptance TEXT NOT NULL,
                overrides_json TEXT NOT NULL,
                request_id TEXT,
                source TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL,
                current_node TEXT NOT NULL,
                rework_used INTEGER NOT NULL DEFAULT 0,
                retry_used INTEGER NOT NULL DEFAULT 0,
                blocked_reason TEXT NOT NULL DEFAULT '',
                delivery_status TEXT NOT NULL DEFAULT 'pending',
                knowledge_status TEXT NOT NULL DEFAULT 'pending',
                terminal_status TEXT,
                created REAL NOT NULL,
                updated REAL NOT NULL,
                UNIQUE(company, request_id)
            );
            CREATE INDEX IF NOT EXISTS rd_tasks_company_status ON rd_tasks(company, status, updated);
            CREATE TABLE IF NOT EXISTS rd_nodes (
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                node TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                status TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                rework_count INTEGER NOT NULL DEFAULT 0,
                latest_config_version INTEGER,
                latest_attempt_id TEXT,
                entered REAL,
                updated REAL NOT NULL,
                PRIMARY KEY(task_id, node)
            );
            CREATE TABLE IF NOT EXISTS rd_attempts (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                node TEXT NOT NULL,
                attempt_no INTEGER NOT NULL,
                trigger TEXT NOT NULL,
                status TEXT NOT NULL,
                config_version_id INTEGER,
                config_json TEXT NOT NULL,
                code_sha TEXT,
                image_digest TEXT,
                executor_version TEXT,
                lease_token INTEGER,
                started REAL NOT NULL,
                finished REAL,
                error TEXT NOT NULL DEFAULT '',
                UNIQUE(task_id, node, attempt_no)
            );
            CREATE INDEX IF NOT EXISTS rd_attempts_task ON rd_attempts(task_id, started);
            CREATE TABLE IF NOT EXISTS rd_events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                node TEXT,
                attempt_id TEXT,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                lease_token INTEGER,
                at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS rd_events_task_seq ON rd_events(task_id, seq);
            CREATE TABLE IF NOT EXISTS rd_human_tasks (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                node TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                context_json TEXT NOT NULL,
                feedback TEXT NOT NULL DEFAULT '',
                feedback_source TEXT NOT NULL DEFAULT '',
                return_node TEXT NOT NULL,
                created REAL NOT NULL,
                updated REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS rd_human_task_open ON rd_human_tasks(task_id, status);
            CREATE TABLE IF NOT EXISTS rd_leases (
                task_id TEXT PRIMARY KEY REFERENCES rd_tasks(id) ON DELETE CASCADE,
                holder TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                heartbeat_at REAL NOT NULL,
                progress_at REAL NOT NULL,
                status TEXT NOT NULL,
                lease_until REAL,
                grace_until REAL,
                quarantine_reason TEXT,
                checkpoint_confirmed INTEGER NOT NULL DEFAULT 0,
                exit_confirmed INTEGER NOT NULL DEFAULT 0,
                released_at REAL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rd_lease_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                holder TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS rd_lease_history_task ON rd_lease_history(task_id, fencing_token, at);
            CREATE TABLE IF NOT EXISTS rd_artifacts (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size INTEGER NOT NULL,
                status TEXT NOT NULL,
                ref_count INTEGER NOT NULL DEFAULT 0,
                expires_at REAL,
                created REAL NOT NULL,
                updated REAL NOT NULL
            );
            PRAGMA user_version=1;
            """
        # sqlite3.executescript() implicitly commits before running its
        # script. Execute each DDL statement separately so the additive
        # migration remains one transaction and can be rolled back.
        for statement in schema.split(";"):
            statement = statement.strip()
            if statement:
                db.execute(statement)

    def _migrate_v2(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(rd_tasks)")}
        if "terminal_status" not in columns:
            db.execute("ALTER TABLE rd_tasks ADD COLUMN terminal_status TEXT")
        db.execute("PRAGMA user_version=2")

    def _migrate_v3(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(rd_tasks)")}
        if "source" not in columns:
            db.execute("ALTER TABLE rd_tasks ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
        db.execute("PRAGMA user_version=3")

    def _migrate_v4(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        settings_columns = {row[1] for row in db.execute("PRAGMA table_info(rd_platform_settings)")}
        if "lease_duration_seconds" not in settings_columns:
            db.execute("ALTER TABLE rd_platform_settings ADD COLUMN lease_duration_seconds INTEGER")
        if "lease_grace_seconds" not in settings_columns:
            db.execute("ALTER TABLE rd_platform_settings ADD COLUMN lease_grace_seconds INTEGER")
        attempt_columns = {row[1] for row in db.execute("PRAGMA table_info(rd_attempts)")}
        if "lease_token" not in attempt_columns:
            db.execute("ALTER TABLE rd_attempts ADD COLUMN lease_token INTEGER")
        event_columns = {row[1] for row in db.execute("PRAGMA table_info(rd_events)")}
        if "lease_token" not in event_columns:
            db.execute("ALTER TABLE rd_events ADD COLUMN lease_token INTEGER")
        lease_columns = {row[1] for row in db.execute("PRAGMA table_info(rd_leases)")}
        for name, definition in (
            ("lease_until", "REAL"),
            ("grace_until", "REAL"),
            ("quarantine_reason", "TEXT"),
            ("checkpoint_confirmed", "INTEGER NOT NULL DEFAULT 0"),
            ("exit_confirmed", "INTEGER NOT NULL DEFAULT 0"),
            ("released_at", "REAL"),
            ("created_at", "REAL"),
        ):
            if name not in lease_columns:
                db.execute(f"ALTER TABLE rd_leases ADD COLUMN {name} {definition}")
        # Existing Stage B databases have no runner leases.  A null
        # creation timestamp is only a historical marker; new leases
        # always receive it in the same transaction as their claim.
        db.execute("UPDATE rd_leases SET created_at=COALESCE(created_at,heartbeat_at)")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS rd_lease_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES rd_tasks(id) ON DELETE CASCADE,
                holder TEXT NOT NULL,
                fencing_token INTEGER NOT NULL,
                status TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                at REAL NOT NULL
            )
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS rd_lease_history_task ON rd_lease_history(task_id, fencing_token, at)"
        )
        db.execute("PRAGMA user_version=4")

    def _migrate_v5(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS rd_image_builds (
            company TEXT NOT NULL,
            project_id TEXT NOT NULL,
            input_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            digest TEXT,
            error TEXT,
            updated REAL NOT NULL,
            PRIMARY KEY (company, project_id, input_hash)
        )""")
        db.execute("PRAGMA user_version=5")

    def _migrate_v6(self, db) -> None:
        from .requirements import migrate_requirements

        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        migrate_requirements(db)
        db.execute("PRAGMA user_version=6")

    def _migrate_v7(self, db) -> None:
        from .profiles import migrate_profiles

        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        migrate_profiles(db)
        db.execute("PRAGMA user_version=7")

    def _migrate_v8(self, db) -> None:
        from .profiles import migrate_profiles

        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        migrate_profiles(db)
        db.execute("PRAGMA user_version=8")

    def _migrate_v9(self, db) -> None:
        from .pull_requests import migrate_pull_requests

        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        migrate_pull_requests(db)
        db.execute("PRAGMA user_version=9")

    def _migrate_v10(self, db) -> None:
        from .pull_requests import migrate_pull_request_events

        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        migrate_pull_request_events(db)
        db.execute("PRAGMA user_version=10")

    def _migrate_v11(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS rd_memory_items (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            employee_id TEXT NOT NULL REFERENCES rd_employees(id),
            task_id TEXT REFERENCES rd_tasks(id) ON DELETE CASCADE,
            layer TEXT NOT NULL,
            text TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            status TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT '',
            decision_actor TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL,
            updated REAL NOT NULL,
            UNIQUE(company, employee_id, layer, content_hash)
        )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS rd_memory_items_employee ON rd_memory_items(company, employee_id, status, updated)"
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS rd_memory_extractions (
            task_id TEXT PRIMARY KEY REFERENCES rd_tasks(id) ON DELETE CASCADE,
            company TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL,
            updated REAL NOT NULL
        )"""
        )
        db.execute("PRAGMA user_version=11")

    def _migrate_v12(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS rd_execution_plans (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            req_id TEXT NOT NULL REFERENCES rd_requirements(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            status TEXT NOT NULL,
            planner TEXT NOT NULL,
            plan_json TEXT NOT NULL,
            plan_hash TEXT NOT NULL,
            error TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL,
            updated REAL NOT NULL,
            UNIQUE(req_id, revision)
        )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS rd_execution_plan_items (
            id TEXT PRIMARY KEY,
            plan_id TEXT NOT NULL REFERENCES rd_execution_plans(id) ON DELETE CASCADE,
            item_key TEXT NOT NULL,
            title TEXT NOT NULL,
            objective TEXT NOT NULL,
            executor TEXT NOT NULL,
            depends_json TEXT NOT NULL,
            write_scope_json TEXT NOT NULL,
            acceptance_json TEXT NOT NULL,
            ordinal INTEGER NOT NULL,
            UNIQUE(plan_id, item_key)
        )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS rd_execution_plans_req ON rd_execution_plans(company, req_id, revision)"
        )
        db.execute("PRAGMA user_version=12")

    def _migrate_v13(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rd_work_orders'"
        ).fetchone()
        columns = (
            {row[1] for row in db.execute("PRAGMA table_info(rd_work_orders)")} if exists else set()
        )
        if exists and "plan_item_key" not in columns:
            db.execute(
                "ALTER TABLE rd_work_orders ADD COLUMN plan_item_key TEXT NOT NULL DEFAULT ''"
            )
        if exists and "executor" not in columns:
            db.execute("ALTER TABLE rd_work_orders ADD COLUMN executor TEXT NOT NULL DEFAULT ''")
        if exists:
            db.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS rd_work_order_plan_item
                ON rd_work_orders(req_id, revision, plan_item_key)
                WHERE plan_item_key<>''"""
            )
        db.execute("PRAGMA user_version=13")

    def _migrate_v14(self, db) -> None:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        db.execute(
            """CREATE TABLE IF NOT EXISTS rd_merge_arbitrations (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            req_id TEXT NOT NULL REFERENCES rd_requirements(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            inputs_json TEXT NOT NULL,
            status TEXT NOT NULL,
            merge_sha TEXT NOT NULL DEFAULT '',
            outcome_json TEXT NOT NULL,
            created REAL NOT NULL,
            updated REAL NOT NULL,
            UNIQUE(req_id, revision, fingerprint)
        )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS rd_merge_arbitrations_req ON rd_merge_arbitrations(company, req_id, revision)"
        )
        db.execute("PRAGMA user_version=14")

    # ---------- validation and serialization ----------

    @staticmethod
    def _employee_config(body: dict[str, Any], *, project_id: str | None = None) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("员工配置必须是对象")
        config: dict[str, Any] = {}
        for key in EMPLOYEE_FIELDS:
            if key == "project_id" and project_id is not None:
                value = project_id
            elif key not in body:
                value = None
            else:
                value = body[key]
            if value is None:
                config[key] = None
            elif key in LIST_FIELDS:
                config[key] = _list(value, key)
            elif key in INT_FIELDS:
                config[key] = _nonnegative_int(value, key)
            elif key == "project_id":
                config[key] = _identifier(value, "project_id")
            elif key in {"memory", "prompt"}:
                config[key] = _text(value, key, required=False)
            elif key == "executor":
                config[key] = _executor(value)
            else:
                config[key] = _text(value, key, required=True)
        if config["concurrency_limit"] == 0:
            raise ValueError("员工并发上限须大于零")
        return config

    @staticmethod
    def _platform_config(body: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("平台配置必须是对象")
        config: dict[str, Any] = {}
        for key in PLATFORM_FIELDS:
            value = body.get(key)
            if value is None:
                config[key] = None
            elif key in LIST_FIELDS:
                config[key] = _list(value, key)
                if key == "allowed_executors":
                    config[key] = list(dict.fromkeys(map(_executor, config[key])))
            elif key == "node_retry_limits":
                config[key] = _node_limits(value)
            else:
                config[key] = _nonnegative_int(value, key)
        if config["global_concurrency"] is not None and config["global_concurrency"] < 1:
            raise ValueError("global_concurrency必须大于零")
        if config["idle_timeout_seconds"] is not None and config["idle_timeout_seconds"] < 1:
            raise ValueError("idle_timeout_seconds必须大于零")
        if config["lease_duration_seconds"] is not None and config["lease_duration_seconds"] < 1:
            raise ValueError("lease_duration_seconds必须大于零")
        return config

    @staticmethod
    def _overrides(value: Any) -> dict[str, Any]:
        if value is None:
            return {}
        if not isinstance(value, dict) or any(key not in OVERRIDE_FIELDS for key in value):
            raise ValueError("任务覆盖配置包含未知字段")
        result: dict[str, Any] = {}
        for key, item in value.items():
            if key in {"tools", "skills"}:
                result[key] = _list(item, key)
            elif key == "rework_limit":
                result[key] = _nonnegative_int(item, key)
            elif key == "executor":
                result[key] = _executor(item)
            else:
                result[key] = _text(item, key, required=True)
        return result

    @staticmethod
    def _employee_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "company": row["company"],
            "project_id": row["project_id"],
            "memory": row["memory"],
            "prompt": row["prompt"],
            "baseline_branch": row["baseline_branch"],
            "executor": row["executor"],
            "model": row["model"],
            "tools": _loads(row["tools_json"], None),
            "skills": _loads(row["skills_json"], None),
            "check_commands": _loads(row["check_commands_json"], None),
            "rework_limit": row["rework_limit"],
            "concurrency_limit": row["concurrency_limit"],
            "config_version": row["config_version"],
            "created": row["created"],
            "updated": row["updated"],
        }

    @staticmethod
    def _settings_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "company": row["company"],
            "global_concurrency": row["global_concurrency"],
            "idle_timeout_seconds": row["idle_timeout_seconds"],
            "retry_limit": row["retry_limit"],
            "retention_days": row["retention_days"],
            "allowed_executors": _loads(row["allowed_executors_json"], None),
            "allowed_models": _loads(row["allowed_models_json"], None),
            "allowed_tools": _loads(row["allowed_tools_json"], None),
            "allowed_skills": _loads(row["allowed_skills_json"], None),
            "node_retry_limits": _loads(row["node_retry_limits_json"], None),
            "lease_duration_seconds": row["lease_duration_seconds"],
            "lease_grace_seconds": row["lease_grace_seconds"],
            "config_version": row["config_version"],
            "updated": row["updated"],
        }

    @staticmethod
    def _event(
        db: sqlite3.Connection,
        task_id: str,
        kind: str,
        payload: Any,
        *,
        node: str | None = None,
        attempt_id: str | None = None,
        lease_token: int | None = None,
    ) -> int:
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", kind):
            raise ValueError("事件类型无效")
        encoded = _json(payload)
        if len(encoded.encode()) > 256_000:
            raise ValueError("事件内容过大")
        cursor = db.execute(
            "INSERT INTO rd_events(task_id,node,attempt_id,kind,payload_json,lease_token,at) VALUES(?,?,?,?,?,?,?)",
            (task_id, node, attempt_id, kind, encoded, lease_token, _now()),
        )
        if cursor.lastrowid is None:
            raise sqlite3.Error("事件写入未返回编号")
        return int(cursor.lastrowid)

    def _task_row(self, db: sqlite3.Connection, company: str, task_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM rd_tasks WHERE company=? AND id=?", (company, task_id)
        ).fetchone()
        if not row:
            raise KeyError("任务不存在")
        return cast(sqlite3.Row, row)

    def _employee_row(self, db: sqlite3.Connection, company: str, employee_id: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM rd_employees WHERE company=? AND id=?", (company, employee_id)
        ).fetchone()
        if not row:
            raise KeyError("员工不存在")
        return cast(sqlite3.Row, row)

    def _settings_row(self, db: sqlite3.Connection, company: str) -> sqlite3.Row:
        row = db.execute(
            "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
        ).fetchone()
        if not row:
            raise KeyError("平台配置不存在")
        return cast(sqlite3.Row, row)

    # ---------- employee and platform configuration ----------

    def list_employees(self, company: str) -> list[dict[str, Any]]:
        if not isinstance(company, str) or not company.strip():
            raise ValueError("公司标识无效")
        with self._db() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT * FROM rd_employees WHERE company=? ORDER BY created,id", (company,)
            ).fetchall()
            counts = db.execute(
                "SELECT employee_id,status,COUNT(*) AS total FROM rd_tasks WHERE company=? GROUP BY employee_id,status",
                (company,),
            )
            summaries: dict[str, dict[str, Any]] = {}
            for count in counts:
                summaries.setdefault(count["employee_id"], {})[count["status"]] = count["total"]
        return [
            dict(self._employee_dict(row), summary=summaries.get(row["id"], {})) for row in rows
        ]

    def employee(self, company: str, employee_id: str) -> dict[str, Any]:
        with self._db() as db:
            db.execute("BEGIN")
            employee = self._employee_dict(self._employee_row(db, company, employee_id))
            rows = db.execute(
                "SELECT id,substr(requirements,1,500) AS requirements,status,current_node,blocked_reason,created,updated FROM rd_tasks WHERE company=? AND employee_id=? ORDER BY created DESC,id LIMIT 50",
                (company, employee_id),
            ).fetchall()
        return {"employee": employee, "tasks": [dict(row) for row in rows]}

    def memory_stats(self, company: str, employee_id: str) -> dict[str, Any]:
        """Count authoritative memory evidence for one employee without copying it."""
        with self._db() as db:
            db.execute("BEGIN")
            self._employee_row(db, company, employee_id)
            params = (company, employee_id)

            def scalar(sql):
                return int(db.execute(sql, params).fetchone()[0])

            event_count = scalar(
                "SELECT COUNT(*) FROM rd_events e JOIN rd_tasks t ON t.id=e.task_id WHERE t.company=? AND t.employee_id=?"
            )
            artifact_count = scalar(
                "SELECT COUNT(*) FROM rd_artifacts a JOIN rd_tasks t ON t.id=a.task_id WHERE t.company=? AND t.employee_id=?"
            )
            human_count = scalar(
                "SELECT COUNT(*) FROM rd_human_tasks h JOIN rd_tasks t ON t.id=h.task_id WHERE t.company=? AND t.employee_id=?"
            )
            knowledge_counts = {
                row["knowledge_status"]: row["total"]
                for row in db.execute(
                    "SELECT knowledge_status,COUNT(*) AS total FROM rd_tasks WHERE company=? AND employee_id=? GROUP BY knowledge_status",
                    params,
                )
            }
            pull_request_counts = {
                row["state"]: row["total"]
                for row in db.execute(
                    "SELECT p.state,COUNT(*) AS total FROM rd_pull_requests p JOIN rd_tasks t ON t.id=p.task_id WHERE t.company=? AND t.employee_id=? GROUP BY p.state",
                    params,
                )
            }
            recent_tasks = [
                dict(row)
                for row in db.execute(
                    "SELECT id,substr(requirements,1,160) AS requirements,status,current_node,knowledge_status,delivery_status,updated FROM rd_tasks WHERE company=? AND employee_id=? ORDER BY updated DESC LIMIT 5",
                    params,
                )
            ]
        return {
            "event_count": event_count,
            "artifact_count": artifact_count,
            "human_count": human_count,
            "knowledge_counts": knowledge_counts,
            "pull_request_counts": pull_request_counts,
            "recent_tasks": recent_tasks,
        }

    @staticmethod
    def _memory_item(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["evidence"] = _loads(item.pop("evidence_json"), [])
        return item

    def memory_tasks_for_consolidation(self, company: str, limit: int = 2) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("记忆提炼批量大小无效")
        with self._db() as db:
            db.execute("BEGIN")
            return [
                dict(row)
                for row in db.execute(
                    """SELECT t.id,t.employee_id,t.actor,t.requirements,t.acceptance,t.updated
                    FROM rd_tasks t LEFT JOIN rd_memory_extractions e ON e.task_id=t.id
                    WHERE t.company=? AND t.status='succeeded'
                    AND (e.task_id IS NULL OR (e.status='failed' AND e.attempts<3))
                    ORDER BY t.updated ASC LIMIT ?""",
                    (company, limit),
                )
            ]

    def finish_memory_extraction(
        self, company: str, task_id: str, status: str, error: str = ""
    ) -> None:
        if status not in {"completed", "empty", "failed"}:
            raise ValueError("记忆提炼状态无效")
        error = _text(error, "记忆提炼错误", required=False, limit=500).strip()
        now = _now()
        with self._tx() as db:
            self._task_row(db, company, task_id)
            db.execute(
                """INSERT INTO rd_memory_extractions(task_id,company,status,attempts,error,created,updated)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(task_id) DO UPDATE SET
                status=excluded.status,attempts=rd_memory_extractions.attempts+1,
                error=excluded.error,updated=excluded.updated""",
                (task_id, company, status, 1, error, now, now),
            )

    def create_memory_candidate(
        self,
        company: str,
        employee_id: str,
        task_id: str,
        layer: str,
        text: str,
        evidence: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if layer not in {"semantic", "procedural"}:
            raise ValueError("记忆层无效")
        text = _text(text, "记忆候选", limit=1000).strip()
        digest = memory_content_hash(text)
        now = _now()
        with self._tx() as db:
            self._employee_row(db, company, employee_id)
            self._task_row(db, company, task_id)
            existing = db.execute(
                "SELECT * FROM rd_memory_items WHERE company=? AND employee_id=? AND layer=? AND content_hash=?",
                (company, employee_id, layer, digest),
            ).fetchone()
            if existing is not None:
                item = self._memory_item(existing)
                item["deduplicated"] = True
                return item
            item_id = secrets.token_hex(16)
            db.execute(
                """INSERT INTO rd_memory_items
                (id,company,employee_id,task_id,layer,text,evidence_json,content_hash,status,actor,created,updated)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item_id,
                    company,
                    employee_id,
                    task_id,
                    layer,
                    text,
                    _json(evidence[:10]),
                    digest,
                    "pending",
                    "memory_consolidator",
                    now,
                    now,
                ),
            )
            row = db.execute("SELECT * FROM rd_memory_items WHERE id=?", (item_id,)).fetchone()
        return self._memory_item(row)

    def memory_candidates(
        self, company: str, employee_id: str, status: str | None = None
    ) -> list[dict[str, Any]]:
        if status is not None and status not in {"pending", "accepted", "rejected", "revoked"}:
            raise ValueError("记忆候选状态无效")
        sql = """SELECT m.*,substr(t.requirements,1,160) AS task_requirements
            FROM rd_memory_items m LEFT JOIN rd_tasks t ON t.id=m.task_id
            WHERE m.company=? AND m.employee_id=?"""
        params: list[Any] = [company, employee_id]
        if status:
            sql += " AND m.status=?"
            params.append(status)
        sql += " ORDER BY CASE m.status WHEN 'pending' THEN 0 ELSE 1 END,m.updated DESC LIMIT 100"
        with self._db() as db:
            db.execute("BEGIN")
            self._employee_row(db, company, employee_id)
            return [self._memory_item(row) for row in db.execute(sql, params)]

    def accepted_memory_items(
        self, company: str, employee_id: str, layer: str | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        if layer is not None and layer not in {"semantic", "procedural"}:
            raise ValueError("记忆层无效")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("记忆读取数量无效")
        sql = """SELECT * FROM rd_memory_items
            WHERE company=? AND employee_id=? AND status='accepted'"""
        params: list[Any] = [company, employee_id]
        if layer:
            sql += " AND layer=?"
            params.append(layer)
        sql += " ORDER BY updated DESC LIMIT ?"
        params.append(limit)
        with self._db() as db:
            db.execute("BEGIN")
            self._employee_row(db, company, employee_id)
            return [self._memory_item(row) for row in db.execute(sql, params)]

    def decide_memory_candidate(
        self,
        company: str,
        employee_id: str,
        candidate_id: str,
        actor: str,
        accept: bool,
        text: str | None = None,
    ) -> dict[str, Any]:
        _safe_actor(actor)
        if type(accept) is not bool:
            raise ValueError("记忆候选处置格式无效")
        now = _now()
        with self._tx() as db:
            self._employee_row(db, company, employee_id)
            row = db.execute(
                "SELECT * FROM rd_memory_items WHERE company=? AND employee_id=? AND id=?",
                (company, employee_id, candidate_id),
            ).fetchone()
            if row is None:
                raise KeyError(candidate_id)
            if row["status"] != "pending":
                raise ConflictError("记忆候选已被处置")
            new_text = row["text"] if text is None else _text(text, "记忆候选", limit=1000).strip()
            digest = memory_content_hash(new_text)
            try:
                db.execute(
                    """UPDATE rd_memory_items SET status=?,text=?,content_hash=?,decision_actor=?,updated=?
                    WHERE id=?""",
                    (
                        "accepted" if accept else "rejected",
                        new_text,
                        digest,
                        actor,
                        now,
                        candidate_id,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ConflictError("相同内容的记忆已存在") from error
            updated = db.execute(
                "SELECT * FROM rd_memory_items WHERE id=?", (candidate_id,)
            ).fetchone()
        return self._memory_item(updated)

    def revoke_memory_item(
        self, company: str, employee_id: str, item_id: str, actor: str
    ) -> dict[str, Any]:
        _safe_actor(actor)
        now = _now()
        with self._tx() as db:
            self._employee_row(db, company, employee_id)
            row = db.execute(
                "SELECT * FROM rd_memory_items WHERE company=? AND employee_id=? AND id=?",
                (company, employee_id, item_id),
            ).fetchone()
            if row is None:
                raise KeyError(item_id)
            if row["status"] != "accepted":
                raise ConflictError("只有已接受记忆可以撤销")
            db.execute(
                "UPDATE rd_memory_items SET status='revoked',decision_actor=?,updated=? WHERE id=?",
                (actor, now, item_id),
            )
            updated = db.execute("SELECT * FROM rd_memory_items WHERE id=?", (item_id,)).fetchone()
        return self._memory_item(updated)

    def save_employee(
        self, company: str, project_id: str, actor: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        _safe_actor(actor)
        config = self._employee_config(body, project_id=project_id)
        now = _now()
        with self._tx() as db:
            existing = db.execute(
                "SELECT * FROM rd_employees WHERE company=? AND project_id=?",
                (company, config["project_id"]),
            ).fetchone()
            if existing:
                employee_id = existing["id"]
                version = int(existing["config_version"]) + 1
                db.execute(
                    "UPDATE rd_employees SET memory=?,prompt=?,baseline_branch=?,executor=?,model=?,tools_json=?,skills_json=?,check_commands_json=?,rework_limit=?,concurrency_limit=?,config_version=?,updated=? WHERE id=? AND company=?",
                    (
                        config["memory"],
                        config["prompt"],
                        config["baseline_branch"],
                        config["executor"],
                        config["model"],
                        _maybe_json(config["tools"]),
                        _maybe_json(config["skills"]),
                        _maybe_json(config["check_commands"]),
                        config["rework_limit"],
                        config["concurrency_limit"],
                        version,
                        now,
                        employee_id,
                        company,
                    ),
                )
            else:
                employee_id = (
                    _identifier(body.get("id"), "员工ID")
                    if body.get("id")
                    else secrets.token_hex(12)
                )
                version = 1
                try:
                    db.execute(
                        "INSERT INTO rd_employees(id,company,project_id,memory,prompt,baseline_branch,executor,model,tools_json,skills_json,check_commands_json,rework_limit,concurrency_limit,config_version,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            employee_id,
                            company,
                            config["project_id"],
                            config["memory"],
                            config["prompt"],
                            config["baseline_branch"],
                            config["executor"],
                            config["model"],
                            _maybe_json(config["tools"]),
                            _maybe_json(config["skills"]),
                            _maybe_json(config["check_commands"]),
                            config["rework_limit"],
                            config["concurrency_limit"],
                            version,
                            now,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ConflictError("员工或项目已存在") from exc
            snapshot = dict(config, id=employee_id, company=company, config_version=version)
            db.execute(
                "INSERT INTO rd_config_versions(company,scope,scope_id,version,config_json,created) VALUES(?,?,?,?,?,?)",
                (company, "employee", employee_id, version, _json(snapshot), now),
            )
            self._requeue_configuration_blocked(db, company)
            row = db.execute("SELECT * FROM rd_employees WHERE id=?", (employee_id,)).fetchone()
        return self._employee_dict(row)

    def settings(self, company: str) -> dict[str, Any]:
        with self._db() as db:
            return self._settings_dict(self._settings_row(db, company))

    def save_settings(
        self, company: str, body: dict[str, Any], *, defaults: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return self._save_settings(company, body, defaults=defaults)

    def ensure_settings(self, company: str, defaults: dict[str, Any]) -> dict[str, Any]:
        """Fill unset fields while preserving even explicitly empty allowlists."""
        return self._save_settings(company, {}, defaults=defaults, missing_only=True)

    def _save_settings(
        self,
        company: str,
        body: dict[str, Any],
        *,
        defaults: dict[str, Any] | None = None,
        missing_only: bool = False,
    ) -> dict[str, Any]:
        now = _now()
        with self._tx() as db:
            previous = db.execute(
                "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
            ).fetchone()
            saved = self._settings_dict(previous) if previous else {}
            values_by_name = {
                **(defaults or {}),
                **{key: value for key, value in saved.items() if value is not None},
            }
            if not missing_only:
                values_by_name.update(body)
            config = self._platform_config(values_by_name)
            if previous and all(saved[key] == config[key] for key in PLATFORM_FIELDS):
                return saved
            version = int(previous["config_version"]) + 1 if previous else 1
            values = (
                company,
                config["global_concurrency"],
                config["idle_timeout_seconds"],
                config["retry_limit"],
                config["retention_days"],
                _maybe_json(config["allowed_executors"]),
                _maybe_json(config["allowed_models"]),
                _maybe_json(config["allowed_tools"]),
                _maybe_json(config["allowed_skills"]),
                _maybe_json(config["node_retry_limits"]),
                config["lease_duration_seconds"],
                config["lease_grace_seconds"],
                version,
                now,
            )
            if previous:
                db.execute(
                    "UPDATE rd_platform_settings SET global_concurrency=?,idle_timeout_seconds=?,retry_limit=?,retention_days=?,allowed_executors_json=?,allowed_models_json=?,allowed_tools_json=?,allowed_skills_json=?,node_retry_limits_json=?,lease_duration_seconds=?,lease_grace_seconds=?,config_version=?,updated=? WHERE company=?",
                    (*values[1:], company),
                )
            else:
                db.execute(
                    "INSERT INTO rd_platform_settings(company,global_concurrency,idle_timeout_seconds,retry_limit,retention_days,allowed_executors_json,allowed_models_json,allowed_tools_json,allowed_skills_json,node_retry_limits_json,lease_duration_seconds,lease_grace_seconds,config_version,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    values,
                )
            snapshot = dict(config, company=company, config_version=version)
            db.execute(
                "INSERT INTO rd_config_versions(company,scope,scope_id,version,config_json,created) VALUES(?,?,?,?,?,?)",
                (company, "platform", company, version, _json(snapshot), now),
            )
            self._requeue_configuration_blocked(db, company)
            row = db.execute(
                "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
            ).fetchone()
        return self._settings_dict(row)

    # ---------- tasks and protocol state ----------

    def _missing_configuration(
        self,
        db: sqlite3.Connection,
        company: str,
        employee: sqlite3.Row,
        overrides: dict[str, Any] | None = None,
    ) -> list[str]:
        missing: list[str] = []
        overrides = overrides or {}
        try:
            settings = self._settings_row(db, company)
        except KeyError:
            missing.append("platform_settings")
            settings = None
        for key in EMPLOYEE_FIELDS:
            column = key if key not in LIST_FIELDS else key + "_json"
            if employee[column] is None and key not in overrides:
                missing.append(f"employee.{key}")
        if employee["check_commands_json"] == "[]":
            missing.append("employee.check_commands")
        if settings is not None:
            for key in PLATFORM_FIELDS:
                # Stage B protocol tasks can be inspected and advanced by a
                # test/manual caller without a real runner lease.  Lease
                # timers are required only by Stage C claim(), never silently
                # filled in here.
                if key in {"node_retry_limits", "lease_duration_seconds", "lease_grace_seconds"}:
                    continue
                column = (
                    key
                    if key
                    in {
                        "global_concurrency",
                        "idle_timeout_seconds",
                        "retry_limit",
                        "retention_days",
                    }
                    else key + "_json"
                )
                if settings[column] is None:
                    missing.append(f"platform.{key}")
        return missing

    def _requeue_configuration_blocked(self, db: sqlite3.Connection, company: str) -> None:
        """配置或授权修复后，恢复仍满足条件的配置缺失/授权阻塞任务。"""
        rows = db.execute(
            "SELECT * FROM rd_tasks WHERE company=? AND ("
            "(status='waiting_info' AND blocked_reason LIKE '缺少配置：%') OR "
            "(status='waiting_approval' AND blocked_reason LIKE '授权阻塞：%') OR "
            "(status='waiting_approval' AND blocked_reason='当前授权不允许执行此节点')"
            ")",
            (company,),
        ).fetchall()
        now = _now()
        for task in rows:
            try:
                employee = self._employee_row(db, company, task["employee_id"])
            except KeyError:
                continue
            overrides = _loads(task["overrides_json"], {})
            missing = self._missing_configuration(db, company, employee, overrides)
            if missing:
                continue
            if self._authorization_violations(db, company, employee, overrides):
                continue
            open_human = db.execute(
                "SELECT 1 FROM rd_human_tasks WHERE task_id=? AND status='open' LIMIT 1",
                (task["id"],),
            ).fetchone()
            if open_human:
                continue
            db.execute(
                "UPDATE rd_tasks SET status='queued',blocked_reason='',updated=? WHERE id=?",
                (now, task["id"]),
            )
            self._queue_node(db, task["id"], task["current_node"], now)
            self._event(
                db,
                task["id"],
                "configuration_revalidated",
                {"status": "queued"},
                node=task["current_node"],
            )

    def _authorization_violations(
        self,
        db: sqlite3.Connection,
        company: str,
        employee: sqlite3.Row,
        overrides: dict[str, Any],
    ) -> list[str]:
        """报告创建时已知的覆盖越权，执行前仍会再次读取授权。"""
        try:
            settings = self._settings_dict(self._settings_row(db, company))
        except KeyError:
            return []
        violations: list[str] = []
        checks = (
            ("executor", "allowed_executors"),
            ("model", "allowed_models"),
        )
        for field, allowed_field in checks:
            if (
                field in overrides
                and settings[allowed_field] is not None
                and overrides[field] not in settings[allowed_field]
            ):
                violations.append(field)
        for field, allowed_field in (("tools", "allowed_tools"), ("skills", "allowed_skills")):
            if (
                field in overrides
                and settings[allowed_field] is not None
                and sorted(set(overrides[field]) - set(settings[allowed_field]))
            ):
                violations.append(field)
        return violations

    @staticmethod
    def _lease_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "task_id": row["task_id"],
            "holder": row["holder"],
            "fencing_token": row["fencing_token"],
            "heartbeat_at": row["heartbeat_at"],
            "progress_at": row["progress_at"],
            "status": row["status"],
            "lease_until": row["lease_until"],
            "grace_until": row["grace_until"],
            "quarantine_reason": row["quarantine_reason"],
            "checkpoint_confirmed": bool(row["checkpoint_confirmed"]),
            "exit_confirmed": bool(row["exit_confirmed"]),
            "released_at": row["released_at"],
            "created_at": row["created_at"],
        }

    def _lease_guard(
        self,
        db: sqlite3.Connection,
        task_id: str,
        lease_token: int | None,
    ) -> sqlite3.Row | None:
        """Require the current fencing token for a leased task.

        A missing lease is deliberately accepted only when no token is
        supplied: this is the Stage B/manual protocol path.  Once a task has
        ever been claimed, an unleased or stale caller cannot bypass the
        fence, including during the small interval between quarantine and a
        later takeover.
        """
        if lease_token is not None and (type(lease_token) is not int or lease_token < 1):
            raise ValueError("租约围栏令牌无效")
        row = db.execute("SELECT * FROM rd_leases WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            if lease_token is not None:
                raise ConflictError("任务没有当前租约")
            return None
        if lease_token is None:
            raise ConflictError("租约任务必须携带当前围栏令牌")
        if int(row["fencing_token"]) != lease_token:
            raise ConflictError("租约围栏令牌已失效")
        if row["status"] not in {"active", "cancelling"}:
            raise ConflictError("租约已失效或处于隔离状态")
        if row["lease_until"] is not None and float(row["lease_until"]) <= self._lease_clock():
            # The queue's recovery transaction will persist quarantine and
            # retain capacity.  This guard is intentionally fail-closed so an
            # old worker cannot write in the interval before recovery runs.
            raise ConflictError("租约已过期，需先隔离并重协调")
        return cast(sqlite3.Row, row)

    def _task_dict(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        nodes = db.execute(
            "SELECT * FROM rd_nodes WHERE task_id=? ORDER BY ordinal", (row["id"],)
        ).fetchall()
        attempts = db.execute(
            "SELECT * FROM rd_attempts WHERE task_id=? ORDER BY started,id", (row["id"],)
        ).fetchall()
        human_tasks = db.execute(
            "SELECT * FROM rd_human_tasks WHERE task_id=? ORDER BY created,id", (row["id"],)
        ).fetchall()
        lease = self._lease_dict(
            db.execute("SELECT * FROM rd_leases WHERE task_id=?", (row["id"],)).fetchone()
        )
        return {
            "id": row["id"],
            "company": row["company"],
            "employee_id": row["employee_id"],
            "actor": row["actor"],
            "requirements": row["requirements"],
            "acceptance": row["acceptance"],
            "overrides": _loads(row["overrides_json"], {}),
            "request_id": row["request_id"],
            "source": row["source"],
            "status": row["status"],
            "current_node": row["current_node"],
            "rework_used": row["rework_used"],
            "retry_used": row["retry_used"],
            "blocked_reason": row["blocked_reason"],
            "delivery_status": row["delivery_status"],
            "knowledge_status": row["knowledge_status"],
            "terminal_status": row["terminal_status"],
            "created": row["created"],
            "updated": row["updated"],
            "lease": lease,
            "nodes": [
                {
                    "node": node["node"],
                    "status": node["status"],
                    "retry_count": node["retry_count"],
                    "rework_count": node["rework_count"],
                    "latest_config_version": node["latest_config_version"],
                    "latest_attempt_id": node["latest_attempt_id"],
                    "entered": node["entered"],
                    "updated": node["updated"],
                    "duration_seconds": round(
                        sum(
                            (attempt["finished"] - attempt["started"])
                            if attempt["finished"] is not None
                            else max(0.0, _now() - attempt["started"])
                            for attempt in attempts
                            if attempt["node"] == node["node"]
                        ),
                        3,
                    ),
                }
                for node in nodes
            ],
            "attempts": [
                {
                    "id": attempt["id"],
                    "node": attempt["node"],
                    "attempt_no": attempt["attempt_no"],
                    "trigger": attempt["trigger"],
                    "status": attempt["status"],
                    "config_version_id": attempt["config_version_id"],
                    "config": _loads(attempt["config_json"], {}),
                    "code_sha": attempt["code_sha"],
                    "image_digest": attempt["image_digest"],
                    "executor_version": attempt["executor_version"],
                    "lease_token": attempt["lease_token"],
                    "started": attempt["started"],
                    "finished": attempt["finished"],
                    "error": attempt["error"],
                }
                for attempt in attempts
            ],
            "human_tasks": [self._human_dict(human) for human in human_tasks],
        }

    def create_task(
        self,
        company: str,
        employee_id: str,
        actor: str,
        body: dict[str, Any],
        *,
        work_order_id: str | None = None,
    ) -> dict[str, Any]:
        _safe_actor(actor)
        if not isinstance(body, dict):
            raise ValueError("任务内容必须是对象")
        requirements = _text(body.get("requirements"), "requirements")
        acceptance = _text(body.get("acceptance"), "acceptance")
        overrides = self._overrides(body.get("overrides", {}))
        request_id = body.get("request_id")
        if request_id is not None:
            request_id = _identifier(request_id, "request_id")
        now = _now()
        with self._tx() as db:
            employee = self._employee_row(db, company, employee_id)
            if work_order_id:
                order = db.execute(
                    """SELECT o.*, q.company, q.employee_id, q.actor, q.revision AS current_revision,
                    q.status AS req_status, d.status AS dependency_status FROM rd_work_orders o
                    JOIN rd_requirements q ON q.id=o.req_id LEFT JOIN rd_work_orders d ON d.id=o.dependency
                    WHERE o.id=?""",
                    (work_order_id,),
                ).fetchone()
                if (
                    order is None
                    or order["company"] != company
                    or order["employee_id"] != employee_id
                    or order["actor"] != actor
                    or order["revision"] != order["current_revision"]
                    or order["req_status"] not in {"SPEC_APPROVED", "DEV_IN_PROGRESS"}
                    or order["status"] != "QUEUED"
                    or (order["dependency"] and order["dependency_status"] != "VERIFIED")
                ):
                    raise ConflictError("工单当前不可派发")
                if order["task_id"]:
                    return self._task_dict(db, self._task_row(db, company, order["task_id"]))
            if request_id:
                old = db.execute(
                    "SELECT * FROM rd_tasks WHERE company=? AND request_id=?", (company, request_id)
                ).fetchone()
                if old:
                    same = (
                        old["employee_id"] == employee_id
                        and old["requirements"] == requirements
                        and old["acceptance"] == acceptance
                        and _loads(old["overrides_json"], {}) == overrides
                    )
                    if not same:
                        raise ConflictError("request_id对应的任务内容不同")
                    return self._task_dict(db, old)
            task_id = secrets.token_hex(16)
            missing = self._missing_configuration(db, company, employee, overrides)
            blocked_auth = self._authorization_violations(db, company, employee, overrides)
            status = "waiting_info" if missing else "waiting_approval" if blocked_auth else "queued"
            reason = (
                "缺少配置：" + ", ".join(missing)
                if missing
                else "授权阻塞：" + ", ".join(blocked_auth)
                if blocked_auth
                else ""
            )
            db.execute(
                "INSERT INTO rd_tasks(id,company,employee_id,actor,requirements,acceptance,overrides_json,request_id,source,status,current_node,blocked_reason,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id,
                    company,
                    employee_id,
                    actor,
                    requirements,
                    acceptance,
                    _json(overrides),
                    request_id,
                    "requirement" if work_order_id else "manual",
                    status,
                    "validate",
                    reason,
                    now,
                    now,
                ),
            )
            for ordinal, node in enumerate(NODE_NAMES):
                db.execute(
                    "INSERT INTO rd_nodes(task_id,node,ordinal,status,updated) VALUES(?,?,?,?,?)",
                    (task_id, node, ordinal, status if node == "validate" else "not_started", now),
                )
            self._event(
                db,
                task_id,
                "task_created",
                {"actor": actor, "status": status, "missing": missing},
                node="validate",
            )
            if blocked_auth:
                self._event(
                    db,
                    task_id,
                    "task_blocked_authorization",
                    {"fields": blocked_auth},
                    node="validate",
                )
            if work_order_id:
                db.execute(
                    "UPDATE rd_work_orders SET task_id=? WHERE id=?", (task_id, work_order_id)
                )
                db.execute(
                    "UPDATE rd_requirements SET status='DEV_IN_PROGRESS',updated=? WHERE id=?",
                    (now, order["req_id"]),
                )
            row = self._task_row(db, company, task_id)
        return self._task_dict_from_new(row, company)

    def _task_dict_from_new(self, row: sqlite3.Row, company: str) -> dict[str, Any]:
        with self._db() as db:
            return self._task_dict(db, self._task_row(db, company, row["id"]))

    def _task_detail(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        task = self._task_dict(db, row)
        nodes = task.pop("nodes")
        attempts = task.pop("attempts")
        human_tasks = task.pop("human_tasks")
        attempt_results = {
            event["attempt_id"]: _loads(event["payload_json"], {}).get("result")
            for event in db.execute(
                "SELECT attempt_id,payload_json FROM rd_events WHERE task_id=? AND kind='attempt_finished'",
                (row["id"],),
            ).fetchall()
            if event["attempt_id"]
        }
        attempt_prompts = {
            event["attempt_id"]: _loads(event["payload_json"], {}).get("prompt")
            for event in db.execute(
                "SELECT attempt_id,payload_json FROM rd_events WHERE task_id=? AND kind='cli_prompt' ORDER BY seq",
                (row["id"],),
            ).fetchall()
            if event["attempt_id"]
        }
        for attempt in attempts:
            result = attempt_results.get(attempt["id"])
            if isinstance(result, dict) and result:
                attempt["result"] = result
            prompt = attempt_prompts.get(attempt["id"])
            if isinstance(prompt, str) and prompt:
                attempt["prompt"] = prompt
        artifact_rows = db.execute(
            "SELECT * FROM rd_artifacts WHERE task_id=? ORDER BY created,id", (row["id"],)
        ).fetchall()
        artifact_refs: dict[str, dict[str, Any]] = {}
        for event in db.execute(
            """
            SELECT seq,node,attempt_id,kind,payload_json FROM rd_events
            WHERE task_id=? AND kind IN (
                'artifact_publish_started','artifact_published','artifact_publish_failed',
                'artifact_publish_recovered','artifact_expired','artifact_expiry_scheduled',
                'artifact_delete_failed'
            )
            ORDER BY seq
            """,
            (row["id"],),
        ).fetchall():
            artifact_id = _loads(event["payload_json"], {}).get("artifact_id")
            if not isinstance(artifact_id, str) or not artifact_id:
                continue
            rank = 2 if event["kind"] in {"artifact_published", "artifact_publish_recovered"} else 1
            current = artifact_refs.get(artifact_id)
            if (
                current is None
                or rank > current["rank"]
                or (rank == current["rank"] and event["seq"] > current["event_seq"])
            ):
                artifact_refs[artifact_id] = {
                    "rank": rank,
                    "event_seq": event["seq"],
                    "node": event["node"],
                    "attempt_id": event["attempt_id"],
                }
        artifacts = []
        for artifact in artifact_rows:
            item = {
                "id": artifact["id"],
                "task_id": artifact["task_id"],
                "kind": artifact["kind"],
                "sha256": artifact["sha256"],
                "size": artifact["size"],
                "status": artifact["status"],
                "ref_count": artifact["ref_count"],
                "expires_at": artifact["expires_at"],
                "created": artifact["created"],
                "updated": artifact["updated"],
            }
            ref = artifact_refs.get(artifact["id"])
            if ref is not None:
                item["node"] = ref["node"]
                item["attempt_id"] = ref["attempt_id"]
                item["event_seq"] = ref["event_seq"]
            artifacts.append(item)
        events = db.execute(
            "SELECT * FROM rd_events WHERE task_id=? ORDER BY seq LIMIT 50", (row["id"],)
        ).fetchall()
        event_items = [
            {
                "seq": event["seq"],
                "task_id": event["task_id"],
                "node": event["node"],
                "attempt_id": event["attempt_id"],
                "kind": event["kind"],
                "payload": _loads(event["payload_json"], {}),
                "lease_token": event["lease_token"],
                "at": event["at"],
            }
            for event in events
        ]
        event_total, last_event_at = db.execute(
            "SELECT COUNT(*),COALESCE(MAX(at),0) FROM rd_events WHERE task_id=?", (row["id"],)
        ).fetchone()
        started_values = [
            attempt["started"] for attempt in attempts if attempt["started"] is not None
        ]
        finished_values = [
            attempt["finished"] for attempt in attempts if attempt["finished"] is not None
        ]
        started = min(started_values) if started_values else row["created"]
        terminal = row["status"] in {"succeeded", "failed", "cancelled"}
        end = max(finished_values) if terminal and finished_values else _now()
        failed_attempt = next(
            (attempt for attempt in reversed(attempts) if attempt["status"] == "failed"), None
        )
        run = {
            "status": row["status"],
            "current_node": row["current_node"],
            "started": started,
            "last_event_at": last_event_at or None,
            "duration_seconds": round(max(0.0, end - started), 3),
            "counts": {
                "nodes": len(nodes),
                "completed_nodes": sum(
                    1 for node in nodes if node["status"] in {"succeeded", "skipped"}
                ),
                "attempts": len(attempts),
                "running_attempts": sum(
                    1 for attempt in attempts if attempt["status"] == "running"
                ),
                "failed_attempts": sum(1 for attempt in attempts if attempt["status"] == "failed"),
                "events": int(event_total),
                "artifacts": len(artifacts),
                "available_artifacts": sum(
                    1 for artifact in artifacts if artifact["status"] == "available"
                ),
                "human_tasks": len(human_tasks),
                "open_human_tasks": sum(1 for item in human_tasks if item["status"] == "open"),
            },
            "latest_failure": (
                {
                    "attempt_id": failed_attempt["id"],
                    "node": failed_attempt["node"],
                    "error": failed_attempt["error"],
                    "finished": failed_attempt["finished"],
                }
                if failed_attempt is not None
                else None
            ),
        }
        return {
            **task,
            "task": task.copy(),
            "run": run,
            "nodes": nodes,
            "attempts": attempts,
            "human_tasks": human_tasks,
            "artifacts": artifacts,
            "events": event_items,
            "next_cursor": event_items[-1]["seq"] if event_items else 0,
        }

    def task(self, company: str, task_id: str) -> dict[str, Any]:
        with self._db() as db:
            db.execute("BEGIN")
            return self._task_detail(db, self._task_row(db, company, task_id))

    def task_status(self, company: str, task_id: str) -> str:
        """Return the durable task status needed by runtime cancellation checks."""
        with self._db() as db:
            db.execute("BEGIN")
            return str(self._task_row(db, company, task_id)["status"])

    def _live_config(
        self, task: sqlite3.Row, employee: sqlite3.Row, settings: sqlite3.Row | None
    ) -> dict[str, Any]:
        employee_config = self._employee_dict(employee)
        platform_config = self._settings_dict(settings) if settings is not None else None
        overrides = _loads(task["overrides_json"], {})
        return {
            "employee": employee_config,
            "platform": platform_config,
            "overrides": overrides,
            "effective": {**employee_config, **overrides},
        }

    def _assert_auth(self, auth_check, company, task, employee, snapshot):
        # A stale task snapshot cannot authorize a new attempt.
        if auth_check is None or not auth_check(company, task["actor"], employee["project_id"]):
            raise PermissionError("当前项目授权检查未通过")
        effective, platform_config = snapshot["effective"], snapshot["platform"]
        if platform_config is None:
            raise PermissionError("当前平台配置不可用")
        if any(
            platform_config.get(field) is None
            for field in ("allowed_executors", "allowed_models", "allowed_tools", "allowed_skills")
        ):
            raise PermissionError("当前平台授权配置不完整")
        if effective.get("executor") not in platform_config["allowed_executors"]:
            raise PermissionError("当前执行器已不在平台授权范围")
        if effective.get("model") not in platform_config["allowed_models"]:
            raise PermissionError("当前模型已不在平台授权范围")
        unauthorized_tools = sorted(
            set(effective.get("tools") or []) - set(platform_config["allowed_tools"])
        )
        unauthorized_skills = sorted(
            set(effective.get("skills") or []) - set(platform_config["allowed_skills"])
        )
        if unauthorized_tools or unauthorized_skills:
            raise PermissionError("任务工具或Skills已超出当前平台授权")

    def authorize_attempt(
        self,
        company: str,
        task_id: str,
        attempt_id: str,
        *,
        auth_check: Callable[[str, str, str], bool] | None = None,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> bool:
        """Re-check access for an in-flight attempt against live settings.

        The persisted attempt snapshot remains immutable.  A cleanup attempt
        is allowed to continue so it can release resources after access is
        revoked; all other nodes must pass the current callback and allowlist.
        """
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            attempt = db.execute(
                "SELECT * FROM rd_attempts WHERE id=? AND task_id=?", (attempt_id, task_id)
            ).fetchone()
            if not attempt or attempt["status"] != "running":
                raise ConflictError("尝试不在运行中")
            if attempt["lease_token"] != lease_token:
                raise ConflictError("尝试租约围栏令牌已失效")
            if attempt["node"] == "cleanup":
                return True
            if task["status"] in {"cancelling", "cancelled", "failed", "succeeded"}:
                raise ConflictError("取消或终态任务不能继续授权非清理节点")
            employee = self._employee_row(db, company, task["employee_id"])
            settings = self._settings_row(db, company)
            saved = _loads(attempt["config_json"], {})
            # Keep the attempt's effective executor/model/tools/skills fixed;
            # only access and the platform's current allowlists are live.
            snapshot = {
                "effective": saved.get("effective", {}),
                "platform": self._settings_dict(settings),
            }
            self._assert_auth(auth_check, company, task, employee, snapshot)
            return True

    def _block_missing_config(self, db, task_id: str, node: str, missing: list[str]) -> None:
        now = _now()
        db.execute(
            "UPDATE rd_tasks SET status='waiting_info',blocked_reason=?,updated=? WHERE id=?",
            ("缺少配置：" + ", ".join(missing), now, task_id),
        )
        db.execute(
            "UPDATE rd_nodes SET status='waiting_info',updated=? WHERE task_id=? AND node=?",
            (now, task_id, node),
        )
        self._event(
            db,
            task_id,
            "dispatch_blocked_missing_config",
            {"node": node, "missing": missing},
            node=node,
        )

    def _block_authorization(self, db, task_id: str, node: str) -> None:
        now = _now()
        db.execute(
            "UPDATE rd_tasks SET status='waiting_approval',blocked_reason=?,updated=? WHERE id=?",
            ("当前授权不允许执行此节点", now, task_id),
        )
        db.execute(
            "UPDATE rd_nodes SET status='waiting_approval',updated=? WHERE task_id=? AND node=?",
            (now, task_id, node),
        )
        self._event(db, task_id, "dispatch_blocked_authorization", {"node": node}, node=node)

    def _validate_begin(self, db, task, task_id: str, node: str) -> None:
        if task["status"] in {"succeeded", "failed", "cancelled"}:
            raise ConflictError("终态任务不能开始新的尝试")
        if node != task["current_node"]:
            raise ConflictError("只能执行当前节点")
        if node == "human":
            raise ConflictError("人工节点只能通过人工反馈恢复")
        open_human = db.execute(
            "SELECT 1 FROM rd_human_tasks WHERE task_id=? AND status='open' LIMIT 1", (task_id,)
        ).fetchone()
        if open_human and task["status"] in {"waiting_approval", "waiting_user"}:
            raise ConflictError("任务已有待处理人工单")
        nrow = db.execute(
            "SELECT * FROM rd_nodes WHERE task_id=? AND node=?", (task_id, node)
        ).fetchone()
        if not nrow or nrow["status"] not in {
            "queued",
            "waiting_info",
            "waiting_user",
            "waiting_approval",
        }:
            raise ConflictError("当前节点不可开始")
        running = db.execute(
            "SELECT 1 FROM rd_attempts WHERE task_id=? AND status='running'", (task_id,)
        ).fetchone()
        if running:
            raise ConflictError("任务已有运行中的尝试")

    def _start_attempt(
        self,
        db,
        company: str,
        task,
        task_id: str,
        node: str,
        trigger: str,
        snapshot: dict[str, Any],
        code_sha: str | None,
        image_digest: str | None,
        executor_version: str | None,
        lease_token: int | None,
    ) -> dict[str, Any]:
        now = _now()
        next_version = int(
            db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM rd_config_versions WHERE company=? AND scope='attempt' AND scope_id=?",
                (company, task_id),
            ).fetchone()[0]
        )
        version_id = int(
            db.execute(
                "INSERT INTO rd_config_versions(company,scope,scope_id,version,config_json,created) VALUES(?,?,?,?,?,?) RETURNING id",
                (company, "attempt", task_id, next_version, _json(snapshot), now),
            ).fetchone()[0]
        )
        attempt_no = int(
            db.execute(
                "SELECT COALESCE(MAX(attempt_no),0)+1 FROM rd_attempts WHERE task_id=? AND node=?",
                (task_id, node),
            ).fetchone()[0]
        )
        attempt_id = secrets.token_hex(16)
        db.execute(
            "INSERT INTO rd_attempts(id,task_id,node,attempt_no,trigger,status,config_version_id,config_json,code_sha,image_digest,executor_version,lease_token,started) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                attempt_id,
                task_id,
                node,
                attempt_no,
                _text(trigger, "trigger", limit=128),
                "running",
                version_id,
                _json(snapshot),
                code_sha,
                image_digest,
                executor_version,
                lease_token,
                now,
            ),
        )
        db.execute(
            "UPDATE rd_nodes SET status='running',latest_config_version=?,latest_attempt_id=?,entered=COALESCE(entered,?),updated=? WHERE task_id=? AND node=?",
            (version_id, attempt_id, now, now, task_id, node),
        )
        dispatch_status = (
            "cancelling" if task["status"] == "cancelling" and node == "cleanup" else "running"
        )
        db.execute(
            "UPDATE rd_tasks SET status=?,blocked_reason='',updated=? WHERE id=?",
            (dispatch_status, now, task_id),
        )
        if node in {"delivery", "knowledge"}:
            db.execute(f"UPDATE rd_tasks SET {node}_status='running' WHERE id=?", (task_id,))
        self._event(
            db,
            task_id,
            "attempt_started",
            {"attempt_id": attempt_id, "node": node, "config_version_id": version_id},
            node=node,
            attempt_id=attempt_id,
            lease_token=lease_token,
        )
        return {
            "id": attempt_id,
            "task_id": task_id,
            "node": node,
            "attempt_no": attempt_no,
            "status": "running",
            "config_version_id": version_id,
            "config": snapshot,
            "lease_token": lease_token,
        }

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
    ) -> dict[str, Any]:
        if node is not None and node not in NODE_NAMES:
            raise ValueError("节点名称无效")
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        blocked: BaseException | None = None
        result: dict[str, Any] | None = None
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            node = node or task["current_node"]
            self._validate_begin(db, task, task_id, node)
            employee = self._employee_row(db, company, task["employee_id"])
            missing = self._missing_configuration(
                db, company, employee, _loads(task["overrides_json"], {})
            )
            if missing and node != "cleanup":
                self._block_missing_config(db, task_id, node, missing)
                blocked = ConflictError("缺少配置，任务已阻塞")
            else:
                settings = db.execute(
                    "SELECT * FROM rd_platform_settings WHERE company=?", (company,)
                ).fetchone()
                snapshot = self._live_config(task, employee, settings)
                if node != "cleanup":
                    try:
                        self._assert_auth(auth_check, company, task, employee, snapshot)
                    except PermissionError as exc:
                        self._block_authorization(db, task_id, node)
                        blocked = exc
                if blocked is None:
                    result = self._start_attempt(
                        db,
                        company,
                        task,
                        task_id,
                        node,
                        trigger,
                        snapshot,
                        code_sha,
                        image_digest,
                        executor_version,
                        lease_token,
                    )
        # Raise only after committing the blocking state and event.
        if blocked is not None:
            raise blocked
        if result is None:
            raise RuntimeError("attempt outcome invariant violated")
        return result

    def interrupt_running_attempts(
        self, company: str, task_id: str, reason: str, *, lease: Any = None
    ) -> int:
        """Close still-running attempts as failed when the live worker abandons them.

        A worker exiting the node loop over a control-plane conflict must not
        leave a running attempt behind: the row blocks every future
        begin_attempt and prevents the lease from releasing, turning the
        original conflict into a misleading lease-expiry failure cycle.  This
        mirrors the post-quarantine fencing closure, but happens immediately
        instead of after lease expiry.
        """
        token = _lease_token(lease)
        with self._tx() as db:
            self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, token)
            now = _now()
            running = db.execute(
                "SELECT * FROM rd_attempts WHERE task_id=? AND status='running'", (task_id,)
            ).fetchall()
            for attempt in running:
                db.execute(
                    "UPDATE rd_attempts SET status='failed',finished=?,error=? WHERE id=? AND status='running'",
                    (now, _text(reason, "error", required=False, limit=32_000), attempt["id"]),
                )
                self._event(
                    db,
                    task_id,
                    "attempt_interrupted",
                    {"attempt_id": attempt["id"], "reason": reason},
                    node=attempt["node"],
                    attempt_id=attempt["id"],
                    lease_token=token,
                )
                db.execute(
                    "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node=? AND status='running'",
                    (now, task_id, attempt["node"]),
                )
            return len(running)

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
    ) -> int:
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        with self._tx() as db:
            self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            if node is not None and node not in NODE_NAMES:
                raise ValueError("节点名称无效")
            if attempt_id is not None:
                attempt = db.execute(
                    "SELECT node,status,lease_token FROM rd_attempts WHERE id=? AND task_id=?",
                    (attempt_id, task_id),
                ).fetchone()
                if (
                    not attempt
                    or attempt["status"] != "running"
                    or (node is not None and attempt["node"] != node)
                ):
                    raise ConflictError("事件不属于当前运行中的尝试")
                if attempt["lease_token"] != lease_token:
                    raise ConflictError("尝试租约围栏令牌已失效")
                node = attempt["node"]
            return self._event(
                db,
                task_id,
                kind,
                payload,
                node=node,
                attempt_id=attempt_id,
                lease_token=lease_token,
            )

    def _next_node(self, node: str) -> str | None:
        index = NODE_NAMES.index(node)
        index += 1
        if index < len(NODE_NAMES) and NODE_NAMES[index] == "human":
            index += 1
        return NODE_NAMES[index] if index < len(NODE_NAMES) else None

    def _queue_node(self, db: sqlite3.Connection, task_id: str, node: str, now: float) -> None:
        db.execute(
            "UPDATE rd_nodes SET status='queued',updated=? WHERE task_id=? AND node=?",
            (now, task_id, node),
        )

    def _timeout_stop_pending(
        self, db, company, task_id, node, attempt_id, lease_token
    ) -> dict[str, Any]:
        now = _now()
        message = "无进展超时，等待确认旧进程已停止"
        db.execute(
            "UPDATE rd_tasks SET blocked_reason=?,updated=? WHERE id=?",
            (message, now, task_id),
        )
        self._event(
            db,
            task_id,
            "timeout_stop_pending",
            {"message": message},
            node=node,
            attempt_id=attempt_id,
            lease_token=lease_token,
        )
        return self._task_dict(db, self._task_row(db, company, task_id))

    @staticmethod
    def _finish_inputs(status: str, lease_token: int | None, lease: Any) -> int | None:
        if status not in {"succeeded", "failed", "skipped", "cancelled"}:
            raise ValueError("尝试结果无效")
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        return lease_token if lease_token is not None else supplied_token

    def _finish_guards(self, db, task_id, attempt_id, lease_token, outcome, status):
        attempt = db.execute(
            "SELECT * FROM rd_attempts WHERE task_id=? AND id=?", (task_id, attempt_id)
        ).fetchone()
        if not attempt:
            raise KeyError("尝试不存在")
        if attempt["status"] != "running":
            raise ConflictError("尝试已经结束")
        if attempt["lease_token"] != lease_token:
            raise ConflictError("尝试租约围栏令牌已失效")
        if outcome == "timeout" and status != "failed":
            raise ValueError("超时须记录为失败")
        if (
            attempt["node"] == "checks"
            and status == "failed"
            and outcome not in {"verdict_failed", "infrastructure_failure", "timeout"}
        ):
            raise ValueError("固定检查失败须区分验收未通过、执行故障或超时")
        return attempt

    def _managed_infra_retry(self, db, task, node, status, outcome, now):
        if (
            status == "failed"
            and node in {"validate", "repository", "environment", "execute", "checks"}
            and outcome != "verdict_failed"
            and task["source"] == "requirement"
        ):
            from .requirements import consume_infra_retry

            return consume_infra_retry(db, task["id"], now)
        return None

    def _timeout_recovery(
        self, db, company, task_id, node, error, now, lease_token
    ) -> dict[str, Any]:
        message = "旧进程已停止。该节点的超时恢复规则待确认，请人工处理。"
        db.execute(
            "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node=?",
            (now, task_id, node),
        )
        self._open_human(
            db,
            task_id,
            node,
            "timeout",
            node,
            now,
            {"message": message, "error": error},
            lease_token=lease_token,
        )
        return self._task_dict(db, self._task_row(db, company, task_id))

    def _cleanup_failed(
        self, db, company, task_id, node, error, now, lease_token
    ) -> dict[str, Any]:
        db.execute(
            "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node='cleanup'",
            (now, task_id),
        )
        self._open_human(
            db,
            task_id,
            node,
            "cleanup_failed",
            node,
            now,
            {"error": error},
            lease_token=lease_token,
        )
        return self._task_dict(db, self._task_row(db, company, task_id))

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
    ) -> dict[str, Any]:
        lease_token = self._finish_inputs(status, lease_token, lease)
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            attempt = self._finish_guards(db, task_id, attempt_id, lease_token, outcome, status)
            node = attempt["node"]
            if outcome == "timeout" and process_stopped is not True:
                return self._timeout_stop_pending(
                    db, company, task_id, node, attempt_id, lease_token
                )
            if task["status"] == "cancelling" and node != "cleanup" and status != "cancelled":
                # Cancellation wins over a late process result. Keep the
                # attempt history, but never queue a following node.
                status = "cancelled"
                error = error or "取消请求已生效"
            now = _now()
            db.execute(
                "UPDATE rd_attempts SET status=?,finished=?,error=? WHERE id=? AND status='running'",
                (status, now, _text(error, "error", required=False, limit=32_000), attempt_id),
            )
            self._event(
                db,
                task_id,
                "attempt_finished",
                {
                    "attempt_id": attempt_id,
                    "status": status,
                    "outcome": outcome,
                    "error": error,
                    "result": result,
                },
                node=node,
                attempt_id=attempt_id,
                lease_token=lease_token,
            )
            if node in {"delivery", "knowledge"}:
                db.execute(f"UPDATE rd_tasks SET {node}_status=? WHERE id=?", (status, task_id))
            managed_retry = self._managed_infra_retry(db, task, node, status, outcome, now)
            if status == "failed" and outcome == "timeout" and managed_retry is None:
                return self._timeout_recovery(db, company, task_id, node, error, now, lease_token)
            if node == "cleanup" and status in {"failed", "cancelled"}:
                return self._cleanup_failed(db, company, task_id, node, error, now, lease_token)
            if status == "succeeded" or status == "skipped":
                self._advance_after_success(db, task, task_id, node, status, now, lease_token)
            elif status == "cancelled":
                db.execute(
                    "UPDATE rd_nodes SET status='cancelled',updated=? WHERE task_id=? AND node=?",
                    (now, task_id, node),
                )
                self._queue_node(db, task_id, "cleanup", now)
                db.execute(
                    "UPDATE rd_tasks SET status='cancelling',current_node='cleanup',terminal_status=COALESCE(terminal_status,'cancelled'),updated=? WHERE id=?",
                    (now, task_id),
                )
            else:
                self._fail_node(
                    db,
                    task,
                    attempt,
                    task_id,
                    node,
                    outcome,
                    error,
                    managed_retry,
                    now,
                    lease_token,
                )
            return self._task_dict(db, self._task_row(db, company, task_id))

    def _advance_after_success(self, db, task, task_id, node, status, now, lease_token) -> None:
        db.execute(
            "UPDATE rd_nodes SET status=?,updated=? WHERE task_id=? AND node=?",
            (status, now, task_id, node),
        )
        following = self._next_node(node)
        if following is None:
            terminal = task["terminal_status"] or (
                "cancelled" if task["status"] == "cancelling" and node == "cleanup" else "succeeded"
            )
            if terminal == "succeeded":
                changed = db.execute(
                    "UPDATE rd_nodes SET status='skipped',updated=? WHERE task_id=? AND node='human' AND status='not_started'",
                    (now, task_id),
                )
                if changed.rowcount:
                    self._event(
                        db,
                        task_id,
                        "node_skipped",
                        {"message": "本任务无需人工处理"},
                        node="human",
                        lease_token=lease_token,
                    )
            db.execute(
                "UPDATE rd_tasks SET status=?,current_node=?,updated=? WHERE id=?",
                (terminal, node, now, task_id),
            )
            return
        self._queue_node(db, task_id, following, now)
        db.execute(
            "UPDATE rd_tasks SET status='queued',current_node=?,updated=? WHERE id=?",
            (following, now, task_id),
        )
        self._event(
            db,
            task_id,
            "node_queued",
            {"node": following},
            node=following,
            lease_token=lease_token,
        )

    def _fail_node(
        self, db, task, attempt, task_id, node, outcome, error, managed_retry, now, lease_token
    ) -> None:
        nrow = db.execute(
            "SELECT * FROM rd_nodes WHERE task_id=? AND node=?", (task_id, node)
        ).fetchone()
        next_retry = int(nrow["retry_count"]) + 1
        snapshot = _loads(attempt["config_json"], {})
        settings = snapshot["platform"]
        limits = settings["node_retry_limits"] or {}
        allowed = limits.get(node, settings["retry_limit"])
        if node == "checks" and outcome == "verdict_failed":
            rework_limit = snapshot["effective"]["rework_limit"]
            next_rework = int(task["rework_used"]) + 1
            if next_rework <= rework_limit:
                db.execute(
                    "UPDATE rd_nodes SET status='failed',rework_count=rework_count+1,updated=? WHERE task_id=? AND node=?",
                    (now, task_id, node),
                )
                self._queue_node(db, task_id, "execute", now)
                db.execute(
                    "UPDATE rd_tasks SET status='queued',current_node='execute',rework_used=?,updated=? WHERE id=?",
                    (next_rework, now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "rework_queued",
                    {"from": "checks", "to": "execute", "rework_used": next_rework},
                    node="execute",
                    lease_token=lease_token,
                )
            else:
                db.execute(
                    "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node=?",
                    (now, task_id, node),
                )
                self._open_human(
                    db,
                    task_id,
                    "checks",
                    "rework_exhausted",
                    "checks",
                    now,
                    {"error": error},
                    lease_token=lease_token,
                )
            return
        if managed_retry is True or (managed_retry is None and next_retry <= allowed):
            db.execute(
                "UPDATE rd_nodes SET status='failed',retry_count=?,updated=? WHERE task_id=? AND node=?",
                (next_retry, now, task_id, node),
            )
            self._queue_node(db, task_id, node, now)
            db.execute(
                "UPDATE rd_tasks SET status='queued',retry_used=?,updated=? WHERE id=?",
                (int(task["retry_used"]) + 1, now, task_id),
            )
            self._event(
                db,
                task_id,
                "retry_queued",
                {"node": node, "retry_used": int(task["retry_used"]) + 1},
                node=node,
                lease_token=lease_token,
            )
        else:
            db.execute(
                "UPDATE rd_nodes SET status='failed',retry_count=?,updated=? WHERE task_id=? AND node=?",
                (next_retry, now, task_id, node),
            )
            self._open_human(
                db,
                task_id,
                node,
                "retry_exhausted",
                node,
                now,
                {"error": error},
                lease_token=lease_token,
            )

    def _open_human(
        self,
        db: sqlite3.Connection,
        task_id: str,
        node: str,
        kind: str,
        return_node: str,
        now: float,
        context: Any,
        *,
        lease_token: int | None = None,
    ) -> str:
        human_id = secrets.token_hex(12)
        db.execute(
            "INSERT INTO rd_human_tasks(id,task_id,node,kind,status,context_json,return_node,created,updated) VALUES(?,?,?,?,?,?,?,?,?)",
            (human_id, task_id, node, kind, "open", _json(context), return_node, now, now),
        )
        task_status = {"sql_feedback": "waiting_user", "missing_information": "waiting_info"}.get(
            kind, "waiting_approval"
        )
        db.execute(
            "UPDATE rd_tasks SET status=?,current_node='human',blocked_reason=?,updated=? WHERE id=?",
            (task_status, "等待人工处理：" + kind, now, task_id),
        )
        db.execute(
            "UPDATE rd_nodes SET status=?,entered=COALESCE(entered,?),updated=? WHERE task_id=? AND node='human'",
            (task_status, now, now, task_id),
        )
        self._event(
            db,
            task_id,
            "human_requested",
            {"human_id": human_id, "kind": kind, "return_node": return_node, "context": context},
            node="human",
            lease_token=lease_token,
        )
        return human_id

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
    ) -> dict[str, Any]:
        if return_node is not None and (return_node not in NODE_NAMES or return_node == "human"):
            raise ValueError("返回节点无效")
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            if task["status"] in {"cancelling", "cancelled", "succeeded", "failed"}:
                raise ConflictError("任务正在清理或已结束")
            if db.execute(
                "SELECT 1 FROM rd_attempts WHERE task_id=? AND status='running'", (task_id,)
            ).fetchone():
                raise ConflictError("请先结束当前尝试，再转人工")
            node = return_node or task["current_node"]
            existing = db.execute(
                "SELECT * FROM rd_human_tasks WHERE task_id=? AND status='open' ORDER BY created DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if existing:
                raise ConflictError("任务已有待处理人工单")
            human_id = self._open_human(
                db,
                task_id,
                task["current_node"],
                _text(kind, "人工单类型", limit=128),
                node,
                _now(),
                context,
                lease_token=lease_token,
            )
            row = db.execute("SELECT * FROM rd_human_tasks WHERE id=?", (human_id,)).fetchone()
        return self._human_dict(row)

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
    ) -> dict[str, Any]:
        """Atomically close a running attempt and open its human pause.

        This is the runner path for a manual intervention after checkpoint
        durability and process exit.  It deliberately does not queue a next
        node; the human decision later returns to ``return_node``.
        """
        if return_node is not None and (return_node not in NODE_NAMES or return_node == "human"):
            raise ValueError("返回节点无效")
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        with self._tx() as db:
            self._task_row(db, company, task_id)
            self._lease_guard(db, task_id, lease_token)
            attempt = db.execute(
                "SELECT * FROM rd_attempts WHERE task_id=? AND id=?", (task_id, attempt_id)
            ).fetchone()
            if not attempt or attempt["status"] != "running":
                raise ConflictError("尝试不在运行中")
            if attempt["lease_token"] != lease_token:
                raise ConflictError("尝试租约围栏令牌已失效")
            if db.execute(
                "SELECT 1 FROM rd_human_tasks WHERE task_id=? AND status='open'", (task_id,)
            ).fetchone():
                raise ConflictError("任务已有待处理人工单")
            now = _now()
            db.execute(
                "UPDATE rd_attempts SET status='paused',finished=?,error=? WHERE id=? AND status='running'",
                (now, _text(kind, "人工暂停类型", limit=128), attempt_id),
            )
            db.execute(
                "UPDATE rd_nodes SET status='waiting_user',updated=? WHERE task_id=? AND node=?",
                (now, task_id, attempt["node"]),
            )
            human_id = self._open_human(
                db,
                task_id,
                attempt["node"],
                _text(kind, "人工单类型", limit=128),
                return_node or attempt["node"],
                now,
                context,
                lease_token=lease_token,
            )
            self._event(
                db,
                task_id,
                "attempt_paused",
                {
                    "attempt_id": attempt_id,
                    "human_id": human_id,
                    "return_node": return_node or attempt["node"],
                },
                node=attempt["node"],
                attempt_id=attempt_id,
                lease_token=lease_token,
            )
            row = db.execute("SELECT * FROM rd_human_tasks WHERE id=?", (human_id,)).fetchone()
        return self._human_dict(row)

    @staticmethod
    def _human_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "node": row["node"],
            "kind": row["kind"],
            "status": row["status"],
            "context": _loads(row["context_json"], {}),
            "feedback": row["feedback"],
            "feedback_source": row["feedback_source"],
            "return_node": row["return_node"],
            "created": row["created"],
            "updated": row["updated"],
        }

    def _approve_tool_request(
        self, db: sqlite3.Connection, company: str, task: sqlite3.Row, human: sqlite3.Row
    ) -> dict[str, str] | None:
        context = _loads(human["context_json"], {})
        tool = context.get("tool") if isinstance(context, dict) else None
        operation = context.get("operation") if isinstance(context, dict) else None
        if not isinstance(tool, str) or not tool:
            return None
        if tool not in CANONICAL_TOOLS:
            # fail-closed parser errors use the generic execute fallback rather than
            # a grantable capability.  Resume may close the stale human task, but it
            # cannot widen the durable task scope; a still-unrecognized command will
            # be assessed again and paused again.
            return None
        settings = self._settings_dict(self._settings_row(db, company))
        if tool not in (settings.get("allowed_tools") or []):
            raise ValueError("该工具尚未加入平台授权，不能通过任务审批绕过")
        employee = self._employee_dict(self._employee_row(db, company, task["employee_id"]))
        overrides = _loads(task["overrides_json"], {})
        if not isinstance(overrides, dict):
            raise ValueError("任务覆盖配置无效")
        base = overrides.get("tools", employee.get("tools") or [])
        if not isinstance(base, list) or not all(isinstance(item, str) for item in base):
            raise ValueError("任务工具配置无效")
        tools = sorted(set(base) | {tool})
        operations = overrides.get("approved_operations", [])
        if not isinstance(operations, list) or not all(
            isinstance(item, str) for item in operations
        ):
            raise ValueError("任务工具审批配置无效")
        operation_text = operation if isinstance(operation, str) else ""
        if operation_text and not re.fullmatch(r"[a-z0-9]+:[a-z0-9-]{1,80}", operation_text):
            raise ValueError("审批上下文中的工具操作无效")
        approved_operations = sorted(
            set(operations) | ({operation_text} if operation_text else set())
        )
        if tools == sorted(set(base)) and approved_operations == sorted(set(operations)):
            return None
        overrides["tools"] = tools
        if approved_operations:
            overrides["approved_operations"] = approved_operations
        db.execute(
            "UPDATE rd_tasks SET overrides_json=?,updated=? WHERE id=?",
            (_json(overrides), _now(), task["id"]),
        )
        return {"tool": tool, "operation": operation_text}

    @staticmethod
    def _validate_decision(human: sqlite3.Row, decision: str, feedback: str, source: Any) -> None:
        if source not in (None, "user_feedback"):
            raise ValueError("SQL反馈来源必须是user_feedback")
        if (decision == "sql_executed" and human["kind"] != "sql_feedback") or (
            decision == "provide_info" and human["kind"] != "missing_information"
        ):
            raise ValueError("处理决定与人工单类型不匹配")
        if (
            decision != "reject"
            and human["kind"] in {"sql_feedback", "missing_information"}
            and not feedback
        ):
            raise ValueError("请填写用户反馈")
        if human["kind"] == "timeout" and decision == "approve":
            raise ValueError("请明确选择继续执行或拒绝")
        if human["kind"] in {"delivery_review", "knowledge_governance"} and decision not in {
            "approve",
            "reject",
        }:
            raise ValueError("请明确批准或拒绝当前人工单")

    def decide(
        self, company: str, task_id: str, human_id: str, actor: str, body: dict[str, Any]
    ) -> dict[str, Any]:
        _safe_actor(actor)
        if not isinstance(body, dict):
            raise ValueError("人工反馈必须是对象")
        decision = _text(body.get("decision"), "decision", limit=64)
        feedback = _text(body.get("feedback", ""), "feedback", required=False, limit=100_000)
        feedback_source = body.get("feedback_source")
        choices = {"approve", "resume", "provide_info", "sql_executed", "reject"}
        if decision not in choices:
            raise ValueError("无效的处理决定")
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            human = db.execute(
                "SELECT * FROM rd_human_tasks WHERE task_id=? AND id=?", (task_id, human_id)
            ).fetchone()
            if not human:
                raise KeyError("人工单不存在")
            if human["status"] != "open":
                raise ConflictError("人工单已经处理")
            if task["status"] in {"cancelling", "cancelled", "succeeded", "failed"}:
                raise ConflictError("任务已经取消或结束，不能接受迟到的人工反馈")
            self._validate_decision(human, decision, feedback, feedback_source)
            tool_approval = None
            if human["kind"] == "tool_approval" and decision in {"approve", "resume"}:
                tool_approval = self._approve_tool_request(db, company, task, human)
            feedback_source = "user_feedback" if feedback or decision == "sql_executed" else ""
            now = _now()
            db.execute(
                "UPDATE rd_human_tasks SET status=?,feedback=?,feedback_source=?,updated=? WHERE id=?",
                (
                    "rejected" if decision == "reject" else "accepted",
                    feedback,
                    feedback_source,
                    now,
                    human_id,
                ),
            )
            if decision != "reject":
                if tool_approval is not None:
                    self._event(
                        db,
                        task_id,
                        "tool_approval_granted",
                        tool_approval,
                        node="human",
                    )
                return_node = human["return_node"]
                db.execute(
                    "UPDATE rd_nodes SET status='succeeded',updated=? WHERE task_id=? AND node='human'",
                    (now, task_id),
                )
                self._queue_node(db, task_id, return_node, now)
                db.execute(
                    "UPDATE rd_tasks SET status='queued',current_node=?,blocked_reason='',updated=? WHERE id=?",
                    (return_node, now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "human_decided",
                    {
                        "human_id": human_id,
                        "actor": actor,
                        "decision": decision,
                        "feedback_source": feedback_source,
                        "return_node": return_node,
                    },
                    node="human",
                )
            else:
                db.execute(
                    "UPDATE rd_nodes SET status='failed',updated=? WHERE task_id=? AND node='human'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE rd_tasks SET status='cancelling',current_node='cleanup',terminal_status='failed',blocked_reason=?,updated=? WHERE id=?",
                    ("人工处理拒绝，正在清理", now, task_id),
                )
                self._queue_node(db, task_id, "cleanup", now)
                self._event(
                    db,
                    task_id,
                    "human_rejected",
                    {
                        "human_id": human_id,
                        "actor": actor,
                        "decision": decision,
                        "feedback_source": feedback_source,
                    },
                    node="human",
                )
            return self._task_dict(db, self._task_row(db, company, task_id))

    def cancel(
        self,
        company: str,
        task_id: str,
        actor: str,
        *,
        lease_token: int | None = None,
        lease: Any = None,
    ) -> dict[str, Any]:
        _safe_actor(actor)
        supplied_token = _lease_token(lease)
        if lease_token is not None and supplied_token is not None and lease_token != supplied_token:
            raise ConflictError("租约围栏令牌不一致")
        lease_token = lease_token if lease_token is not None else supplied_token
        with self._tx() as db:
            task = self._task_row(db, company, task_id)
            # Cancellation is a user control action and is therefore allowed
            # without a runner token.  A worker-supplied stale token must not
            # be allowed to win a control race, however.
            current_lease = db.execute(
                "SELECT * FROM rd_leases WHERE task_id=?", (task_id,)
            ).fetchone()
            if lease_token is not None:
                self._lease_guard(db, task_id, lease_token)
            if task["status"] in {"succeeded", "failed", "cancelling", "cancelled"}:
                return self._task_dict(db, task)
            now = _now()
            db.execute(
                "UPDATE rd_tasks SET status='cancelling',current_node='cleanup',terminal_status='cancelled',blocked_reason='用户请求取消',updated=? WHERE id=?",
                (now, task_id),
            )
            db.execute(
                "UPDATE rd_nodes SET status=CASE WHEN status='running' THEN 'cancelling' ELSE 'cancelled' END,updated=? WHERE task_id=? AND status IN ('queued','running','waiting_approval','waiting_user','waiting_info') AND node!='cleanup'",
                (now, task_id),
            )
            db.execute(
                "UPDATE rd_human_tasks SET status='cancelled',updated=? WHERE task_id=? AND status='open'",
                (now, task_id),
            )
            if current_lease is not None and current_lease["status"] == "active":
                db.execute(
                    "UPDATE rd_leases SET status='cancelling',quarantine_reason=NULL WHERE task_id=?",
                    (task_id,),
                )
                lease_token = current_lease["fencing_token"]
            self._event(
                db,
                task_id,
                "cancel_requested",
                {"actor": actor},
                node="cleanup",
                lease_token=lease_token,
            )
            if not db.execute(
                "SELECT 1 FROM rd_attempts WHERE task_id=? LIMIT 1", (task_id,)
            ).fetchone():
                reason = "任务还未进入执行，无需清理执行环境"
                db.execute(
                    "UPDATE rd_nodes SET status='skipped',updated=? WHERE task_id=? AND node='cleanup'",
                    (now, task_id),
                )
                db.execute(
                    "UPDATE rd_tasks SET status='cancelled',blocked_reason=?,updated=? WHERE id=?",
                    (reason, now, task_id),
                )
                self._event(
                    db,
                    task_id,
                    "node_skipped",
                    {"message": reason},
                    node="cleanup",
                    lease_token=lease_token,
                )
            elif not db.execute(
                "SELECT 1 FROM rd_attempts WHERE task_id=? AND node='cleanup' AND status='running'",
                (task_id,),
            ).fetchone():
                self._queue_node(db, task_id, "cleanup", now)
            return self._task_dict(db, self._task_row(db, company, task_id))

    # ---------- read-only trace ----------

    def timeline(
        self, company: str, task_id: str, after: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        if isinstance(after, bool) or not isinstance(after, int) or after < 0:
            raise ValueError("事件游标无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("事件分页大小无效")
        with self._db() as db:
            self._task_row(db, company, task_id)
            rows = db.execute(
                "SELECT * FROM rd_events WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?",
                (task_id, after, limit),
            ).fetchall()
            latest = int(
                db.execute(
                    "SELECT COALESCE(MAX(seq),0) FROM rd_events WHERE task_id=?", (task_id,)
                ).fetchone()[0]
            )
        return {
            "events": [
                {
                    "seq": row["seq"],
                    "task_id": row["task_id"],
                    "node": row["node"],
                    "attempt_id": row["attempt_id"],
                    "kind": row["kind"],
                    "payload": _loads(row["payload_json"], {}),
                    "lease_token": row["lease_token"],
                    "at": row["at"],
                }
                for row in rows
            ],
            "after": after,
            "next": int(rows[-1]["seq"]) if rows else after,
            "latest": latest,
        }
