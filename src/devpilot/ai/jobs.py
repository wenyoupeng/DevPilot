"""Bounded account-owned AI jobs; separate from the authentication database."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import struct
import time
import unicodedata
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from devpilot.ai.providers import (
    COMPANY_KEYS,
    DEFAULTS,
    GLOBAL_KEYS,
    MODEL_ID_PATTERN,
    global_settings,
    normalize_legacy,
    settings,
)
from devpilot.config import setting

MODEL = DEFAULTS["magpie_model"]


class Jobs:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "jobs.sqlite3"
        # Production roots and their ACLs are provisioned by the installer. The
        # application must not request SGID bits under RestrictSUIDSGID services.
        self.directory.mkdir(mode=0o770, parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
                    question TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
                    work_notes TEXT NOT NULL, status TEXT NOT NULL, created REAL NOT NULL,
                    started REAL, finished REAL, result TEXT, error TEXT);
                CREATE INDEX IF NOT EXISTS jobs_owner ON jobs(owner,created);
                CREATE TABLE IF NOT EXISTS worker (id INTEGER PRIMARY KEY, observed REAL, state TEXT, model TEXT);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
            for name, default in [
                ("conversation_id", "''"),
                ("request_id", "''"),
                ("context", "'[]'"),
                ("config", "'{}'"),
                ("draft_text", "''"),
                ("claim_token", "''"),
                ("access_scope", "''"),
                ("factory_ready", "'1'"),
            ]:
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE jobs ADD COLUMN {name} TEXT NOT NULL DEFAULT {default}"
                    )
            db.executescript("""
                CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS conversation_owner ON conversations(owner, updated);
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ai_secrets(provider TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, revision TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS model_catalog(provider TEXT PRIMARY KEY, value TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS catalog_request(id INTEGER PRIMARY KEY, requested INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, at REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS events_job ON events(job_id,seq);
                CREATE UNIQUE INDEX IF NOT EXISTS request_dedup ON jobs(owner,request_id) WHERE request_id!='';
            """)
            db.executescript("""
                CREATE TABLE IF NOT EXISTS company_settings(company TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS company_secrets(company TEXT,provider TEXT,ciphertext TEXT,revision TEXT,PRIMARY KEY(company,provider));
                CREATE TABLE IF NOT EXISTS company_catalog(company TEXT,provider TEXT,value TEXT,updated REAL,PRIMARY KEY(company,provider));
                CREATE TABLE IF NOT EXISTS company_catalog_request(company TEXT PRIMARY KEY,requested INTEGER);
                CREATE TABLE IF NOT EXISTS company_retrieval(company TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ai_migrations(id INTEGER PRIMARY KEY);
            """)
            if not db.execute("SELECT 1 FROM ai_migrations WHERE id=1").fetchone():
                db.execute(
                    "INSERT OR IGNORE INTO company_settings SELECT 'acme-travel',value FROM settings WHERE id=1"
                )
                db.execute(
                    "INSERT OR IGNORE INTO company_secrets SELECT 'acme-travel',provider,ciphertext,revision FROM ai_secrets"
                )
                db.execute(
                    "INSERT OR IGNORE INTO company_catalog SELECT 'acme-travel',provider,value,updated FROM model_catalog"
                )
                db.execute("INSERT INTO ai_migrations VALUES(1)")
            if not db.execute("SELECT 1 FROM ai_migrations WHERE id=2").fetchone():
                # 网关连接方式迁移为部署级全局配置（沿用遗留 settings/ai_secrets 表）；
                # 各公司原 magpie_model 变成本公司白名单唯一项与默认模型。
                rows = db.execute("SELECT company,value FROM company_settings").fetchall()
                conn = {}
                for row in sorted(rows, key=lambda r: 0 if r["company"] == "acme-travel" else 1):
                    try:
                        data = json.loads(row["value"])
                    except ValueError:
                        continue
                    for key in GLOBAL_KEYS:
                        if key not in conn and isinstance(data.get(key), str) and data[key]:
                            conn[key] = data[key]
                try:
                    conn = global_settings(conn)
                except ValueError:
                    conn = {}
                db.execute(
                    "INSERT INTO settings VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                    (json.dumps(conn, ensure_ascii=False),),
                )
                secret = db.execute(
                    "SELECT ciphertext,revision FROM company_secrets WHERE provider='magpie' ORDER BY company!='acme-travel' LIMIT 1"
                ).fetchone()
                if secret:
                    db.execute(
                        "INSERT OR IGNORE INTO ai_secrets VALUES('magpie',?,?)",
                        (secret["ciphertext"], secret["revision"]),
                    )
                for row in rows:
                    try:
                        value = json.loads(row["value"])
                    except ValueError:
                        continue
                    changed = False
                    for key in GLOBAL_KEYS:
                        if key in value:
                            value.pop(key)
                            changed = True
                    model = value.get("magpie_model")
                    valid = isinstance(model, str) and re.fullmatch(MODEL_ID_PATTERN, model)
                    if "magpie_models" not in value:
                        value["magpie_models"] = [model if valid else DEFAULTS["magpie_model"]]
                        changed = True
                    if model is not None and not valid:
                        value["magpie_model"] = value["magpie_models"][0]
                        changed = True
                    if changed:
                        db.execute(
                            "UPDATE company_settings SET value=? WHERE company=?",
                            (json.dumps(value, ensure_ascii=False), row["company"]),
                        )
                db.execute("INSERT INTO ai_migrations VALUES(2)")
            if "deleted_at" not in {
                row[1] for row in db.execute("PRAGMA table_info(conversations)")
            }:
                db.execute("ALTER TABLE conversations ADD COLUMN deleted_at REAL")
            for table in ["jobs", "conversations"]:
                if "company" not in {
                    row[1] for row in db.execute("PRAGMA table_info(" + table + ")")
                }:
                    db.execute(
                        "ALTER TABLE "
                        + table
                        + " ADD COLUMN company TEXT NOT NULL DEFAULT 'acme-travel'"
                    )
                if "source" not in {
                    row[1] for row in db.execute("PRAGMA table_info(" + table + ")")
                }:
                    db.execute(
                        "ALTER TABLE " + table + " ADD COLUMN source TEXT NOT NULL DEFAULT 'chat'"
                    )
            db.execute(
                "INSERT OR IGNORE INTO conversations(id,owner,title,created,updated,company,source) "
                "SELECT id,owner,substr(CASE WHEN question='' THEN kind ELSE question END,1,100),created,COALESCE(finished,created),company,source "
                "FROM jobs WHERE conversation_id=''"
            )
            db.execute("UPDATE jobs SET conversation_id=id WHERE conversation_id=''")
        if self.path.stat().st_uid == os.geteuid():
            self.path.chmod(0o660)

    @contextmanager
    def db(self):
        if os.environ.get("KB_AI_REQUIRE_PINNED") == "1":
            directory = self.directory.lstat()
            if (
                not stat.S_ISDIR(directory.st_mode)
                or directory.st_uid != 0
                or directory.st_mode & 0o027
            ):
                raise ValueError("AI queue directory must be root-pinned")
            for path in [self.path, Path(str(self.path) + "-journal")]:
                info = path.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != 0
                    or info.st_nlink != 1
                    or info.st_mode & 0o007
                ):
                    raise ValueError("AI queue files must be root-pinned")
            self._acl(self.directory, True)
            for path in [self.path, Path(str(self.path) + "-journal")]:
                self._acl(path, False)
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            # Fixed root-owned files + TRUNCATE journal: neither service can replace the DB or
            # redirect the other service through a symlink into its private credential store.
            db.execute("PRAGMA journal_mode=TRUNCATE")
            page_size = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute("PRAGMA max_page_count=" + str(384 * 1024 * 1024 // page_size))
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _acl(path, directory):
        import grp
        import pwd

        uid = pwd.getpwnam("agentops").pw_uid
        gid = grp.getgrnam(setting("SERVICE_USER", "devpilot")).gr_gid
        if path.stat().st_gid != gid:
            raise ValueError("Unexpected queue group")
        try:
            raw = os.getxattr(path, "system.posix_acl_access")
        except OSError:
            raise ValueError("Missing reviewed queue ACL") from None
        if len(raw) < 4 or struct.unpack("<I", raw[:4])[0] != 2 or (len(raw) - 4) % 8:
            raise ValueError("Invalid queue ACL")
        entries = {struct.unpack("<HHI", raw[i : i + 8]) for i in range(4, len(raw), 8)}
        perm = 5 if directory else 6
        undefined = 2**32 - 1
        expected = {
            (1, 7 if directory else 6, undefined),
            (2, perm, uid),
            (4, perm, undefined),
            (16, perm, undefined),
            (32, 0, undefined),
        }
        if entries != expected:
            raise ValueError("Unexpected queue ACL principals or permissions")

    def submit(
        self,
        owner,
        kind,
        question="",
        start_date="",
        end_date="",
        work_notes="",
        conversation_id="",
        request_id="",
        company="acme-travel",
        source="chat",
        expected_config_revision="",
        access_scope=None,
        model="",
    ):
        if source not in ("chat", "eval", "skill_factory"):
            raise ValueError("无效任务来源")
        if not isinstance(expected_config_revision, str) or (
            expected_config_revision and not re.fullmatch("[a-f0-9]{64}", expected_config_revision)
        ):
            raise ValueError("无效模型配置版本")
        if not isinstance(owner, str) or not re.fullmatch("[a-z0-9_.-]{3,48}", owner):
            raise ValueError("需要有效的登录账号")
        if kind not in {"ask", "ask_agent", "daily", "weekly", "skill_factory"}:
            raise ValueError("不支持的任务类型")
        if (kind == "skill_factory") != (source == "skill_factory"):
            raise ValueError("工厂任务必须使用独立来源")
        if not all(isinstance(x, str) for x in [question, start_date, end_date, work_notes]):
            raise ValueError("任务参数必须是文字")
        question, work_notes = question.strip(), work_notes.strip()
        if (
            len(question) > 2000
            or len(work_notes) > (120000 if kind == "skill_factory" else 12000)
            or (kind in ("ask", "ask_agent", "skill_factory") and not question)
        ):
            raise ValueError("问题限 2,000 字，工作记录限 12,000 字")
        if kind in ("daily", "weekly"):
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start_date) or not re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}", end_date
                ):
                    raise ValueError("Noncanonical date")
                start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
            except ValueError:
                raise ValueError("请使用 YYYY-MM-DD 日期") from None
            if (end - start).days < 0 or (end - start).days > (0 if kind == "daily" else 6):
                raise ValueError("日报请选择同一天，周报请选择不超过 7 天的范围")
        else:
            start_date = end_date = ""
        if not isinstance(conversation_id, str) or (
            conversation_id and not re.fullmatch("[a-f0-9]{32}", conversation_id)
        ):
            raise ValueError("无效会话编号")
        if not isinstance(request_id, str) or (
            request_id and not re.fullmatch("[a-zA-Z0-9_-]{8,80}", request_id)
        ):
            raise ValueError("无效请求编号")
        if (
            not isinstance(model, str)
            or len(model) > 200
            or (model and not re.fullmatch(MODEL_ID_PATTERN, model))
        ):
            raise ValueError("无效模型选择")
        from devpilot.knowledge.tenants import segment

        segment(company)
        access = (
            json.dumps(access_scope, sort_keys=True, ensure_ascii=False)
            if access_scope is not None
            else ""
        )
        legacy_scope_allowed = bool(access_scope and access_scope.get("unrestricted"))
        now, job_id = time.time(), secrets.token_hex(16)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._cleanup(db, now)
            if request_id:
                old = db.execute(
                    "SELECT id,conversation_id,status,source,config,access_scope FROM jobs WHERE owner=? AND request_id=?",
                    (owner, request_id),
                ).fetchone()
                if old:
                    self._conversation(db, owner, old["conversation_id"], company)
                    if old["source"] != source:
                        raise ValueError("请求编号的任务来源不匹配")
                    if old["access_scope"] != access and not (
                        not old["access_scope"] and legacy_scope_allowed
                    ):
                        raise ValueError("公司项目配置已变化，请新建会话")
                    snapshot = normalize_legacy(json.loads(old["config"] or "{}"))
                    provider = snapshot.get("provider", "magpie")
                    return {
                        "job_id": old["id"],
                        "conversation_id": old["conversation_id"],
                        "status": old["status"],
                        "provider": provider,
                        "model": snapshot.get(provider + "_model", MODEL),
                        "config_revision": snapshot.get("config_revision"),
                    }
            if conversation_id:
                info = self._conversation(db, owner, conversation_id, company)
                if info["source"] != source:
                    raise ValueError("不能混用普通会话与评测会话")
                if db.execute(
                    "SELECT 1 FROM jobs WHERE conversation_id=? AND access_scope!=? AND NOT(access_scope='' AND ?)",
                    (conversation_id, access, legacy_scope_allowed),
                ).fetchone():
                    raise ValueError("公司项目配置已变化，请新建会话")
                if db.execute(
                    "SELECT 1 FROM jobs WHERE conversation_id=? AND status IN ('queued','running')",
                    (conversation_id,),
                ).fetchone():
                    raise ValueError("本会话仍有待处理任务")
            else:
                conversation_id = secrets.token_hex(16)
                db.execute(
                    "INSERT INTO conversations(id,owner,title,created,updated) VALUES(?,?,?,?,?)",
                    (conversation_id, owner, (question or kind)[:100], now, now),
                )
                db.execute(
                    "UPDATE conversations SET company=?,source=? WHERE id=?",
                    (company, source, conversation_id),
                )
            context = []
            for row in reversed(
                db.execute(
                    "SELECT question,work_notes,result FROM jobs WHERE conversation_id=? AND owner=? AND source=? AND status='done' ORDER BY created DESC LIMIT 12",
                    (conversation_id, owner, source),
                ).fetchall()
            ):
                answer = json.loads(row["result"] or "{}")
                context.append(
                    {
                        "question": row["question"],
                        "work_notes": row["work_notes"],
                        "answer": answer.get("markdown", "")[:8000],
                        "notice": "历史模型回答仅帮助理解指代，不是事实来源；必须重新检索核实",
                    }
                )
            while len(json.dumps(context, ensure_ascii=False)) > 32000:
                context.pop(0)
            selected_config = self._settings(db, company)
            public = self._public_settings(db, company)
            if expected_config_revision and expected_config_revision != public["config_revision"]:
                raise ValueError("模型配置已变化，请重新启动整次评测，避免混用引擎")
            if not public["configured"]:
                raise ValueError("请先配置当前公司的模型")
            selected_config["config_revision"] = public["config_revision"]
            if selected_config["provider"] in ("deepseek", "zhipu", "custom", "magpie"):
                if not public[selected_config["provider"] + "_key_configured"]:
                    raise ValueError("请先在模型配置保存所选引擎的 API Key")
                selected_config["credential_revision"] = public["credential_revision"]
            if model:
                if selected_config["provider"] != "magpie":
                    raise ValueError("当前引擎未启用模型白名单，不能指定模型")
                if model not in selected_config["magpie_models"]:
                    raise ValueError("所选模型不在启用白名单中，请联系管理员添加")
                selected_config["magpie_model"] = model
            selected_config.pop("magpie_models", None)
            pages = (
                db.execute("PRAGMA page_count").fetchone()[0]
                - db.execute("PRAGMA freelist_count").fetchone()[0]
            )
            if pages * db.execute("PRAGMA page_size").fetchone()[0] > 320 * 1024 * 1024:
                raise ValueError("AI 历史存储接近上限，请等待历史过期或联系管理员")
            # 评测等内部账号可通过 KB_AI_UNLIMITED_OWNERS 声明豁免配额（逗号分隔用户名）；
            # 输入校验与 1500 条历史硬上限仍然生效。
            unlimited = owner in {
                x.strip()
                for x in os.environ.get("KB_AI_UNLIMITED_OWNERS", "").split(",")
                if x.strip()
            }
            if db.execute("SELECT count(*) FROM jobs").fetchone()[0] >= 1500:
                raise ValueError("任务历史已满，请稍后重试")
            if not unlimited:
                if (
                    db.execute(
                        "SELECT count(*) FROM jobs WHERE created>?", (now - 86400,)
                    ).fetchone()[0]
                    >= 50
                ):
                    raise ValueError("今天的 AI 任务已达到 50 次上限")
                if (
                    db.execute(
                        "SELECT count(*) FROM jobs WHERE owner=? AND created>?", (owner, now - 60)
                    ).fetchone()[0]
                    >= 3
                ):
                    raise ValueError("每个账号每分钟最多提交 3 个任务")
                if (
                    db.execute(
                        "SELECT count(*) FROM jobs WHERE status IN ('queued','running')"
                    ).fetchone()[0]
                    >= 10
                ):
                    raise ValueError("任务队列已满，请稍后重试")
                if (
                    db.execute(
                        "SELECT count(*) FROM jobs WHERE owner=? AND status IN ('queued','running')",
                        (owner,),
                    ).fetchone()[0]
                    >= 2
                ):
                    raise ValueError("你的待处理任务已达到上限，请等待完成")
            db.execute(
                "INSERT INTO jobs(id,owner,kind,question,start_date,end_date,work_notes,status,created) "
                "VALUES(?,?,?,?,?,?,?,'queued',?)",
                (job_id, owner, kind, question, start_date, end_date, work_notes, now),
            )
            db.execute("UPDATE jobs SET company=?,source=? WHERE id=?", (company, source, job_id))
            if kind == "skill_factory":
                db.execute("UPDATE jobs SET factory_ready='0' WHERE id=?", (job_id,))
            db.execute("UPDATE jobs SET access_scope=? WHERE id=?", (access, job_id))
            db.execute(
                "UPDATE jobs SET conversation_id=?,request_id=?,context=?,config=? WHERE id=?",
                (
                    conversation_id,
                    request_id,
                    json.dumps(context, ensure_ascii=False),
                    json.dumps(selected_config),
                    job_id,
                ),
            )
            db.execute("UPDATE conversations SET updated=? WHERE id=?", (now, conversation_id))
        return {
            "conversation_id": conversation_id,
            "job_id": job_id,
            "status": "queued",
            "provider": selected_config["provider"],
            "model": selected_config[selected_config["provider"] + "_model"],
            "config_revision": public["config_revision"],
            "next_step": "使用 kb_ai_result 查询结果；生成内容是草稿，不会自动保存或推送 Git",
        }

    def result(self, owner, job_id, admin=False, company=None):
        if not isinstance(job_id, str) or not re.fullmatch("[a-f0-9]{32}", job_id):
            raise ValueError("无效任务编号")
        with self.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row and row["owner"] == owner:
                self._conversation(db, owner, row["conversation_id"], company)
        if not row or row["owner"] != owner:
            raise ValueError("任务不存在或无权访问")
        data = dict(row)
        data["job_id"] = data.pop("id")
        config = normalize_legacy(json.loads(data.get("config") or "{}"))
        provider = config.get("provider", "magpie")
        data["provider"] = provider
        data["config_revision"] = config.get("config_revision")
        data["model"] = config.get(provider + "_model", MODEL)
        data.pop("context", None)
        data.pop("config", None)
        data.pop("claim_token", None)
        data["result"] = json.loads(data["result"]) if data["result"] else None
        if data["result"]:
            data["model"] = data["result"].get("model", data["model"])
        return data

    def listing(self, owner, admin=False, company="acme-travel"):
        with self.db() as db:
            query = "SELECT id AS job_id,owner,kind,question,start_date,end_date,status,created,finished FROM jobs "
            rows = db.execute(
                query
                + "WHERE owner=? AND company=? AND source='chat' AND conversation_id IN (SELECT id FROM conversations WHERE deleted_at IS NULL AND source='chat') ORDER BY created DESC LIMIT 50",
                (owner, company),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._cleanup(db, time.time())
            db.execute(
                "UPDATE jobs SET status='failed',error='处理超时或服务重启，请重新提交',finished=? "
                "WHERE status='running' AND started<?",
                (time.time(), time.time() - 960),
            )
            db.execute(
                "UPDATE jobs SET status='failed',finished=?,error='工厂任务未完成草稿绑定，请重新提交' WHERE kind='skill_factory' AND status='queued' AND factory_ready='0' AND created<?",
                (time.time(), time.time() - 60),
            )
            row = db.execute(
                "SELECT * FROM jobs WHERE status='queued' AND (kind!='skill_factory' OR factory_ready='1') ORDER BY created LIMIT 1"
            ).fetchone()
            if row:
                token = secrets.token_hex(16)
                db.execute(
                    "UPDATE jobs SET status='running',started=?,claim_token=? WHERE id=?",
                    (time.time(), token, row["id"]),
                )
                return dict(row, claim_token=token)
        return None

    def activate_factory(self, owner, job_id, company):
        self.result(owner, job_id, company=company)
        with self.db() as db:
            db.execute(
                "UPDATE jobs SET factory_ready='1' WHERE id=? AND owner=? AND company=? AND kind='skill_factory' AND status='queued'",
                (job_id, owner, company),
            )

    def finish(self, job_id, result=None, error=None, claim_token=None):
        payload = json.dumps(result, ensure_ascii=False) if result is not None else None
        if payload and len(payload.encode()) > 180000:
            raise ValueError("模型结果超过大小限制")
        with self.db() as db:
            changed = db.execute(
                "UPDATE jobs SET status=?,finished=?,result=?,error=?,draft_text='' WHERE id=? AND status='running' "
                "AND (? IS NULL OR claim_token=?)",
                (
                    "failed" if error else "done",
                    time.time(),
                    payload,
                    str(error)[:32000] if error else None,
                    job_id,
                    claim_token,
                    claim_token,
                ),
            )
            if changed.rowcount:
                db.execute(
                    "INSERT INTO events(job_id,kind,payload,at) VALUES(?,?,?,?)",
                    (
                        job_id,
                        "failed" if error else "done",
                        json.dumps({"job_id": job_id}),
                        time.time(),
                    ),
                )
            return changed.rowcount == 1

    def heartbeat(self, state="ready"):
        with self.db() as db:
            db.execute(
                "INSERT INTO worker(id,observed,state,model) VALUES(1,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET observed=excluded.observed,state=excluded.state,model=excluded.model",
                (time.time(), state, MODEL),
            )

    def worker_status(self):
        with self.db() as db:
            row = db.execute("SELECT observed,state,model FROM worker WHERE id=1").fetchone()
        return (
            dict(row, online=time.time() - row["observed"] < 45)
            if row
            else {"online": False, "model": MODEL}
        )

    @staticmethod
    def _cleanup(db, now):
        cutoff = now - 30 * 86400
        db.execute(
            "DELETE FROM events WHERE job_id IN (SELECT id FROM jobs WHERE created<? AND finished IS NOT NULL)",
            (cutoff,),
        )
        db.execute("DELETE FROM jobs WHERE created<? AND finished IS NOT NULL", (cutoff,))
        db.execute(
            "DELETE FROM conversations WHERE updated<? AND id NOT IN (SELECT conversation_id FROM jobs)",
            (cutoff,),
        )

    @staticmethod
    def _conversation(db, owner, ident, company=None):
        if not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{32}", ident):
            raise ValueError("无效会话编号")
        row = db.execute(
            "SELECT * FROM conversations WHERE id=? AND owner=? AND deleted_at IS NULL",
            (ident, owner),
        ).fetchone()
        if not row or (company is not None and row["company"] != company):
            raise ValueError("会话不存在或无权访问")
        return dict(row)

    def conversations(self, owner, company="acme-travel"):
        with self.db() as db:
            self._cleanup(db, time.time())
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM conversations WHERE owner=? AND company=? AND source='chat' AND deleted_at IS NULL ORDER BY updated DESC LIMIT 100",
                    (owner, company),
                )
            ]

    def history(self, owner, ident, company=None):
        with self.db() as db:
            info = self._conversation(db, owner, ident, company)
            if info["source"] != "chat":
                raise ValueError("评测会话请在评测结果中查看")
            rows = db.execute(
                "SELECT id FROM jobs WHERE conversation_id=? AND owner=? AND source='chat' ORDER BY created DESC LIMIT 100",
                (ident, owner),
            ).fetchall()
        info["messages"] = [self.result(owner, r["id"]) for r in reversed(rows)]
        return info

    def rename(self, owner, ident, title, company=None):
        if not isinstance(title, str):
            raise ValueError("请输入会话名称")
        title = " ".join(title.split())
        if not 1 <= len(title) <= 60 or any(
            unicodedata.category(char).startswith("C") for char in title
        ):
            raise ValueError("会话名称需要1–60个可见字符")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._conversation(db, owner, ident, company)
            db.execute(
                "UPDATE conversations SET title=? WHERE id=? AND owner=?", (title, ident, owner)
            )
        return {"id": ident, "title": title}

    def cancel(self, owner, ident, company=None):
        self.result(owner, ident, company=company)
        with self.db() as db:
            changed = db.execute(
                "UPDATE jobs SET status='cancelled',finished=?,draft_text='' WHERE id=? AND owner=? AND status IN ('queued','running')",
                (time.time(), ident, owner),
            )
            if changed.rowcount:
                db.execute(
                    "INSERT INTO events(job_id,kind,payload,at) VALUES(?,?,?,?)",
                    (ident, "cancelled", "{}", time.time()),
                )
        return {"ok": True}

    def delete_conversation(self, owner, ident, company=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._conversation(db, owner, ident, company)
            if db.execute(
                "SELECT 1 FROM jobs WHERE conversation_id=? AND status IN ('queued','running')",
                (ident,),
            ).fetchone():
                raise ValueError("请先停止此会话中正在生成的回答，再删除会话")
            db.execute(
                "UPDATE conversations SET deleted_at=? WHERE id=? AND owner=?",
                (time.time(), ident, owner),
            )
        return {"ok": True, "id": ident}

    def cancelled(self, ident):
        with self.db() as db:
            row = db.execute("SELECT status FROM jobs WHERE id=?", (ident,)).fetchone()
        return not row or row["status"] == "cancelled"

    def isolate_evaluations(self, owner, records):
        """Reclassify exact report-linked jobs. Preserve human turns and all results."""
        if not isinstance(owner, str) or not re.fullmatch("[a-z0-9_.-]{3,48}", owner):
            raise ValueError("无效账号")
        if not isinstance(records, list) or len(records) > 5000:
            raise ValueError("评测记录过多或格式错误")
        matched, conversations = set(), set()
        import hashlib

        from devpilot.knowledge.tenants import segment

        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for record in records:
                if not isinstance(record, dict) or not all(
                    isinstance(record.get(k), str)
                    for k in ("job_id", "conversation_id", "company", "question_sha256")
                ):
                    raise ValueError("评测关联信息无效")
                if not all(
                    re.fullmatch("[a-f0-9]{32}", record[k]) for k in ("job_id", "conversation_id")
                ) or not re.fullmatch("[a-f0-9]{64}", record["question_sha256"]):
                    raise ValueError("评测关联编号无效")
                segment(record["company"])
                row = db.execute(
                    "SELECT * FROM jobs WHERE id=? AND owner=? AND company=? AND conversation_id=?",
                    (record["job_id"], owner, record["company"], record["conversation_id"]),
                ).fetchone()
                if (
                    not row
                    or hashlib.sha256(row["question"].encode()).hexdigest()
                    != record["question_sha256"]
                ):
                    continue
                matched.add(row["id"])
                conversations.add(row["conversation_id"])
                db.execute("UPDATE jobs SET source='eval' WHERE id=?", (row["id"],))
            hidden = 0
            for ident in conversations:
                if not db.execute(
                    "SELECT 1 FROM jobs WHERE conversation_id=? AND source!='eval'", (ident,)
                ).fetchone():
                    hidden += db.execute(
                        "UPDATE conversations SET source='eval' WHERE id=? AND owner=? AND source!='eval'",
                        (ident, owner),
                    ).rowcount
        return {"matched_jobs": len(matched), "hidden_conversations": hidden}

    @staticmethod
    def _gateway(db):
        merged = {key: DEFAULTS[key] for key in GLOBAL_KEYS}
        try:
            row = db.execute("SELECT value FROM settings WHERE id=1").fetchone()
        except sqlite3.Error:
            row = None
        if row:
            data = json.loads(row[0])
            merged.update(global_settings({k: v for k, v in data.items() if k in GLOBAL_KEYS}))
        return merged

    def gateway(self):
        """Deployment-level magpie gateway connection shared by every company."""
        with self.db() as db:
            return self._gateway(db)

    @classmethod
    def _settings(cls, db, company="acme-travel"):
        merged = dict(DEFAULTS, **cls._gateway(db))
        row = db.execute(
            "SELECT value FROM company_settings WHERE company=?", (company,)
        ).fetchone()
        if row:
            merged.update(
                {k: v for k, v in normalize_legacy(json.loads(row[0])).items() if k in COMPANY_KEYS}
            )
        merged["magpie_default_model"] = merged["magpie_model"]
        return settings(merged)

    @classmethod
    def _public_settings(cls, db, company="acme-travel"):
        config = cls._settings(db, company)
        revisions = {
            r["provider"]: r["revision"]
            for r in db.execute(
                "SELECT provider,revision FROM company_secrets WHERE company=? AND provider IN ('deepseek','zhipu','custom','bailian','magpie')",
                (company,),
            )
        }
        try:
            grow = db.execute(
                "SELECT ciphertext,revision FROM ai_secrets WHERE provider='magpie'"
            ).fetchone()
        except sqlite3.Error:
            grow = None
        if grow:
            revisions["magpie"] = grow["revision"]
        revision = revisions.get(config["provider"], "")
        config_revision = hashlib.sha256(
            json.dumps([company, config, revisions], sort_keys=True).encode()
        ).hexdigest()
        flags = {}
        for provider in ("deepseek", "zhipu", "custom", "bailian", "magpie"):
            flags[provider + "_key_configured"] = provider in revisions
            flags[provider + "_credential_revision"] = revisions.get(provider, "")
            if provider in revisions:
                row = (
                    grow
                    if provider == "magpie"
                    else db.execute(
                        "SELECT ciphertext FROM company_secrets WHERE company=? AND provider=?",
                        (company, provider),
                    ).fetchone()
                )
                try:
                    from devpilot.ai.credentials import decrypt

                    flags[provider + "_key_hint"] = "…" + decrypt(row["ciphertext"])[-4:]
                except Exception:
                    pass
        return dict(
            config,
            **flags,
            configured=company == "acme-travel"
            or bool(
                db.execute("SELECT 1 FROM company_settings WHERE company=?", (company,)).fetchone()
            ),
            credential_revision=revision,
            config_revision=config_revision,
        )

    def settings(self, value=None, company="acme-travel"):
        with self.db() as db:
            if value is not None:
                db.execute("BEGIN IMMEDIATE")
                if not isinstance(value, dict):
                    raise ValueError("无效模型配置")
                value = dict(value)
                credentials = {
                    p: (value.pop(p + "_api_key", None), value.pop("clear_" + p + "_key", False))
                    for p in ("deepseek", "zhipu", "custom", "bailian", "magpie")
                }
                expected = value.pop("expected_config_revision", None)
                conn = {k: value.pop(k) for k in GLOBAL_KEYS if k in value}
                current = self._public_settings(db, company)
                if expected is not None and expected != current["config_revision"]:
                    raise ValueError("设置已被修改，请刷新页面后重试")
                selected = settings(dict(self._settings(db, company), **value))
                if selected["magpie_model"] not in selected["magpie_models"]:
                    if "magpie_models" in value:
                        raise ValueError("默认模型必须在启用白名单中")
                    if len(selected["magpie_models"]) >= 50:
                        raise ValueError("启用模型白名单已满")
                    selected["magpie_models"] = selected["magpie_models"] + [
                        selected["magpie_model"]
                    ]
                if conn:
                    merged_conn = dict(self._gateway(db), **global_settings(conn))
                    db.execute(
                        "INSERT INTO settings VALUES(1,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                        (json.dumps(merged_conn, ensure_ascii=False),),
                    )
                for provider, (supplied, clear) in credentials.items():
                    if type(clear) is not bool or (clear and supplied):
                        raise ValueError("不能同时保存与清除 API Key")
                    if supplied is not None and not isinstance(supplied, str):
                        raise ValueError("API Key 格式无效")
                    if supplied:
                        from devpilot.ai.credentials import encrypt

                        encrypted = encrypt(supplied, minimum=1 if provider == "magpie" else 8)
                        if provider == "magpie":
                            db.execute(
                                "INSERT INTO ai_secrets VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET ciphertext=excluded.ciphertext,revision=excluded.revision",
                                (provider, encrypted, secrets.token_hex(16)),
                            )
                        else:
                            db.execute(
                                "INSERT INTO company_secrets VALUES(?,?,?,?) ON CONFLICT(company,provider) DO UPDATE SET ciphertext=excluded.ciphertext,revision=excluded.revision",
                                (company, provider, encrypted, secrets.token_hex(16)),
                            )
                    elif clear:
                        if provider == "magpie":
                            db.execute("DELETE FROM ai_secrets WHERE provider='magpie'")
                        else:
                            db.execute(
                                "DELETE FROM company_secrets WHERE company=? AND provider=?",
                                (company, provider),
                            )
                if selected["provider"] in credentials:
                    if selected["provider"] == "magpie":
                        exists = db.execute(
                            "SELECT 1 FROM ai_secrets WHERE provider='magpie'"
                        ).fetchone()
                    else:
                        exists = db.execute(
                            "SELECT 1 FROM company_secrets WHERE company=? AND provider=?",
                            (company, selected["provider"]),
                        ).fetchone()
                    if not exists:
                        raise ValueError(
                            "选择该 API 引擎前请保存对应 API Key；清除时请切换到其他引擎"
                        )
                db.execute(
                    "INSERT INTO company_settings VALUES(?,?) ON CONFLICT(company) DO UPDATE SET value=excluded.value",
                    (
                        company,
                        json.dumps({k: selected[k] for k in COMPANY_KEYS}, ensure_ascii=False),
                    ),
                )
            return self._public_settings(db, company)

    def api_key(self, revision, company="acme-travel", provider="deepseek"):
        if provider not in ("deepseek", "zhipu", "custom", "bailian", "magpie"):
            raise ValueError("无效 API 引擎")
        with self.db() as db:
            if provider == "magpie":
                row = db.execute(
                    "SELECT ciphertext,revision FROM ai_secrets WHERE provider='magpie'"
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT ciphertext,revision FROM company_secrets WHERE company=? AND provider=?",
                    (company, provider),
                ).fetchone()
        if not row or not revision or row["revision"] != revision:
            raise ValueError("API Key 已清除或更换，请重新提交任务")
        from devpilot.ai.credentials import decrypt

        return decrypt(row["ciphertext"])

    def enabled_models(self, company="acme-travel"):
        """Company magpie whitelist for the ask page; marks models missing from the latest catalog. Never exposes secrets."""
        with self.db() as db:
            config = self._settings(db, company)
            row = db.execute(
                "SELECT value,updated FROM model_catalog WHERE provider='magpie'"
            ).fetchone()
        catalog = json.loads(row[0]) if row else {}
        checked = bool(row) and not catalog.get("error")
        entries = [m for m in catalog.get("models", []) if isinstance(m, dict)]
        ids = {m.get("id") for m in entries}
        names = {m.get("id"): m.get("name") for m in entries}
        return {
            "provider": config["provider"],
            "default": config["magpie_model"],
            "catalog_updated": row["updated"] if row else 0,
            "catalog_error": catalog.get("error") or "",
            "models": [
                {
                    "id": item,
                    "name": names.get(item) or item,
                    "status": "missing"
                    if checked and item not in ids
                    else ("unchecked" if not checked else "available"),
                }
                for item in config["magpie_models"]
            ],
        }

    def request_models(self, company="acme-travel"):
        with self.db() as db:
            db.execute(
                "INSERT INTO company_catalog_request VALUES(?,1) ON CONFLICT(company) DO UPDATE SET requested=1",
                (company,),
            )
        return {"requested": True}

    def take_model_request(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT company FROM company_catalog_request WHERE requested=1 ORDER BY company LIMIT 1"
            ).fetchone()
            if not row:
                return False
            db.execute("UPDATE company_catalog_request SET requested=0 WHERE company=?", (row[0],))
            return row[0]

    def models(self, company="acme-travel"):
        with self.db() as db:
            result = {
                r["provider"]: dict(json.loads(r["value"]), updated=r["updated"])
                for r in db.execute("SELECT * FROM company_catalog WHERE company=?", (company,))
            }
            row = db.execute("SELECT * FROM model_catalog WHERE provider='magpie'").fetchone()
            if row:
                result["magpie"] = dict(json.loads(row["value"]), updated=row["updated"])
            return result

    def authorize_scope(self, owner, company, scope, job_id="", conversation_id=""):
        """A permission change hides old context/results instead of trying to redact prose."""
        expected = json.dumps(scope, sort_keys=True, ensure_ascii=False)
        with self.db() as db:
            query = "SELECT access_scope FROM jobs WHERE owner=? AND company=?"
            args = [owner, company]
            if job_id:
                query += " AND id=?"
                args.append(job_id)
            if conversation_id:
                query += " AND conversation_id=?"
                args.append(conversation_id)
            rows = db.execute(query, args).fetchall()
        if any(r[0] != expected and not (not r[0] and scope["unrestricted"]) for r in rows):
            raise ValueError("公司项目配置已变化，历史任务已隔离，请新建会话")

    def save_models(self, provider, value, company="acme-travel"):
        with self.db() as db:
            if provider == "magpie":
                db.execute(
                    "INSERT INTO model_catalog VALUES(?,?,?) ON CONFLICT(provider) DO UPDATE SET value=excluded.value,updated=excluded.updated",
                    (provider, json.dumps(value), time.time()),
                )
            else:
                db.execute(
                    "INSERT INTO company_catalog VALUES(?,?,?,?) ON CONFLICT(company,provider) DO UPDATE SET value=excluded.value,updated=excluded.updated",
                    (company, provider, json.dumps(value), time.time()),
                )

    def event(self, ident, kind, payload):
        encoded = json.dumps(payload, ensure_ascii=False)
        if len(encoded.encode()) > 12000:
            raise ValueError("事件超过大小限制")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (ident,)).fetchone()
            if not row or row["status"] != "running":
                return False
            if kind == "delta":
                db.execute(
                    "UPDATE jobs SET draft_text=substr(draft_text || ?,1,32000) WHERE id=? AND status='running'",
                    (payload["text"], ident),
                )
            elif kind == "reset":
                db.execute("UPDATE jobs SET draft_text='' WHERE id=?", (ident,))
            db.execute(
                "INSERT INTO events(job_id,kind,payload,at) VALUES(?,?,?,?)",
                (ident, kind, encoded, time.time()),
            )
            db.execute(
                "DELETE FROM events WHERE job_id=? AND seq < COALESCE((SELECT seq FROM events WHERE job_id=? ORDER BY seq DESC LIMIT 1 OFFSET 2047),0)",
                (ident, ident),
            )
            return True

    def events(self, owner, ident, after=0):
        self.result(owner, ident)
        with self.db() as db:
            db.execute("BEGIN")
            job = db.execute("SELECT status,draft_text FROM jobs WHERE id=?", (ident,)).fetchone()
            rows = db.execute(
                "SELECT seq,kind,payload FROM events WHERE job_id=? AND seq>? ORDER BY seq LIMIT 100",
                (ident, after),
            ).fetchall()
            latest = (
                db.execute("SELECT max(seq) FROM events WHERE job_id=?", (ident,)).fetchone()[0]
                or 0
            )
            # Sequence IDs are global; detect retention gaps using the oldest job event.
            earliest = (
                db.execute("SELECT min(seq) FROM events WHERE job_id=?", (ident,)).fetchone()[0]
                or 0
            )
            if not after or (earliest and after < earliest - 1):
                return [
                    {
                        "seq": latest,
                        "kind": "snapshot",
                        "payload": {"text": job["draft_text"], "status": job["status"]},
                    }
                ]
            return [
                {"seq": r["seq"], "kind": r["kind"], "payload": json.loads(r["payload"])}
                for r in rows
            ]
