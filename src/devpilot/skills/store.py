"""Company-scoped drafts and immutable reviewed release snapshots."""

import difflib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager
from pathlib import Path

from devpilot.config import setting

from . import packages

REMOTE = setting("SKILLS_REMOTE", "https://example.com/acme/devpilot-skills.git")
MAX_OWNER_DRAFTS = 100
MAX_OWNER_BYTES = 128 * 1024 * 1024
MAX_COMPANY_BYTES = 512 * 1024 * 1024
MAX_STORAGE_BYTES = 768 * 1024 * 1024


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("无效的技能或发布编号")
    return value


class Database:
    def __init__(self, path, pinned=False):
        self.path, self.pinned = Path(path), pinned
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    @contextmanager
    def db(self):
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise ValueError("技能存储路径不安全")
        if self.pinned:
            directory = self.path.parent.stat()
            if directory.st_uid != 0 or directory.st_mode & 0o022:
                raise ValueError("同步队列目录必须由 root 固定")
            for path in (self.path, Path(str(self.path) + "-journal")):
                info = path.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != 0
                    or info.st_nlink != 1
                    or info.st_mode & 0o007
                ):
                    raise ValueError("同步队列文件必须由 root 固定")
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=TRUNCATE")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA max_page_count=262144")
            with db:
                yield db
        finally:
            db.close()


class Outbox(Database):
    """Contains approved snapshots only; shared with the isolated Git worker."""

    def __init__(self, directory=None):
        root = Path(
            directory
            or os.environ.get(
                "KB_SKILLS_OUTBOX",
                str(Path(os.environ.get("KB_STATE", "/var/lib/devpilot")) / "skills-outbox"),
            )
        )
        super().__init__(root / "outbox.sqlite3", os.environ.get("KB_SKILLS_REQUIRE_PINNED") == "1")
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS publications(
                id TEXT PRIMARY KEY,company TEXT NOT NULL,payload TEXT NOT NULL,payload_sha TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',commit_sha TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',attempts INTEGER NOT NULL DEFAULT 0,updated REAL NOT NULL)""")

    def enqueue(self, payload):
        ident, sha = identifier(payload["publish_id"]), packages.digest(payload)
        with self.db() as db:
            row = db.execute("SELECT payload_sha FROM publications WHERE id=?", (ident,)).fetchone()
            if row and row["payload_sha"] != sha:
                raise ValueError("发布编号内容不一致")
            db.execute(
                "INSERT OR IGNORE INTO publications(id,company,payload,payload_sha,updated) VALUES(?,?,?,?,?)",
                (
                    ident,
                    payload["company"],
                    json.dumps(payload, ensure_ascii=False),
                    sha,
                    time.time(),
                ),
            )

    def receipt(self, ident, sha, company):
        with self.db() as db:
            row = db.execute(
                "SELECT status,commit_sha,error,attempts,updated FROM publications WHERE id=? AND payload_sha=? AND company=?",
                (ident, sha, company),
            ).fetchone()
        return (
            dict(row)
            if row
            else {
                "status": "unqueued",
                "commit_sha": "",
                "error": "发布尚未入队，请重试",
                "attempts": 0,
            }
        )

    def retry(self, ident):
        with self.db() as db:
            db.execute(
                "UPDATE publications SET status='queued',error='',updated=? WHERE id=? AND status='failed'",
                (time.time(), ident),
            )

    def claim(self):
        # Caller must hold the worker's exclusive filesystem lock. A prior worker
        # cannot still be pushing when an interrupted publication is reclaimed.
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM publications WHERE status IN ('queued','syncing') ORDER BY updated LIMIT 1"
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE publications SET status='syncing',attempts=attempts+1,updated=? WHERE id=?",
                    (time.time(), row["id"]),
                )
                return dict(row)

    def finish(self, ident, sha, commit="", error=""):
        if commit and not re.fullmatch("[a-f0-9]{40,64}", commit):
            raise ValueError("无效的 Git 提交编号")
        with self.db() as db:
            db.execute(
                "UPDATE publications SET status=?,commit_sha=?,error=?,updated=? WHERE id=? AND payload_sha=? AND status='syncing'",
                ("failed" if error else "pushed", commit, error[:300], time.time(), ident, sha),
            )


def snapshot(value):
    if not isinstance(value, dict) or value.get("kind") not in ("skill", "workflow"):
        raise ValueError("请选择技能包或流程文档")
    result = {"kind": value["kind"], "slug": packages.slug(value.get("slug"))}
    for key, maximum in [("title", 100), ("description", 2000), ("dependencies", 4000)]:
        text = value.get(key, "")
        if (
            not isinstance(text, str)
            or len(text) > maximum
            or (key == "title" and not text.strip())
        ):
            raise ValueError(key + " 为空或超过长度限制")
        result[key] = text.strip()
    tags = value.get("tags", [])
    if (
        not isinstance(tags, list)
        or len(tags) > 15
        or any(not isinstance(t, str) or not 1 <= len(t) <= 30 for t in tags)
    ):
        raise ValueError("标签最多15个，每个1至30字")
    result["tags"] = list(dict.fromkeys(tags))
    result["files"] = packages.normalize_files(value.get("files"))
    credential_problems = packages.credential_errors(result)
    if credential_problems:
        raise ValueError("；".join(credential_problems)[:180])
    return result


class Skills(Database):
    def __init__(self, directory=None, outbox=None):
        root = Path(directory or os.environ.get("KB_STATE", "/var/lib/devpilot"))
        super().__init__(root / "skills.sqlite3")
        self.outbox = outbox or Outbox()
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS entries(id TEXT PRIMARY KEY,company TEXT NOT NULL,owner TEXT NOT NULL,
                    kind TEXT NOT NULL,slug TEXT NOT NULL,revision INTEGER NOT NULL,snapshot TEXT NOT NULL,
                    created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(company,kind,slug));
                CREATE TABLE IF NOT EXISTS reviews(id TEXT PRIMARY KEY,entry_id TEXT NOT NULL REFERENCES entries(id),
                    revision INTEGER NOT NULL,snapshot TEXT NOT NULL,sha TEXT NOT NULL,status TEXT NOT NULL,
                    reviewer TEXT NOT NULL DEFAULT '',note TEXT NOT NULL DEFAULT '',created REAL NOT NULL,updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS releases(id TEXT PRIMARY KEY,entry_id TEXT NOT NULL REFERENCES entries(id),
                    version INTEGER NOT NULL,payload TEXT NOT NULL,payload_sha TEXT NOT NULL,created REAL NOT NULL,
                    UNIQUE(entry_id,version));
                CREATE TABLE IF NOT EXISTS factory_jobs(job_id TEXT PRIMARY KEY,entry_id TEXT NOT NULL REFERENCES entries(id),
                    revision INTEGER NOT NULL,applied_revision INTEGER,created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS skills_company ON entries(company,owner);
                CREATE TABLE IF NOT EXISTS skill_mutations(company TEXT NOT NULL,owner TEXT NOT NULL,at REAL NOT NULL);
            """)
        if os.name == "posix":
            info = self.path.stat()
            if info.st_uid == os.geteuid():
                self.path.chmod(0o600)
            elif info.st_mode & 0o077:
                raise ValueError("技能草稿数据库权限过宽")

    @staticmethod
    def budget(db, company, owner, additional=0):
        now = time.time()
        db.execute("DELETE FROM skill_mutations WHERE at<?", (now - 60,))
        if (
            db.execute(
                "SELECT count(*) FROM skill_mutations WHERE company=? AND owner=?", (company, owner)
            ).fetchone()[0]
            >= 30
        ):
            raise ValueError("技能修改过于频繁，每分钟最多30次，请稍后重试")
        draft_bytes = db.execute(
            """SELECT (SELECT COALESCE(sum(length(CAST(snapshot AS BLOB))),0) FROM entries WHERE company=? AND owner=?) +
            (SELECT COALESCE(sum(length(CAST(r.snapshot AS BLOB))),0) FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE e.company=? AND e.owner=?) +
            (SELECT COALESCE(sum(length(CAST(r.payload AS BLOB))),0) FROM releases r JOIN entries e ON e.id=r.entry_id WHERE e.company=? AND e.owner=?)""",
            (company, owner, company, owner, company, owner),
        ).fetchone()[0]
        company_bytes = db.execute(
            """SELECT (SELECT COALESCE(sum(length(CAST(snapshot AS BLOB))),0) FROM entries WHERE company=?) +
            (SELECT COALESCE(sum(length(CAST(r.snapshot AS BLOB))),0) FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE e.company=?) +
            (SELECT COALESCE(sum(length(CAST(r.payload AS BLOB))),0) FROM releases r JOIN entries e ON e.id=r.entry_id WHERE e.company=?)""",
            (company, company, company),
        ).fetchone()[0]
        used = (
            db.execute("PRAGMA page_count").fetchone()[0]
            - db.execute("PRAGMA freelist_count").fetchone()[0]
        ) * db.execute("PRAGMA page_size").fetchone()[0]
        if (
            draft_bytes + max(0, additional) > MAX_OWNER_BYTES
            or company_bytes + max(0, additional) > MAX_COMPANY_BYTES
            or used + max(0, additional) > MAX_STORAGE_BYTES
        ):
            raise ValueError("技能存储额度不足，请删除不需要的未发布草稿或联系管理员归档")
        db.execute("INSERT INTO skill_mutations VALUES(?,?,?)", (company, owner, now))

    @staticmethod
    def _entry(db, company, ident, owner=None):
        row = db.execute(
            "SELECT * FROM entries WHERE id=? AND company=?", (identifier(ident), company)
        ).fetchone()
        if not row or (owner is not None and row["owner"] != owner):
            raise ValueError("技能不存在或无权访问")
        return row

    def create(self, company, owner, value):
        content, ident, now = snapshot(value), secrets.token_hex(16), time.time()
        try:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if (
                    db.execute(
                        "SELECT count(*) FROM entries WHERE company=? AND owner=?", (company, owner)
                    ).fetchone()[0]
                    >= MAX_OWNER_DRAFTS
                ):
                    raise ValueError("个人技能草稿已达到100份上限")
                self.budget(
                    db, company, owner, len(json.dumps(content, ensure_ascii=False).encode())
                )
                db.execute(
                    "INSERT INTO entries VALUES(?,?,?,?,?,1,?,?,?)",
                    (
                        ident,
                        company,
                        owner,
                        content["kind"],
                        content["slug"],
                        json.dumps(content, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            raise ValueError("当前公司已有同类型同标识技能，请更换标识") from None
        return self.draft(company, owner, ident)

    def draft(self, company, owner, ident):
        with self.db() as db:
            row = self._entry(db, company, ident, owner)
            reviews = [
                dict(r)
                for r in db.execute(
                    "SELECT id,revision,status,reviewer,note,created FROM reviews WHERE entry_id=? ORDER BY created DESC LIMIT 20",
                    (ident,),
                )
            ]
            factory = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM factory_jobs WHERE entry_id=? ORDER BY created DESC LIMIT 100",
                    (ident,),
                )
            ]
        value = json.loads(row["snapshot"])
        from urllib.parse import urlencode

        return dict(
            value,
            id=ident,
            owner=owner,
            revision=row["revision"],
            files=packages.previews(
                value["files"],
                lambda p: (
                    "/api/admin/skills/draft-file?"
                    + urlencode({"id": ident, "path": p, "knowledge_path": company})
                ),
            ),
            validation=packages.validate(value),
            reviews=reviews,
            factory_jobs=factory,
            releases=self.releases(company, ident),
        )

    def save(self, company, owner, ident, expected_revision, value):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._entry(db, company, ident, owner)
            if type(expected_revision) is not int or row["revision"] != expected_revision:
                raise ValueError("草稿已变化，请刷新后重新应用修改")
            previous = json.loads(row["snapshot"])
            existing = {f["path"]: f for f in previous["files"]}
            if not isinstance(value.get("files"), list):
                raise ValueError("文件清单无效")
            hydrated = []
            for f in value["files"]:
                if isinstance(f, dict) and f.get("preserve") is True:
                    original = existing.get(f.get("path"))
                    if not original or packages.manifest(dict(previous, files=[original]))["files"][
                        0
                    ]["sha256"] != f.get("sha256"):
                        raise ValueError("保留资源的版本不一致，请刷新草稿")
                    hydrated.append(original)
                else:
                    hydrated.append(f)
            content = snapshot(dict(value, files=hydrated))
            if content["slug"] != row["slug"] or content["kind"] != row["kind"]:
                raise ValueError("已创建技能的类型与标识不能修改，请复制为新草稿")
            self.budget(
                db,
                company,
                owner,
                len(json.dumps(content, ensure_ascii=False).encode())
                - len(row["snapshot"].encode()),
            )
            db.execute(
                "UPDATE entries SET snapshot=?,revision=revision+1,updated=? WHERE id=?",
                (json.dumps(content, ensure_ascii=False), time.time(), ident),
            )
            db.execute(
                "UPDATE reviews SET status='superseded',updated=? WHERE entry_id=? AND status='pending'",
                (time.time(), ident),
            )
        return self.draft(company, owner, ident)

    def submit(self, company, owner, ident, revision):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._entry(db, company, ident, owner)
            if type(revision) is not int or revision != row["revision"]:
                raise ValueError("草稿已变化，请刷新后提交")
            value = json.loads(row["snapshot"])
            report = packages.validate(value)
            if not report["valid"]:
                raise ValueError("校验未通过：" + "；".join(report["errors"])[:160])
            prior = db.execute(
                "SELECT id FROM reviews WHERE entry_id=? AND revision=? AND status IN ('pending','approved')",
                (ident, revision),
            ).fetchone()
            if prior:
                return {"review_id": prior["id"]}
            review, now = secrets.token_hex(16), time.time()
            self.budget(db, company, owner, len(row["snapshot"].encode()))
            db.execute(
                "INSERT INTO reviews(id,entry_id,revision,snapshot,sha,status,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                (
                    review,
                    ident,
                    revision,
                    row["snapshot"],
                    packages.digest(value),
                    "pending",
                    now,
                    now,
                ),
            )
        return {"review_id": review}

    def repair_name(self, company, owner, ident, revision):
        with self.db() as db:
            row = self._entry(db, company, ident, owner)
            if type(revision) is not int or revision != row["revision"]:
                raise ValueError("草稿已变化，请刷新后修复")
            value = json.loads(row["snapshot"])
        if value["kind"] != "skill":
            raise ValueError("流程文档没有 SKILL.md 入口标识")
        raw = packages.read_file(value["files"], "SKILL.md")
        if raw is None or len(raw) > packages.MAX_TEXT:
            raise ValueError("请先补齐有效的 SKILL.md 文件")
        try:
            meta, body = packages.frontmatter(raw.decode("utf-8"))
        except (ValueError, UnicodeError):
            raise ValueError(
                "入口 YAML 格式无法自动修复，请在编辑器中修订；已有内容已保留"
            ) from None
        if meta.get("name") == value["slug"]:
            return self.draft(company, owner, ident)
        meta["name"] = value["slug"]
        text = (
            "---\n"
            + packages.yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).rstrip("\n")
            + "\n---\n"
            + body
        )
        value["files"] = [
            ({"path": "SKILL.md", "text": text} if f["path"] == "SKILL.md" else f)
            for f in value["files"]
        ]
        return self.save(company, owner, ident, revision, value)

    def releases(self, company, ident):
        with self.db() as db:
            self._entry(db, company, ident)
            rows = db.execute(
                "SELECT * FROM releases WHERE entry_id=? ORDER BY version DESC", (ident,)
            ).fetchall()
        result = []
        for row in rows:
            receipt = self.outbox.receipt(row["id"], row["payload_sha"], company)
            result.append(
                {
                    "publish_id": row["id"],
                    "version": row["version"],
                    "created": row["created"],
                    **receipt,
                }
            )
        return result

    def published(self, company, ident, version=None):
        with self.db() as db:
            self._entry(db, company, ident)
            rows = db.execute(
                "SELECT * FROM releases WHERE entry_id=? ORDER BY version DESC", (ident,)
            ).fetchall()
        for row in rows:
            receipt = self.outbox.receipt(row["id"], row["payload_sha"], company)
            if (
                receipt["status"] == "pushed"
                and receipt["commit_sha"]
                and (version is None or row["version"] == version)
            ):
                payload = json.loads(row["payload"])
                return {
                    "id": ident,
                    "version": row["version"],
                    "publish_id": row["id"],
                    "git_commit": receipt["commit_sha"],
                    "snapshot": payload["snapshot"],
                    "manifest": dict(
                        packages.manifest(payload["snapshot"]),
                        id=ident,
                        version=row["version"],
                        publish_id=row["id"],
                        git_commit=receipt["commit_sha"],
                    ),
                }
        raise ValueError("技能版本尚未发布或无权访问")

    def listing(self, company, owner, scope="published", admin=False, query="", kind="", tag=""):
        if scope not in ("published", "mine", "reviews") or (scope == "reviews" and not admin):
            raise ValueError("无权访问此技能列表")
        with self.db() as db:
            if scope == "reviews":
                rows = db.execute(
                    "SELECT r.id,r.entry_id,r.revision,r.snapshot,r.created,e.owner FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE e.company=? AND r.status='pending' ORDER BY r.created DESC LIMIT 500",
                    (company,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM entries WHERE company=?"
                    + (" AND owner=?" if scope == "mine" else "")
                    + " ORDER BY updated DESC LIMIT 500",
                    (company, owner) if scope == "mine" else (company,),
                ).fetchall()
        items = []
        for row in rows:
            if scope == "published":
                try:
                    pub = self.published(company, row["id"])
                except ValueError:
                    continue
                content, extra = (
                    pub["snapshot"],
                    {
                        "version": pub["version"],
                        "git_commit": pub["git_commit"],
                        "status": "published",
                    },
                )
            else:
                content = json.loads(row["snapshot"])
                extra = {
                    "status": "pending" if scope == "reviews" else "draft",
                    "revision": row["revision"],
                    "owner": row["owner"],
                }
                if scope == "reviews":
                    extra["review_id"] = row["id"]
            if (
                query
                and query.casefold()
                not in (
                    content["title"] + " " + content["slug"] + " " + content["description"]
                ).casefold()
            ):
                continue
            if (kind and content["kind"] != kind) or (tag and tag not in content["tags"]):
                continue
            items.append(
                {
                    k: content[k]
                    for k in ("title", "slug", "kind", "description", "tags", "dependencies")
                }
                | {"id": row["entry_id"] if scope == "reviews" else row["id"], **extra}
            )
        return {"items": items, "bounded": len(rows) == 500, "remote": REMOTE}

    def review(self, company, ident, admin):
        if not admin:
            raise ValueError("仅管理员可审核技能")
        with self.db() as db:
            row = db.execute(
                "SELECT r.*,e.company,e.owner FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE r.id=? AND e.company=?",
                (identifier(ident), company),
            ).fetchone()
        if not row:
            raise ValueError("审核不存在或无权访问")
        content = json.loads(row["snapshot"])
        if not content.get("files"):
            raise ValueError("此审核正文已归档，决定与 SHA256 保留；需要原文时请从管理员备份恢复")
        try:
            previous = self.published(company, row["entry_id"])["snapshot"]
        except ValueError:
            previous = {"files": []}
        old = {f["path"]: f for f in previous["files"]}
        new = {f["path"]: f for f in content["files"]}
        diffs = [
            json.dumps(
                {k: v for k, v in content.items() if k != "files"}, ensure_ascii=False, indent=2
            )
        ]
        for path in sorted(old.keys() | new.keys()):
            if (
                path in old
                and path in new
                and packages.file_info(old[path]) == packages.file_info(new[path])
            ):
                continue
            if (
                max(
                    packages.file_info(old[path])["size"] if path in old else 0,
                    packages.file_info(new[path])["size"] if path in new else 0,
                )
                > 64000
            ):
                diffs.append(path + "：大型文件已变化，请下载核对哈希与完整内容")
                continue
            try:
                diff = "".join(
                    difflib.unified_diff(
                        (packages.read_file(previous["files"], path) or b"")
                        .decode("utf-8")
                        .splitlines(True),
                        (packages.read_file(content["files"], path) or b"")
                        .decode("utf-8")
                        .splitlines(True),
                        fromfile="原版/" + path,
                        tofile="新稿/" + path,
                    )
                )
            except UnicodeError:
                diff = path + "：二进制资源已变化"
            diffs.append(diff[:12000])
            if sum(map(len, diffs)) > 60000:
                diffs.append("差异预览已截断，请检查文件完整内容")
                break
        from urllib.parse import urlencode

        return {
            "review_id": ident,
            "id": row["entry_id"],
            "owner": row["owner"],
            "status": row["status"],
            "revision": row["revision"],
            "sha256": row["sha"],
            "snapshot": dict(
                content,
                files=packages.previews(
                    content["files"],
                    lambda p: (
                        "/api/admin/skills/review-file?"
                        + urlencode({"id": ident, "path": p, "knowledge_path": company})
                    ),
                ),
            ),
            "validation": packages.validate(content),
            "diff": "\n".join(diffs),
        }

    def decide(self, company, reviewer, ident, decision, sha, note="", admin=False):
        if not admin or decision not in ("approve", "reject"):
            raise ValueError("需要管理员审核决定")
        if not isinstance(note, str) or len(note) > 1000:
            raise ValueError("审核备注最多1000字")
        payload = None
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            review = db.execute(
                "SELECT r.*,e.company,e.kind,e.slug FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE r.id=? AND e.company=?",
                (identifier(ident), company),
            ).fetchone()
            if not review or review["sha"] != sha or review["status"] != "pending":
                raise ValueError("审核快照已变化或已处理，请刷新")
            entry = self._entry(db, company, review["entry_id"])
            if entry["revision"] != review["revision"]:
                raise ValueError("草稿已修改，请重新提交审核")
            if decision == "approve":
                content = json.loads(review["snapshot"])
                if not packages.validate(content)["valid"]:
                    raise ValueError("内容未通过静态校验")
                releases = db.execute(
                    "SELECT * FROM releases WHERE entry_id=? ORDER BY version DESC", (entry["id"],)
                ).fetchall()
                if len(releases) >= 200:
                    raise ValueError("该技能已达到200个发布版本，请管理员归档")
                for release in releases:
                    if (
                        self.outbox.receipt(release["id"], release["payload_sha"], company)[
                            "status"
                        ]
                        != "pushed"
                    ):
                        raise ValueError("此技能仍有未完成同步的版本，请先处理")
                base = json.loads(releases[0]["payload"])["snapshot"] if releases else None
                publish_id = secrets.token_hex(16)
                payload = {
                    "publish_id": publish_id,
                    "entry_id": entry["id"],
                    "company": company,
                    "company_id": hashlib.sha256(company.encode()).hexdigest()[:16],
                    "reviewer": reviewer,
                    "version": releases[0]["version"] + 1 if releases else 1,
                    "snapshot": content,
                    "base_files": packages.manifest(base)["files"] if base else [],
                }
                self.budget(
                    db,
                    company,
                    entry["owner"],
                    len(json.dumps(payload, ensure_ascii=False).encode()),
                )
                db.execute(
                    "INSERT INTO releases VALUES(?,?,?,?,?,?)",
                    (
                        publish_id,
                        entry["id"],
                        payload["version"],
                        json.dumps(payload, ensure_ascii=False),
                        packages.digest(payload),
                        time.time(),
                    ),
                )
            db.execute(
                "UPDATE reviews SET status=?,reviewer=?,note=?,updated=? WHERE id=?",
                (
                    "approved" if decision == "approve" else "rejected",
                    reviewer,
                    note,
                    time.time(),
                    ident,
                ),
            )
        if payload:
            self.outbox.enqueue(payload)
        return {
            "status": "queued" if payload else "rejected",
            "publish_id": payload["publish_id"] if payload else None,
        }

    def recover_outbox(self):
        """Called at service startup; recover an approved transaction interrupted before enqueue."""
        with self.db() as db:
            rows = db.execute("SELECT payload FROM releases").fetchall()
        for row in rows:
            self.outbox.enqueue(json.loads(row["payload"]))

    def retry(self, company, owner, ident, admin=False):
        with self.db() as db:
            row = db.execute(
                "SELECT r.*,e.owner,e.company FROM releases r JOIN entries e ON e.id=r.entry_id WHERE r.id=? AND e.company=?",
                (identifier(ident), company),
            ).fetchone()
        if not row or not (row["owner"] == owner or admin):
            raise ValueError("发布记录不存在或无权重试")
        self.outbox.enqueue(json.loads(row["payload"]))
        self.outbox.retry(ident)
        return self.outbox.receipt(ident, row["payload_sha"], company)

    def file(self, company, owner, ident, path, review=False, admin=False):
        with self.db() as db:
            if review:
                if not admin:
                    raise ValueError("仅管理员可查看审核文件")
                row = db.execute(
                    "SELECT r.snapshot FROM reviews r JOIN entries e ON e.id=r.entry_id WHERE r.id=? AND e.company=?",
                    (identifier(ident), company),
                ).fetchone()
                if not row:
                    raise ValueError("审核不存在或无权访问")
            else:
                row = self._entry(db, company, ident, owner)
            value = json.loads(row["snapshot"])
        raw = packages.read_file(value["files"], packages.file_path(path))
        if raw is None:
            raise ValueError("包内文件不存在")
        return raw

    def deletion_jobs(self, company, owner, ident):
        with self.db() as db:
            self._entry(db, company, ident, owner)
            if db.execute("SELECT 1 FROM releases WHERE entry_id=?", (ident,)).fetchone():
                raise ValueError("已有发布记录的技能不能删除，请保留历史版本")
            return [
                r["job_id"]
                for r in db.execute("SELECT job_id FROM factory_jobs WHERE entry_id=?", (ident,))
            ]

    def delete_draft(self, company, owner, ident):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._entry(db, company, ident, owner)
            if db.execute("SELECT 1 FROM releases WHERE entry_id=?", (ident,)).fetchone():
                raise ValueError("已有发布记录的技能不能删除，请保留历史版本")
            # Owner deletion withdraws pending reviews in the same transaction;
            # concurrent approval either wins first (and prevents deletion) or
            # finds the withdrawn snapshot missing and cannot publish it.
            db.execute("DELETE FROM factory_jobs WHERE entry_id=?", (ident,))
            db.execute("DELETE FROM reviews WHERE entry_id=?", (ident,))
            db.execute("DELETE FROM entries WHERE id=?", (ident,))
        return {"deleted": True}

    def clone(self, company, owner, ident, new_slug, version=None, admin=False, update=False):
        pub = self.published(company, ident, version)
        if update:
            with self.db() as db:
                row = self._entry(db, company, ident)
                if not admin or row["owner"] == owner:
                    raise ValueError("仅管理员可接管其他作者的技能制作")
                db.execute(
                    "UPDATE entries SET owner=?,updated=? WHERE id=?", (owner, time.time(), ident)
                )
            return self.draft(company, owner, ident)
        content = dict(pub["snapshot"], slug=packages.slug(new_slug))
        if content["kind"] == "skill":
            # Preserve all original content except the format-required name.
            files = packages.editable(content["files"])
            for f in files:
                if f["path"] == "SKILL.md":
                    f["text"] = re.sub(
                        r"(?m)^name:.*$", "name: " + content["slug"], f["text"], count=1
                    )
            content["files"] = files
        return self.create(company, owner, content)

    def bind_factory(self, company, owner, ident, revision, job_id):
        with self.db() as db:
            row = self._entry(db, company, ident, owner)
            if row["revision"] != revision:
                raise ValueError("草稿已变化，请重新生成")
            db.execute(
                "INSERT OR IGNORE INTO factory_jobs(job_id,entry_id,revision,created) VALUES(?,?,?,?)",
                (identifier(job_id), ident, revision, time.time()),
            )

    def factory_binding(self, company, owner, job_id):
        with self.db() as db:
            row = db.execute(
                "SELECT f.*,e.company,e.owner FROM factory_jobs f JOIN entries e ON e.id=f.entry_id WHERE f.job_id=? AND e.company=? AND e.owner=?",
                (identifier(job_id), company, owner),
            ).fetchone()
        if not row:
            raise ValueError("工厂任务不存在或无权访问")
        return dict(row)

    def apply_factory(self, company, owner, job_id, result):
        from .factory import changes

        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            binding = db.execute(
                "SELECT * FROM factory_jobs WHERE job_id=?", (identifier(job_id),)
            ).fetchone()
            if not binding:
                raise ValueError("工厂任务不存在")
            row = self._entry(db, company, binding["entry_id"], owner)
            if (
                result.get("draft_id") != row["id"]
                or result.get("base_revision") != binding["revision"]
            ):
                raise ValueError("模型结果与工厂草稿快照不匹配")
            if binding["applied_revision"] is not None:
                return {
                    "id": row["id"],
                    "revision": binding["applied_revision"],
                    "already_applied": True,
                }
            if row["revision"] != binding["revision"]:
                raise ValueError("生成期间草稿已变化，请重新生成；当前草稿已保留")
            value = json.loads(row["snapshot"])
            current = {f["path"]: f for f in value["files"]}
            for change in changes(result):
                if change["action"] == "delete":
                    current.pop(change["path"], None)
                else:
                    current[change["path"]] = {"path": change["path"], "text": change["text"]}
            value["files"] = list(current.values())
            value = snapshot(value)
            self.budget(
                db,
                company,
                owner,
                len(json.dumps(value, ensure_ascii=False).encode()) - len(row["snapshot"].encode()),
            )
            db.execute(
                "UPDATE entries SET snapshot=?,revision=revision+1,updated=? WHERE id=?",
                (json.dumps(value, ensure_ascii=False), time.time(), row["id"]),
            )
            db.execute(
                "UPDATE factory_jobs SET applied_revision=? WHERE job_id=?",
                (row["revision"] + 1, job_id),
            )
            db.execute(
                "UPDATE reviews SET status='superseded',updated=? WHERE entry_id=? AND status='pending'",
                (time.time(), row["id"]),
            )
        return {"id": row["id"], "revision": row["revision"] + 1}
