"""Password accounts, revocable sessions/keys and bounded metadata-only audit."""

import base64
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from devpilot.config import legacy_company


def password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("密码需要 12–128 个字符，建议使用长密码或短语")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024, dklen=32
    )
    return (
        "scrypt$32768$8$3$"
        + base64.b64encode(salt).decode()
        + "$"
        + base64.b64encode(digest).decode()
    )


def password_matches(password, stored):
    if not isinstance(password, str) or len(password) > 128:
        return False
    try:
        algorithm, n, r, p, salt, expected = stored.split("$")
        if (algorithm, n, r, p) != ("scrypt", "32768", "8", "3"):
            return False
        digest = hashlib.scrypt(
            password.encode(),
            salt=base64.b64decode(salt, validate=True),
            n=32768,
            r=8,
            p=3,
            maxmem=64 * 1024 * 1024,
            dklen=32,
        )
        return hmac.compare_digest(digest, base64.b64decode(expected, validate=True))
    except (ValueError, TypeError):
        return False


DUMMY_HASH = password_hash("Not-a-real-user-password-2026")


def _validate_projects(projects, segment):
    for alias, project in projects.items():
        segment(alias)
        segment(project)
        if alias.casefold() == "@shared" or project.casefold() == "@shared":
            raise ValueError("@shared 是权限系统保留名称")
    folded = {}
    for alias, project in projects.items():
        prior = folded.setdefault(alias.casefold(), project)
        if prior != project:
            raise ValueError("项目别名大小写冲突")
    values = {}
    for project in projects.values():
        prior = values.setdefault(project.casefold(), project)
        if prior != project:
            raise ValueError("项目名称大小写冲突")


class AuthStore:
    def __init__(self, state, legacy_file):
        self.path = Path(state) / "admin.sqlite3"
        self.legacy_file = Path(legacy_file)
        self.basic_cache = {}
        self.cache_lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            existing = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL,
                    password TEXT NOT NULL, role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                    created REAL NOT NULL, company TEXT REFERENCES companies(name), identity_version INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS sessions (
                    digest TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    csrf TEXT NOT NULL, created REAL NOT NULL, last_seen REAL NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                    name TEXT NOT NULL, digest TEXT UNIQUE NOT NULL, suffix TEXT NOT NULL,
                    role TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL,
                    last_used REAL);
                CREATE TABLE IF NOT EXISTS legacy_state (
                    digest TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, last_used REAL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL,
                    action TEXT NOT NULL, ok INTEGER NOT NULL, duration_ms INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS search_details (
                    id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT NOT NULL, company TEXT NOT NULL,
                    arguments TEXT NOT NULL, result TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS login_failures (
                    at REAL NOT NULL, ip TEXT NOT NULL, username TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS events_at ON events(at);
                CREATE INDEX IF NOT EXISTS failures_ip ON login_failures(ip,at);
                CREATE TABLE IF NOT EXISTS companies(name TEXT PRIMARY KEY, projects TEXT NOT NULL DEFAULT '{}');
                CREATE TABLE IF NOT EXISTS git_projects(company TEXT NOT NULL, project TEXT NOT NULL,
                    project_id TEXT NOT NULL UNIQUE, PRIMARY KEY(company,project));
                CREATE TABLE IF NOT EXISTS git_project_aliases(company TEXT NOT NULL, project TEXT NOT NULL,
                    remote TEXT NOT NULL, PRIMARY KEY(company,remote));
                CREATE TABLE IF NOT EXISTS company_members(username TEXT NOT NULL, company TEXT NOT NULL REFERENCES companies(name), PRIMARY KEY(username,company));
                CREATE TABLE IF NOT EXISTS company_migrations(id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS project_access(username TEXT NOT NULL,company TEXT NOT NULL,
                    project TEXT NOT NULL,permission TEXT NOT NULL,PRIMARY KEY(username,company,project));
            """)
            db.execute(
                "INSERT OR IGNORE INTO companies(name,projects) VALUES(?,?)",
                (
                    legacy_company(),
                    json.dumps(
                        {
                            "order-core": "order-core",
                            "gateway-infra": "gateway-infra",
                            "devpilot-arch": "devpilot-arch",
                            "finance": "finance",
                            "channel-integration": "channel-integration",
                            "currencyapi": "currencyapi",
                        }
                    ),
                ),
            )
            if not db.execute("SELECT 1 FROM company_migrations WHERE id=1").fetchone():
                db.execute(
                    "INSERT OR IGNORE INTO company_members SELECT username,? FROM users",
                    (legacy_company(),),
                )
                db.execute("INSERT INTO company_migrations VALUES(1)")
            if "search_matches" not in {r[1] for r in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN search_matches INTEGER")
            if "company" not in {r[1] for r in db.execute("PRAGMA table_info(api_keys)")}:
                db.execute(
                    "ALTER TABLE api_keys ADD COLUMN company TEXT NOT NULL DEFAULT '"
                    + legacy_company().replace("'", "''")
                    + "'"
                )
            if existing and "company" not in {r[1] for r in db.execute("PRAGMA table_info(users)")}:
                db.execute("ALTER TABLE users ADD COLUMN company TEXT REFERENCES companies(name)")
                db.execute(
                    "ALTER TABLE users ADD COLUMN identity_version INTEGER NOT NULL DEFAULT 0"
                )
            if "deleted" not in {r[1] for r in db.execute("PRAGMA table_info(users)")}:
                db.execute("ALTER TABLE users ADD COLUMN deleted REAL")
            # Legacy rows stay untouched until an explicit, backed-up migration.
            db.executescript("""
                CREATE TRIGGER IF NOT EXISTS identity_insert BEFORE INSERT ON users BEGIN
                    SELECT CASE WHEN NEW.identity_version!=1 OR NOT (
                        (NEW.role='admin' AND NEW.company IS NULL) OR
                        (NEW.role IN ('owner','viewer') AND NEW.company IS NOT NULL
                         AND EXISTS(SELECT 1 FROM companies WHERE name=NEW.company)))
                        THEN RAISE(ABORT,'invalid account identity') END;
                END;
                CREATE TRIGGER IF NOT EXISTS identity_update BEFORE UPDATE ON users
                WHEN OLD.identity_version=1 OR NEW.identity_version=1 BEGIN
                    SELECT CASE WHEN NEW.identity_version!=1 OR NOT (
                        (NEW.role='admin' AND NEW.company IS NULL) OR
                        (NEW.role IN ('owner','viewer') AND NEW.company IS NOT NULL
                         AND EXISTS(SELECT 1 FROM companies WHERE name=NEW.company)))
                        THEN RAISE(ABORT,'invalid account identity') END;
                    SELECT CASE WHEN OLD.identity_version=1 AND
                        (OLD.company IS NOT NEW.company OR (OLD.role='admin')!=(NEW.role='admin'))
                        THEN RAISE(ABORT,'account company is immutable') END;
                END;
            """)
        self.path.chmod(0o600)
        with self.db() as db:
            if "display" not in {
                r[1] for r in db.execute("PRAGMA table_info(git_project_aliases)")
            }:
                db.execute(
                    "ALTER TABLE git_project_aliases ADD COLUMN display TEXT NOT NULL DEFAULT ''"
                )

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=3000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def configured(self):
        with self.db() as db:
            return db.execute("SELECT count(*) FROM users").fetchone()[0] > 0

    def basic(self, raw, ip):
        """Cache expensive verification briefly; check account/password state every request."""
        if not isinstance(raw, str) or len(raw) > 1024:
            return None
        try:
            username, password = base64.b64decode(raw, validate=True).decode("utf-8").split(":", 1)
            username = username.strip().lower()
        except (ValueError, UnicodeError):
            return None
        digest, now = (
            hashlib.sha256((username + "\0" + password).encode()).hexdigest(),
            time.monotonic(),
        )
        with self.cache_lock:
            cached = self.basic_cache.get(digest)
        if cached and cached["until"] > now:
            with self.db() as db:
                row = db.execute(
                    "SELECT id,username,role,enabled,password FROM users WHERE id=?",
                    (cached["id"],),
                ).fetchone()
            if row and row["enabled"] and hmac.compare_digest(row["password"], cached["hash"]):
                return {
                    "role": "write" if row["role"] == "admin" else "read",
                    "actor": row["username"],
                    "bucket": "user:" + str(row["id"]),
                }
            with self.cache_lock:
                self.basic_cache.pop(digest, None)
        user = self.verify_password(username, password, ip)
        if not user:
            return None
        with self.db() as db:
            row = db.execute(
                "SELECT enabled,password,role FROM users WHERE id=?", (user["id"],)
            ).fetchone()
        if not row or not row["enabled"] or row["password"] != user["_verified_hash"]:
            return None
        with self.cache_lock:
            self.basic_cache = {k: v for k, v in self.basic_cache.items() if v["until"] > now}
            if len(self.basic_cache) >= 256:
                self.basic_cache.pop(next(iter(self.basic_cache)))
            self.basic_cache[digest] = {
                "until": now + 30,
                "id": user["id"],
                "hash": user["_verified_hash"],
            }
        return {
            "role": "write" if row["role"] == "admin" else "read",
            "actor": user["username"],
            "bucket": "user:" + str(user["id"]),
        }

    @staticmethod
    def _check_actor_permission(actor, role, company):
        if actor["role"] != "admin" and not (
            actor["role"] == "owner" and role == "viewer" and actor["company"] == company
        ):
            raise ValueError("无权创建此账号")

    def create_user(self, username, password, role="viewer", company=None, actor=None):
        username = username.strip().lower() if isinstance(username, str) else ""
        if not re.fullmatch(r"[a-z0-9_.-]{3,48}", username):
            raise ValueError("账号需要 3–48 位字母、数字、下划线或短横线")
        if role not in {"admin", "owner", "viewer"}:
            raise ValueError("无效的账号权限")
        if actor is not None:
            actor = self.identity(actor["id"])
            self._check_actor_permission(actor, role, company)
        elif self.configured():
            raise ValueError("创建账号需要明确操作者")
        if (role == "admin") != (company is None):
            raise ValueError("平台管理员不能绑定公司，公司账号必须绑定唯一公司")
        encoded = password_hash(password)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if actor is not None:
                actor = self.identity(actor["id"])
                self._check_actor_permission(actor, role, company)
            elif db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("创建账号需要明确操作者")
            if (
                company is not None
                and not db.execute("SELECT 1 FROM companies WHERE name=?", (company,)).fetchone()
            ):
                raise ValueError("公司尚未登记")
            if db.execute("SELECT count(*) FROM users WHERE enabled=1").fetchone()[0] >= 20:
                raise ValueError("账号数量已达到上限")
            try:
                cursor = db.execute(
                    "INSERT INTO users(username,password,role,created,company,identity_version) VALUES(?,?,?,?,?,1)",
                    (username, encoded, role, time.time(), company),
                )
                if company:
                    db.execute("INSERT INTO company_members VALUES(?,?)", (username, company))
            except sqlite3.IntegrityError:
                raise ValueError("账号已存在") from None
        return cursor.lastrowid

    @staticmethod
    def public_identity(row):
        return {
            "id": row["id"],
            "username": row["username"],
            "role": row["role"],
            "company": row["company"],
            "account_type": "platform_admin" if row["role"] == "admin" else "company_user",
            "company_role": None
            if row["role"] == "admin"
            else ("owner" if row["role"] == "owner" else "member"),
            "capabilities": (
                ["platform", "accounts", "models"]
                if row["role"] == "admin"
                else ["business", "keys"]
                + (["accounts", "review"] if row["role"] == "owner" else [])
            ),
        }

    def identity(self, user_id):
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM users WHERE id=? AND enabled=1 AND identity_version=1", (user_id,)
            ).fetchone()
        if not row:
            raise ValueError("账号未启用或尚未完成迁移")
        return self.public_identity(row)

    def manages(self, actor, target, allow_self=False):
        target_columns = target.keys()
        if "deleted" in target_columns and target["deleted"] is not None:
            return False
        if actor["id"] == target["id"]:
            return allow_self
        return actor["role"] == "admin" or (
            actor["role"] == "owner"
            and target["role"] == "viewer"
            and actor["company"] == target["company"]
            and target["identity_version"] == 1
        )

    def companies(self, username=None):
        with self.db() as db:
            rows = (
                db.execute("SELECT name,projects FROM companies ORDER BY name").fetchall()
                if username is None
                else db.execute(
                    "SELECT c.name,c.projects FROM companies c JOIN users u ON u.company=c.name WHERE u.username=? AND u.role IN ('owner','viewer') AND u.identity_version=1 AND u.enabled=1",
                    (username,),
                ).fetchall()
            )
        return [
            {
                "name": r["name"],
                "company_id": self.company_id(r["name"]),
                "projects": json.loads(r["projects"]),
            }
            for r in rows
        ]

    def company(self, username, name):
        from devpilot.knowledge.tenants import segment

        segment(name)
        with self.db() as db:
            row = db.execute(
                "SELECT c.projects FROM companies c JOIN users u ON u.company=c.name WHERE u.username=? AND u.company=? AND u.role IN ('owner','viewer') AND u.identity_version=1 AND u.enabled=1",
                (username, name),
            ).fetchone()
        if not row:
            raise ValueError("无权访问此公司知识库")
        return {
            "name": name,
            "company_id": self.company_id(name),
            "projects": json.loads(row["projects"]),
        }

    def platform_admin(self, username):
        with self.db() as db:
            row = db.execute(
                "SELECT 1 FROM users WHERE username=? AND role='admin' AND company IS NULL AND enabled=1 AND identity_version=1",
                (username,),
            ).fetchone()
        return row is not None

    def company_registered(self, name):
        """Membership-free company lookup, reserved for full-access platform admins."""
        from devpilot.knowledge.tenants import segment

        segment(name)
        with self.db() as db:
            row = db.execute("SELECT projects FROM companies WHERE name=?", (name,)).fetchone()
        if not row:
            raise ValueError("公司未登记")
        return {
            "name": name,
            "company_id": self.company_id(name),
            "projects": json.loads(row["projects"]),
        }

    @staticmethod
    def company_id(name):
        return hashlib.sha256(name.encode()).hexdigest()[:16]

    def company_name(self, ident):
        for row in self.companies():
            if row["company_id"] == ident:
                return row["name"]
        raise ValueError("公司不存在")

    def access_scope(self, username, company):
        info = self.company(username, company)
        return {
            "projects": sorted(set(info["projects"].values())),
            "shared_read": True,
            "unrestricted": True,
        }

    def git_project_aliases(self, company):
        with self.db() as db:
            rows = db.execute(
                "SELECT project,remote,display FROM git_project_aliases WHERE company=? ORDER BY project,remote",
                (company,),
            ).fetchall()
        result = {}
        for row in rows:
            host, port, path = json.loads(row["remote"])
            result.setdefault(row["project"], []).append(
                row["display"]
                or "ssh://git@" + host + (":" + str(port) if port else "") + "/" + path + ".git"
            )
        return result

    def company_git_projects(self, company):
        with self.db() as db:
            row = db.execute("SELECT projects FROM companies WHERE name=?", (company,)).fetchone()
            if not row:
                raise ValueError("公司未登记")
            configured = set(json.loads(row["projects"]).values())
            rows = db.execute(
                """SELECT p.project_id, p.project FROM git_projects p
                WHERE p.company=? AND EXISTS (SELECT 1 FROM git_project_aliases a
                    WHERE a.company=p.company AND a.project=p.project)
                ORDER BY p.project""",
                (company,),
            ).fetchall()
        return [
            {"id": row["project_id"], "name": row["project"]}
            for row in rows
            if row["project"] in configured
        ]

    def registered_git_projects(self, username, company):
        """Read the owner's current projects with a configured Git remote."""
        with self.db() as db:
            user_row = db.execute(
                "SELECT role, company, enabled FROM users WHERE username=? AND identity_version=1 AND deleted IS NULL",
                (username,),
            ).fetchone()
            if user_row and user_row["role"] == "admin" and user_row["enabled"]:
                from devpilot.config import admin_full_access

                if admin_full_access():
                    rows = db.execute(
                        """SELECT p.project_id, p.project, c.projects
                        FROM companies c JOIN git_projects p ON p.company=c.name
                        WHERE c.name=?
                            AND EXISTS (SELECT 1 FROM git_project_aliases a
                                WHERE a.company=p.company AND a.project=p.project)
                        ORDER BY p.project""",
                        (company,),
                    ).fetchall()
                    return [
                        {"id": row["project_id"], "name": row["project"]}
                        for row in rows
                        if row["project"] in json.loads(row["projects"]).values()
                    ]
            rows = db.execute(
                """SELECT p.project_id, p.project, c.projects
                FROM users u JOIN companies c ON c.name=u.company
                JOIN git_projects p ON p.company=c.name
                WHERE u.username=? AND u.company=? AND u.role='owner'
                    AND u.enabled=1 AND u.identity_version=1 AND u.deleted IS NULL
                    AND EXISTS (SELECT 1 FROM git_project_aliases a
                        WHERE a.company=p.company AND a.project=p.project)
                ORDER BY p.project""",
                (username, company),
            ).fetchall()
        return [
            {"id": row["project_id"], "name": row["project"]}
            for row in rows
            if row["project"] in json.loads(row["projects"]).values()
        ]

    @staticmethod
    def require_company_manager(db, actor, company):
        account = db.execute(
            "SELECT role,company FROM users WHERE username=? AND enabled=1 AND identity_version=1",
            (actor,),
        ).fetchone()
        if not account or not (
            account["role"] == "admin"
            or (account["role"] == "owner" and account["company"] == company)
        ):
            raise ValueError("需要本公司负责人或平台管理员权限")

    def configure_git_aliases(self, actor, company, aliases, connection=None):
        from devpilot.knowledge.git_identity import normalize_git_remote

        if not isinstance(aliases, dict) or len(aliases) > 100:
            raise ValueError("Git 地址配置必须是项目到地址列表的对象")
        with self.db() if connection is None else contextlib.nullcontext(connection) as db:
            self.require_company_manager(db, actor, company)
            row = db.execute("SELECT projects FROM companies WHERE name=?", (company,)).fetchone()
            if not row:
                raise ValueError("公司未登记")
            projects = set(json.loads(row["projects"]).values())
            normalized = {}
            for project, urls in aliases.items():
                if project not in projects or not isinstance(urls, list) or len(urls) > 50:
                    raise ValueError("项目未登记或 Git 地址列表无效")
                for url in urls:
                    host, port, path = normalize_git_remote(url)
                    canonical = json.dumps(
                        [host, port, path], ensure_ascii=False, separators=(",", ":")
                    )
                    if canonical in normalized and normalized[canonical][0] != project:
                        raise ValueError("Git 地址已属于其他项目")
                    normalized[canonical] = (project, url)
            db.execute("DELETE FROM git_project_aliases WHERE company=?", (company,))
            for remote, (project, display) in normalized.items():
                db.execute(
                    "INSERT OR IGNORE INTO git_projects VALUES(?,?,?)",
                    (company, project, secrets.token_hex(16)),
                )
                db.execute(
                    "INSERT INTO git_project_aliases(company,project,remote,display) VALUES(?,?,?,?)",
                    (company, project, remote, display),
                )

    def resolve_git_project(self, username, company, remote="", directory=""):
        from devpilot.knowledge.git_identity import normalize_git_remote

        info = self.company(username, company)
        if remote:
            host, port, path = normalize_git_remote(remote)
            canonical = json.dumps([host, port, path], ensure_ascii=False, separators=(",", ":"))
            with self.db() as db:
                row = db.execute(
                    "SELECT p.project,p.project_id FROM git_project_aliases a JOIN git_projects p ON p.company=a.company AND p.project=a.project WHERE a.company=? AND a.remote=?",
                    (company, canonical),
                ).fetchone()
            if not row or row["project"] not in info["projects"].values():
                return {"status": "unknown"}
            return {
                "status": "matched",
                "project_id": row["project_id"],
                "project": row["project"],
                "knowledge_directory": "项目/" + row["project"],
            }
        matches = (
            {v for k, v in info["projects"].items() if k.casefold() == directory.casefold()}
            if directory
            else set()
        )
        if len(matches) != 1:
            return {"status": "ambiguous" if matches else "unknown"}
        project = next(iter(matches))
        with self.db() as db:
            row = db.execute(
                "SELECT project_id FROM git_projects WHERE company=? AND project=?",
                (company, project),
            ).fetchone()
        return {
            "status": "matched_legacy",
            "project_id": row[0] if row else None,
            "project": project,
            "knowledge_directory": "项目/" + project,
        }

    def configure_company_with_git(self, actor, name, projects, aliases):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.configure_company(actor, name, projects, connection=db)
            self.configure_git_aliases(actor, name, aliases, connection=db)

    def configure_company(self, actor, name, projects, connection=None):
        with self.db() as db:
            self.require_company_manager(db, actor, name)
        from devpilot.knowledge.tenants import segment

        segment(name)
        if name in {"项目", "共享知识", "模板", "MCP收件箱"}:
            raise ValueError("公司名称不能使用保留目录名")
        if not isinstance(projects, dict) or len(projects) > 100:
            raise ValueError("项目映射需要对象，最多100项")
        _validate_projects(projects, segment)
        with self.db() if connection is None else contextlib.nullcontext(connection) as db:
            self.require_company_manager(db, actor, name)
            account = db.execute("SELECT role FROM users WHERE username=?", (actor,)).fetchone()
            if (
                account["role"] != "admin"
                and not db.execute("SELECT 1 FROM companies WHERE name=?", (name,)).fetchone()
            ):
                raise ValueError("只有平台管理员可以登记新公司")
            for row in db.execute("SELECT name FROM companies"):
                if row[0] != name and row[0].casefold() == name.casefold():
                    raise ValueError("公司名称大小写冲突")
            if (
                not db.execute("SELECT 1 FROM companies WHERE name=?", (name,)).fetchone()
                and db.execute("SELECT count(*) FROM companies").fetchone()[0] >= 20
            ):
                raise ValueError("公司数量已达上限")
            previous = db.execute("SELECT projects FROM companies WHERE name=?", (name,)).fetchone()
            old_projects = set(json.loads(previous["projects"]).values()) if previous else set()
            db.execute(
                "INSERT INTO companies VALUES(?,?) ON CONFLICT(name) DO UPDATE SET projects=excluded.projects",
                (name, json.dumps(projects, ensure_ascii=False)),
            )
            for project in set(projects.values()) - old_projects:
                db.execute(
                    "INSERT OR IGNORE INTO git_projects VALUES(?,?,?)",
                    (name, project, secrets.token_hex(16)),
                )

    def company_membership(self, username, company, enabled):
        raise ValueError("公司绑定创建后不可更改，请创建独立公司账号或执行明确的迁移")

    def verify_password(self, username, password, ip="unknown"):
        username = username.strip().lower()[:100] if isinstance(username, str) else ""
        ip = str(ip)[:64]
        now = time.time()
        with self.db() as db:
            db.execute("DELETE FROM login_failures WHERE at < ?", (now - 600,))
            failures = db.execute(
                "SELECT count(*) FROM login_failures WHERE ip=?", (ip,)
            ).fetchone()[0]
            specific = db.execute(
                "SELECT count(*) FROM login_failures WHERE ip=? AND username=?", (ip, username)
            ).fetchone()[0]
            if failures >= 30 or specific >= 10:
                raise ValueError("尝试次数过多，请 10 分钟后再试")
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        valid = password_matches(password, user["password"] if user else DUMMY_HASH)
        if not valid or not user or not user["enabled"]:
            with self.db() as db:
                db.execute("INSERT INTO login_failures VALUES(?,?,?)", (now, ip, username))
                db.execute(
                    "DELETE FROM login_failures WHERE rowid NOT IN "
                    "(SELECT rowid FROM login_failures ORDER BY at DESC LIMIT 5000)"
                )
            self.audit(username or "unknown", "login", False)
            return None
        if user["identity_version"] != 1:
            raise ValueError("账号尚未完成单公司迁移，请联系平台管理员")
        return dict(self.public_identity(user), _verified_hash=user["password"])

    def login(self, username, password, ip):
        user = self.verify_password(username, password, ip)
        if not user:
            return None
        raw, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), time.time()
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT enabled,password,role FROM users WHERE id=?", (user["id"],)
            ).fetchone()
            if (
                not current
                or not current["enabled"]
                or current["password"] != user["_verified_hash"]
            ):
                return None
            user["role"] = current["role"]
            db.execute("DELETE FROM sessions WHERE expires<? OR last_seen<?", (now, now - 1800))
            db.execute(
                "DELETE FROM sessions WHERE user_id=? AND digest NOT IN "
                "(SELECT digest FROM sessions WHERE user_id=? ORDER BY created DESC LIMIT 4)",
                (user["id"], user["id"]),
            )
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?,?)",
                (digest, user["id"], csrf, now, now, now + 8 * 3600),
            )
        self.audit(user["username"], "login", True)
        return {
            "token": raw,
            "csrf": csrf,
            "user": {k: v for k, v in user.items() if not k.startswith("_")},
        }

    def session(self, raw):
        if not raw or len(raw) > 256:
            return None
        digest, now = hashlib.sha256(raw.encode()).hexdigest(), time.time()
        with self.db() as db:
            row = db.execute(
                "SELECT s.*,u.username,u.role,u.company,u.identity_version,u.enabled FROM sessions s "
                "JOIN users u ON u.id=s.user_id WHERE s.digest=?",
                (digest,),
            ).fetchone()
            if (
                not row
                or not row["enabled"]
                or row["identity_version"] != 1
                or row["expires"] < now
                or row["last_seen"] < now - 1800
            ):
                return None
            if row["last_seen"] < now - 60:
                db.execute("UPDATE sessions SET last_seen=? WHERE digest=?", (now, digest))
            return dict(row)

    def logout(self, raw):
        if raw:
            with self.db() as db:
                db.execute(
                    "DELETE FROM sessions WHERE digest=?",
                    (hashlib.sha256(raw.encode()).hexdigest(),),
                )

    def change_password(self, user_id, current, new):
        with self.db() as db:
            user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user or not password_matches(current, user["password"]):
            raise ValueError("当前密码不正确")
        encoded = password_hash(new)
        with self.db() as db:
            changed = db.execute(
                "UPDATE users SET password=? WHERE id=? AND password=? AND enabled=1",
                (encoded, user_id, user["password"]),
            )
            if changed.rowcount != 1:
                raise ValueError("账号状态或密码已改变，请重新登录")
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        self.audit(user["username"], "password_changed", True)

    def legacy(self):
        try:
            with self.legacy_file.open("rb") as stream:
                data = stream.read(65537)
            if len(data) > 65536:
                return []
            return [
                x
                for x in json.loads(data)["credentials"]
                if re.fullmatch("[0-9a-f]{64}", x.get("sha256", ""))
                and x.get("role") in {"read", "write"}
            ]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def bearer(self, raw):
        if not raw or len(raw) > 256:
            return None
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.db() as db:
            key = db.execute(
                "SELECT k.*,u.enabled AS user_enabled,u.username,u.role AS user_role,u.company AS user_company,u.identity_version "
                "FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.digest=?",
                (digest,),
            ).fetchone()
            if (
                key
                and key["enabled"]
                and key["user_enabled"]
                and key["identity_version"] == 1
                and key["user_role"] in ("owner", "viewer")
                and key["user_company"] == key["company"]
            ):
                db.execute("UPDATE api_keys SET last_used=? WHERE id=?", (time.time(), key["id"]))
                return {
                    "role": "write",
                    "actor": key["username"],
                    "id": key["id"],
                    "bucket": digest,
                    "company": key["company"],
                }
            return None  # Unbound legacy Keys cannot satisfy single-company authorization.

    def keys(self, user_id, admin=False, company=None):
        with self.db() as db:
            rows = db.execute(
                "SELECT k.id,k.name,k.suffix,k.enabled,k.created,k.last_used,k.company,u.username "
                "FROM api_keys k JOIN users u ON u.id=k.user_id "
                + ("" if admin else "WHERE k.user_id=? ")
                + "ORDER BY k.created DESC",
                () if admin else (user_id,),
            ).fetchall()
            result = [
                dict(r, legacy=False) for r in rows if company is None or r["company"] == company
            ]
            if admin and os.environ.get("KB_LEGACY_BEARER") == "1":
                for index, entry in enumerate(self.legacy()):
                    row = db.execute(
                        "SELECT enabled,last_used FROM legacy_state WHERE digest=?",
                        (entry["sha256"],),
                    ).fetchone()
                    result.append(
                        {
                            "id": f"legacy-{index}",
                            "name": "本机 Codex / Cursor"
                            if entry["role"] == "read"
                            else "初始可写连接",
                            "suffix": "原有密钥",
                            "enabled": row["enabled"] if row else 1,
                            "created": None,
                            "last_used": row["last_used"] if row else None,
                            "username": "兼容连接",
                            "legacy": True,
                        }
                    )
            return result

    def create_key(self, user, name, company=None):
        name = str(name).strip()
        if not 1 <= len(name) <= 60:
            raise ValueError("请填写密钥名称")
        user = self.identity(user["id"])
        company = company or user["company"]
        if user["role"] == "admin":
            raise ValueError("平台管理员不能签发业务 Key")
        self.company(user["username"], company)
        token = "kbm_" + secrets.token_urlsafe(32)
        key_id = secrets.token_hex(12)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            user = self.identity(user["id"])
            self.company(user["username"], company)
            if (
                db.execute(
                    "SELECT count(*) FROM api_keys WHERE user_id=? AND enabled=1", (user["id"],)
                ).fetchone()[0]
                >= 20
            ):
                raise ValueError("每个账号最多保留 20 个启用的访问密钥")
            # Keep the legacy column for rollback; authorization ignores its value.
            db.execute(
                "INSERT INTO api_keys(id,user_id,name,digest,suffix,role,created,company) VALUES(?,?,?,?,?,?,?,?)",
                (
                    key_id,
                    user["id"],
                    name,
                    hashlib.sha256(token.encode()).hexdigest(),
                    token[-4:],
                    "write",
                    time.time(),
                    company,
                ),
            )
        self.audit(user["username"], "key_created", True)
        return {"id": key_id, "token": token, "name": name, "company": company}

    def revoke_key(self, user, key_id):
        if not isinstance(key_id, str) or not re.fullmatch(r"(?:[a-f0-9]{24}|legacy-\d+)", key_id):
            raise ValueError("无效Key编号")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if key_id.startswith("legacy-"):
                if user["role"] != "admin":
                    raise ValueError("需要管理员权限")
                try:
                    if not re.fullmatch(r"legacy-\d+", key_id):
                        raise ValueError("Invalid key identifier")
                    entry = self.legacy()[int(key_id.removeprefix("legacy-"))]
                except (ValueError, IndexError):
                    raise ValueError("密钥不存在") from None
                db.execute(
                    "INSERT INTO legacy_state(digest,enabled) VALUES(?,0) ON CONFLICT(digest) DO UPDATE SET enabled=0",
                    (entry["sha256"],),
                )
            else:
                user = self.identity(user["id"])
                key = db.execute(
                    "SELECT k.user_id,u.* FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.id=?",
                    (key_id,),
                ).fetchone()
                if (
                    not key
                    or user["role"] == "admin"
                    or not self.manages(user, key, allow_self=True)
                ):
                    raise ValueError("密钥不存在或无权操作")
                db.execute("UPDATE api_keys SET enabled=0 WHERE id=?", (key_id,))
        self.audit(user["username"], "key_revoked", True)

    def users(self):
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,username,role,company,identity_version,enabled,created FROM users WHERE deleted IS NULL ORDER BY id"
                )
            ]

    def delete_user(self, actor, user_id):
        """Retain identity tombstones: private data is keyed by historical username."""
        if type(user_id) is not int:
            raise ValueError("无效账号编号")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self.identity(actor["id"])
            target = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target or not self.manages(actor, target):
                raise ValueError("账号不存在、无权删除或不能删除当前账号")
            self.protect_last(db, target)
            db.execute(
                "UPDATE users SET enabled=0,deleted=?,password=? WHERE id=?",
                (time.time(), DUMMY_HASH, user_id),
            )
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
            db.execute("UPDATE api_keys SET enabled=0 WHERE user_id=?", (user_id,))
        self.audit(actor["username"], "user_deleted", True)

    @staticmethod
    def protect_last(db, target):
        if not target["enabled"]:
            return
        if target["role"] == "admin":
            count = db.execute(
                "SELECT count(*) FROM users WHERE role='admin' AND enabled=1 AND identity_version=1"
            ).fetchone()[0]
        elif target["role"] == "owner":
            count = db.execute(
                "SELECT count(*) FROM users WHERE role='owner' AND company=? AND enabled=1 AND identity_version=1",
                (target["company"],),
            ).fetchone()[0]
        else:
            return
        if count <= 1:
            raise ValueError("必须保留至少一个启用的平台管理员或公司负责人")

    def set_user_enabled(self, actor, user_id, enabled):
        actor = self.identity(actor["id"])
        if type(enabled) is not bool or type(user_id) is not int:
            raise ValueError("无效账号状态")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self.identity(actor["id"])
            target = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target:
                raise ValueError("账号不存在")
            if not self.manages(actor, target):
                raise ValueError("无权管理此账号或不能停用当前账号")
            if not enabled:
                self.protect_last(db, target)
            db.execute("UPDATE users SET enabled=? WHERE id=?", (int(bool(enabled)), user_id))
            if not enabled:
                db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        self.audit(actor["username"], "user_enabled" if enabled else "user_disabled", True)

    def set_user_role(self, actor, user_id, role):
        actor = self.identity(actor["id"])
        if actor["role"] != "admin" or type(user_id) is not int or actor["id"] == user_id:
            raise ValueError("不能修改当前账号权限")
        if role not in {"owner", "viewer"}:
            raise ValueError("无效权限")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self.identity(actor["id"])
            if actor["role"] != "admin":
                raise ValueError("需要平台管理员权限")
            target = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target:
                raise ValueError("账号不存在")
            if (
                target["deleted"] is not None
                or target["role"] == "admin"
                or target["identity_version"] != 1
            ):
                raise ValueError("账号类型不可直接转换，请使用独立账号")
            if role != target["role"]:
                self.protect_last(db, target)
            db.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        self.audit(actor["username"], "user_role_changed", True)

    def reset_password(self, actor, user_id, new):
        actor = self.identity(actor["id"])
        if type(user_id) is not int or actor["id"] == user_id:
            raise ValueError("自己的密码请在账号设置中修改")
        encoded = password_hash(new)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self.identity(actor["id"])
            target = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if not target or not self.manages(actor, target):
                raise ValueError("账号不存在")
            db.execute("UPDATE users SET password=? WHERE id=?", (encoded, user_id))
            db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        self.audit(actor["username"], "user_password_reset", True)

    def audit(self, actor, action, ok, duration_ms=0, search_matches=None):
        try:
            with self.db() as db:
                db.execute(
                    "INSERT INTO events(at,actor,action,ok,duration_ms,search_matches) VALUES(?,?,?,?,?,?)",
                    (
                        time.time(),
                        str(actor)[:80],
                        str(action)[:80],
                        int(ok),
                        min(int(duration_ms), 3600000),
                        search_matches,
                    ),
                )
                db.execute(
                    "DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY id DESC LIMIT 5000)"
                )
        except sqlite3.Error:
            pass

    def events(self, limit=50, username=None):
        with self.db() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM events "
                    + ("WHERE actor=? " if username else "")
                    + "ORDER BY id DESC LIMIT ?",
                    (username, min(limit, 100)) if username else (min(limit, 100),),
                )
            ]

    def record_search_detail(self, actor, company, arguments, result):
        # Free text may contain credentials; discard the entire detail rather than
        # persisting recognizable authorization material. Oversized records are skipped.
        try:
            args = json.dumps(arguments, ensure_ascii=False)
            output = json.dumps(result, ensure_ascii=False)
            sensitive = r"""(?i)(bearer\s+\S+|(?:password|passwd|secret|token|api[_-]?key|密码|密钥)[\"'\\]*\s*[=:：]\s*[\"'\\]*\S+|sk-[A-Za-z0-9_-]{12,}|kbm_[A-Za-z0-9_-]{43})"""
            if re.search(sensitive, args + " " + output):
                args, output = "{}", json.dumps({"recording_status": "contains_sensitive_data"})
            elif len(args.encode("utf-8")) + len(output.encode("utf-8")) > 131072:
                args, output = "{}", json.dumps({"recording_status": "too_large"})
            with self.db() as db:
                db.execute(
                    "INSERT INTO search_details(at,actor,company,arguments,result) VALUES(?,?,?,?,?)",
                    (time.time(), actor, company, args, output),
                )
                db.execute(
                    "DELETE FROM search_details WHERE id NOT IN (SELECT id FROM search_details ORDER BY id DESC LIMIT 5000)"
                )
        except (sqlite3.Error, TypeError, ValueError):
            pass

    def search_details(self, actor, company):
        with self.db() as db:
            rows = db.execute(
                "SELECT at,arguments,result FROM search_details WHERE actor=? AND company=? ORDER BY id DESC LIMIT 50",
                (actor, company),
            ).fetchall()
        return [
            {
                "at": r["at"],
                "arguments": json.loads(r["arguments"]),
                "result": json.loads(r["result"]),
            }
            for r in rows
        ]

    def statistics(self, username=None):
        with self.db() as db:
            rows = db.execute(
                "SELECT at,action,ok,duration_ms,search_matches FROM events WHERE at>? "
                + ("AND actor=?" if username else ""),
                (time.time() - 7 * 86400, username) if username else (time.time() - 7 * 86400,),
            ).fetchall()
        return [dict(r) for r in rows]
