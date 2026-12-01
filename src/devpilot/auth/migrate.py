"""Offline, explicit single-company identity migration. Never run inside the web service."""

import argparse
import getpass
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

from .store import password_hash

TABLES = {
    "jobs": ("jobs", "conversations"),
    "skills": ("entries", "skill_mutations"),
    "employees": ("tasks", "configs"),
}


def connect(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def content_paths(paths):
    paths = dict(paths)
    extra = Path(paths["auth"]).parent / "platform-content.sqlite3"
    if "platform" not in paths and (extra.exists() or extra.is_symlink()):
        paths["platform"] = extra
    return paths


def _collect_stats(db, alias, tables, result):
    if alias == "auth":
        for row in db.execute("SELECT id,username,role,enabled FROM users ORDER BY id"):
            item = dict(row)
            item["companies"] = [
                r[0]
                for r in db.execute(
                    "SELECT company FROM company_members WHERE username=? ORDER BY company",
                    (row["username"],),
                )
            ]
            item["active_keys"] = db.execute(
                "SELECT count(*) FROM api_keys WHERE user_id=? AND enabled=1", (row["id"],)
            ).fetchone()[0]
            result["accounts"].append(item)
    if alias == "platform":
        result["platform_todos"] = [
            dict(r)
            for r in db.execute(
                "SELECT owner,count(*) AS count FROM todos GROUP BY owner ORDER BY owner"
            )
        ]
        result["prompt_count"] = db.execute("SELECT count(*) FROM prompts").fetchone()[0]
    for table in TABLES.get(alias, ()):
        if table in tables:
            for row in db.execute(
                f"SELECT owner,company,count(*) AS count FROM {table} GROUP BY owner,company ORDER BY owner,company"
            ):
                result["resources"].append(dict(row, database=alias, table=table))
    if alias in ("jobs", "employees", "outbox"):
        table, statuses = {
            "jobs": ("jobs", ("queued", "running")),
            "employees": (
                "tasks",
                ("queued", "running", "needs_login", "needs_verification"),
            ),
            "outbox": ("publications", ("queued", "syncing")),
        }[alias]
        if table in tables:
            marks = ",".join("?" for _ in statuses)
            result["pending"][alias] = db.execute(
                f"SELECT count(*) FROM {table} WHERE status IN ({marks})", statuses
            ).fetchone()[0]
    if alias == "skills" and "reviews" in tables:
        result["pending"]["reviews"] = db.execute(
            "SELECT count(*) FROM reviews WHERE status='pending'"
        ).fetchone()[0]
    if alias == "previews" and "review_decisions" in tables:
        result["pending"]["knowledge_decisions"] = sum(
            json.loads(r[0]).get("status") == "pending_publication"
            for r in db.execute("SELECT result FROM review_decisions")
        )


def inventory(paths, inbox=None):
    """Only account metadata and counts; no credentials, titles, prompts or documents."""
    paths = content_paths(paths)
    result = {"accounts": [], "resources": [], "pending": {}, "databases": {}}
    for alias, path in paths.items():
        if Path(path).is_symlink() or not Path(path).is_file():
            raise ValueError("指定的数据库不存在或是链接：" + alias)
        with connect(path) as db:
            db.row_factory = sqlite3.Row
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            required = {
                "auth": {
                    "users",
                    "companies",
                    "company_members",
                    "api_keys",
                    "sessions",
                    "legacy_state",
                },
                "jobs": {"jobs", "conversations"},
                "skills": {"entries", "reviews", "releases", "skill_mutations"},
                "employees": {"tasks", "configs"},
                "previews": {"receipts"},
                "outbox": {"publications"},
                "platform": {"prompts", "todos", "content_meta"},
            }
            if alias not in required or not required[alias].issubset(tables):
                raise ValueError("指定数据库结构不符合预期：" + alias)
            # A full-file digest locks the reviewed inventory to the stopped state.
            hasher = hashlib.sha256()
            with open(path, "rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(chunk)
            result["databases"][alias] = hasher.hexdigest()
            if db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
                raise ValueError("先停止服务并将数据库 checkpoint、切换到 DELETE 日志模式")
            _collect_stats(db, alias, tables, result)
    if inbox is not None:
        inbox = Path(inbox)
        if inbox.is_symlink() or not inbox.is_dir():
            raise ValueError("知识收件箱路径不存在或是链接")
        result["pending"]["knowledge_queue"] = sum(1 for _ in inbox.glob("*/MCP收件箱/提交/*.md"))
    result["inventory_sha256"] = digest(result)
    return result


def restore_journals(actual):
    # Root-run migrations must preserve pinned journals and service ACLs.
    # DELETE mode would remove them; new TRUNCATE journals inherit root's
    # identity, so give them the database's reviewed owner/mode/ACL.
    for path in actual.values():
        journal = path.with_name(path.name + "-journal")
        if journal.is_symlink():
            raise ValueError("迁移日志不能是链接")
        if journal.is_file():
            info = path.stat()
            if os.name == "posix":
                os.chown(journal, info.st_uid, info.st_gid)
            journal.chmod(info.st_mode & 0o777)
            if os.name == "posix" and "system.posix_acl_access" in os.listxattr(path):
                os.setxattr(
                    journal, "system.posix_acl_access", os.getxattr(path, "system.posix_acl_access")
                )


def _validate_invariants(targets, old, companies):
    if not any(
        a["role"] == "admin" and old.get(n, {}).get("enabled", a.get("enabled", True))
        for n, a in targets.items()
    ):
        raise ValueError("至少保留一个启用的平台管理员")
    for company in companies:
        if not any(
            a["role"] == "owner"
            and a["company"] == company
            and old.get(n, {}).get("enabled", a.get("enabled", True))
            for n, a in targets.items()
        ):
            raise ValueError("每家公司必须明确指定至少一个启用的负责人：" + company)


def _resolve_transfers(mapping, targets, before):
    transfers = {}
    for t in mapping.get("transfers", []):
        key = (t["from"], t["company"])
        destination = targets.get(t["to"])
        if key in transfers or not destination or destination["company"] != t["company"]:
            raise ValueError("数据迁移目标重复、缺失或不属于同一公司")
        transfers[key] = t["to"]
    for resource in before["resources"]:
        key = (resource["owner"], resource["company"])
        if key not in transfers:
            raise ValueError("每份私有数据必须明确归属：" + str(key))
    return transfers


def _migrate_users(db, targets, old, encoded):
    for name, account in targets.items():
        if name in old:
            db.execute(
                "UPDATE users SET role=?,company=?,identity_version=1 WHERE username=?",
                (account["role"], account["company"], name),
            )
        else:
            db.execute(
                "INSERT INTO users(username,password,role,company,identity_version,created,enabled) VALUES(?,?,?,?,1,?,?)",
                (
                    name,
                    encoded[name],
                    account["role"],
                    account["company"],
                    time.time(),
                    int(account.get("enabled", True)),
                ),
            )
    db.execute("DELETE FROM company_members")
    db.execute(
        "INSERT INTO company_members SELECT username,company FROM users WHERE company IS NOT NULL"
    )


def _transfer_resources(db, actual, companies, transfers):
    for alias, tables in TABLES.items():
        if alias not in actual:
            continue
        for table in tables:
            # One CASE statement prevents chained transfers from moving data twice.
            for company in companies:
                group = [(source, dest) for (source, c), dest in transfers.items() if c == company]
                if not group:
                    continue
                cases = " ".join("WHEN ? THEN ?" for _ in group)
                args = [x for pair in group for x in pair]
                db.execute(
                    f"UPDATE {alias}.{table} SET owner=CASE owner {cases} ELSE owner END WHERE company=?",
                    (*args, company),
                )


def _validate_targets(targets, old, companies):
    for name, account in targets.items():
        role, company = account.get("role"), account.get("company")
        if type(account.get("enabled", True)) is not bool:
            raise ValueError("启用状态必须是布尔值")
        if (
            name in old
            and "enabled" in account
            and account["enabled"] != bool(old[name]["enabled"])
        ):
            raise ValueError("迁移不得顺便改变已有账号启用状态")
        if not (
            (role == "admin" and company is None)
            or (role in ("owner", "viewer") and company in companies)
        ):
            raise ValueError("无效的账号类型或公司绑定")
        if name in old and old[name]["role"] == "admin" and role != "admin":
            raise ValueError("旧管理员须保留平台身份，业务迁至独立公司账号")
        if name in old and old[name]["role"] != "admin" and company not in old[name]["companies"]:
            raise ValueError("旧公司账号只能保留原有公司之一")


def _migration_targets(mapping, before):
    if mapping.get("inventory_sha256") != before["inventory_sha256"]:
        raise ValueError("数据库已变化，请停止服务后重新生成并确认迁移清单")
    if not mapping.get("maintenance_confirmed"):
        raise ValueError("必须确认已停止网页、AI、数字员工和发布同步服务")
    if any(before["pending"].values()):
        raise ValueError("存在在途生成、员工或发布任务，请先处理后重新生成清单")
    accounts = mapping.get("accounts", [])
    names = [a["username"] for a in accounts]
    if len(names) != len(set(names)) or not all(
        re.fullmatch("[a-z0-9_.-]{3,48}", n) for n in names
    ):
        raise ValueError("迁移账号名称重复或无效")
    targets = {a["username"]: a for a in accounts}
    old = {a["username"]: a for a in before["accounts"]}
    if not set(old).issubset(targets):
        raise ValueError("必须明确列出每个旧账号，不能静默丢弃")
    for row in before.get("platform_todos", []):
        if targets.get(row["owner"], {}).get("role") != "admin":
            raise ValueError("管理员私人待办须保留给原平台账号，不能迁给公司账号")
    return targets, old


def apply(paths, mapping, backup, passwords=None, inbox=None):
    """Require all accounts and every private scope to have an explicit destination."""
    paths = content_paths(paths)
    before = inventory(paths, inbox)
    targets, old = _migration_targets(mapping, before)
    with connect(paths["auth"]) as db:
        companies = {r[0] for r in db.execute("SELECT name FROM companies")}
    _validate_targets(targets, old, companies)
    _validate_invariants(targets, old, companies)
    transfers = _resolve_transfers(mapping, targets, before)
    encoded = {n: password_hash((passwords or {}).get(n)) for n in targets.keys() - old.keys()}
    backup = Path(backup)
    backup.mkdir(mode=0o700, parents=True, exist_ok=False)
    actual = {a: Path(p).resolve() for a, p in paths.items() if Path(p).is_file()}
    # Back up with SQLite's API rather than copying potentially incomplete files.
    for alias, path in actual.items():
        target = backup / (alias + ".sqlite3")
        with connect(path) as source, sqlite3.connect(target) as dest:
            source.backup(dest)
        target.chmod(0o600)
    db = sqlite3.connect(actual["auth"], timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA main.journal_mode=TRUNCATE")
        for alias, path in actual.items():
            if alias != "auth":
                db.execute(f"ATTACH DATABASE ? AS {alias}", (str(path),))
                db.execute(f"PRAGMA {alias}.journal_mode=TRUNCATE")
        db.execute("BEGIN IMMEDIATE")
        # Recheck under locks; neither mapping nor source may change during backup.
        if inventory(paths, inbox)["inventory_sha256"] != before["inventory_sha256"]:
            raise ValueError("备份期间数据已变化，请重新确认清单")
        columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
        if "company" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN company TEXT REFERENCES companies(name)")
            db.execute("ALTER TABLE users ADD COLUMN identity_version INTEGER NOT NULL DEFAULT 0")
        if db.execute("SELECT count(*) FROM users WHERE identity_version=1").fetchone()[0]:
            raise ValueError("仅支持对旧身份数据库执行一次迁移")
        _migrate_users(db, targets, old, encoded)
        _transfer_resources(db, actual, companies, transfers)
        db.execute("DELETE FROM sessions")
        db.execute("UPDATE api_keys SET enabled=0")
        db.execute("UPDATE legacy_state SET enabled=0")
        if "previews" in actual:
            db.execute("UPDATE previews.receipts SET expires=0")
        # Published payloads, review actors, Git SHAs and immutable files are untouched.
        restore_journals(actual)
        db.commit()
    except BaseException:
        db.rollback()
        restore_journals(actual)
        raise
    finally:
        db.close()
    return {
        "status": "migrated",
        "accounts": len(targets),
        "backup": str(backup),
        "inventory_sha256": before["inventory_sha256"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--jobs", required=True)
    parser.add_argument("--employees", required=True)
    parser.add_argument("--outbox", required=True)
    parser.add_argument("--inbox", required=True)
    parser.add_argument("--mapping", help="明确确认后的 JSON 映射；省略时仅输出清单")
    parser.add_argument("--backup")
    args = parser.parse_args()
    paths = {
        "auth": Path(args.state) / "admin.sqlite3",
        "skills": Path(args.state) / "skills.sqlite3",
        "previews": Path(args.state) / "previews.sqlite3",
        "jobs": Path(args.jobs) / "jobs.sqlite3",
        "employees": Path(args.employees) / "tasks.sqlite3",
        "outbox": Path(args.outbox) / "outbox.sqlite3",
    }
    if not args.mapping:
        sys.stdout.write(
            json.dumps(inventory(paths, args.inbox), ensure_ascii=False, indent=2) + "\n"
        )
        return
    if not args.backup:
        parser.error("迁移必须指定新的 --backup 目录")
    mapping = json.loads(Path(args.mapping).read_text(encoding="utf-8"))
    existing = {a["username"] for a in inventory(paths, args.inbox)["accounts"]}
    passwords = {
        a["username"]: getpass.getpass("新账号 " + a["username"] + " 初始密码：")
        for a in mapping["accounts"]
        if a["username"] not in existing
    }
    sys.stdout.write(
        json.dumps(apply(paths, mapping, args.backup, passwords, args.inbox), ensure_ascii=False)
        + "\n"
    )


if __name__ == "__main__":
    main()
