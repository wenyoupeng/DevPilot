"""Shared prompt catalog and account-private platform administrator todos."""

import secrets
import sqlite3
import time
from contextlib import contextmanager

from starlette.responses import JSONResponse

from .premium_prompts import PREMIUM_PROMPTS
from .prompts import CODING_PROMPTS, DEFAULT_PROMPTS, PROMPT_CATEGORIES, RETIRED_PROMPTS


class RevisionConflict(ValueError):
    pass


def text(value, label, maximum, required=True):
    if (
        not isinstance(value, str)
        or len(value) > maximum
        or "\x00" in value
        or (required and not value.strip())
    ):
        raise ValueError(f"{label}需要有效文字，最多 {maximum} 字")
    return value.strip()


class Content:
    def __init__(self, directory):
        self.path = directory / "platform-content.sqlite3"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS prompts(id TEXT PRIMARY KEY,title TEXT NOT NULL,category TEXT NOT NULL,
                    summary TEXT NOT NULL,body TEXT NOT NULL,revision INTEGER NOT NULL,updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS todos(id TEXT PRIMARY KEY,owner TEXT NOT NULL,title TEXT NOT NULL,
                    notes TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('pending','doing','done')),
                    priority TEXT NOT NULL CHECK(priority IN ('high','normal','low')),revision INTEGER NOT NULL,
                    created REAL NOT NULL,updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS todos_owner ON todos(owner,updated);
                CREATE TABLE IF NOT EXISTS content_meta(name TEXT PRIMARY KEY);
            """)
            columns = {r[1] for r in db.execute("PRAGMA table_info(prompts)")}
            for name, default in [("scope", "public"), ("owner", ""), ("company", "")]:
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE prompts ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'"
                    )
            db.execute(
                "CREATE INDEX IF NOT EXISTS prompts_visibility ON prompts(scope,company,owner)"
            )
            todo_columns = {r[1] for r in db.execute("PRAGMA table_info(todos)")}
            if "resolution" not in todo_columns:
                db.execute("ALTER TABLE todos ADD COLUMN resolution TEXT NOT NULL DEFAULT ''")
            if "outcome_note" not in todo_columns:
                db.execute("ALTER TABLE todos ADD COLUMN outcome_note TEXT NOT NULL DEFAULT ''")
            if "problem" not in todo_columns:
                db.execute("ALTER TABLE todos ADD COLUMN problem TEXT NOT NULL DEFAULT ''")
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM content_meta WHERE name='prompts-v1'").fetchone():
                db.executemany(
                    "INSERT OR IGNORE INTO prompts(id,title,category,summary,body,revision,updated) VALUES(?,?,?,?,?,1,?)",
                    [(*p, time.time()) for p in DEFAULT_PROMPTS],
                )
                db.execute("INSERT INTO content_meta VALUES('prompts-v1')")
            if not db.execute(
                "SELECT 1 FROM content_meta WHERE name='prompts-simple-v2'"
            ).fetchone():
                db.executemany("DELETE FROM prompts WHERE id=?", [(p,) for p in RETIRED_PROMPTS])
                # Preserve review templates already edited by an administrator.
                p = DEFAULT_PROMPTS[0]
                db.execute(
                    "UPDATE prompts SET title=?,category=?,summary=?,body=?,revision=revision+1,updated=? WHERE id=? AND revision=1",
                    (*p[1:], time.time(), p[0]),
                )
                db.execute("INSERT INTO content_meta VALUES('prompts-simple-v2')")
            if not db.execute(
                "SELECT 1 FROM content_meta WHERE name='coding-prompts-20261111-v1'"
            ).fetchone():
                now = time.time()
                db.executemany(
                    "INSERT OR IGNORE INTO prompts"
                    "(id,title,category,summary,body,revision,updated,scope,owner,company) "
                    "VALUES(?,?,?,?,?,1,?,'public','','')",
                    [(*p, now) for p in CODING_PROMPTS],
                )
                # Only replace the previous built-in category; preserve custom metadata and text.
                db.execute(
                    "UPDATE prompts SET category='Review',revision=revision+1,updated=? "
                    "WHERE id='plan-review' AND category='方案审阅'",
                    (now,),
                )
                db.execute("INSERT INTO content_meta VALUES('coding-prompts-20261111-v1')")
            if not db.execute(
                "SELECT 1 FROM content_meta WHERE name='premium-prompts-20261111-v1'"
            ).fetchone():
                # Explicitly authorized catalog replacement across all scopes, once only.
                # The release installer backs up this entire database before startup.
                db.execute("DELETE FROM prompts")
                db.executemany(
                    "INSERT INTO prompts"
                    "(id,title,category,summary,body,revision,updated,scope,owner,company) "
                    "VALUES(?,?,?,?,?,1,?,'public','','')",
                    [(*p, time.time()) for p in PREMIUM_PROMPTS],
                )
                db.execute("INSERT INTO content_meta VALUES('premium-prompts-20261111-v1')")
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def readable(row, user):
        company = user.get("company") or ""
        return (
            row["scope"] == "public"
            or (row["scope"] == "company" and bool(company) and row["company"] == company)
            or (
                row["scope"] == "private"
                and row["owner"] == user["username"]
                and row["company"] == company
            )
        )

    @classmethod
    def editable(cls, row, user):
        return cls.readable(row, user) and (
            row["scope"] == "private"
            or (row["scope"] == "public" and user["role"] == "admin")
            or (row["scope"] == "company" and user["role"] == "owner")
        )

    def prompt_result(self, row, user):
        return dict(row, can_edit=self.editable(row, user))

    def prompts(self, user, query="", scope="all", category=""):
        query = text(query, "搜索", 200, False).casefold()
        category = text(category, "分类", 30, False)
        if scope not in ("all", "public", "company", "private"):
            raise ValueError("无效的提示词范围")
        company = user.get("company") or ""
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM prompts WHERE scope='public' OR "
                "(scope='company' AND company=? AND company!='') OR "
                "(scope='private' AND owner=? AND company=?) "
                "ORDER BY CASE id WHEN 'plan-review' THEN 0 ELSE 1 END,updated DESC,id",
                (company, user["username"], company),
            ).fetchall()
        rows = [r for r in rows if scope == "all" or r["scope"] == scope]
        categories = [
            *PROMPT_CATEGORIES,
            *sorted({r["category"] for r in rows} - set(PROMPT_CATEGORIES)),
        ]
        return {
            "items": [
                self.prompt_result(r, user)
                for r in rows
                if (not category or r["category"] == category)
                and (
                    not query
                    or query in (r["title"] + " " + r["summary"] + " " + r["body"]).casefold()
                )
            ],
            "categories": categories,
        }

    def save_prompt(self, user, value):
        title = text(value.get("title"), "标题", 100)
        category = text(value.get("category", "自定义"), "分类", 30)
        summary = text(value.get("summary", ""), "用途说明", 300, False)
        body = text(value.get("body"), "提示词正文", 16000)
        ident, company = value.get("id"), user.get("company") or ""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if ident:
                row = self.row(db, "prompts", ident)
                if not self.readable(row, user):
                    raise ValueError("记录不存在或无权访问")
                if not self.editable(row, user):
                    raise PermissionError("无权修改此提示词，可另存为私有提示词")
                if value.get("scope", row["scope"]) != row["scope"]:
                    raise ValueError("请通过另存创建不同范围的提示词")
                self.revision(row, value)
                db.execute(
                    "UPDATE prompts SET title=?,category=?,summary=?,body=?,revision=revision+1,updated=? WHERE id=?",
                    (title, category, summary, body, time.time(), ident),
                )
            else:
                scope = value.get("scope", "private")
                if scope not in ("public", "company", "private"):
                    raise ValueError("无效的提示词范围")
                if (scope == "public" and user["role"] != "admin") or (
                    scope == "company" and (user["role"] != "owner" or not company)
                ):
                    raise PermissionError(
                        "公共提示词由平台管理员维护，公司提示词由本公司负责人维护"
                    )
                stored_company = company if scope != "public" else ""
                stored_owner = user["username"]
                count = db.execute(
                    "SELECT count(*) FROM prompts WHERE scope=? AND company=?"
                    + (" AND owner=?" if scope == "private" else ""),
                    (scope, stored_company, stored_owner)
                    if scope == "private"
                    else (scope, stored_company),
                ).fetchone()[0]
                if count >= 200:
                    raise ValueError("此范围的提示词已达 200 条上限")
                ident = secrets.token_hex(16)
                db.execute(
                    "INSERT INTO prompts(id,title,category,summary,body,revision,updated,scope,owner,company) "
                    "VALUES(?,?,?,?,?,1,?,?,?,?)",
                    (
                        ident,
                        title,
                        category,
                        summary,
                        body,
                        time.time(),
                        scope,
                        stored_owner,
                        stored_company,
                    ),
                )
            return self.prompt_result(self.row(db, "prompts", ident), user)

    def delete_prompt(self, user, value):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.row(db, "prompts", value.get("id"))
            if not self.readable(row, user):
                raise ValueError("记录不存在或无权访问")
            if not self.editable(row, user):
                raise PermissionError("无权删除此提示词")
            self.revision(row, value)
            db.execute("DELETE FROM prompts WHERE id=?", (row["id"],))
        return {"ok": True}

    @staticmethod
    def row(db, table, ident, owner=None):
        if not isinstance(ident, str) or len(ident) > 64:
            raise ValueError("记录编号无效")
        row = db.execute(
            "SELECT * FROM "
            + table
            + " WHERE id=?"
            + (" AND owner=?" if owner is not None else ""),
            (ident, owner) if owner is not None else (ident,),
        ).fetchone()
        if not row:
            raise ValueError("记录不存在或无权访问")
        return row

    @staticmethod
    def revision(row, value):
        if type(value.get("revision")) is not int or value["revision"] != row["revision"]:
            raise RevisionConflict("记录已被修改，请保留当前内容，刷新后重新编辑")

    def todos(self, owner):
        with self.db() as db:
            return {
                "items": [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM todos WHERE owner=? ORDER BY "
                        "CASE status WHEN 'done' THEN 1 ELSE 0 END,CASE priority WHEN 'high' THEN 0 WHEN 'normal' THEN 1 ELSE 2 END,created ASC,id",
                        (owner,),
                    )
                ]
            }

    def save_todo(self, owner, value):
        title = text(value.get("title"), "待办标题", 200)
        notes = text(value.get("notes", ""), "补充说明", 10000, False)
        status, priority = value.get("status", "pending"), value.get("priority", "normal")
        resolution = value.get("resolution", "")
        outcome_note = text(value.get("outcome_note", ""), "处理说明", 500, False)
        if resolution not in ("", "skipped") or (resolution == "skipped" and status != "done"):
            raise ValueError("无效的待办处理结果")
        if status not in ("pending", "doing", "done") or priority not in ("high", "normal", "low"):
            raise ValueError("无效的待办状态或优先级")
        ident, now = value.get("id"), time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if ident:
                row = self.row(db, "todos", ident, owner)
                self.revision(row, value)
                problem = text(value.get("problem", row["problem"]), "解决什么问题", 10000, False)
                db.execute(
                    "UPDATE todos SET title=?,notes=?,problem=?,status=?,priority=?,resolution=?,outcome_note=?,revision=revision+1,updated=? WHERE id=? AND owner=?",
                    (
                        title,
                        notes,
                        problem,
                        status,
                        priority,
                        resolution,
                        outcome_note,
                        now,
                        ident,
                        owner,
                    ),
                )
            else:
                if (
                    db.execute("SELECT count(*) FROM todos WHERE owner=?", (owner,)).fetchone()[0]
                    >= 500
                ):
                    raise ValueError("待办数量已达 500 条上限，请先整理已完成事项")
                ident = secrets.token_hex(16)
                problem = text(value.get("problem", ""), "解决什么问题", 10000, False)
                db.execute(
                    "INSERT INTO todos(id,owner,title,notes,problem,status,priority,revision,created,updated,resolution,outcome_note) VALUES(?,?,?,?,?,?,?,1,?,?,?,?)",
                    (
                        ident,
                        owner,
                        title,
                        notes,
                        problem,
                        status,
                        priority,
                        now,
                        now,
                        resolution,
                        outcome_note,
                    ),
                )
            return dict(self.row(db, "todos", ident, owner))

    def delete(self, table, value, owner=None):
        if table != "todos" or owner is None:
            raise ValueError("此删除接口仅适用于本人待办")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.row(db, table, value.get("id"), owner)
            self.revision(row, value)
            db.execute("DELETE FROM " + table + " WHERE id=?", (row["id"],))
        return {"ok": True}


def content_api(web, request, user, action, body, post):
    platform = user["role"] == "admin"
    if action.startswith("todos") and not platform:
        return JSONResponse({"error": "待办清单仅对平台管理员本人开放"}, 403)
    try:
        if action == "prompts" and not post:
            return JSONResponse(
                web.content.prompts(
                    user,
                    request.query_params.get("q", ""),
                    request.query_params.get("scope", "all"),
                    request.query_params.get("category", ""),
                )
            )
        if action == "prompts/save" and post:
            result = web.content.save_prompt(user, body)
        elif action == "prompts/delete" and post:
            result = web.content.delete_prompt(user, body)
        elif action == "todos" and not post:
            return JSONResponse(web.content.todos(user["username"]))
        elif action == "todos/save" and post:
            result = web.content.save_todo(user["username"], body)
        elif action == "todos/delete" and post:
            result = web.content.delete("todos", body, user["username"])
        else:
            return JSONResponse({"error": "接口或请求方法不支持"}, 405)
        web.store.audit(user["username"], action.replace("/", "_"), True)
        return JSONResponse(result)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc)}, 403)
    except RevisionConflict as exc:
        return JSONResponse({"error": str(exc)}, 409)
