"""Product-owned capability profiles for registered projects."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from .requirements import RequirementStore
from .storage import ConflictError, _json, _text

PROFILE_FIELDS = ("positioning", "capabilities", "boundaries", "relations")
FIELD_LABELS = {
    "positioning": "项目定位",
    "capabilities": "能力清单",
    "boundaries": "项目边界",
    "relations": "项目衔接",
}
FIELD_LIMIT = 8000
SPEC_LIMIT = 4000
ARCHIVED_SPEC_COUNT = 5


def migrate_profiles(db: sqlite3.Connection) -> None:
    statements = (
        """CREATE TABLE IF NOT EXISTS rd_project_profiles (
            company TEXT NOT NULL, project_id TEXT NOT NULL,
            positioning TEXT NOT NULL DEFAULT '', capabilities TEXT NOT NULL DEFAULT '',
            boundaries TEXT NOT NULL DEFAULT '', relations TEXT NOT NULL DEFAULT '',
            based_on_sha TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL,
            status TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '', updated REAL NOT NULL,
            PRIMARY KEY (company, project_id))""",
        """CREATE TABLE IF NOT EXISTS rd_project_profile_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company TEXT NOT NULL, project_id TEXT NOT NULL, version INTEGER NOT NULL,
            config_json TEXT NOT NULL, actor TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
            UNIQUE(company, project_id, version))""",
        """CREATE TABLE IF NOT EXISTS rd_profile_changes (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL, project_id TEXT NOT NULL,
            source TEXT NOT NULL, source_id TEXT NOT NULL, sha TEXT NOT NULL DEFAULT '',
            proposed TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
            merge_verified INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
            actor TEXT NOT NULL DEFAULT '', created REAL NOT NULL, updated REAL NOT NULL,
            UNIQUE(company, source, source_id))""",
    )
    for statement in statements:
        db.execute(statement)


def profile_fields(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("画像内容必须是对象")
    unknown = [key for key in value if key not in PROFILE_FIELDS]
    if unknown:
        labels = []
        for key in unknown[:5]:
            label = re.sub(r"[^0-9A-Za-z_.\-\u4e00-\u9fff]", "?", str(key))[:60]
            labels.append(label or "未命名字段")
        suffix = " 等" if len(unknown) > 5 else ""
        raise ValueError("画像内容包含未知字段：" + "、".join(labels) + suffix)
    fields: dict[str, str] = {}
    for key in PROFILE_FIELDS:
        item = value.get(key)
        if item is None:
            item = ""
        fields[key] = _text(item, FIELD_LABELS[key], required=False, limit=FIELD_LIMIT)
    return fields


class ProfileStore:
    def __init__(self, requirements: RequirementStore, *, clock: Callable[[], float] = time.time):
        self.requirements, self.clock = requirements, clock

    @staticmethod
    def _heads(db: sqlite3.Connection, company: str) -> dict[str, list[str]]:
        heads: dict[str, list[str]] = {}
        for row in db.execute(
            """SELECT r.project_id, r.head_sha FROM rd_repositories r
            JOIN rd_workspaces w ON w.id=r.workspace_id WHERE w.company=?""",
            (company,),
        ):
            heads.setdefault(row["project_id"], []).append(row["head_sha"])
        return heads

    @staticmethod
    def _serialize(row: sqlite3.Row, heads: list[str]) -> dict[str, Any]:
        based = row["based_on_sha"]
        return {
            "project_id": row["project_id"],
            "positioning": row["positioning"],
            "capabilities": row["capabilities"],
            "boundaries": row["boundaries"],
            "relations": row["relations"],
            "based_on_sha": based,
            "head_sha": heads[0] if heads else "",
            "stale": bool(based) and bool(heads) and based not in heads,
            "version": row["version"],
            "status": row["status"],
            "actor": row["actor"],
            "updated": row["updated"],
        }

    def list_profiles(self, company: str) -> list[dict[str, Any]]:
        with self.requirements.store._db() as db:
            heads = self._heads(db, company)
            return [
                self._serialize(row, heads.get(row["project_id"], []))
                for row in db.execute(
                    "SELECT * FROM rd_project_profiles WHERE company=? ORDER BY project_id",
                    (company,),
                )
            ]

    def get(self, company: str, project_id: str) -> dict[str, Any]:
        with self.requirements.store._db() as db:
            row = db.execute(
                "SELECT * FROM rd_project_profiles WHERE company=? AND project_id=?",
                (company, project_id),
            ).fetchone()
            if row is None:
                raise KeyError(project_id)
            return self._serialize(row, self._heads(db, company).get(project_id, []))

    def current_version(self, company: str, project_id: str) -> int:
        with self.requirements.store._db() as db:
            row = db.execute(
                "SELECT version FROM rd_project_profiles WHERE company=? AND project_id=?",
                (company, project_id),
            ).fetchone()
            return int(row["version"]) if row else 0

    def versions(self, company: str, project_id: str) -> list[dict[str, Any]]:
        with self.requirements.store._db() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT project_id,version,config_json,actor,created
                    FROM rd_project_profile_versions WHERE company=? AND project_id=?
                    ORDER BY version""",
                    (company, project_id),
                )
            ]

    def save(self, company: str, project_id: str, actor: str, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("画像请求必须是对象")
        if set(body) - set(PROFILE_FIELDS) - {"version", "confirm"}:
            raise ValueError("画像请求包含未知字段")
        fields = profile_fields({key: body.get(key, "") for key in PROFILE_FIELDS})
        confirm = body.get("confirm", False)
        if type(confirm) is not bool:
            raise ValueError("确认标记格式无效")
        version = body.get("version")
        if type(version) is not int:
            raise ValueError("画像版本号格式无效")
        with self.requirements.store._tx() as db:
            row = db.execute(
                "SELECT version FROM rd_project_profiles WHERE company=? AND project_id=?",
                (company, project_id),
            ).fetchone()
            current = int(row["version"]) if row else 0
            if version != current:
                raise ConflictError("画像已被修改，请重新读取")
            heads = self._heads(db, company).get(project_id, [])
            based = heads[0] if heads else ""
            new_version = current + 1
            status = "confirmed" if confirm else "draft"
            now = self.clock()
            db.execute(
                """INSERT INTO rd_project_profiles VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(company,project_id) DO UPDATE SET
                positioning=excluded.positioning,capabilities=excluded.capabilities,
                boundaries=excluded.boundaries,relations=excluded.relations,
                based_on_sha=excluded.based_on_sha,version=excluded.version,
                status=excluded.status,actor=excluded.actor,updated=excluded.updated""",
                (
                    company,
                    project_id,
                    fields["positioning"],
                    fields["capabilities"],
                    fields["boundaries"],
                    fields["relations"],
                    based,
                    new_version,
                    status,
                    actor,
                    now,
                ),
            )
            db.execute(
                """INSERT INTO rd_project_profile_versions(company,project_id,version,config_json,actor,created)
                VALUES(?,?,?,?,?,?)""",
                (
                    company,
                    project_id,
                    new_version,
                    _json({**fields, "based_on_sha": based, "status": status}),
                    actor,
                    now,
                ),
            )
        return self.get(company, project_id)

    # ---------- profile change drafts ----------

    @staticmethod
    def _change(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["merge_verified"] = bool(data["merge_verified"])
        data["proposed"] = json.loads(data["proposed"]) if data["proposed"] else {}
        return data

    def create_change(
        self,
        company: str,
        project_id: str,
        source: str,
        source_id: str,
        sha: str,
        merge_verified: bool,
    ) -> dict[str, Any]:
        if source not in {"requirement", "manual_task"}:
            raise ValueError("变更来源无效")
        now = self.clock()
        change_id = secrets.token_hex(16)
        with self.requirements.store._tx() as db:
            db.execute(
                """INSERT OR IGNORE INTO rd_profile_changes
                (id,company,project_id,source,source_id,sha,status,merge_verified,created,updated)
                VALUES(?,?,?,?,?,?,'pending',?,?,?)""",
                (
                    change_id,
                    company,
                    project_id,
                    source,
                    source_id,
                    sha,
                    int(merge_verified),
                    now,
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM rd_profile_changes WHERE company=? AND source=? AND source_id=?",
                (company, source, source_id),
            ).fetchone()
        return self._change(row)

    def list_changes(self, company: str) -> list[dict[str, Any]]:
        with self.requirements.store._db() as db:
            return [
                self._change(row)
                for row in db.execute(
                    "SELECT * FROM rd_profile_changes WHERE company=? ORDER BY updated DESC,created DESC LIMIT 200",
                    (company,),
                )
            ]

    def get_change(self, company: str, change_id: str) -> dict[str, Any]:
        with self.requirements.store._db() as db:
            row = db.execute(
                "SELECT * FROM rd_profile_changes WHERE company=? AND id=?",
                (company, change_id),
            ).fetchone()
            if row is None:
                raise KeyError(change_id)
            return self._change(row)

    def pending_generation(self, company: str) -> list[dict[str, Any]]:
        with self.requirements.store._db() as db:
            return [
                self._change(row)
                for row in db.execute(
                    """SELECT * FROM rd_profile_changes WHERE company=?
                    AND status='pending' AND proposed='' AND attempts<3 ORDER BY created LIMIT 5""",
                    (company,),
                )
            ]

    def bump_attempts(self, change_id: str) -> None:
        with self.requirements.store._tx() as db:
            db.execute(
                "UPDATE rd_profile_changes SET attempts=attempts+1,updated=? WHERE id=?",
                (self.clock(), change_id),
            )

    def fill_proposal(self, change_id: str, fields: dict[str, str]) -> None:
        validated = profile_fields(fields)
        if not any(validated.values()):
            raise ValueError("画像变更建议不能为空")
        with self.requirements.store._tx() as db:
            db.execute(
                "UPDATE rd_profile_changes SET proposed=?,updated=? WHERE id=? AND status='pending'",
                (_json(validated), self.clock(), change_id),
            )

    def decide(self, company: str, change_id: str, actor: str, accept: bool) -> dict[str, Any]:
        if type(accept) is not bool:
            raise ValueError("变更处置格式无效")
        with self.requirements.store._tx() as db:
            row = db.execute(
                "SELECT * FROM rd_profile_changes WHERE company=? AND id=?",
                (company, change_id),
            ).fetchone()
            if row is None:
                raise KeyError(change_id)
            if row["status"] != "pending":
                raise ConflictError("画像变更已被处置")
            if accept and not row["proposed"]:
                raise ConflictError("画像变更建议尚未生成，无法确认")
            db.execute(
                "UPDATE rd_profile_changes SET status=?,actor=?,updated=? WHERE id=?",
                ("accepted" if accept else "rejected", actor, self.clock(), change_id),
            )
        if accept:
            proposed = json.loads(row["proposed"])
            self.save(
                company,
                row["project_id"],
                actor,
                {
                    **proposed,
                    "version": self.current_version(company, row["project_id"]),
                    "confirm": True,
                },
            )
        return self.get_change(company, change_id)
