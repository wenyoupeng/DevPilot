"""增量索引任务队列：agentops 入队、DevPilot 后端消费的共享 SQLite 状态。

Milvus Lite 是单进程嵌入式库，唯一的写者仍是 DevPilot 后端进程内的常驻消费者；
本模块只提供任务与期望状态的持久化，任何函数都不打开 Milvus。
export（agentops）把"检索可见文档的期望状态"事务性写入 expected_state 并按
revision 生成任务；消费者按 revision 校验后执行，过期任务记 done(superseded)。

schema 演进只允许加法式变更，全部在 BEGIN IMMEDIATE 事务内按 user_version
执行；只读连接（mode=ro）绝不迁移，发现更高版本明确报错。
"""

import argparse
import hashlib
import json
import os
import random
import secrets
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_DB = "/var/lib/devpilot-status/indexing/index-tasks.sqlite3"
OPS = ("upsert", "delete")
DONE_KEEP_S = 30 * 86400
MAX_ERROR = 200


def default_path():
    return os.environ.get("KB_INDEX_TASK_DB", DEFAULT_DB)


def connect(path=None, readonly=False):
    """写连接自动做事务内迁移；只读连接仅校验版本，绝不动 schema。"""
    path = str(path or default_path())
    if readonly:
        db = sqlite3.connect("file:" + path.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            db.close()
            raise ValueError("索引任务库 schema 版本过新，请先升级客户端")
        return db
    # 上次连接可能崩在 chmod 前：先补救自己拥有的残留文件，再让 SQLite 打开。
    _share_files(path)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    # WAL：agentops 与 DevPilot 后端两个进程并发读写；SQLite 恒以 0644 建库/-wal/-shm，
    # 目录默认 ACL 的 mask 随组类落成 r--，命名条目被剪成只读，须由创建者补 chmod。
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute("PRAGMA busy_timeout=5000")
    try:
        _migrate(db)
    finally:
        _share_files(path)
    return db


def _share_files(path):
    """把自己拥有的 db/-wal/-shm 补为 0660：mask 转 rw 后目录默认 ACL 的
    u:agentops 与 u:devpilot 条目才同时生效。非属主或无 POSIX 权限时忽略。"""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return
    me = geteuid()
    for suffix in ("", "-wal", "-shm"):
        try:
            f = path + suffix
            if os.path.isfile(f) and os.stat(f).st_uid == me:
                os.chmod(f, 0o660)
        except OSError:
            pass


def _migrate(db):
    """schema 迁移只在 BEGIN IMMEDIATE 内执行，中断整体回滚可重放。"""
    db.execute("BEGIN IMMEDIATE")
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError("索引任务库 schema 版本过新，请先升级客户端")
        if version < 1:
            # executescript 会隐式提交事务，事务内必须逐条 execute。
            for ddl in (
                "CREATE TABLE IF NOT EXISTS expected_state("
                "company TEXT NOT NULL,doc_path TEXT NOT NULL,"
                "revision INTEGER NOT NULL CHECK(revision>0),"
                "target_sha TEXT NOT NULL DEFAULT '',"
                "deleted INTEGER NOT NULL DEFAULT 0,"
                "updated_at REAL NOT NULL,"
                "PRIMARY KEY(company,doc_path))",
                "CREATE TABLE IF NOT EXISTS index_tasks("
                "id INTEGER PRIMARY KEY,"
                "company TEXT NOT NULL,doc_path TEXT NOT NULL,"
                "revision INTEGER NOT NULL CHECK(revision>0),"
                "op TEXT NOT NULL CHECK(op IN ('upsert','delete')),"
                "target_sha TEXT NOT NULL DEFAULT '',"
                "status TEXT NOT NULL DEFAULT 'pending'"
                " CHECK(status IN ('pending','running','done','dead')),"
                "result TEXT,"
                "attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),"
                "max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts>0),"
                "last_error TEXT,claim_token TEXT,locked_by TEXT,"
                "locked_at REAL,heartbeat_at REAL,"
                "next_run_at REAL NOT NULL DEFAULT 0,"
                "created_at REAL NOT NULL,updated_at REAL NOT NULL,done_at REAL,"
                "UNIQUE(company,doc_path,revision,op))",
                "CREATE INDEX IF NOT EXISTS idx_tasks_claim ON index_tasks(status,next_run_at,id)",
                "CREATE TABLE IF NOT EXISTS worker_state("
                "id INTEGER PRIMARY KEY CHECK(id=1),"
                "consumer TEXT,last_poll REAL,last_ok REAL)",
            ):
                db.execute(ddl)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _now():
    return time.time()


_system_random = random.SystemRandom()


def backoff(attempts, base=30.0, cap=900.0, jitter=0.2):
    """指数退避：attempts 已含本次失败，30/60/120/240/480s，上限 900s，±20% 抖动。"""
    delay = min(cap, base * (2 ** max(0, attempts - 1)))
    return delay * (1 + _system_random.uniform(-jitter, jitter))


def apply_manifest(db, company, manifest, allow_deletes=True, now=None):
    """把导出产生的可见清单（path→sha256）写成期望状态与任务，一个事务完成。

    期望状态变化才递增 revision；重复导出同一 revision 由唯一键自然去重，
    A→B→A 会产生新 revision，不会被历史任务吞掉。
    """
    now = _now() if now is None else now
    stats = {"upserts": 0, "deletes": 0, "unchanged": 0}
    db.execute("BEGIN IMMEDIATE")
    try:
        rows = {
            r["doc_path"]: r
            for r in db.execute(
                "SELECT doc_path,revision,target_sha,deleted FROM expected_state WHERE company=?",
                (company,),
            )
        }
        for path, sha in sorted(manifest.items()):
            row = rows.get(path)
            if row and not row["deleted"] and row["target_sha"] == sha:
                stats["unchanged"] += 1
                continue
            revision = (row["revision"] if row else 0) + 1
            db.execute(
                "INSERT INTO expected_state VALUES(?,?,?,?,0,?) "
                "ON CONFLICT(company,doc_path) DO UPDATE SET "
                "revision=excluded.revision,target_sha=excluded.target_sha,"
                "deleted=0,updated_at=excluded.updated_at",
                (company, path, revision, sha, now),
            )
            stats["upserts"] += db.execute(
                "INSERT OR IGNORE INTO index_tasks("
                "company,doc_path,revision,op,target_sha,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (company, path, revision, "upsert", sha, now, now),
            ).rowcount
        if allow_deletes:
            for path, row in rows.items():
                if path in manifest or row["deleted"]:
                    continue
                revision = row["revision"] + 1
                db.execute(
                    "UPDATE expected_state SET revision=?,deleted=1,updated_at=? WHERE company=? AND doc_path=?",
                    (revision, now, company, path),
                )
                stats["deletes"] += db.execute(
                    "INSERT OR IGNORE INTO index_tasks("
                    "company,doc_path,revision,op,target_sha,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (company, path, revision, "delete", "", now, now),
                ).rowcount
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return stats


def expected(db, company, path):
    row = db.execute(
        "SELECT * FROM expected_state WHERE company=? AND doc_path=?", (company, path)
    ).fetchone()
    return dict(row) if row else None


def claim(db, worker, now=None):
    """BEGIN IMMEDIATE 内选最早到期任务并原子领取；失败任务回 pending 后自然再领。"""
    now = _now() if now is None else now
    db.execute("BEGIN IMMEDIATE")
    try:
        row = db.execute(
            "SELECT id,company,doc_path,revision,op,target_sha,attempts,max_attempts"
            " FROM index_tasks WHERE status='pending' AND next_run_at<=?"
            " ORDER BY next_run_at,id LIMIT 1",
            (now,),
        ).fetchone()
        if not row:
            db.execute("COMMIT")
            return None
        token = secrets.token_hex(8)
        changed = db.execute(
            "UPDATE index_tasks SET status='running',attempts=attempts+1,"
            "claim_token=?,locked_by=?,locked_at=?,heartbeat_at=?,updated_at=?"
            " WHERE id=? AND status='pending'",
            (token, worker, now, now, now, row["id"]),
        ).rowcount
        if changed != 1:
            db.execute("ROLLBACK")
            return None
        db.execute("COMMIT")
        task = dict(row)
        task["claim_token"] = token
        task["attempts"] += 1
        return task
    except BaseException:
        db.execute("ROLLBACK")
        raise


def heartbeat(db, task_id, token, now=None):
    """续租；租约已被回收或任务终结时返回 False，调用方必须放弃处理。"""
    return (
        db.execute(
            "UPDATE index_tasks SET heartbeat_at=? WHERE id=? AND claim_token=? AND status='running'",
            (_now() if now is None else now, task_id, token),
        ).rowcount
        == 1
    )


def finish(db, task_id, token, result, now=None):
    """任务完成：done(result=…)，清理锁字段。"""
    now = _now() if now is None else now
    return (
        db.execute(
            "UPDATE index_tasks SET status='done',result=?,done_at=?,updated_at=?,"
            "claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
            " WHERE id=? AND claim_token=? AND status='running'",
            (result, now, now, task_id, token),
        ).rowcount
        == 1
    )


def fail_or_requeue(db, task, token, error, now=None):
    """可重试失败：回 pending 并写退避 next_run_at；超过 max_attempts 记 dead。"""
    now = _now() if now is None else now
    error = str(error)[:MAX_ERROR]
    task_id = task["id"] if isinstance(task, dict) else task
    attempts = task["attempts"] if isinstance(task, dict) else 0
    max_attempts = task.get("max_attempts", 5) if isinstance(task, dict) else 5
    if attempts >= max_attempts:
        return (
            db.execute(
                "UPDATE index_tasks SET status='dead',last_error=?,updated_at=?,"
                "claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
                " WHERE id=? AND claim_token=? AND status='running'",
                (error, now, task_id, token),
            ).rowcount
            == 1
        )
    return (
        db.execute(
            "UPDATE index_tasks SET status='pending',last_error=?,next_run_at=?,"
            "updated_at=?,claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
            " WHERE id=? AND claim_token=? AND status='running'",
            (error, now + backoff(attempts), now, task_id, token),
        ).rowcount
        == 1
    )


def release(db, task_id, token, now=None, next_run_at=None, refund=True):
    """优雅交还：停机或内容漂移时放回 pending，不视为失败，退还本次 attempt。"""
    now = _now() if now is None else now
    next_run_at = now if next_run_at is None else next_run_at
    refund_sql = "attempts=MAX(attempts-1,0)," if refund else ""
    return (
        db.execute(
            "UPDATE index_tasks SET status='pending'," + refund_sql + "next_run_at=?,updated_at=?,"
            "claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
            " WHERE id=? AND claim_token=? AND status='running'",
            (next_run_at, now, task_id, token),
        ).rowcount
        == 1
    )


def recover(db, now=None, lease_s=600.0):
    """租约（heartbeat_at）过期的 running 任务回收；尊重 attempts 上限。"""
    now = _now() if now is None else now
    deadline = now - lease_s
    db.execute("BEGIN IMMEDIATE")
    try:
        dead = db.execute(
            "UPDATE index_tasks SET status='dead',last_error='lease_expired',"
            "updated_at=?,claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
            " WHERE status='running' AND heartbeat_at<? AND attempts>=max_attempts",
            (now, deadline),
        ).rowcount
        back = db.execute(
            "UPDATE index_tasks SET status='pending',next_run_at=?,updated_at=?,"
            "claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
            " WHERE status='running' AND heartbeat_at<? AND attempts<max_attempts",
            (now, now, deadline),
        ).rowcount
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return {"requeued": back, "dead": dead}


def prune_done(db, now=None, keep_s=DONE_KEEP_S, limit=500):
    now = _now() if now is None else now
    return db.execute(
        "DELETE FROM index_tasks WHERE id IN (SELECT id FROM index_tasks WHERE status='done' AND done_at<? LIMIT ?)",
        (now - keep_s, limit),
    ).rowcount


def retry_dead(db, company=None, task_id=None, now=None):
    """人工复活 dead：重置 attempts 与锁，不自动由导出触发。"""
    now = _now() if now is None else now
    cond, args = "status='dead'", [now, now]
    if task_id is not None:
        cond += " AND id=?"
        args.append(task_id)
    elif company is not None:
        cond += " AND company=?"
        args.append(company)
    else:
        raise ValueError("retry_dead 需要 company 或 task_id")
    return db.execute(
        "UPDATE index_tasks SET status='pending',attempts=0,next_run_at=?,updated_at=?,"
        "last_error=NULL,claim_token=NULL,locked_by=NULL,locked_at=NULL,heartbeat_at=NULL"
        " WHERE " + cond,
        args,
    ).rowcount


def worker_beat(db, consumer, now=None, ok=False):
    now = _now() if now is None else now
    db.execute(
        "INSERT INTO worker_state VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET "
        "consumer=excluded.consumer,last_poll=excluded.last_poll,"
        "last_ok=CASE WHEN ? THEN excluded.last_ok ELSE worker_state.last_ok END",
        (consumer, now, now if ok else None, ok),
    )


def seed_expected(db, ledger_ro, company, now=None):
    """一次性迁移：把账本里已索引/已跳过的文档写成 revision=1 的期望状态。"""
    now = _now() if now is None else now
    seeded = 0
    db.execute("BEGIN IMMEDIATE")
    try:
        for path, sha in ledger_ro.execute(
            "SELECT path,doc_sha FROM docs WHERE company=?", (company,)
        ):
            seeded += db.execute(
                "INSERT OR IGNORE INTO expected_state VALUES(?,?,?,?,0,?)",
                (company, path, 1, sha, now),
            ).rowcount
        try:
            skipped = ledger_ro.execute(
                "SELECT path,doc_sha FROM skipped_sha WHERE company=?", (company,)
            )
        except sqlite3.Error:
            skipped = []
        for path, sha in skipped:
            seeded += db.execute(
                "INSERT OR IGNORE INTO expected_state VALUES(?,?,?,?,0,?)",
                (company, path, 1, sha or "", now),
            ).rowcount
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return seeded


def stats(db, now=None):
    now = _now() if now is None else now
    counts = {r["company"]: {} for r in db.execute("SELECT DISTINCT company FROM index_tasks")}
    for r in db.execute("SELECT company,status,COUNT(*) c FROM index_tasks GROUP BY 1,2"):
        counts.setdefault(r["company"], {})[r["status"]] = r["c"]
    global_counts = {}
    for per in counts.values():
        for k, v in per.items():
            global_counts[k] = global_counts.get(k, 0) + v
    oldest_pending = db.execute(
        "SELECT MIN(created_at) FROM index_tasks WHERE status='pending'"
    ).fetchone()[0]
    oldest_due = db.execute(
        "SELECT MIN(next_run_at) FROM index_tasks WHERE status='pending' AND next_run_at<=?", (now,)
    ).fetchone()[0]
    running = [
        dict(r)
        for r in db.execute(
            "SELECT id,company,doc_path,locked_by,locked_at,heartbeat_at,attempts"
            " FROM index_tasks WHERE status='running' ORDER BY locked_at LIMIT 10"
        )
    ]
    errors = [
        dict(r)
        for r in db.execute(
            "SELECT company,doc_path,op,status,last_error,updated_at FROM index_tasks"
            " WHERE last_error IS NOT NULL ORDER BY updated_at DESC LIMIT 5"
        )
    ]
    worker = db.execute("SELECT * FROM worker_state WHERE id=1").fetchone()
    expected_total = db.execute("SELECT COUNT(*) FROM expected_state").fetchone()[0]
    return {
        "counts": counts,
        "global": global_counts,
        "expected_state_total": expected_total,
        "oldest_pending_wait_s": round(now - oldest_pending, 1) if oldest_pending else 0,
        "oldest_due_wait_s": round(now - oldest_due, 1) if oldest_due else 0,
        "running": running,
        "recent_errors": errors,
        "worker": dict(worker) if worker else None,
        "now": now,
    }


def manifest_of(kb):
    """遍历可见文档产出 path→sha256 与完整标记。

    读取失败与扫描截断同等处理：清单不完整就不能据它产生 delete，
    与 export 的 read_errors→complete=False 口径保持一致。
    """
    manifest, scan_state, read_errors = {}, {}, 0
    for path in kb._notes(scan_state=scan_state):
        try:
            raw = kb.raw(path)
        except (OSError, ValueError):
            read_errors += 1
            continue
        manifest[path] = hashlib.sha256(raw).hexdigest()
    return manifest, bool(scan_state.get("incomplete")) or read_errors > 0


def visible_manifest(company, roster_path, mirror_root):
    """按登记口径列出镜像中检索可见文档的 path→sha256；需要 POSIX dir_fd。"""
    roster = json.loads(Path(roster_path).read_text(encoding="utf-8"))
    row = next((r for r in roster if r.get("name") == company), None)
    if not row:
        raise ValueError("roster 中未登记公司: " + company)
    projects = set(row.get("projects", {}).values())
    root = Path(mirror_root) / company
    from devpilot.knowledge.core import Knowledge

    with tempfile.TemporaryDirectory(prefix="kb-manifest-") as state:
        kb = Knowledge(
            root, Path(state), enforce_quota=False, allowed_projects=projects, shared_read=True
        )
        manifest, incomplete = manifest_of(kb)
    return manifest, incomplete, projects


def diff_report(db_ro, company, manifest):
    """只读比对：镜像可见清单 vs expected_state（不做任何写入）。"""
    rows = {
        r["doc_path"]: r
        for r in db_ro.execute(
            "SELECT doc_path,revision,target_sha,deleted FROM expected_state WHERE company=?",
            (company,),
        )
    }
    missing = sorted(
        p
        for p, s in manifest.items()
        if p not in rows or rows[p]["deleted"] or rows[p]["target_sha"] != s
    )
    stale = sorted(p for p, r in rows.items() if p not in manifest and not r["deleted"])
    return {
        "missing_or_changed": missing,
        "expected_but_not_visible": stale,
        "expected_total": len(rows),
        "manifest_total": len(manifest),
    }


def reconcile_report(task_ro, ledger_ro, company):
    """只读三方对账：expected_state vs 向量账本（docs + skipped_sha）。不打开 Milvus。"""
    exp = {
        r["doc_path"]: r
        for r in task_ro.execute(
            "SELECT doc_path,target_sha,deleted FROM expected_state WHERE company=?", (company,)
        )
    }
    docs = {
        r[0]: r[1]
        for r in ledger_ro.execute("SELECT path,doc_sha FROM docs WHERE company=?", (company,))
    }
    try:
        skipped = {
            r[0]: r[1]
            for r in ledger_ro.execute(
                "SELECT path,doc_sha FROM skipped_sha WHERE company=?", (company,)
            )
        }
    except sqlite3.Error:
        skipped = {}
    ledger = dict(docs, **skipped)
    missing_in_index, sha_mismatch = [], []
    for path, r in exp.items():
        if r["deleted"]:
            if path in docs:
                sha_mismatch.append(path + " (已删但账本仍有索引记录)")
            continue
        if path not in ledger:
            missing_in_index.append(path)
        elif ledger[path] != r["target_sha"]:
            sha_mismatch.append(path)
    extra_in_index = sorted(p for p in ledger if p not in exp or exp[p]["deleted"])
    return {
        "missing_in_index": missing_in_index,
        "sha_mismatch": sha_mismatch,
        "extra_in_index": extra_in_index,
        "expected_total": len(exp),
        "ledger_total": len(ledger),
    }


def _fmt_task_status(data):
    lines = [f"任务库时间基准 {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(data['now']))}Z"]
    worker = data["worker"] or {}
    lines.append(
        "消费者: {} last_poll={} last_ok={}".format(
            worker.get("consumer", "无记录"),
            round(data["now"] - worker["last_poll"], 1) if worker.get("last_poll") else "-",
            round(data["now"] - worker["last_ok"], 1) if worker.get("last_ok") else "-",
        )
    )
    lines.append(
        "全局: "
        + json.dumps(data["global"], ensure_ascii=False)
        + f" 期望状态 {data['expected_state_total']} 条"
    )
    for company, per in sorted(data["counts"].items()):
        lines.append(f"  {company}: " + json.dumps(per, ensure_ascii=False))
    lines.append(
        f"最老 pending 等待 {data['oldest_pending_wait_s']}s; 已到期最老任务等待 {data['oldest_due_wait_s']}s"
    )
    for r in data["running"]:
        lines.append(
            "  running #{} {}/{} worker={} 租约={}s 心跳={}s attempts={}".format(
                r["id"],
                r["company"],
                r["doc_path"],
                r["locked_by"],
                round(data["now"] - (r["locked_at"] or data["now"]), 1),
                round(data["now"] - (r["heartbeat_at"] or data["now"]), 1),
                r["attempts"],
            )
        )
    for r in data["recent_errors"]:
        lines.append(
            "  error {}/{} {} {}: {}".format(
                r["company"], r["doc_path"], r["op"], r["status"], r["last_error"]
            )
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="index_tasks", description="增量索引任务队列管理")
    parser.add_argument("--db", default="", help="任务库路径，默认读 KB_INDEX_TASK_DB")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="创建/迁移任务库 schema")
    seed = sub.add_parser("seed-expected", help="从向量账本一次性灌入期望状态")
    seed.add_argument("--company", required=True)
    seed.add_argument("--meta", default="", help="vectors-meta.sqlite3 路径（默认 KB_STATE 下）")
    enq = sub.add_parser("enqueue-missing", help="按镜像清单补入缺失任务（默认 dry-run）")
    enq.add_argument("--company", required=True)
    enq.add_argument("--apply", action="store_true", help="实际入队；不带时只打印差异")
    enq.add_argument("--roster", default="/var/lib/devpilot/inbox/.companies.json")
    enq.add_argument("--mirror", default="/var/lib/devpilot/library")
    sub.add_parser("status", help="队列与消费者状态")
    ret = sub.add_parser("retry-dead", help="人工复活 dead 任务")
    ret.add_argument("--company", default="")
    ret.add_argument("--id", type=int, default=0)
    rec = sub.add_parser("reconcile", help="expected_state 与向量账本只读对账")
    rec.add_argument("--company", required=True)
    rec.add_argument("--meta", default="", help="vectors-meta.sqlite3 路径（默认 KB_STATE 下）")
    args = parser.parse_args(argv)
    path = args.db or default_path()

    if args.cmd == "init":
        with connect(path) as db:
            pass
        sys.stdout.write("任务库已就绪: " + path + "\n")
        return 0
    if args.cmd == "status":
        with connect(path, readonly=True) as db:
            sys.stdout.write(_fmt_task_status(stats(db)) + "\n")
        return 0
    if args.cmd == "retry-dead":
        with connect(path) as db:
            n = retry_dead(db, company=args.company or None, task_id=args.id or None)
        sys.stdout.write(f"已复活 dead 任务 {n} 条\n")
        return 0

    def _meta_ro():
        meta = args.meta or str(
            Path(os.environ.get("KB_STATE", "/var/lib/devpilot")) / "vectors-meta.sqlite3"
        )
        db = sqlite3.connect("file:" + meta.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > 1:
            db.close()
            raise ValueError("向量账本 schema 版本过新，请先升级客户端")
        return db

    if args.cmd == "seed-expected":
        ledger = _meta_ro()
        try:
            with connect(path) as db:
                n = seed_expected(db, ledger, args.company)
        finally:
            ledger.close()
        sys.stdout.write(f"已写入期望状态 {n} 条（已存在的跳过）\n")
        return 0
    if args.cmd == "enqueue-missing":
        manifest, incomplete, _ = visible_manifest(args.company, args.roster, args.mirror)
        with connect(path, readonly=not args.apply) as db:
            if args.apply:
                stats_out = apply_manifest(db, args.company, manifest, allow_deletes=not incomplete)
                sys.stdout.write(
                    "入队结果: "
                    + json.dumps(stats_out, ensure_ascii=False)
                    + ("" if not incomplete else "（扫描不完整，未产生 delete）")
                    + "\n"
                )
            else:
                report = diff_report(db, args.company, manifest)
                sys.stdout.write(
                    "dry-run 差异: " + json.dumps(report, ensure_ascii=False, indent=1) + "\n"
                )
        return 0
    if args.cmd == "reconcile":
        ledger = _meta_ro()
        try:
            with connect(path, readonly=True) as db:
                sys.stdout.write(
                    json.dumps(
                        reconcile_report(db, ledger, args.company), ensure_ascii=False, indent=1
                    )
                    + "\n"
                )
        finally:
            ledger.close()
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
