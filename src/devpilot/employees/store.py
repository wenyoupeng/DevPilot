"""A separate bounded queue; company and job ownership are checked on every web access."""

import contextlib
import json
import re
import secrets
import sqlite3
import stat
import time
from pathlib import Path

from devpilot.config import data_path

COMPANY = "personal"
TERMINAL = {"completed", "partial", "failed", "cancelled", "policy_blocked"}
STATES = TERMINAL | {"queued", "running", "needs_login", "needs_verification"}
EMPLOYEES = {"boss_jobs": "BOSS直聘职位采集员"}
DEFAULT_KEYWORDS = [".NET开发", "vibe Coding", "AI应用", "AI Agent"]
STATE_KEYS = ("last_run", "login_state", "login_checked")


def parameters(body):
    keyword = str(body.get("keyword", "")).strip()
    if not 1 <= len(keyword) <= 80 or any(ord(c) < 32 for c in keyword):
        raise ValueError("关键词需为1–80个普通字符")
    employee = str(body.get("employee", "boss_jobs")).strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,29}", employee) or employee not in EMPLOYEES:
        raise ValueError("员工标识无效")
    city = str(body.get("city", "101010100")).strip()
    if not re.fullmatch(r"\d{9}", city):
        raise ValueError("城市代码应为9位数字")
    degree = body.get("degree", "不限")
    experience = body.get("experience", "不限")
    if degree not in (
        "不限",
        "学历不限",
        "大专及以下",
        "初中及以下",
        "高中",
        "中专/中技",
        "大专",
        "本科",
        "硕士",
        "博士",
    ):
        raise ValueError("学历筛选无效")
    if experience not in (
        "不限",
        "经验不限",
        "在校/应届",
        "1年以内",
        "1-3年",
        "3-5年",
        "5-10年",
        "10年以上",
    ):
        raise ValueError("经验筛选无效")
    values = {}
    for field, default, upper in [
        ("limit", 20, 50),
        ("salary_min", 0, 300),
        ("salary_max", 0, 300),
    ]:
        value = body.get(field, default)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= upper:
            raise ValueError("数量或薪资参数无效")
        values[field] = value
    if not values["limit"]:
        raise ValueError("采集数量至少1条")
    if (
        values["salary_min"]
        and values["salary_max"]
        and values["salary_min"] > values["salary_max"]
    ):
        raise ValueError("薪资下限不能高于上限")
    return dict(
        keyword=keyword,
        employee=employee,
        city=city,
        degree=degree,
        experience=experience,
        **values,
    )


def configuration(body):
    if body is None:
        body = {}
    if not isinstance(body, dict):
        raise ValueError("员工配置必须是对象")
    keywords = body.get("keywords", DEFAULT_KEYWORDS)
    if not isinstance(keywords, list) or not 1 <= len(keywords) <= 8:
        raise ValueError("关键词数量需在1到8个之间")
    seen = []
    for word in keywords:
        word = str(word).strip()
        if not 1 <= len(word) <= 40 or any(ord(c) < 32 for c in word):
            raise ValueError("关键词需为1–40个普通字符")
        if word not in seen:
            seen.append(word)
    moment = str(body.get("time", "17:00")).strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", moment):
        raise ValueError("定时需为HH:MM格式")
    checked = parameters(dict(body, keyword="配置校验"))
    checked.pop("keyword")
    profile = str(body.get("profile", "")).strip()
    if len(profile) > 1000 or any(ord(c) < 32 and c not in "\n\t" for c in profile):
        raise ValueError("求职者画像限1000个普通字符")
    return dict(
        checked,
        enabled=bool(body.get("enabled", True)),
        time=moment,
        keywords=seen,
        profile=profile,
    )


class Tasks:
    def __init__(self, root=None):
        self.root = Path(
            root
            or data_path("EMPLOYEE_QUEUE", "/var/lib/devpilot/employees", "/var/lib/kb-employees")
        )
        if self.root.is_symlink():
            raise ValueError("Invalid employee queue")
        self.root.mkdir(mode=0o2770, parents=True, exist_ok=True)
        self.path = self.root / "tasks.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Invalid employee database")
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,company TEXT NOT NULL,owner TEXT NOT NULL,
                parameters TEXT NOT NULL,request_id TEXT NOT NULL,status TEXT NOT NULL,created REAL,updated REAL,
                message TEXT NOT NULL,progress INTEGER DEFAULT 0,result TEXT,qr BLOB,check_login INTEGER DEFAULT 0,
                UNIQUE(company,owner,request_id))""")
            db.execute("CREATE TABLE IF NOT EXISTS heartbeat(id INTEGER PRIMARY KEY,observed REAL)")
            db.execute("""CREATE TABLE IF NOT EXISTS configs(company TEXT NOT NULL,owner TEXT NOT NULL,employee TEXT NOT NULL,
                payload TEXT NOT NULL,PRIMARY KEY(company,owner,employee))""")
        if stat.S_IMODE(self.path.stat().st_mode) != 0o660:
            self.path.chmod(0o660)
        journal = self.path.with_name(self.path.name + "-journal")
        if journal.exists() and stat.S_IMODE(journal.stat().st_mode) != 0o660:
            journal.chmod(0o660)

    @contextlib.contextmanager
    def db(self):
        for path in (self.path, self.path.with_name(self.path.name + "-journal")):
            if path.is_symlink():
                raise ValueError("Invalid employee database path")
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=TRUNCATE")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def public(row):
        out = {
            k: row[k]
            for k in (
                "id",
                "company",
                "owner",
                "status",
                "created",
                "updated",
                "message",
                "progress",
            )
        }
        out["parameters"] = json.loads(row["parameters"])
        out["has_qr"] = bool(row["qr"])
        out["has_result"] = bool(row["result"])
        return out

    def submit(self, company, owner, body):
        if company != COMPANY:
            raise ValueError("该员工仅在personal空间启用")
        params = parameters(body)
        rid = body.get("request_id", "")
        if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,80}", rid):
            raise ValueError("请刷新页面后重新提交")
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT * FROM tasks WHERE company=? AND owner=? AND request_id=?",
                (company, owner, rid),
            ).fetchone()
            if old:
                if json.loads(old["parameters"]) != params:
                    raise ValueError("相同提交编号的参数不同")
                return self.public(old)
            if (
                db.execute(
                    "SELECT count(*) FROM tasks WHERE status NOT IN ('completed','partial','failed','cancelled','policy_blocked')"
                ).fetchone()[0]
                >= 4
            ):
                raise ValueError("员工任务队列已满，请等待")
            if db.execute("SELECT count(*) FROM tasks").fetchone()[0] >= 500:
                raise ValueError("任务归档已满，请先由管理员归档")
            ident = secrets.token_hex(12)
            db.execute(
                "INSERT INTO tasks(id,company,owner,parameters,request_id,status,created,updated,message) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    company,
                    owner,
                    json.dumps(params, ensure_ascii=False),
                    rid,
                    "queued",
                    now,
                    now,
                    "等待职位采集员工",
                ),
            )
            return self.public(db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone())

    def listing(self, company, owner):
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM tasks WHERE company=? AND owner=? ORDER BY created DESC LIMIT 50",
                (company, owner),
            ).fetchall()
            beat = db.execute("SELECT observed FROM heartbeat WHERE id=1").fetchone()
        return {
            "tasks": [self.public(r) for r in rows],
            "worker_online": bool(beat and time.time() - beat[0] < 90),
        }

    def row(self, ident, company=None, owner=None):
        if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{24}", ident):
            raise ValueError("任务不存在或无权访问")
        with self.db() as db:
            row = db.execute("SELECT * FROM tasks WHERE id=?", (ident,)).fetchone()
        if (
            not row
            or (company is not None and row["company"] != company)
            or (owner is not None and row["owner"] != owner)
        ):
            raise ValueError("任务不存在或无权访问")
        return dict(row)

    def action(self, ident, company, owner, command):
        row = self.row(ident, company, owner)
        if row["status"] in TERMINAL:
            return self.public(row)
        with self.db() as db:
            if command == "cancel":
                db.execute(
                    "UPDATE tasks SET status='cancelled',message='用户已取消',qr=NULL,updated=? WHERE id=? AND company=? AND owner=? AND status NOT IN ('completed','partial','failed','cancelled','policy_blocked')",
                    (time.time(), ident, company, owner),
                )
            elif command == "check" and row["status"] == "needs_login":
                db.execute(
                    "UPDATE tasks SET check_login=check_login+1 WHERE id=? AND status='needs_login'",
                    (ident,),
                )
            else:
                raise ValueError("当前状态不能执行此操作")
        return self.public(self.row(ident))

    def config(self, company, owner, employee="boss_jobs"):
        if employee not in EMPLOYEES:
            raise ValueError("员工不存在")
        with self.db() as db:
            row = db.execute(
                "SELECT payload FROM configs WHERE company=? AND owner=? AND employee=?",
                (company, owner, employee),
            ).fetchone()
        saved = json.loads(row["payload"]) if row else {}
        merged = configuration(saved)
        merged.update({k: saved[k] for k in STATE_KEYS if k in saved})
        return merged

    def save_config(self, company, owner, body):
        if company != COMPANY:
            raise ValueError("该员工仅在personal空间启用")
        employee = body.get("employee", "boss_jobs") if isinstance(body, dict) else "boss_jobs"
        if employee not in EMPLOYEES:
            raise ValueError("员工不存在")
        merged = {
            **self.config(company, owner, employee),
            **configuration(dict(body, employee=employee)),
        }
        with self.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO configs(company,owner,employee,payload) VALUES(?,?,?,?)",
                (company, owner, employee, json.dumps(merged, ensure_ascii=False)),
            )
        return merged

    def set_state(self, company, owner, employee, **fields):
        allowed = {k: fields[k] for k in STATE_KEYS if k in fields}
        if not allowed or employee not in EMPLOYEES:
            return
        with self.db() as db:
            row = db.execute(
                "SELECT payload FROM configs WHERE company=? AND owner=? AND employee=?",
                (company, owner, employee),
            ).fetchone()
            payload = json.loads(row["payload"]) if row else configuration({})
            payload.update(allowed)
            db.execute(
                "INSERT OR REPLACE INTO configs(company,owner,employee,payload) VALUES(?,?,?,?)",
                (company, owner, employee, json.dumps(payload, ensure_ascii=False)),
            )

    def due_configs(self, hour_minute, today):
        out = []
        with self.db() as db:
            rows = db.execute("SELECT company,owner,employee,payload FROM configs").fetchall()
        for row in rows:
            try:
                p = json.loads(row["payload"])
            except ValueError:
                continue
            if (
                p.get("enabled")
                and p.get("time", "99:99") <= hour_minute
                and p.get("last_run") != today
            ):
                out.append((row["company"], row["owner"], row["employee"], p))
        return out

    def beat(self):
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO heartbeat VALUES(1,?)", (time.time(),))

    def recover(self):
        with self.db() as db:
            db.execute(
                "UPDATE tasks SET status='failed',qr=NULL,message='员工服务重启，原任务已停止；请重新提交',updated=? WHERE status IN ('running','needs_login','needs_verification')",
                (time.time(),),
            )

    def take(self):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM tasks WHERE status='queued' ORDER BY created LIMIT 1"
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE tasks SET status='running',message='检查站点访问规则',updated=? WHERE id=?",
                    (time.time(), row["id"]),
                )
        return dict(row) if row else None

    def update(self, ident, status, message, progress=None, result=None, qr=None):
        if status not in STATES:
            raise ValueError("Invalid task state")
        encoded = json.dumps(result, ensure_ascii=False) if result else None
        if encoded and len(encoded.encode()) > 10 * 1024 * 1024:
            raise ValueError("Result exceeds size limit")
        if qr and (len(qr) > 256 * 1024 or not qr.startswith(b"\x89PNG\r\n\x1a\n")):
            raise ValueError("Invalid login QR image")
        with self.db() as db:
            db.execute(
                "UPDATE tasks SET status=?,message=?,updated=?,progress=COALESCE(?,progress),result=COALESCE(?,result),qr=? WHERE id=? AND status NOT IN ('cancelled','completed','partial','failed','policy_blocked')",
                (status, message[:1000], time.time(), progress, encoded, qr, ident),
            )

    def set_result(self, ident, result):
        """已完成任务的结果在采集之后还会补上模型判断，所以单独允许更新。"""
        encoded = json.dumps(result, ensure_ascii=False)
        if len(encoded.encode()) > 10 * 1024 * 1024:
            raise ValueError("Result exceeds size limit")
        with self.db() as db:
            db.execute(
                "UPDATE tasks SET result=?,updated=? WHERE id=? AND status IN ('completed','partial')",
                (encoded, time.time(), ident),
            )

    def judging(self):
        """还有模型判断没回来的任务（只看最近3天）。"""
        with self.db() as db:
            rows = db.execute(
                """SELECT id,result FROM tasks WHERE status IN ('completed','partial') AND updated>?
                AND result LIKE '%"judge_pending"%'""",
                (time.time() - 3 * 86400,),
            ).fetchall()
        out = []
        for row in rows:
            result = json.loads(row["result"])
            if result.get("judge_pending"):
                out.append((row["id"], result))
        return out

    def previous(self, row):
        import datetime as dt

        zone = dt.timezone(dt.timedelta(hours=8))
        yesterday = dt.datetime.fromtimestamp(row["created"], zone).date() - dt.timedelta(days=1)
        params = json.loads(row["parameters"])
        params.pop("limit", None)
        params.pop("employee", None)
        with self.db() as db:
            records = db.execute(
                "SELECT parameters,result,created FROM tasks WHERE company=? AND owner=? AND status='completed' ORDER BY created DESC LIMIT 100",
                (row["company"], row["owner"]),
            ).fetchall()
        for prior in records:
            p = json.loads(prior["parameters"])
            p.pop("limit", None)
            p.pop("employee", None)
            if (
                p == params
                and dt.datetime.fromtimestamp(prior["created"], zone).date() == yesterday
            ):
                return json.loads(prior["result"])["jobs"]
        return None
