"""Durable requirement coordination in the existing research database."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from . import requirement_contract as contract
from .execution_plans import (
    canonical_plan_json,
    execution_plan_hash,
    legacy_execution_plan,
    parallelism_width,
    topological_order,
    validate_executable_plan,
    validate_execution_plan,
)
from .storage import ConflictError, RdStore, _identifier, _json, _loads, _text

TERMINAL = ("ARCHIVED", "EXPIRED", "CANCELED")
APPROVAL_SECONDS = 7 * 86400


def migrate_requirements(db: sqlite3.Connection) -> None:
    statements = (
        """CREATE TABLE IF NOT EXISTS rd_repository_initializations (
            identity TEXT PRIMARY KEY, token TEXT NOT NULL, expires REAL NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS rd_workspaces (
            id TEXT PRIMARY KEY, company TEXT NOT NULL, name TEXT NOT NULL, created REAL NOT NULL,
            UNIQUE(company, name))""",
        """CREATE TABLE IF NOT EXISTS rd_repositories (
            id TEXT PRIMARY KEY, identity TEXT NOT NULL, workspace_id TEXT NOT NULL REFERENCES rd_workspaces(id),
            project_id TEXT NOT NULL, remote TEXT NOT NULL, branch TEXT NOT NULL, head_sha TEXT NOT NULL,
            initialized INTEGER NOT NULL, summary TEXT NOT NULL, UNIQUE(workspace_id, identity))""",
        """CREATE TABLE IF NOT EXISTS rd_requirements (
            id TEXT PRIMARY KEY, company TEXT NOT NULL, repo_id TEXT NOT NULL REFERENCES rd_repositories(id),
            identity TEXT NOT NULL, employee_id TEXT NOT NULL REFERENCES rd_employees(id),
            actor TEXT NOT NULL, request_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
            objective TEXT NOT NULL, mode TEXT NOT NULL, skip_pm INTEGER NOT NULL, base_sha TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, manifest TEXT,
            protected TEXT NOT NULL, questions TEXT NOT NULL DEFAULT '[]', inputs TEXT NOT NULL DEFAULT '{}',
            deadline REAL, pm_token TEXT, pm_until REAL, pm_failures INTEGER NOT NULL DEFAULT 0,
            reason TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
            UNIQUE(company, request_id))""",
        """CREATE UNIQUE INDEX IF NOT EXISTS rd_requirement_repo_lock ON rd_requirements(identity)
            WHERE status NOT IN ('ARCHIVED','EXPIRED','CANCELED')""",
        """CREATE TABLE IF NOT EXISTS rd_work_orders (
            id TEXT PRIMARY KEY, req_id TEXT NOT NULL REFERENCES rd_requirements(id), revision INTEGER NOT NULL,
            kind TEXT NOT NULL, dependency TEXT REFERENCES rd_work_orders(id), status TEXT NOT NULL,
            task_id TEXT UNIQUE REFERENCES rd_tasks(id), base_sha TEXT, delivered_sha TEXT, report_id TEXT,
            repro TEXT, conflict TEXT, retry_count INTEGER NOT NULL DEFAULT 0, infra_retry_count INTEGER NOT NULL DEFAULT 0,
            UNIQUE(req_id, revision, kind))""",
        """CREATE TABLE IF NOT EXISTS rd_verification_runs (
            id TEXT PRIMARY KEY, work_order_id TEXT NOT NULL REFERENCES rd_work_orders(id),
            attempt_id TEXT NOT NULL REFERENCES rd_attempts(id), task_id TEXT NOT NULL REFERENCES rd_tasks(id),
            sha TEXT NOT NULL, image TEXT NOT NULL, status TEXT NOT NULL, report TEXT, category TEXT,
            container_id TEXT, created REAL NOT NULL, finished REAL)""",
        """CREATE INDEX IF NOT EXISTS rd_verification_round
            ON rd_verification_runs(work_order_id, sha, created)""",
    )
    for statement in statements:
        db.execute(statement)


def consume_infra_retry(db: sqlite3.Connection, task_id: str, now: float) -> bool | None:
    order = db.execute(
        "SELECT id,req_id,infra_retry_count FROM rd_work_orders WHERE task_id=?", (task_id,)
    ).fetchone()
    if order is None:
        return None
    db.execute(
        "UPDATE rd_verification_runs SET status='FAILED',category='INFRA_ERROR',container_id=NULL,finished=? WHERE task_id=? AND status='RUNNING'",
        (now, task_id),
    )
    if order["infra_retry_count"] < 2:
        db.execute(
            "UPDATE rd_work_orders SET infra_retry_count=infra_retry_count+1 WHERE id=?",
            (order["id"],),
        )
        return True
    db.execute("UPDATE rd_work_orders SET status='BLOCKED' WHERE id=?", (order["id"],))
    db.execute(
        """UPDATE rd_requirements SET status='ESCALATED_TO_HUMAN',reason='基础设施重试次数已用尽',updated=?
        WHERE id=? AND status IN ('DEV_IN_PROGRESS','QA_VERIFYING')""",
        (now, order["req_id"]),
    )
    return False


def write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class RequirementStore:
    def __init__(self, store: RdStore, *, clock: Callable[[], float] = time.time):
        self.store, self.clock = store, clock
        self.root = store.root / "requirements"
        self.merge_check_ssh_command: str | None = None

    def folder(self, req_id: str) -> Path:
        return self.root / _identifier(req_id, "需求编号")

    @contextlib.contextmanager
    def initializing(self, identity: str):
        token = secrets.token_hex(16)
        with self.store._tx() as db:
            now = self.clock()
            db.execute("DELETE FROM rd_repository_initializations WHERE expires<=?", (now,))
            if not db.execute(
                "INSERT OR IGNORE INTO rd_repository_initializations VALUES(?,?,?)",
                (identity, token, now + 900),
            ).rowcount:
                raise ConflictError("仓库正在绑定或初始化，请稍后刷新")
        try:
            yield
        finally:
            with self.store._tx() as db:
                db.execute(
                    "DELETE FROM rd_repository_initializations WHERE identity=? AND token=?",
                    (identity, token),
                )

    def bind(
        self,
        company: str,
        name: str,
        project_id: str,
        identity: str,
        remote: str,
        branch: str,
        sha: str,
        summary: dict[str, Any],
        *,
        initialized: bool,
    ) -> dict[str, Any]:
        name = _text(name, "业务域", limit=60)
        with self.store._tx() as db:
            db.execute(
                "INSERT OR IGNORE INTO rd_workspaces VALUES(?,?,?,?)",
                (secrets.token_hex(16), company, name, self.clock()),
            )
            workspace = db.execute(
                "SELECT id FROM rd_workspaces WHERE company=? AND name=?", (company, name)
            ).fetchone()[0]
            db.execute(
                """INSERT INTO rd_repositories VALUES(?,?,?,?,?,?,?,?,?)
                ON CONFLICT(workspace_id,identity) DO UPDATE SET project_id=excluded.project_id,remote=excluded.remote,
                branch=excluded.branch,head_sha=excluded.head_sha,summary=excluded.summary,
                initialized=MAX(rd_repositories.initialized,excluded.initialized)""",
                (
                    secrets.token_hex(16),
                    identity,
                    workspace,
                    project_id,
                    remote,
                    branch,
                    sha,
                    int(initialized),
                    _json(summary),
                ),
            )
            row = db.execute(
                "SELECT * FROM rd_repositories WHERE workspace_id=? AND identity=?",
                (workspace, identity),
            ).fetchone()
        return self._repository(row, name)

    @staticmethod
    def _repository(row: sqlite3.Row, name: str) -> dict[str, Any]:
        return {
            **{key: row[key] for key in ("id", "workspace_id", "project_id", "branch", "head_sha")},
            "workspace": name,
            "is_bootstrapped": bool(row["initialized"]),
            "capability_summary": _loads(row["summary"], {}),
        }

    def repositories(self, company: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                self._repository(row, row["name"])
                for row in db.execute(
                    """SELECT r.*, w.name FROM rd_repositories r JOIN rd_workspaces w ON w.id=r.workspace_id
                WHERE w.company=? ORDER BY w.name,r.project_id""",
                    (company,),
                )
            ]

    def refresh_repository(
        self, company: str, repo_id: str, sha: str, summary: dict[str, Any]
    ) -> None:
        """Advance only the recorded head and summary; binding, branch and project stay unchanged."""
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Git 提交编号无效")
        with self.store._tx() as db:
            cursor = db.execute(
                """UPDATE rd_repositories SET head_sha=?,summary=? WHERE id=? AND EXISTS(
                SELECT 1 FROM rd_workspaces w WHERE w.id=rd_repositories.workspace_id AND w.company=?)""",
                (sha, _json(summary), repo_id, company),
            )
            if not cursor.rowcount:
                raise KeyError(repo_id)

    def archived_specs(self, company: str, project_id: str, *, limit: int = 5) -> list[str]:
        with self.store._db() as db:
            rows = db.execute(
                """SELECT q.id,q.manifest FROM rd_requirements q JOIN rd_repositories r ON r.id=q.repo_id
                WHERE q.company=? AND r.project_id=? AND q.status='ARCHIVED' AND q.manifest IS NOT NULL
                ORDER BY q.updated DESC,q.id LIMIT ?""",
                (company, project_id, limit),
            ).fetchall()
        specs = []
        for row in rows:
            try:
                specs.append(self.public(row)[:4000])
            except OSError:
                continue
        return specs

    def verification_runs(self, company: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            rows = db.execute(
                """SELECT v.id,v.sha,v.image,v.status,v.category,v.created,v.finished,v.report,
                q.id AS req_id,q.objective,r.project_id FROM rd_verification_runs v
                JOIN rd_work_orders o ON o.id=v.work_order_id
                JOIN rd_requirements q ON q.id=o.req_id
                JOIN rd_repositories r ON r.id=q.repo_id
                WHERE q.company=? ORDER BY v.created DESC,v.id LIMIT 100""",
                (company,),
            ).fetchall()
        runs = []
        for row in rows:
            item = {
                key: row[key]
                for key in ("id", "sha", "image", "status", "category", "created", "finished")
            }
            item.update(
                req_id=row["req_id"], objective=row["objective"], project_id=row["project_id"]
            )
            verdicts: list[dict[str, Any]] = []
            if row["report"]:
                try:
                    report = json.loads((self.folder(row["req_id"]) / row["report"]).read_bytes())
                    verdicts = scenario_verdicts(report)
                except (OSError, ValueError):
                    verdicts = []
            item["scenarios"] = verdicts
            runs.append(item)
        return runs

    def spec_for(self, company: str, req_id: str) -> str:
        with self.store._db() as db:
            row = self._req(db, company, req_id)
        return self.public(row)

    def active_requirements(self, company: str, project_id: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT q.id,q.objective,q.status,q.revision,q.updated FROM rd_requirements q
                    JOIN rd_repositories r ON r.id=q.repo_id
                    WHERE q.company=? AND r.project_id=? AND q.status NOT IN (?,?,?)
                    ORDER BY q.updated DESC,q.id LIMIT 20""",
                    (company, project_id, *TERMINAL),
                )
            ]

    def _req(self, db: sqlite3.Connection, company: str, req_id: str) -> sqlite3.Row:
        row = db.execute(
            """SELECT q.*, r.project_id, r.branch, r.remote, r.summary, r.workspace_id FROM rd_requirements q
            JOIN rd_repositories r ON r.id=q.repo_id WHERE q.company=? AND q.id=?""",
            (company, req_id),
        ).fetchone()
        if row is None:
            raise KeyError(req_id)
        return cast(sqlite3.Row, row)

    def list_requirements(self, company: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT q.id,q.status,q.objective,q.mode,q.revision,q.updated,
                q.repo_id,r.project_id FROM rd_requirements q JOIN rd_repositories r ON r.id=q.repo_id
                WHERE q.company=? ORDER BY q.updated DESC,q.id LIMIT 200""",
                    (company,),
                )
            ]

    def _execution_plan_detail(
        self, db: sqlite3.Connection, company: str, req_id: str, revision: int
    ) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT * FROM rd_execution_plans WHERE company=? AND req_id=? AND revision=?",
            (company, req_id, revision),
        ).fetchone()
        if row is None:
            return None
        return self._execution_plan_from_row(db, row)

    def detail(self, company: str, req_id: str) -> dict[str, Any]:
        with self.store._db() as db:
            row = self._req(db, company, req_id)
            result = {
                key: row[key]
                for key in (
                    "id",
                    "status",
                    "objective",
                    "mode",
                    "revision",
                    "repo_id",
                    "project_id",
                    "employee_id",
                    "actor",
                    "deadline",
                    "reason",
                    "created",
                    "updated",
                )
            }
            result.update(skip_pm=bool(row["skip_pm"]), questions=_loads(row["questions"], []))
            result["branch"] = self.delivery_ref(req_id).removeprefix("refs/heads/")
            orders = db.execute(
                "SELECT * FROM rd_work_orders WHERE req_id=? ORDER BY revision, rowid", (req_id,)
            ).fetchall()
            result["orders"] = [
                {
                    key: order[key]
                    for key in (
                        "id",
                        "kind",
                        "dependency",
                        "plan_item_key",
                        "executor",
                        "task_id",
                        "revision",
                        "status",
                        "base_sha",
                        "delivered_sha",
                        "retry_count",
                        "infra_retry_count",
                    )
                }
                for order in orders
            ]
            result["execution_plan"] = self._execution_plan_detail(
                db, company, req_id, row["revision"]
            )
            result["merge_arbitrations"] = [
                self._merge_arbitration_dict(item)
                for item in db.execute(
                    """SELECT * FROM rd_merge_arbitrations
                    WHERE company=? AND req_id=? AND revision=? ORDER BY created""",
                    (company, req_id, row["revision"]),
                )
            ]
            result["reports"] = [
                dict(report)
                for report in db.execute(
                    """SELECT v.id, v.work_order_id, v.sha, v.status,
                v.category, v.created, v.finished FROM rd_verification_runs v JOIN rd_work_orders o ON o.id=v.work_order_id
                WHERE o.req_id=? ORDER BY v.rowid""",
                    (req_id,),
                )
            ]
            result["pull_requests"] = [
                {
                    key: pr[key]
                    for key in (
                        "task_id",
                        "provider",
                        "number",
                        "url",
                        "state",
                        "base_branch",
                        "head_branch",
                        "head_sha",
                        "last_error",
                        "last_sync",
                    )
                }
                for pr in db.execute(
                    """SELECT task_id,provider,number,url,state,base_branch,head_branch,head_sha,
                    last_error,last_sync FROM rd_pull_requests
                    WHERE company=? AND requirement_id=? ORDER BY created""",
                    (company, req_id),
                )
            ]
            result["spec"] = self.public(row) if row["manifest"] else None
            result["delivery_approval"] = None
            if row["status"] == "AWAITING_DELIVERY_APPROVAL":
                decision = db.execute(
                    """SELECT h.id,h.task_id,h.kind FROM rd_human_tasks h JOIN rd_work_orders o ON o.task_id=h.task_id
                    WHERE o.req_id=? AND o.revision=? AND h.return_node='delivery' AND h.status='open'
                    AND h.kind IN ('delivery_review','delivery_reconcile','reconcile_required')""",
                    (req_id, row["revision"]),
                ).fetchone()
                result["delivery_approval"] = dict(decision) if decision else None
            return result

    @staticmethod
    def delivery_ref(req_id: str) -> str:
        return f"refs/heads/rd/requirement/{req_id}"

    def create(
        self, company: str, actor: str, body: dict[str, Any], authorize: Callable[[str], bool]
    ) -> dict[str, Any]:
        request_id = _identifier(body.get("request_id"), "请求编号")
        repo_id = _identifier(body.get("repo_id"), "仓库编号")
        employee_id = _identifier(body.get("employee_id"), "员工编号")
        objective = _text(body.get("objective"), "需求目标", limit=8000)
        skip_pm = body.get("skip_pm", False)
        if type(skip_pm) is not bool:
            raise ValueError("快速通道选项格式无效")
        protected = contract.protected_paths(body.get("protected_paths", []))
        cases = (
            contract.scenarios(body.get("scenarios")) if skip_pm or body.get("scenarios") else []
        )
        fingerprint = _json(
            dict(
                repo_id=repo_id,
                employee_id=employee_id,
                objective=objective,
                skip_pm=skip_pm,
                protected=protected,
                cases=cases,
            )
        )
        now = self.clock()
        with self.store._tx() as db:
            repo = db.execute(
                """SELECT r.* FROM rd_repositories r JOIN rd_workspaces w ON w.id=r.workspace_id
                WHERE r.id=? AND w.company=?""",
                (repo_id, company),
            ).fetchone()
            employee = self.store._employee_row(db, company, employee_id)
            if (
                repo is None
                or employee["project_id"] != repo["project_id"]
                or not authorize(repo["project_id"])
            ):
                raise PermissionError("仓库或研发员工未授权")
            old = db.execute(
                "SELECT * FROM rd_requirements WHERE company=? AND request_id=?",
                (company, request_id),
            ).fetchone()
            if old:
                if old["fingerprint"] != fingerprint or old["actor"] != actor:
                    raise ConflictError("需求请求编号已被使用")
                req_id = old["id"]
            else:
                occupied = db.execute(
                    "SELECT q.id,q.company FROM rd_requirements q WHERE identity=? AND status NOT IN (?,?,?)",
                    (repo["identity"], *TERMINAL),
                ).fetchone()
                if occupied:
                    detail = f"（{occupied['id']}）" if occupied["company"] == company else ""
                    raise ConflictError("仓库已有正在处理的需求" + detail)
                req_id = secrets.token_hex(16)
                summary = _loads(repo["summary"], {})
                mode = "EXISTING" if summary["source_count"] else "GREENFIELD"
                db.execute(
                    """INSERT INTO rd_requirements(id,company,repo_id,identity,employee_id,actor,request_id,
                    fingerprint,objective,mode,skip_pm,base_sha,status,protected,inputs,created,updated)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        req_id,
                        company,
                        repo_id,
                        repo["identity"],
                        employee_id,
                        actor,
                        request_id,
                        fingerprint,
                        objective,
                        mode,
                        int(skip_pm),
                        repo["head_sha"],
                        "DRAFT" if skip_pm else "PM_ANALYZING",
                        _json(protected),
                        _json({"scenarios": cases}),
                        now,
                        now,
                    ),
                )
                if skip_pm:
                    self._publish(db, self._req(db, company, req_id), cases, "", [])
        return self.detail(company, req_id)

    def _save_execution_plan_tx(
        self,
        db: sqlite3.Connection,
        company: str,
        req_id: str,
        revision: int,
        plan: dict[str, Any],
        *,
        planner: str,
        error: str = "",
    ) -> dict[str, Any]:
        digest = execution_plan_hash(plan)
        existing = db.execute(
            "SELECT * FROM rd_execution_plans WHERE req_id=? AND revision=?",
            (req_id, revision),
        ).fetchone()
        now = self.clock()
        if existing is not None:
            if existing["company"] != company:
                raise KeyError(req_id)
            if existing["plan_hash"] != digest:
                raise ConflictError("同一规格修订的执行计划不可变")
            return self._execution_plan_from_row(db, existing)
        plan_id = secrets.token_hex(16)
        db.execute(
            """INSERT INTO rd_execution_plans
            (id,company,req_id,revision,status,planner,plan_json,plan_hash,error,created,updated)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                plan_id,
                company,
                req_id,
                revision,
                "active",
                planner,
                canonical_plan_json(plan),
                digest,
                error,
                now,
                now,
            ),
        )
        order = topological_order(plan)
        positions = {key: index for index, key in enumerate(order)}
        for item in plan["items"]:
            db.execute(
                """INSERT INTO rd_execution_plan_items
                (id,plan_id,item_key,title,objective,executor,depends_json,write_scope_json,acceptance_json,ordinal)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    secrets.token_hex(16),
                    plan_id,
                    item["key"],
                    item["title"],
                    item["objective"],
                    item["executor"],
                    _json(item["depends_on"]),
                    _json(item["write_scope"]),
                    _json(item["acceptance"]),
                    positions[item["key"]],
                ),
            )
        row = db.execute("SELECT * FROM rd_execution_plans WHERE id=?", (plan_id,)).fetchone()
        return self._execution_plan_from_row(db, row)

    def save_execution_plan(
        self,
        company: str,
        req_id: str,
        revision: int,
        value: dict[str, Any],
        *,
        planner: str = "execution-planner",
        valid_spec_ids: set[str] | None = None,
        protected: list[str] | None = None,
    ) -> dict[str, Any]:
        planner = _text(planner, "规划器", limit=80)
        plan = validate_execution_plan(value, valid_spec_ids=valid_spec_ids, protected=protected)
        with self.store._tx() as db:
            row = self._req(db, company, req_id)
            if revision != row["revision"]:
                raise ConflictError("执行计划必须绑定当前规格修订")
            return self._save_execution_plan_tx(
                db, company, req_id, revision, plan, planner=planner
            )

    def _execution_plan_from_row(self, db: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        items = [
            {
                "id": item["id"],
                "key": item["item_key"],
                "title": item["title"],
                "objective": item["objective"],
                "executor": item["executor"],
                "depends_on": _loads(item["depends_json"], []),
                "write_scope": _loads(item["write_scope_json"], []),
                "acceptance": _loads(item["acceptance_json"], []),
                "ordinal": item["ordinal"],
            }
            for item in db.execute(
                "SELECT * FROM rd_execution_plan_items WHERE plan_id=? ORDER BY ordinal,item_key",
                (row["id"],),
            )
        ]
        plan = {
            "schema_version": 1,
            "summary": _loads(row["plan_json"], {}).get("summary", ""),
            "items": [
                {
                    key: item[key]
                    for key in (
                        "key",
                        "title",
                        "objective",
                        "executor",
                        "depends_on",
                        "write_scope",
                        "acceptance",
                    )
                }
                for item in sorted(items, key=lambda entry: entry["ordinal"])
            ],
        }
        return {
            "id": row["id"],
            "req_id": row["req_id"],
            "revision": row["revision"],
            "status": row["status"],
            "planner": row["planner"],
            "hash": row["plan_hash"],
            "error": row["error"],
            "created": row["created"],
            "updated": row["updated"],
            "summary": plan["summary"],
            "items": items,
            "topological_order": topological_order(plan),
            "parallelism_width": parallelism_width(plan),
        }

    def execution_plan(
        self, company: str, req_id: str, revision: int | None = None
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM rd_execution_plans WHERE company=? AND req_id=?"
        params: list[Any] = [company, req_id]
        if revision is not None:
            sql += " AND revision=?"
            params.append(revision)
        sql += " ORDER BY revision DESC LIMIT 1"
        with self.store._db() as db:
            row = db.execute(sql, params).fetchone()
            if row is None:
                return None
            return self._execution_plan_from_row(db, row)

    def _publish(
        self,
        db: sqlite3.Connection,
        row: sqlite3.Row,
        cases: list[dict[str, Any]],
        text: str,
        answers: list[dict[str, Any]],
        execution_plan: dict[str, Any] | None = None,
        *,
        planner: str = "legacy-fixed-workflow",
        plan_error: str = "",
    ) -> None:
        revision = row["revision"] + 1
        if revision > 3:
            raise ConflictError("已达到规范修订上限")
        manifest = f"revision-{revision}-{secrets.token_hex(8)}"
        root = self.folder(row["id"]) / manifest
        resolved = "\n".join(
            f"- {answer['question']} → {answer.get('selected_label') or ''} {answer['free_text']}"
            for answer in answers
        )
        spec = ["# 需求规范", row["objective"], text, resolved, "## 验收条件"]
        spec.extend(f"- {case['spec_id']} {case['public_expectation']}" for case in cases)
        spec.append("## 保护路径")
        spec.extend(f"- `{path}`" for path in _loads(row["protected"], []))
        spec_bytes = "\n\n".join(spec).encode()
        write_bytes(root / "public" / "spec.md", spec_bytes)
        if row["mode"] == "GREENFIELD":
            write_bytes(
                root / "public" / "AGENTS.md",
                "# 项目约定\n\n按已批准的需求规范开发并执行项目检查。\n".encode(),
            )
        write_bytes(
            root / "private" / "holdout_scenarios.json",
            _json(dict(req_id=row["id"], spec_revision=revision, scenarios=cases)).encode(),
        )
        spec_ids = [case["spec_id"] for case in cases]
        protected = _loads(row["protected"], [])
        plan = validate_executable_plan(
            execution_plan or legacy_execution_plan(row["mode"], spec_ids),
            valid_spec_ids=set(spec_ids),
            protected=protected,
            require_bootstrap=row["mode"] == "GREENFIELD",
        )
        plan_record = self._save_execution_plan_tx(
            db,
            row["company"],
            row["id"],
            revision,
            plan,
            planner=planner,
            error=plan_error,
        )
        items = {item["key"]: item for item in plan_record["items"]}
        # Orders follow DAG depends_on readiness instead of a linear dependency chain:
        # roots start from the requirement base, dependents get their base materialized
        # at dispatch time (single parent delivered sha, or a merge integration commit).
        for key in plan_record["topological_order"]:
            item = items[key]
            order_id = secrets.token_hex(16)
            kind = (
                "BOOTSTRAP"
                if row["mode"] == "GREENFIELD" and key == "bootstrap"
                else key.upper().replace("-", "_")
            )
            db.execute(
                """INSERT INTO rd_work_orders
                (id,req_id,revision,kind,dependency,status,base_sha,plan_item_key,executor)
                VALUES(?,?,?,?,NULL,'QUEUED',?,?,?)""",
                (
                    order_id,
                    row["id"],
                    revision,
                    kind,
                    row["base_sha"] if not item["depends_on"] else None,
                    key,
                    item["executor"],
                ),
            )
        db.execute(
            """UPDATE rd_requirements SET revision=?,manifest=?,status='SPEC_APPROVED',deadline=NULL,
            inputs='{}',pm_token=NULL,pm_until=NULL,pm_failures=0,reason='',updated=? WHERE id=?""",
            (revision, manifest, self.clock(), row["id"]),
        )

    @staticmethod
    def _merge_arbitration_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "company": row["company"],
            "req_id": row["req_id"],
            "revision": row["revision"],
            "fingerprint": row["fingerprint"],
            "inputs": _loads(row["inputs_json"], []),
            "status": row["status"],
            "merge_sha": row["merge_sha"],
            "outcome": _loads(row["outcome_json"], {}),
            "created": row["created"],
            "updated": row["updated"],
        }

    def merge_arbitration(
        self, company: str, req_id: str, revision: int, fingerprint: str
    ) -> dict[str, Any] | None:
        with self.store._db() as db:
            row = db.execute(
                """SELECT * FROM rd_merge_arbitrations
                WHERE company=? AND req_id=? AND revision=? AND fingerprint=?""",
                (company, req_id, revision, fingerprint),
            ).fetchone()
            return self._merge_arbitration_dict(row) if row is not None else None

    def record_merge_arbitration(
        self,
        company: str,
        req_id: str,
        revision: int,
        fingerprint: str,
        inputs: list[dict[str, Any]],
        status: str,
        merge_sha: str,
        outcome: dict[str, Any],
    ) -> dict[str, Any]:
        if status not in {"merged", "scope_violation", "write_overlap", "conflict"}:
            raise ValueError("合并仲裁状态无效")
        now = self.clock()
        with self.store._tx() as db:
            requirement = self._req(db, company, req_id)
            if requirement["revision"] != revision:
                raise ConflictError("合并仲裁必须绑定当前规格修订")
            db.execute(
                """INSERT OR IGNORE INTO rd_merge_arbitrations
                (id,company,req_id,revision,fingerprint,inputs_json,status,merge_sha,outcome_json,created,updated)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    secrets.token_hex(16),
                    company,
                    req_id,
                    revision,
                    fingerprint,
                    _json(inputs),
                    status,
                    merge_sha,
                    _json(outcome),
                    now,
                    now,
                ),
            )
            row = db.execute(
                """SELECT * FROM rd_merge_arbitrations
                WHERE company=? AND req_id=? AND revision=? AND fingerprint=?""",
                (company, req_id, revision, fingerprint),
            ).fetchone()
            if row is None:
                raise ConflictError("合并仲裁结果未能持久化")
            result = self._merge_arbitration_dict(row)
            if result["inputs"] != inputs:
                raise ConflictError("合并仲裁输入指纹冲突")
            return result

    def dependency_merge_inputs(
        self, company: str, req_id: str, revision: int, item_key: str
    ) -> list[dict[str, Any]]:
        """Read verified upstream commits and declared scopes for one plan item."""
        with self.store._db() as db:
            requirement = self._req(db, company, req_id)
            if requirement["revision"] != revision:
                raise ConflictError("合并输入必须绑定当前规格修订")
            target = db.execute(
                """SELECT i.depends_json FROM rd_execution_plan_items i
                JOIN rd_execution_plans p ON p.id=i.plan_id
                WHERE p.company=? AND p.req_id=? AND p.revision=? AND i.item_key=?""",
                (company, req_id, revision, item_key),
            ).fetchone()
            if target is None:
                raise KeyError(item_key)
            dependencies = _loads(target["depends_json"], [])
            rows = []
            for dependency in dependencies:
                plan_item = db.execute(
                    """SELECT i.write_scope_json FROM rd_execution_plan_items i
                    JOIN rd_execution_plans p ON p.id=i.plan_id
                    WHERE p.company=? AND p.req_id=? AND p.revision=? AND i.item_key=?""",
                    (company, req_id, revision, dependency),
                ).fetchone()
                order = db.execute(
                    """SELECT status,delivered_sha FROM rd_work_orders
                    WHERE req_id=? AND revision=? AND plan_item_key=?""",
                    (req_id, revision, dependency),
                ).fetchone()
                if plan_item is None or order is None:
                    raise ConflictError("执行计划上游缺少对应工单")
                if order["status"] != "VERIFIED" or not order["delivered_sha"]:
                    raise ConflictError("执行计划上游尚未验收完成")
                rows.append(
                    {
                        "key": dependency,
                        "sha": order["delivered_sha"],
                        "write_scope": _loads(plan_item["write_scope_json"], []),
                    }
                )
            return sorted(rows, key=lambda item: item["key"])

    def public(self, row: sqlite3.Row | dict[str, Any]) -> str:
        row_columns = row.keys()
        req_id = str(row["req_id"] if "req_id" in row_columns else row["id"])
        manifest = str(row["manifest"])
        return (self.folder(req_id) / manifest / "public" / "spec.md").read_text(encoding="utf-8")

    def execution_prompt(self, order: dict[str, Any]) -> str:
        public = self.public(order)
        item_key = order.get("plan_item_key") or ""
        if not item_key:
            return public
        with self.store._db() as db:
            row = db.execute(
                """SELECT i.title,i.objective,i.write_scope_json,i.acceptance_json
                FROM rd_execution_plan_items i JOIN rd_execution_plans p ON p.id=i.plan_id
                WHERE p.req_id=? AND p.revision=? AND i.item_key=?""",
                (order["req_id"], order["revision"], item_key),
            ).fetchone()
        if row is None:
            return public
        scopes = "、".join(_loads(row["write_scope_json"], [])) or "未限定；不得修改保护路径"
        acceptance = "、".join(_loads(row["acceptance_json"], []))
        return (
            public
            + "\n\n## 当前执行子任务\n"
            + f"本子任务 `{item_key}`：{row['title']}\n\n"
            + f"目标：{row['objective']}\n\n"
            + f"写入范围：{scopes}\n\n"
            + f"主要验收：{acceptance}\n\n"
            + "先完成当前子任务；已批准规格仍是最高优先级，不要借本子任务扩大范围。"
        )

    def holdout(self, order: dict[str, Any]) -> list[dict[str, Any]]:
        path = (
            self.folder(order["req_id"]) / order["manifest"] / "private" / "holdout_scenarios.json"
        )
        value: list[dict[str, Any]] = json.loads(path.read_bytes())["scenarios"]
        item_key = order.get("plan_item_key") or ""
        if item_key:
            with self.store._db() as db:
                plan_row = db.execute(
                    "SELECT id FROM rd_execution_plans WHERE req_id=? AND revision=?",
                    (order["req_id"], order["revision"]),
                ).fetchone()
                item = (
                    db.execute(
                        "SELECT acceptance_json FROM rd_execution_plan_items WHERE plan_id=? AND item_key=?",
                        (plan_row["id"], item_key),
                    ).fetchone()
                    if plan_row
                    else None
                )
            if item is not None:
                with self.store._db() as db:
                    # The convergent leaf contains all integrated work, so only it runs
                    # the full regression; parallel branches verify their own SPEC-IDs.
                    final = (
                        db.execute(
                            """SELECT 1 FROM rd_execution_plan_items di, json_each(di.depends_json) d
                            WHERE di.plan_id=? AND d.value=? LIMIT 1""",
                            (plan_row["id"], item_key),
                        ).fetchone()
                        is None
                    )
                if final:
                    return value
                accepted = set(_loads(item["acceptance_json"], []))
                return [case for case in value if case["spec_id"] in accepted]
        return value

    def approve(self, company: str, req_id: str, body: dict[str, Any]) -> None:
        with self.store._tx() as db:
            row = self._req(db, company, req_id)
            if row["status"] != "AWAITING_HUMAN_APPROVAL" or row["deadline"] <= self.clock():
                raise ConflictError("当前需求未在有效审批期内")
            if body.get("revision") != row["revision"]:
                raise ConflictError("需求修订已变化，请重新读取")
            if row["skip_pm"]:
                cases = contract.scenarios(body.get("scenarios"))
                self._publish(
                    db,
                    row,
                    cases,
                    _text(body.get("notes", ""), "修订说明", required=False, limit=6000),
                    [],
                )
            else:
                confirmed = contract.answers(body.get("answers"), _loads(row["questions"], []))
                inputs = _loads(row["inputs"], {})
                inputs["answers"] = confirmed
                if body.get("scenarios"):
                    inputs["scenarios"] = contract.scenarios(body["scenarios"])
                db.execute(
                    """UPDATE rd_requirements SET status='PM_ANALYZING',deadline=NULL,inputs=?,
                    pm_failures=0,updated=? WHERE id=?""",
                    (_json(inputs), self.clock(), req_id),
                )

    def _merge_verification(self, company: str, req_id: str) -> dict[str, Any] | None:
        with self.store._db() as db:
            row = self._req(db, company, req_id)
            if row["status"] != "READY_FOR_MERGE":
                return None
            order = db.execute(
                """SELECT delivered_sha FROM rd_work_orders WHERE req_id=? AND revision=?
                AND delivered_sha IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
                (req_id, row["revision"]),
            ).fetchone()
            data = {
                "sha": (order["delivered_sha"] or "") if order else "",
                "remote": row["remote"],
                "branch": row["branch"],
                "project_id": row["project_id"],
            }
        from .requirement_git import verify_merge_ancestor

        return verify_merge_ancestor(
            self.store.root / "merge-checks",
            data["project_id"],
            data["remote"],
            data["branch"],
            data["sha"],
            ssh_command=self.merge_check_ssh_command,
        )

    def _archive_merged(self, db: sqlite3.Connection, row: sqlite3.Row, verification) -> None:
        req_id = row["id"]
        order = db.execute(
            """SELECT delivered_sha FROM rd_work_orders WHERE req_id=? AND revision=?
            AND delivered_sha IS NOT NULL ORDER BY rowid DESC LIMIT 1""",
            (req_id, row["revision"]),
        ).fetchone()
        now = self.clock()
        db.execute(
            """INSERT OR IGNORE INTO rd_profile_changes
            (id,company,project_id,source,source_id,sha,status,merge_verified,created,updated)
            VALUES(?,?,?,?,?,?,'pending',?,?,?)""",
            (
                secrets.token_hex(16),
                row["company"],
                row["project_id"],
                "requirement",
                req_id,
                (order["delivered_sha"] or "") if order else "",
                int(bool(verification and verification["verified"])),
                now,
                now,
            ),
        )
        if verification and verification["head_sha"]:
            db.execute(
                "UPDATE rd_repositories SET head_sha=? WHERE id=?",
                (verification["head_sha"], row["repo_id"]),
            )

    def archive_verified_merge(self, company: str, req_id: str) -> dict[str, Any]:
        verification = self._merge_verification(company, req_id)
        if not verification or not verification["verified"]:
            raise ConflictError("交付提交尚未确认进入目标分支，不能自动归档")
        with self.store._tx() as db:
            row = self._req(db, company, req_id)
            if row["status"] != "READY_FOR_MERGE":
                raise ConflictError("当前需求状态不支持自动合并归档")
            db.execute(
                "UPDATE rd_requirements SET status='ARCHIVED',deadline=NULL,updated=? WHERE id=?",
                (self.clock(), req_id),
            )
            self._archive_merged(db, row, verification)
        return verification

    def control(self, company: str, req_id: str, action: str) -> None:
        verification = (
            self._merge_verification(company, req_id) if action == "confirm-merge" else None
        )
        with self.store._tx() as db:
            row = self._req(db, company, req_id)
            status = row["status"]
            archived = False
            if action == "cancel" and status not in TERMINAL:
                status = "CANCELLING"
            elif action == "confirm-merge" and status == "READY_FOR_MERGE":
                status = "ARCHIVED"
                archived = True
            elif action == "resume" and status == "ESCALATED_TO_HUMAN" and row["revision"] < 3:
                self._revise(db, row, "人工请求重新确认需求")
                return
            else:
                raise ConflictError("当前需求状态不支持此操作")
            db.execute(
                "UPDATE rd_requirements SET status=?,deadline=NULL,updated=? WHERE id=?",
                (status, self.clock(), req_id),
            )
            if archived:
                self._archive_merged(db, row, verification)

    def _revise(self, db: sqlite3.Connection, row: sqlite3.Row, reason: str) -> None:
        status = (
            "ESCALATED_TO_HUMAN"
            if row["revision"] >= 3
            else ("AWAITING_HUMAN_APPROVAL" if row["skip_pm"] else "PM_ANALYZING")
        )
        db.execute(
            """UPDATE rd_requirements SET status=?,reason=?,questions='[]',inputs='{}',pm_token=NULL,
            pm_until=NULL,pm_failures=0,deadline=?,updated=? WHERE id=?""",
            (
                status,
                reason,
                self.clock() + APPROVAL_SECONDS if status == "AWAITING_HUMAN_APPROVAL" else None,
                self.clock(),
                row["id"],
            ),
        )

    def expire(self, company: str) -> None:
        with self.store._tx() as db:
            now = self.clock()
            db.execute(
                """UPDATE rd_requirements SET status='EXPIRED', reason='审批已过期', updated=?
                WHERE company=? AND status='AWAITING_HUMAN_APPROVAL' AND deadline<=?""",
                (now, company, now),
            )
            db.execute(
                """UPDATE rd_requirements SET status='CANCELED', updated=? WHERE company=? AND status='CANCELLING'
                AND NOT EXISTS(SELECT 1 FROM rd_work_orders o JOIN rd_tasks t ON t.id=o.task_id
                    WHERE o.req_id=rd_requirements.id AND (t.status NOT IN ('succeeded','failed','cancelled','skipped')
                        OR EXISTS(SELECT 1 FROM rd_leases l WHERE l.task_id=t.id AND l.status<>'released')))""",
                (now, company),
            )

    def claim_pm(self, company: str) -> dict[str, Any] | None:
        with self.store._tx() as db:
            now = self.clock()
            item = db.execute(
                """SELECT id FROM rd_requirements WHERE company=? AND status='PM_ANALYZING'
                AND (pm_until IS NULL OR pm_until<=?) ORDER BY updated,id LIMIT 1""",
                (company, now),
            ).fetchone()
            if item is None:
                return None
            token = secrets.token_hex(16)
            db.execute(
                "UPDATE rd_requirements SET pm_token=?,pm_until=? WHERE id=?",
                (token, now + 180, item["id"]),
            )
            return dict(self._req(db, company, item["id"]))

    def finish_pm(
        self,
        claim: dict[str, Any],
        result: dict[str, Any] | None,
        *,
        execution_plan: dict[str, Any] | None = None,
        planner: str = "legacy-fixed-workflow",
        plan_error: str = "",
    ) -> None:
        with self.store._tx() as db:
            row = self._req(db, claim["company"], claim["id"])
            if (
                row["status"] != "PM_ANALYZING"
                or row["pm_token"] != claim["pm_token"]
                or row["pm_until"] <= self.clock()
            ):
                return
            inputs = _loads(row["inputs"], {})
            if result is not None and "answers" in inputs:
                cases = inputs.get("scenarios") or contract.scenarios(result.get("scenarios"))
                self._publish(
                    db,
                    row,
                    cases,
                    _text(result.get("spec"), "产品规范", limit=12000),
                    inputs["answers"],
                    execution_plan,
                    planner=planner,
                    plan_error=plan_error,
                )
            elif result is not None:
                questions = contract.clarification(result.get("questions"), row["mode"])
                status = "AWAITING_HUMAN_APPROVAL"
                db.execute(
                    """UPDATE rd_requirements SET status=?,questions=?,deadline=?,pm_token=NULL,pm_until=NULL,
                    pm_failures=0,updated=? WHERE id=?""",
                    (
                        status,
                        _json(questions),
                        self.clock() + APPROVAL_SECONDS,
                        self.clock(),
                        row["id"],
                    ),
                )
            else:
                failures = row["pm_failures"] + 1
                db.execute(
                    """UPDATE rd_requirements SET status=?,reason='产品分析暂不可用',pm_failures=?,pm_token=NULL,
                    pm_until=NULL,updated=? WHERE id=?""",
                    (
                        "ESCALATED_TO_HUMAN" if failures >= 2 else "PM_ANALYZING",
                        failures,
                        self.clock(),
                        row["id"],
                    ),
                )

    def pending(self, company: str) -> list[dict[str, Any]]:
        # Plan-driven orders are ready when every depends_on upstream is VERIFIED;
        # legacy rows without a plan item keep the single dependency-column rule.
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT o.*, q.company, q.actor, q.employee_id, q.objective,
                q.manifest, q.base_sha AS requirement_base_sha, r.project_id, r.branch
                FROM rd_work_orders o JOIN rd_requirements q ON q.id=o.req_id
                JOIN rd_repositories r ON r.id=q.repo_id LEFT JOIN rd_work_orders d ON d.id=o.dependency
                WHERE q.company=? AND o.revision=q.revision AND q.status IN ('SPEC_APPROVED','DEV_IN_PROGRESS')
                AND o.status='QUEUED' AND o.task_id IS NULL
                AND (
                    (o.plan_item_key IS NULL AND (o.dependency IS NULL OR d.status='VERIFIED'))
                    OR (o.plan_item_key IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM rd_execution_plan_items pi
                        JOIN rd_execution_plans p ON p.id=pi.plan_id
                        JOIN json_each(pi.depends_json) dep
                        WHERE p.req_id=o.req_id AND p.revision=o.revision AND pi.item_key=o.plan_item_key
                        AND NOT EXISTS (
                            SELECT 1 FROM rd_work_orders uo
                            WHERE uo.req_id=o.req_id AND uo.revision=o.revision
                            AND uo.plan_item_key=dep.value AND uo.status='VERIFIED'
                        )
                    ))
                )
                AND NOT EXISTS (SELECT 1 FROM rd_work_orders old JOIN rd_tasks t ON t.id=old.task_id
                    WHERE old.req_id=q.id AND old.revision<q.revision AND t.status NOT IN ('succeeded','failed','cancelled','skipped'))
                ORDER BY q.updated,o.id""",
                    (company,),
                )
            ]

    def obsolete_tasks(self, company: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT t.id,t.actor FROM rd_tasks t JOIN rd_work_orders o ON o.task_id=t.id
                JOIN rd_requirements q ON q.id=o.req_id WHERE q.company=?
                AND (q.status IN ('CANCELLING','CANCELED','EXPIRED') OR o.revision<q.revision
                    OR o.status='CONFLICT_REPORTED') AND t.status NOT IN ('succeeded','failed','cancelled','skipped','cancelling')""",
                    (company,),
                )
            ]

    def order(self, task_id: str) -> dict[str, Any] | None:
        with self.store._db() as db:
            row = db.execute(
                """SELECT o.*,q.company,q.status AS req_status,q.revision AS current_revision,q.actor,
                q.manifest,q.protected,q.mode,q.base_sha AS requirement_base_sha,r.branch,r.remote,r.project_id,
                d.delivered_sha AS previous_sha,d.task_id AS previous_task FROM rd_work_orders o
                JOIN rd_requirements q ON q.id=o.req_id JOIN rd_repositories r ON r.id=q.repo_id
                LEFT JOIN rd_work_orders d ON d.id=o.dependency WHERE o.task_id=?""",
                (task_id,),
            ).fetchone()
            return dict(row) if row else None

    def _guard(self, db: sqlite3.Connection, order: dict[str, Any], token: int) -> sqlite3.Row:
        self.store._lease_guard(db, order["task_id"], token)
        row = self._req(db, order["company"], order["req_id"])
        if row["revision"] != order["revision"] or row["status"] not in {
            "DEV_IN_PROGRESS",
            "QA_VERIFYING",
            "AWAITING_DELIVERY_APPROVAL",
            "READY_FOR_MERGE",
        }:
            raise ConflictError("工单已停止或被新修订取代")
        return row

    def mark_running(self, order: dict[str, Any], token: int, base: str) -> None:
        with self.store._tx() as db:
            self.store._lease_guard(db, order["task_id"], token)
            row = self._req(db, order["company"], order["req_id"])
            if (
                row["status"] in {"ESCALATED_TO_HUMAN", "AWAITING_HUMAN_APPROVAL"}
                and row["revision"] == order["revision"]
                and order["status"]
                in {
                    "DEV_RUNNING",
                    "BLOCKED",
                }
            ):
                decision = db.execute(
                    """SELECT kind FROM rd_human_tasks
                    WHERE task_id=? AND status='accepted' ORDER BY updated DESC LIMIT 1""",
                    (order["task_id"],),
                ).fetchone()
                if decision is None or decision["kind"] not in {
                    "execution_unavailable",
                    "retry_exhausted",
                    "tool_approval",
                }:
                    raise ConflictError("工单已停止或被新修订取代")
                db.execute(
                    """UPDATE rd_requirements SET status='DEV_IN_PROGRESS',reason='',updated=?
                    WHERE id=? AND revision=? AND status IN ('ESCALATED_TO_HUMAN','AWAITING_HUMAN_APPROVAL')""",
                    (self.clock(), order["req_id"], order["revision"]),
                )
                db.execute(
                    """UPDATE rd_work_orders SET status='DEV_RUNNING',infra_retry_count=0
                    WHERE id=? AND status IN ('DEV_RUNNING','BLOCKED')""",
                    (order["id"],),
                )
            else:
                self._guard(db, order, token)
            if base != (order["previous_sha"] or order["base_sha"]):
                raise ConflictError("工作区基线与已冻结的需求不符")
            db.execute(
                "UPDATE rd_work_orders SET status='DEV_RUNNING',base_sha=? WHERE id=?",
                (base, order["id"]),
            )

    def reject_development(
        self, order: dict[str, Any], token: int, reason: str, conflict: dict[str, Any] | None = None
    ) -> None:
        with self.store._tx() as db:
            row = self._guard(db, order, token)
            if conflict:
                db.execute(
                    "UPDATE rd_work_orders SET status='CONFLICT_REPORTED',conflict=? WHERE id=?",
                    (_json(conflict), order["id"]),
                )
                self._revise(db, row, conflict["blocking_question"])
            else:
                db.execute("UPDATE rd_work_orders SET status='BLOCKED' WHERE id=?", (order["id"],))
                self._escalate(db, order["req_id"], reason)

    def _escalate(self, db: sqlite3.Connection, req_id: str, reason: str) -> None:
        db.execute(
            "UPDATE rd_requirements SET status='ESCALATED_TO_HUMAN',reason=?,updated=? WHERE id=?",
            (reason, self.clock(), req_id),
        )

    def previous_runs(self, order: dict[str, Any], sha: str, image: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT * FROM rd_verification_runs
                    WHERE work_order_id=? AND sha=? AND image=? ORDER BY rowid""",
                    (order["id"], sha, image),
                )
            ]

    def running_runs(self, task_id: str) -> list[dict[str, Any]]:
        with self.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM rd_verification_runs WHERE task_id=? AND status='RUNNING'",
                    (task_id,),
                )
            ]

    def abandon_run(self, task_id: str, token: int, run_id: str) -> None:
        with self.store._tx() as db:
            self.store._lease_guard(db, task_id, token)
            db.execute(
                """UPDATE rd_verification_runs SET status='FAILED',category='INFRA_ERROR',container_id=NULL,finished=?
                WHERE id=? AND task_id=? AND status='RUNNING'""",
                (self.clock(), run_id, task_id),
            )

    def materialize_order_base(self, order: dict[str, Any], base: str) -> None:
        """Freeze the integration base for a DAG-driven order exactly once."""
        with self.store._tx() as db:
            updated = db.execute(
                """UPDATE rd_work_orders SET base_sha=? WHERE id=?
                AND status='QUEUED' AND task_id IS NULL
                AND (base_sha IS NULL OR base_sha='' OR base_sha=?)""",
                (base, order["id"], base),
            )
            if updated.rowcount != 1:
                raise ConflictError("工单集成基线已被其他流程冻结")

    def block_pending(self, order: dict[str, Any], reason: str) -> None:
        with self.store._tx() as db:
            req = self._req(db, order["company"], order["req_id"])
            if req["revision"] == order["revision"] and req["status"] in {
                "SPEC_APPROVED",
                "DEV_IN_PROGRESS",
            }:
                self._escalate(db, order["req_id"], reason)

    def begin_run(
        self, order: dict[str, Any], token: int, attempt_id: str, sha: str, image: str
    ) -> str:
        run_id = secrets.token_hex(16)
        with self.store._tx() as db:
            self._guard(db, order, token)
            now = self.clock()
            db.execute(
                """INSERT INTO rd_verification_runs(id,work_order_id,attempt_id,task_id,sha,image,status,created)
                VALUES(?,?,?,?,?,?,'RUNNING',?)""",
                (run_id, order["id"], attempt_id, order["task_id"], sha, image, now),
            )
            db.execute(
                "UPDATE rd_work_orders SET status='DEV_DELIVERED',delivered_sha=? WHERE id=?",
                (sha, order["id"]),
            )
            db.execute(
                "UPDATE rd_requirements SET status='QA_VERIFYING',updated=? WHERE id=?",
                (now, order["req_id"]),
            )
        return run_id

    def set_container(
        self, order: dict[str, Any], token: int, run_id: str, container_id: str | None
    ) -> None:
        with self.store._tx() as db:
            self._guard(db, order, token)
            updated = db.execute(
                """UPDATE rd_verification_runs SET container_id=?
                WHERE id=? AND work_order_id=? AND status='RUNNING'""",
                (container_id, run_id, order["id"]),
            )
            if updated.rowcount != 1:
                raise ConflictError("验收轮次已结束")

    def finish_run(
        self,
        order: dict[str, Any],
        token: int,
        run_id: str,
        category: str | None,
        items: list[dict[str, Any]],
        repro: dict[str, str] | None = None,
    ) -> str:
        with self.store._tx() as db:
            req = self._guard(db, order, token)
            run = db.execute(
                "SELECT * FROM rd_verification_runs WHERE id=? AND work_order_id=?",
                (run_id, order["id"]),
            ).fetchone()
            if run is None or run["status"] != "RUNNING" or run["container_id"] is not None:
                raise ConflictError("验收轮次已结束或容器尚未确认退出")
            row = db.execute("SELECT * FROM rd_work_orders WHERE id=?", (order["id"],)).fetchone()
            passed = (
                category is None and bool(items) and all(item["passed"] is True for item in items)
            )
            if passed:
                db.execute(
                    "UPDATE rd_work_orders SET status='VERIFIED',report_id=?,repro=NULL WHERE id=?",
                    (run_id, order["id"]),
                )
                # Delivery becomes approvable only when every order of this revision is
                # verified; a convergent DAG makes the leaf the final integration point.
                remaining = db.execute(
                    """SELECT COUNT(*) FROM rd_work_orders
                    WHERE req_id=? AND revision=? AND status<>'VERIFIED'""",
                    (order["req_id"], order["revision"]),
                ).fetchone()[0]
                status = "AWAITING_DELIVERY_APPROVAL" if remaining == 0 else "DEV_IN_PROGRESS"
                db.execute(
                    "UPDATE rd_requirements SET status=?,updated=? WHERE id=?",
                    (status, self.clock(), order["req_id"]),
                )
                action = "passed"
            elif category == "INFRA_ERROR" and row["infra_retry_count"] < 2:
                db.execute(
                    "UPDATE rd_work_orders SET infra_retry_count=infra_retry_count+1 WHERE id=?",
                    (order["id"],),
                )
                action = "retry"
            elif (
                category == "TEST_FLAKY"
                and db.execute(
                    """SELECT COUNT(*) FROM rd_verification_runs
                WHERE work_order_id=? AND sha=? AND image=? AND category='TEST_FLAKY'""",
                    (order["id"], run["sha"], run["image"]),
                ).fetchone()[0]
                == 0
            ):
                action = "retry"
            elif category == "CODE_DEFECT" and row["retry_count"] < 2 and repro:
                db.execute(
                    "UPDATE rd_work_orders SET status='QUEUED',retry_count=retry_count+1,repro=? WHERE id=?",
                    (_json(repro), order["id"]),
                )
                db.execute(
                    "UPDATE rd_requirements SET status='DEV_IN_PROGRESS',updated=? WHERE id=?",
                    (self.clock(), order["req_id"]),
                )
                action = "rework"
            elif category == "SPEC_GAP":
                db.execute(
                    "UPDATE rd_work_orders SET status='CONFLICT_REPORTED' WHERE id=?",
                    (order["id"],),
                )
                self._revise(db, req, "验收规范存在缺口，请确认修订")
                action = "revision"
            else:
                self._escalate(db, order["req_id"], "验收失败，需要人工处理")
                db.execute("UPDATE rd_work_orders SET status='BLOCKED' WHERE id=?", (order["id"],))
                action = "blocked"
            report = dict(
                run_id=run_id,
                scope="BOOTSTRAP" if order["kind"] == "BOOTSTRAP" else "HOLDOUT",
                spec_revision=order["revision"],
                sha=run["sha"],
                image=run["image"],
                overall_passed=passed,
                items=items,
                category=category,
                action=action,
            )
            relative = f"evidence/{run_id}/verify_report.json"
            write_bytes(self.folder(order["req_id"]) / relative, _json(report).encode())
            db.execute(
                "UPDATE rd_verification_runs SET status=?,report=?,category=?,finished=? WHERE id=?",
                ("PASSED" if passed else "FAILED", relative, category, self.clock(), run_id),
            )
        return action

    def run_action(self, order: dict[str, Any], run: dict[str, Any]) -> str:
        report = json.loads((self.folder(order["req_id"]) / run["report"]).read_bytes())
        return str(report["action"])

    def mark_delivered(self, order: dict[str, Any], token: int, sha: str) -> None:
        with self.store._tx() as db:
            req = self._guard(db, order, token)
            row = db.execute("SELECT * FROM rd_work_orders WHERE id=?", (order["id"],)).fetchone()
            if (
                req["status"] not in {"AWAITING_DELIVERY_APPROVAL", "READY_FOR_MERGE"}
                or row["status"] != "VERIFIED"
                or row["delivered_sha"] != sha
            ):
                raise ConflictError("推送结果与当前验收提交不符")
            db.execute(
                "UPDATE rd_requirements SET status='READY_FOR_MERGE',updated=? WHERE id=?",
                (self.clock(), order["req_id"]),
            )

    def guard_delivery(self, order: dict[str, Any], token: int) -> None:
        with self.store._db() as db:
            req = self._guard(db, order, token)
            if req["status"] not in {"AWAITING_DELIVERY_APPROVAL", "READY_FOR_MERGE"}:
                raise ConflictError("当前需求未获交付批准")

    def synchronize(self, company: str) -> None:
        with self.store._tx() as db:
            rows = db.execute(
                """SELECT q.id, t.status, t.current_node, t.blocked_reason FROM rd_requirements q
                JOIN rd_work_orders o ON o.req_id=q.id AND o.revision=q.revision
                JOIN rd_tasks t ON t.id=o.task_id WHERE q.company=?
                AND q.status IN ('DEV_IN_PROGRESS','QA_VERIFYING','AWAITING_DELIVERY_APPROVAL')
                AND (t.status IN ('failed','cancelled','waiting_info') OR
                    (t.status='waiting_approval' AND t.blocked_reason NOT IN
                            ('等待人工处理：delivery_review','等待人工处理：delivery_reconcile','等待人工处理：execution_review',
                             '租约恢复涉及外部副作用，等待人工核对')))""",
                (company,),
            ).fetchall()
            for row in rows:
                self._escalate(db, row["id"], row["blocked_reason"] or "研发工单未能完成")


def scenario_verdicts(value: Any) -> list[dict[str, Any]]:
    """Collect per-scenario pass/fail verdicts from a verification report.

    Whitelist extraction: only spec_id/passed/executed are surfaced; hidden
    scenario inputs and assertions never leave the report file.
    """
    verdicts: list[dict[str, Any]] = []
    safe = {"spec_id", "passed", "observed_code", "executed"}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if set(node) <= safe and type(node.get("passed")) is bool:
                verdicts.append(
                    {
                        "spec_id": str(node.get("spec_id", "")),
                        "passed": node["passed"],
                        "executed": bool(node.get("executed")),
                    }
                )
                return
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    return verdicts
