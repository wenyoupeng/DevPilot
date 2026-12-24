"""Version-bound review commands; source replacement runs only in the import bridge."""

import contextlib
import difflib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time

from devpilot.knowledge.core import Knowledge, parts

PENDING = "MCP收件箱/待审稿/"
HISTORY = "MCP收件箱/审核记录/"
FAILURES = "MCP收件箱/审核异常/"
CREATE_INTENTS = "MCP收件箱/审核执行/"
MARKER = "<!-- WEN_KB_REVIEW "


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{48}", value):
        raise ValueError("无效修改建议编号")
    return value


def digest(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("缺少有效文档版本，请重新打开修改建议")
    return value


def original_digest(value):
    if value == "":
        return ""
    return digest(value)


def parse_draft(raw):
    text = raw.decode("utf-8-sig")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError("修改建议格式无效")
    header, content = text[4:].split("\n---\n", 1)
    meta = dict(line.split(": ", 1) for line in header.splitlines() if ": " in line)
    path = json.loads(meta["original_path"])
    parts(path)
    if "original_sha256" not in meta:
        raise ValueError("建议缺少原文版本")
    original = original_digest(meta["original_sha256"])
    submitter = json.loads(meta.get("submitter", '""'))
    if not isinstance(submitter, str) or len(submitter) > 80:
        raise ValueError("提交人无效")
    return {
        "original_path": path,
        "original_sha256": original,
        "mode": "update" if original else "create",
        "submitter": submitter,
        "proposal_sha256": hashlib.sha256(raw).hexdigest(),
        "content": content.removeprefix("\n"),
    }


def optional(store, path):
    try:
        return store.raw(path)
    except FileNotFoundError:
        return None


def history(store, ident):
    identifier(ident)
    raw = optional(store, FAILURES + ident + ".md")
    if raw is None:
        raw = optional(store, HISTORY + ident + ".md")
    if raw is None:
        return None
    text = raw.decode("utf-8")
    if not text.startswith(MARKER):
        raise ValueError("审核记录格式无效")
    return json.loads(text[len(MARKER) :].split(" -->\n", 1)[0])


def company_library(tenants, owner, company):
    company, info, kb = tenants.scope(owner, company)
    return company, info, Knowledge(kb.root, tenants.state, enforce_quota=False)


def decision_state(tenants, company, ident):
    with tenants.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_decisions'"
        ).fetchone():
            return None
        row = db.execute(
            "SELECT result FROM review_decisions WHERE company=? AND proposal=?", (company, ident)
        ).fetchone()
    result = json.loads(row[0]) if row else None
    if result:
        from devpilot.knowledge.tenants import DEFAULT, segment

        segment(company)
        root = tenants.root if company == DEFAULT else tenants.root.parent / company
        kb = Knowledge(root, tenants.state, enforce_quota=False)
        record = history(kb, ident)
        if record:
            result.update(
                status=record["status"],
                notice=record.get("notice", "审核已有终态，请刷新列表查看。"),
            )
            with tenants.db() as db:
                columns = {r[1] for r in db.execute("PRAGMA table_info(review_decisions)")}
                db.execute(
                    "UPDATE review_decisions SET result=?"
                    + (",packet=NULL" if "packet" in columns else "")
                    + " WHERE company=? AND proposal=?",
                    (json.dumps(result, ensure_ascii=False), company, ident),
                )
    return result


def publish_outbox(tenants, company, ident, result, packet):
    incoming = tenants.incoming(company)
    queued = "MCP收件箱/提交/" + result["decision_id"] + ".md"
    with incoming.locked():
        existing = optional(incoming, queued)
        if existing is None:
            incoming.save(queued, packet)
        elif existing != packet.encode():
            raise ValueError("收件箱已有不同的审核内容，未覆盖")
    result.update(status="queued", notice="审核决定已提交，等待入库与镜像；Git 推送另行核对。")
    with tenants.db() as db:
        db.execute(
            "UPDATE review_decisions SET result=? WHERE company=? AND proposal=?",
            (json.dumps(result, ensure_ascii=False), company, ident),
        )
    return result


def recover_outbox(tenants):
    """Resume durable unpublished intents after a backend restart, without new consent."""
    with tenants.db() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_decisions'"
        ).fetchone():
            return
        if "packet" not in {r[1] for r in db.execute("PRAGMA table_info(review_decisions)")}:
            return
        rows = db.execute(
            "SELECT company,proposal,result,packet FROM review_decisions WHERE packet IS NOT NULL AND result LIKE ? LIMIT 1000",
            ('%"status": "pending_publication"%',),
        ).fetchall()
    for company, ident, raw, packet in rows:
        result = json.loads(raw)
        if result.get("status") != "pending_publication":
            continue
        try:
            publish_outbox(tenants, company, ident, result, packet)
        except (OSError, ValueError):
            import logging

            logging.getLogger(__name__).warning(
                "Knowledge review outbox publication remains pending"
            )


def listing(tenants, owner, company):
    company, _, kb = company_library(tenants, owner, company)
    entries = []
    idents = set()
    truncated = False
    # HISTORY/FAILURES 扫描虽已不入列表，仍需保留：decision_state 借此合并终态并清理 packet。
    for folder in (PENDING, HISTORY, FAILURES):
        try:
            page = kb.listing(folder.rstrip("/"), limit=200)
        except FileNotFoundError:
            continue
        truncated = truncated or page["truncated"] or page["next_offset"] is not None
        for item in page["entries"]:
            ident = item["path"].removeprefix(folder).removesuffix(".md")
            if item["kind"] == "note" and re.fullmatch("[a-f0-9]{48}", ident):
                idents.add(ident)
    for ident in sorted(idents):
        record = history(kb, ident)
        raw = optional(kb, PENDING + ident + ".md")
        if raw is None and record is None:
            continue
        data = (
            parse_draft(raw)
            if raw is not None
            else {"original_path": record.get("requested_path", "原建议已移除")}
        )
        pending = decision_state(tenants, company, ident)
        status = record["status"] if record else pending["status"] if pending else "pending_review"
        if status != "pending_review":
            continue
        entries.append(
            {
                "id": ident,
                "original_path": data["original_path"],
                "mode": data.get("mode", "update"),
                "submitter": data.get("submitter", ""),
                "status": status,
            }
        )
    return {"knowledge_path": company, "entries": entries, "truncated": truncated}


def detail(tenants, owner, company, ident):
    company, _, kb = company_library(tenants, owner, company)
    identifier(ident)
    record = history(kb, ident)
    raw = optional(kb, PENDING + ident + ".md")
    if raw is None:
        if not record:
            raise FileNotFoundError("Review draft unavailable")
        return {
            "id": ident,
            "knowledge_path": company,
            "original_path": record.get("requested_path", "原建议已移除"),
            "review": record,
            "decision": decision_state(tenants, company, ident),
            "content": "（待审稿文件已移除；审核状态保留。）",
            "diff": "",
            "stale": True,
        }
    data = parse_draft(raw)
    original = optional(kb, data["original_path"])
    current = hashlib.sha256(original).hexdigest() if original is not None else ""
    data.update(
        id=ident,
        knowledge_path=company,
        current_sha256=current,
        stale=current != data["original_sha256"],
        review=record,
        decision=decision_state(tenants, company, ident),
        diff="".join(
            difflib.unified_diff(
                (original or b"").decode("utf-8-sig").splitlines(True),
                data["content"].splitlines(True),
                fromfile=data["original_path"],
                tofile=data["original_path"],
            )
        )[:60000],
    )
    # Suggestions are evidence for the human reviewer, never automatic edits or decisions.
    path = parts(data["original_path"])
    project = path[1] if len(path) > 1 and path[0] == "项目" else ""
    scoped = tenants.scope(owner, company)[2]
    query = path[-1].removesuffix(".md")[:200]
    try:
        from devpilot.knowledge.retrieval import company_config

        related = (
            scoped.search(
                query,
                limit=5,
                project=project,
                # 审核对比正是需要看到废止文档的场景：不启用 include_deprecated
                # 会让审核人永远不知道库里有一篇已废止的相似经验。
                config={**company_config(company), "include_deprecated": True},
            )
            if query
            else {"matches": [], "incomplete": False}
        )
    except (OSError, ValueError, sqlite3.Error):
        related = {"matches": [], "incomplete": True}
    data["assessment"] = {
        "related_notes": [
            {
                "path": x["path"],
                "line": x["line"],
                "excerpt": x["excerpt"],
                "published_at": x.get("published_at"),
                "deprecated": x.get("deprecated", False),
                "superseded_by": x.get("superseded_by", ""),
                "applies_to": x.get("applies_to", ""),
                "valid_until": x.get("valid_until", ""),
            }
            # 生效中的文档优先占用对比位：废止文档是上下文，活跃文档才是冲突裁决对象，
            # 否则高分的废止文档会挤占全部五个对比位。
            for x in sorted(
                (x for x in related["matches"] if x["path"] != data["original_path"]),
                key=lambda x: bool(x.get("deprecated")),
            )
        ],
        "search_incomplete": related.get("incomplete", False),
        "notice": "相似结果仅供审核参考，不代表重复、根因一致或已验证；原始提交未被修改。",
    }
    return data


def decide(tenants, owner, company, ident, decision, proposal_sha256, original_sha256):
    identifier(ident)
    digest(proposal_sha256)
    original_digest(original_sha256)
    if decision not in {"approve", "reject"}:
        raise ValueError("请选择通过发布或退回建议")
    company, info, kb = company_library(tenants, owner, company)
    data = parse_draft(kb.raw(PENDING + ident + ".md"))
    if data["proposal_sha256"] != proposal_sha256 or data["original_sha256"] != original_sha256:
        raise ValueError("建议已变化，请重新打开差异后审核")
    from devpilot.knowledge.tenants import Tenants

    Tenants.validate(info, data["original_path"], data["content"])
    with tenants.db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS review_decisions(company TEXT,proposal TEXT,decision TEXT,result TEXT,packet TEXT,PRIMARY KEY(company,proposal))"
        )
        if "packet" not in {r[1] for r in db.execute("PRAGMA table_info(review_decisions)")}:
            db.execute("ALTER TABLE review_decisions ADD COLUMN packet TEXT")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT decision,result,packet FROM review_decisions WHERE company=? AND proposal=?",
            (company, ident),
        ).fetchone()
        if row:
            if row[0] != decision:
                raise ValueError("这份建议已有审核决定，不能重复改变决定")
            result, packet = json.loads(row[1]), row[2]
        else:
            if history(kb, ident):
                raise ValueError("这份修改建议已审核，请刷新列表")
            current = optional(kb, data["original_path"])
            current_sha = hashlib.sha256(current).hexdigest() if current is not None else ""
            if decision == "approve" and current_sha != original_sha256:
                raise ValueError("目标文档已变化，请重新读取原文并提交新建议；本次未覆盖")
            receipt = hashlib.sha256(
                json.dumps([company, ident], ensure_ascii=False).encode()
            ).hexdigest()[:48]
            meta = {
                "operation": "review",
                "preview_id": receipt,
                "requested_path": data["original_path"],
                "content_sha256": hashlib.sha256(data["content"].encode()).hexdigest(),
                "original_sha256": original_sha256,
                "proposal_id": ident,
                "proposal_sha256": proposal_sha256,
                "decision": decision,
                "reviewer": owner,
                "reviewed_at": time.time(),
            }
            packet = (
                "<!-- WEN_KB_SUBMISSION "
                + json.dumps(meta, ensure_ascii=False)
                + " -->\n"
                + data["content"]
            )
            result = {
                "status": "pending_publication",
                "decision": decision,
                "id": ident,
                "decision_id": receipt,
                "knowledge_path": company,
                "notice": "审核决定已持久化，等待发布到收件箱。",
            }
            db.execute(
                "INSERT INTO review_decisions(company,proposal,decision,result,packet) VALUES(?,?,?,?,?)",
                (company, ident, decision, json.dumps(result, ensure_ascii=False), packet),
            )
    # Commit the immutable outbox intent BEFORE publishing. A crash can only replay
    # this same decision and receipt, never create an opposite or second decision.
    record = history(kb, ident)
    if record:
        result.update(status=record["status"], notice="审核已有终态，请刷新列表查看。")
    elif packet:
        return publish_outbox(tenants, company, ident, result, packet)
    with tenants.db() as db:
        db.execute(
            "UPDATE review_decisions SET result=? WHERE company=? AND proposal=?",
            (json.dumps(result, ensure_ascii=False), company, ident),
        )
    return result


def apply_decision(source, info, meta, content):
    """All managed source writers hold the repository lock. Manual writers must too."""
    ident = identifier(meta["proposal_id"])
    receipt = identifier(meta["preview_id"])
    try:
        _apply_decision(source, info, meta, content)
    except (ValueError, FileNotFoundError, KeyError, UnicodeError):
        status = "review_failed"
        # If only history publication failed after replacing the body, report the
        # already-applied body truthfully, with an independent durable outcome.
        try:
            current = optional(source, meta["requested_path"])
            backup = optional(source, "MCP收件箱/原文备份/" + receipt + ".md")
            intent = optional(source, CREATE_INTENTS + receipt + ".md")
            if current == content.encode() and (
                (
                    backup is not None
                    and hashlib.sha256(backup).hexdigest() == meta["original_sha256"]
                )
                or (not meta["original_sha256"] and intent is not None)
            ):
                status = "applied"
        except (ValueError, KeyError):
            pass
        record = {
            "proposal_id": ident,
            "decision_id": receipt,
            "status": status,
            "notice": "正文已发布，审核记录保存在异常记录中。"
            if status == "applied"
            else "建议、原文备份或文档校验已变化，未发布；请重新预览提交。",
        }
        # No unvalidated document body or exception text is persisted here.
        path = FAILURES + ident + ".md"
        if optional(source, path) is None:
            source.save(path, MARKER + json.dumps(record, ensure_ascii=False) + " -->\n")


def _apply_approved(source, draft, content, receipt, ident):
    current = optional(source, draft["original_path"])
    sha = hashlib.sha256(current).hexdigest() if current is not None else ""
    backup = "MCP收件箱/原文备份/" + receipt + ".md"
    previous = optional(source, backup)
    new = content.encode()
    if not draft["original_sha256"]:
        intent_path = CREATE_INTENTS + receipt + ".md"
        intent = (
            "<!-- WEN_KB_CREATE "
            + json.dumps(
                {
                    "proposal_id": ident,
                    "requested_path": draft["original_path"],
                    "content_sha256": hashlib.sha256(new).hexdigest(),
                },
                ensure_ascii=False,
            )
            + " -->\n"
        )
        previous_intent = optional(source, intent_path)
        if previous_intent is not None and previous_intent != intent.encode():
            raise ValueError("新文档发布记录不一致")
        if current is None:
            if previous_intent is None:
                source.save(intent_path, intent)
            try:
                source.save(draft["original_path"], content)
                status = "applied"
            except (FileExistsError, ValueError):
                status = "version_conflict"
        elif previous_intent is not None and current == new:
            status = "applied"
        else:
            status = "version_conflict"
    elif sha == draft["original_sha256"]:
        if previous is None:
            source.save(backup, current.decode("utf-8"))
        elif hashlib.sha256(previous).hexdigest() != draft["original_sha256"]:
            raise ValueError("原文备份不一致")
        p = parts(draft["original_path"])
        with source.directory(p[:-1]) as fd:
            temp = ".review-" + secrets.token_hex(12)
            try:
                f = os.open(
                    temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=fd
                )
                with os.fdopen(f, "wb") as stream:
                    stream.write(new)
                    stream.flush()
                    os.fsync(stream.fileno())
                if source.raw(draft["original_path"]) == current:
                    os.replace(temp, p[-1], src_dir_fd=fd, dst_dir_fd=fd)
                    os.fsync(fd)
                    status = "applied"
                else:
                    status = "version_conflict"
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp, dir_fd=fd)
    elif (
        current == new
        and previous is not None
        and hashlib.sha256(previous).hexdigest() == draft["original_sha256"]
    ):
        status = "applied"  # Retry after source replacement but before recording its result.
    else:
        status = "version_conflict"
    return status


def _apply_decision(source, info, meta, content):
    ident = identifier(meta["proposal_id"])
    receipt = identifier(meta["preview_id"])
    if history(source, ident):
        return
    draft = parse_draft(source.raw(PENDING + ident + ".md"))
    if (
        draft["proposal_sha256"] != digest(meta["proposal_sha256"])
        or draft["original_sha256"] != original_digest(meta["original_sha256"])
        or draft["original_path"] != meta["requested_path"]
        or draft["content"] != content
    ):
        raise ValueError("审核决定与原建议不一致")
    if meta["decision"] not in {"approve", "reject"}:
        raise ValueError("无效审核决定")
    if not isinstance(meta.get("reviewer"), str) or not meta["reviewer"].strip():
        raise ValueError("缺少审核人")
    from devpilot.knowledge.tenants import Tenants

    Tenants.validate(info, draft["original_path"], content)
    status = "rejected"
    if meta["decision"] == "approve":
        status = _apply_approved(source, draft, content, receipt, ident)
    record = {
        key: meta[key]
        for key in (
            "proposal_id",
            "decision",
            "reviewer",
            "reviewed_at",
            "requested_path",
            "original_sha256",
        )
    }
    record.update(status=status, decision_id=receipt)
    source.save(
        HISTORY + ident + ".md",
        MARKER + json.dumps(record, ensure_ascii=False) + " -->\n" + content,
    )
