"""Explicit company authorization, strict write schema and expiring preview receipts."""

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

from devpilot.config import legacy_company
from devpilot.knowledge.core import Knowledge, parts

DEFAULT = legacy_company()


def segment(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 60:
        raise ValueError("无效公司或项目名称")
    if len(parts(value, directory=True)) != 1:
        raise ValueError("名称不能包含路径")
    if any(__import__("unicodedata").category(c).startswith("C") for c in value):
        raise ValueError("名称不能包含隐藏字符")
    return value


class Tenants:
    def __init__(
        self,
        store,
        root,
        inbox,
        state,
        legacy_check=lambda: False,
        company_check=lambda: None,
        guest_company=None,
    ):
        self.store, self.root, self.inbox, self.state = store, Path(root), Path(inbox), Path(state)
        self.legacy_check = legacy_check
        self.company_check = company_check
        self.guest_company = guest_company or (lambda actor: None)
        self.path = self.state / "previews.sqlite3"
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY,owner TEXT,company TEXT,path TEXT,digest TEXT,original TEXT,expires REAL,result TEXT)"
            )
        self.path.chmod(0o600)

    def db(self):
        return sqlite3.connect(self.path, timeout=5)

    def scope(self, owner, company=""):
        bound = self.company_check()
        if bound:
            if company and company != bound:
                raise ValueError("Key 不属于此公司")
            company = bound
        if not company:
            choices = self.store.companies(owner)
            if self.legacy_check():
                company = DEFAULT
            elif len(choices) == 1:
                company = choices[0]["name"]
            else:
                raise ValueError("请明确选择knowledge_path，不能跨公司猜测")
        company = segment(company)
        # Legacy bearer is test/migration-only, restricted to the original company.
        if self.legacy_check() and company == DEFAULT and os.environ.get("KB_LEGACY_BEARER") == "1":
            info = next(c for c in self.store.companies() if c["name"] == DEFAULT)
        else:
            try:
                info = self.store.company(owner, company)
            except ValueError:
                from devpilot.config import admin_full_access

                if not (admin_full_access() and self.store.platform_admin(owner)):
                    raise
                info = self.store.company_registered(company)
        kb = self._registered_library(company, info)
        return company, info, kb

    def _registered_library(self, company, info):
        root = self.root if company == DEFAULT else self.root.parent / company
        kb = Knowledge(
            root,
            self.state,
            enforce_quota=False,
            allowed_projects=set(info["projects"].values()),
            shared_read=True,
        )
        kb.company = company
        return kb

    def guest_scope(self, actor, company):
        """Read-only demo scope: bound company session, registered company, physical-root isolation."""
        from devpilot.config import guest_companies

        company = segment(company)
        if not isinstance(actor, str) or not actor.startswith("guest_"):
            raise ValueError("无效访客身份")
        if self.guest_company(actor) != company:
            raise ValueError("访客会话与公司不匹配或已过期")
        if company not in guest_companies():
            raise ValueError("访客演示未开放此公司")
        info = next((c for c in self.store.companies() if c["name"] == company), None)
        if not info:
            raise ValueError("公司未登记")
        return company, info, self._registered_library(company, info)

    def retrieval_scope(self, owner, company):
        """Internal QA/index scope; platform chat rights never become MCP business rights."""
        company = segment(company)
        if (
            isinstance(owner, str)
            and owner.startswith("guest_")
            and self.guest_company(owner) is not None
        ):
            return self.guest_scope(owner, company)
        with self.store.db() as db:
            account = db.execute(
                "SELECT role FROM users WHERE username=? AND enabled=1 AND identity_version=1",
                (owner,),
            ).fetchone()
        if not account or account["role"] != "admin":
            return self.scope(owner, company)
        if self.company_check():
            raise ValueError("平台管理员不能通过公司 Key 访问业务知识")
        info = next((c for c in self.store.companies() if c["name"] == company), None)
        if not info:
            raise ValueError("请选择已登记的目标公司")
        return company, info, self._registered_library(company, info)

    def authorize_write(self, owner, company, path):
        company, info, _ = self.scope(owner, company)
        self.document_kind(info, path)
        return company

    def incoming(self, company):
        # Provisioning is performed by the isolated import/export bridge, not arbitrary paths.
        return Knowledge(self.inbox / company, self.state)

    def publish(self):
        target = self.inbox / ".companies.json"
        data = json.dumps(self.store.companies(), ensure_ascii=False).encode()
        temporary = self.inbox / (".companies-" + secrets.token_hex(8))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(temporary, target)

    @staticmethod
    def document_kind(info, path):
        p = parts(path)
        from devpilot.sync.engine import sensitive_text

        if sensitive_text(path):
            raise ValueError("知识路径疑似包含凭据，请更换不含秘密的文件名。")
        if len(path.encode("utf-16-le")) // 2 > 200:
            raise ValueError("目标路径超过 Windows 知识库的 200 字符限制，请缩短目录或文件名。")
        if p == ["00-知识库首页.md"]:
            return "home"
        if len(p) >= 2 and p[0] == "共享知识":
            return "shared"
        if len(p) < 3 or p[0] != "项目" or p[1] not in set(info["projects"].values()):
            raise ValueError(
                "目标项目未登记，仅可写入已登记项目。请先用 kb_list 查看本公司 projects 映射，使用 项目/<登记项目>/需求规格/<文件名>.md；公司由 Key 绑定。"
            )
        if p[2] == "项目说明.md" and len(p) == 3:
            return "project-spec"
        if len(p) >= 4 and p[2] in {"故障案例", "需求规格", "研发经验"}:
            return {"故障案例": "case", "需求规格": "requirement", "研发经验": "experience"}[p[2]]
        raise ValueError(
            "目标目录不支持。请使用 项目/<项目>/项目说明.md、项目/<项目>/需求规格/<可选子目录>/<文件名>.md、项目/<项目>/故障案例/<文件名>.md、项目/<项目>/研发经验/<文件名>.md 或 共享知识/<文件名>.md。"
        )

    @staticmethod
    def metadata(content):
        if not content.startswith("---\n") or "\n---\n" not in content[4:]:
            raise ValueError("Markdown 元数据未闭合；请使用独占一行的 --- 包住文档元数据。")
        header = content.split("\n---\n", 1)[0][4:]
        meta = {}
        for line in header.splitlines():
            if line and not line[0].isspace() and not line.startswith("#") and ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                if k in meta:
                    raise ValueError("文档元数据字段重复，请保留每个字段的一份定义。")
                meta[k] = v.strip().strip("\"'")
        return header, meta

    @classmethod
    def prepare(cls, info, path, content, at):
        if not isinstance(content, str) or len(content.encode()) > 512 * 1024:
            raise ValueError("内容过长或格式无效")
        from devpilot.sync.engine import sensitive_text

        if sensitive_text(content):
            raise ValueError("内容疑似包含凭据或未脱敏信息，请本地检查")
        kind = cls.document_kind(info, path)
        text = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            raise ValueError("文档正文不能为空")
        if kind in {"home", "shared"}:
            return text
        stamp = dt.datetime.fromtimestamp(at, dt.timezone(dt.timedelta(hours=8))).date().isoformat()
        if text.startswith("---\n"):
            header, meta = cls.metadata(text)
            body = text.split("\n---\n", 1)[1]
        else:
            header, meta, body = "", {}, "\n" + text
        default_type = "investigation" if kind == "case" else kind
        defaults = {"type": default_type, "project": parts(path)[1], "updated": stamp}
        if kind == "case" and meta.get("type", default_type) == "investigation":
            defaults.update(status="investigating", created=stamp)
        additions = [key + ": " + value for key, value in defaults.items() if key not in meta]
        if not additions:
            return text
        return "---\n" + header + ("\n" if header else "") + "\n".join(additions) + "\n---\n" + body

    @classmethod
    def validate(cls, info, path, content):
        kind = cls.document_kind(info, path)
        if not isinstance(content, str) or len(content.encode()) > 512 * 1024:
            raise ValueError("内容过长或格式无效")
        from devpilot.sync.engine import sensitive_text

        if sensitive_text(content):
            raise ValueError("内容疑似包含凭据或未脱敏信息，请本地检查")
        if not content.strip():
            raise ValueError("文档正文不能为空")
        if kind in {"home", "shared"}:
            return
        _, meta = cls.metadata(content)
        allowed = {"bug", "investigation"} if kind == "case" else {kind}
        if meta.get("project") != parts(path)[1] or meta.get("type") not in allowed:
            raise ValueError(
                "元数据 project/type 与目标路径不一致；请保留预览返回的 content，或更正字段后重新预览。"
            )
        if meta.get("type") == "investigation" and meta.get("status") not in {
            "investigating",
            "blocked",
        }:
            raise ValueError("排查记录必须标记 investigating 或 blocked，不能冒充已验证案例。")
        if meta.get("type") == "bug":
            cls._validate_bug_meta(meta, content)
        cls._validate_dates(meta, kind)

    @staticmethod
    def _validate_bug_meta(meta, content):
        if not meta.get("title", "").strip():
            raise ValueError("缺少案例标题")
        if meta.get("status") not in {"resolved", "已解决"}:
            raise ValueError("正式故障案例必须已解决并验证")
        for heading in ["现象", "根因", "排查步骤", "解决方案", "验证结果", "适用范围", "来源"]:
            match = re.search(r"^## " + heading + r"\s*\n(.+?)(?=^## |\Z)", content, re.M | re.S)
            if (
                not match
                or not match[1].strip()
                or match[1].strip() in {"待补充", "未知", "无", "未验证"}
            ):
                raise ValueError("缺少有效章节：" + heading)

    @staticmethod
    def _validate_dates(meta, kind):
        for field in ["created", "updated"] if kind == "case" else ["updated"]:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", meta.get(field, "")):
                raise ValueError("需要有效的updated日期")
            try:
                __import__("datetime").date.fromisoformat(meta[field])
            except ValueError:
                raise ValueError("日期不存在") from None

    @staticmethod
    def _check_already_present(kb, db, company, path, content, preview_id):
        try:
            kb.raw(path)
        except FileNotFoundError:
            return None
        if kb.raw(path) != content.encode():
            raise ValueError("原文已存在，请提交修改建议")
        result = {
            "path": path,
            "status": "already_present",
            "knowledge_path": company,
            "preview_id": preview_id,
        }
        db.execute(
            "UPDATE receipts SET result=? WHERE id=?",
            (json.dumps(result, ensure_ascii=False), preview_id),
        )
        return result

    def preview(self, owner, company, path, content, original=""):
        if not isinstance(original, str) or (
            original and not re.fullmatch("[a-f0-9]{64}", original)
        ):
            raise ValueError("无效原文版本")
        company, info, kb = self.scope(owner, company)
        issued = time.time()
        submitted = content
        content = self.prepare(info, path, content, issued)
        self.validate(info, path, content)
        if len(content.encode()) > 508 * 1024:
            raise ValueError("文档需小于 508 KiB，以保留提交信封与审核记录空间；请拆分文档。")
        result = kb.preview(path, content)
        if original and result["expected_sha256"] != original:
            raise ValueError("原文已改变，请重新读取")
        if result["expected_sha256"] and not original:
            raise ValueError("已有文档需要提供原文SHA256并提交修改建议")
        title = re.search(r"^title:\s*(.+)$", content, re.M)
        path_parts = parts(path)
        project = path_parts[1] if len(path_parts) > 1 and path_parts[0] == "项目" else ""
        related = kb.search((title[1] if title else Path(path).stem)[:200], 3, project=project)
        result["related_notes"] = related["matches"]
        if not original:
            for old in kb._notes():
                if (
                    old != path
                    and hashlib.sha256(kb.raw(old)).digest()
                    == hashlib.sha256(content.encode()).digest()
                ):
                    raise ValueError("已有相同内容，请读取原文并提出修改建议")
        receipt = secrets.token_hex(24)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM receipts WHERE expires<? AND result IS NULL", (time.time(),))
            db.execute("DELETE FROM receipts WHERE expires<?", (time.time() - 30 * 86400,))
            if (
                db.execute(
                    "SELECT count(*) FROM receipts WHERE owner=? AND company=? AND result IS NULL",
                    (owner, company),
                ).fetchone()[0]
                >= 30
            ):
                raise ValueError("当前账号预览过多，请等待过期后重试")
            db.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?,?,?,NULL)",
                (
                    receipt,
                    owner,
                    company,
                    path,
                    hashlib.sha256(content.encode()).hexdigest(),
                    original,
                    issued + 900,
                ),
            )
        result.update(
            preview_id=receipt,
            knowledge_path=company,
            mode="proposal" if original else "create",
            expires_in=900,
            content=content,
            normalized=content != submitted,
            notice="预览编号只校验内容一致性，不代表用户已同意；须展示预览并获得明确确认。",
        )
        return result

    def confirmation_preview(self, owner, company, path, content, preview_id, original=""):
        company, info, kb = self.scope(owner, company)
        with self.db() as db:
            row = db.execute("SELECT * FROM receipts WHERE id=?", (preview_id,)).fetchone()
        if not row or (row[1], row[2], row[3], row[5]) != (owner, company, path, original):
            raise ValueError("缺少匹配的预览")
        if row[7]:
            return {"submitted": json.loads(row[7])}
        if row[6] < time.time():
            raise ValueError("预览已过期，请重新预览")
        self.validate(info, path, content)
        if hashlib.sha256(content.encode()).hexdigest() != row[4]:
            raise ValueError("内容与预览不一致，请重新预览并确认")
        result = kb.preview(path, content)
        if original and result["expected_sha256"] != original:
            raise ValueError("原文已变化，请重新预览")
        return dict(result, content=content, knowledge_path=company)

    def save(self, owner, company, path, content, preview_id, original=""):
        if not isinstance(preview_id, str) or not re.fullmatch("[a-f0-9]{48}", preview_id):
            raise ValueError("缺少有效预览编号")
        self.authorize_write(owner, company, path)
        company, info, kb = self.scope(owner, company)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM receipts WHERE id=?", (preview_id,)).fetchone()
            if not row or (row[1], row[2], row[3], row[5]) != (owner, company, path, original):
                raise ValueError("缺少匹配的预览，请先预览并确认")
            content = self.prepare(info, path, content, row[6] - 900)
            self.validate(info, path, content)
            if row[4] != hashlib.sha256(content.encode()).hexdigest():
                raise ValueError("内容与预览不一致，请使用预览返回的 content，或重新预览并确认。")
            if row[7]:
                return json.loads(row[7])
            if row[6] < time.time():
                raise ValueError("预览已过期，请重新预览")
            incoming = self.incoming(company)
            if original:
                if hashlib.sha256(kb.raw(path)).hexdigest() != original:
                    raise ValueError("原文已改变，请重新读取和预览")
                destination = "MCP收件箱/待审稿/" + preview_id + ".md"
                (
                    "---\noriginal_path: "
                    + json.dumps(path, ensure_ascii=False)
                    + "\noriginal_sha256: "
                    + original
                    + "\nstatus: pending_review\n---\n\n"
                    + content
                )
            else:
                present = self._check_already_present(kb, db, company, path, content, preview_id)
                if present is not None:
                    return present
                destination = "MCP收件箱/待审稿/" + preview_id + ".md"
            envelope = {
                "operation": "proposal" if original else "create",
                "requested_path": path,
                "preview_id": preview_id,
                "submitter": owner,
                "original_sha256": original,
                "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
            }
            packet = (
                "<!-- WEN_KB_SUBMISSION "
                + json.dumps(envelope, ensure_ascii=False)
                + " -->\n"
                + content
            )
            queued = "MCP收件箱/提交/" + preview_id + ".md"
            with incoming.locked():
                try:
                    result = incoming.save(queued, packet)
                except (FileExistsError, ValueError):
                    if incoming.raw(queued) != packet.encode():
                        raise ValueError("收件箱已存在不同内容，未覆盖") from None
                    result = {"path": queued, "sha256": hashlib.sha256(packet.encode()).hexdigest()}
            result["target_path"] = destination
            result.update(
                status="queued",
                knowledge_path=company,
                original_path=path,
                preview_id=preview_id,
                notice="已提交收件箱，等待进入审核；尚未发布知识库或推送 Git。",
            )
            db.execute(
                "UPDATE receipts SET result=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False), preview_id),
            )
        return result
