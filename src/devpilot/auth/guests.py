"""Isolated guest demo sessions: short-lived, rate-limited, never tied to user accounts."""

import hashlib
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    SHANGHAI: tzinfo = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - Windows boxes without tzdata fall back to fixed UTC+8
    SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

SESSION_LIFETIME = 2 * 3600
LOOKUP_GRACE = 24 * 3600
MAX_LIVE_SESSIONS = 2000
ACTOR_RE = re.compile(r"guest_[a-f0-9]{24}\Z")


def shanghai_day(at=None):
    return (
        datetime.fromtimestamp(at if at is not None else time.time(), SHANGHAI).date().isoformat()
    )


class GuestStore:
    def __init__(self, state_dir):
        directory = Path(state_dir)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "guests.sqlite3"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    digest TEXT PRIMARY KEY, actor TEXT NOT NULL, csrf TEXT NOT NULL,
                    company TEXT NOT NULL, ip TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS guest_sessions_actor ON sessions(actor);
                CREATE TABLE IF NOT EXISTS usage (
                    day TEXT NOT NULL, ip TEXT NOT NULL, count INTEGER NOT NULL,
                    PRIMARY KEY(day, ip));
                CREATE TABLE IF NOT EXISTS usage_global (day TEXT PRIMARY KEY, count INTEGER NOT NULL);
            """)
        self.path.chmod(0o600)

    def db(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def create(self, company, ip, replace_raw=None):
        from devpilot.config import guest_companies

        if company not in guest_companies():
            raise ValueError("访客演示未开放此公司")
        raw = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        actor = "guest_" + secrets.token_hex(12)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = time.time()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if replace_raw:
                db.execute(
                    "DELETE FROM sessions WHERE digest=?",
                    (hashlib.sha256(replace_raw.encode()).hexdigest(),),
                )
            db.execute("DELETE FROM sessions WHERE expires<?", (now - LOOKUP_GRACE,))
            live = db.execute("SELECT count(*) FROM sessions WHERE expires>=?", (now,)).fetchone()[
                0
            ]
            if live >= MAX_LIVE_SESSIONS:
                raise ValueError("访客演示当前繁忙，请稍后重试")
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?,?)",
                (digest, actor, csrf, company, ip, now, now + SESSION_LIFETIME),
            )
        return {
            "token": raw,
            "csrf": csrf,
            "actor": actor,
            "company": company,
            "expires": now + SESSION_LIFETIME,
        }

    def session(self, raw):
        if not raw or len(raw) > 256:
            return None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        now = time.time()
        with self.db() as db:
            row = db.execute("SELECT * FROM sessions WHERE digest=?", (digest,)).fetchone()
        if not row or row["expires"] < now:
            return None
        return dict(row)

    def revoke(self, raw):
        if not raw:
            return
        with self.db() as db:
            db.execute(
                "DELETE FROM sessions WHERE digest=?", (hashlib.sha256(raw.encode()).hexdigest(),)
            )

    def company_of(self, actor):
        """Bound company for a guest actor; expired rows survive 24h so running jobs can finish."""
        if not isinstance(actor, str) or not ACTOR_RE.fullmatch(actor):
            return None
        with self.db() as db:
            row = db.execute(
                "SELECT company,expires FROM sessions WHERE actor=? ORDER BY created DESC LIMIT 1",
                (actor,),
            ).fetchone()
        if not row or row["expires"] < time.time() - LOOKUP_GRACE:
            return None
        return row["company"]

    def consume(self, ip, ip_limit, global_limit):
        """Atomically consume one question slot; returns None or the valve that refused."""
        day = shanghai_day()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT count FROM usage WHERE day=? AND ip=?", (day, ip)).fetchone()
            ip_count = row["count"] if row else 0
            row = db.execute("SELECT count FROM usage_global WHERE day=?", (day,)).fetchone()
            global_count = row["count"] if row else 0
            if ip_count >= ip_limit:
                return "ip"
            if global_count >= global_limit:
                return "global"
            db.execute(
                "INSERT INTO usage VALUES(?,?,1) ON CONFLICT(day,ip) DO UPDATE SET count=count+1",
                (day, ip),
            )
            db.execute(
                "INSERT INTO usage_global VALUES(?,1) ON CONFLICT(day) DO UPDATE SET count=count+1",
                (day,),
            )
        return None

    def refund(self, ip):
        day = shanghai_day()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE usage SET count=max(count-1,0) WHERE day=? AND ip=?", (day, ip))
            db.execute("UPDATE usage_global SET count=max(count-1,0) WHERE day=?", (day,))

    def remaining(self, ip, ip_limit, global_limit):
        day = shanghai_day()
        with self.db() as db:
            row = db.execute("SELECT count FROM usage WHERE day=? AND ip=?", (day, ip)).fetchone()
            ip_count = row["count"] if row else 0
            row = db.execute("SELECT count FROM usage_global WHERE day=?", (day,)).fetchone()
            global_count = row["count"] if row else 0
        return min(max(ip_limit - ip_count, 0), max(global_limit - global_count, 0))
