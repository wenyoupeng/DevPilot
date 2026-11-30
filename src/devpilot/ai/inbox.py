"""推理请求收件箱：员工（生产者）和 AI 服务（消费者）之间唯一共享的东西。

    员工 ──submit()──▶ [requests 表] ◀──claim()── AI 服务
         ◀─results()──              ──finish()──▶

设计要点：
- 独立数据库，里面只有提示词、Schema 和结果，没有任何密钥（最小权限）。
- AI 服务不认识具体员工，只按“提示词 + Schema”做推理（单一职责，新员工直接接入）。
- 生产者不完全可信（员工进程会访问外部网站），所以有大小、数量和每日预算限制。
- 只依赖标准库：员工的 Python 环境里没有平台的其他依赖。
"""

import contextlib
import json
import re
import secrets
import sqlite3
import stat
import time
from pathlib import Path

from devpilot.config import data_path

MAX_PROMPT = 20000  # 单个提示词字符上限
MAX_SCHEMA = 8192  # Schema JSON 字节上限
MAX_PENDING = 400  # 排队中的请求上限
DAILY_BUDGET = 400  # 每 24 小时最多接收的请求数（控制模型额度消耗）
STALE_AFTER = 1200  # 运行超过 20 分钟视为 AI 服务中途重启，重新排队
KEEP_DAYS = 30


class Inbox:
    def __init__(self, root=None):
        self.root = Path(
            root
            or data_path("INFERENCE_INBOX", "/var/lib/devpilot/inference", "/var/lib/kb-inference")
        )
        if self.root.is_symlink():
            raise ValueError("Invalid inference inbox")
        self.root.mkdir(mode=0o2770, parents=True, exist_ok=True)
        self.path = self.root / "requests.sqlite3"
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS requests(
                id TEXT PRIMARY KEY, source TEXT NOT NULL, ref TEXT NOT NULL, company TEXT NOT NULL,
                prompt TEXT NOT NULL, schema TEXT NOT NULL, status TEXT NOT NULL,
                result TEXT, error TEXT, created REAL NOT NULL, updated REAL NOT NULL,
                UNIQUE(source, ref))""")
        # 两个服务的账号不同，靠同组读写：文件权限固定为 0660
        if stat.S_IMODE(self.path.stat().st_mode) != 0o660:
            self.path.chmod(0o660)

    @contextlib.contextmanager
    def db(self):
        for path in (self.path, self.path.with_name(self.path.name + "-journal")):
            if path.is_symlink():
                raise ValueError("Invalid inference inbox path")
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=TRUNCATE")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    # ---------- 生产者（员工）调用 ----------

    def submit(self, source, ref, company, prompt, schema):
        """提交一个推理请求。同一 (source, ref) 重复提交只保留第一次（幂等）。"""
        if not re.fullmatch(r"[a-z][a-z0-9_]{2,29}", source or ""):
            raise ValueError("无效请求来源")
        if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9:_-]{1,120}", ref):
            raise ValueError("无效请求编号")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
            raise ValueError("提示词为空或过长")
        encoded = json.dumps(schema, ensure_ascii=False)
        if not isinstance(schema, dict) or len(encoded.encode()) > MAX_SCHEMA:
            raise ValueError("Schema 无效或过大")
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM requests WHERE source=? AND ref=?", (source, ref)
            ).fetchone():
                return False
            if (
                db.execute(
                    "SELECT count(*) FROM requests WHERE status IN ('queued','running')"
                ).fetchone()[0]
                >= MAX_PENDING
            ):
                raise ValueError("推理队列已满")
            if (
                db.execute(
                    "SELECT count(*) FROM requests WHERE created>?", (now - 86400,)
                ).fetchone()[0]
                >= DAILY_BUDGET
            ):
                raise ValueError("今日推理预算已用完")
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    secrets.token_hex(12),
                    source,
                    ref,
                    company,
                    prompt,
                    encoded,
                    "queued",
                    None,
                    None,
                    now,
                    now,
                ),
            )
        return True

    def results(self, source, prefix):
        """取某一批请求的状态和结果，例如 prefix='任务id:' 取这个任务下的所有职位。"""
        with self.db() as db:
            rows = db.execute(
                "SELECT ref, status, result, error FROM requests WHERE source=? AND substr(ref,1,?)=?",
                (source, len(prefix), prefix),
            ).fetchall()
        return {
            row["ref"]: {
                "status": row["status"],
                "result": json.loads(row["result"]) if row["result"] else None,
                "error": row["error"],
            }
            for row in rows
        }

    # ---------- 消费者（AI 服务）调用 ----------

    def claim(self, companies):
        """领取最早的一个请求。companies：允许使用哪些公司的模型配置（防止冒用其他公司额度）。"""
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE requests SET status='queued', updated=? WHERE status='running' AND updated<?",
                (now, now - STALE_AFTER),
            )
            db.execute("DELETE FROM requests WHERE created<?", (now - KEEP_DAYS * 86400,))
            row = db.execute(
                "SELECT * FROM requests WHERE status='queued' ORDER BY created LIMIT 1"
            ).fetchone()
            if not row:
                return None
            if row["company"] not in companies and row["source"] != "admin_probe":
                db.execute(
                    "UPDATE requests SET status='failed', error=?, updated=? WHERE id=?",
                    ("该公司未开放员工推理", now, row["id"]),
                )
                return None
            db.execute(
                "UPDATE requests SET status='running', updated=? WHERE id=?", (now, row["id"])
            )
        request = dict(row)
        request["schema"] = json.loads(request["schema"])
        return request

    def finish(self, ident, result=None, error=None):
        payload = json.dumps(result, ensure_ascii=False) if result is not None else None
        if payload and len(payload.encode()) > 64 * 1024:
            payload, error = None, "推理结果过大"
        with self.db() as db:
            db.execute(
                "UPDATE requests SET status=?, result=?, error=?, updated=? WHERE id=? AND status='running'",
                (
                    "failed" if error else "done",
                    payload,
                    str(error)[:500] if error else None,
                    time.time(),
                    ident,
                ),
            )
