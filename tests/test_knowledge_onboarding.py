"""Plain Markdown, actionable MCP errors, and company-scoped review publication."""

import datetime as dt
import hashlib
import json
import os

import httpx
import pytest

from devpilot.knowledge import reviews
from devpilot.knowledge.export import run
from test_admin import ORIGIN, login
from test_http import call

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX knowledge runtime")
COMPANY = "acme-travel"


def decode(response):
    result = response["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


@pytest.mark.asyncio
async def test_plain_nested_markdown_pipeline_and_actionable_errors(accounts, tmp_path):
    s, ident, _ = accounts
    key = s.store.create_key(
        {"id": ident, "username": "qa_admin", "role": "admin"}, "onboarding", COMPANY
    )["token"]
    path = "项目/finance/需求规格/二期/接口/需求.md"
    raw = "# 汇率需求\r\n\r\n保留原始需求正文。\r\n"
    source = tmp_path / "source"
    source.mkdir()
    info = s.store.company("qa_admin", COMPANY)
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as c:
            p = decode(await call(c, "kb_preview_save", {"path": path, "content": raw}, key))
            assert (
                p["normalized"]
                and "type: requirement" in p["content"]
                and "保留原始需求正文。" in p["content"]
            )
            assert "\r" not in p["content"] and p["knowledge_path"] == COMPANY
            args = {"path": path, "content": p["content"], "preview_id": p["preview_id"]}
            queued = decode(await call(c, "kb_save", args, key))
            assert decode(await call(c, "kb_save", dict(args, content=raw), key)) == queued
            changed = await call(c, "kb_save", dict(args, content=p["content"] + "tampered"), key)
            assert (
                changed["result"]["isError"]
                and "预览不一致" in changed["result"]["content"][0]["text"]
            )
            for bad_path, bad_body, message in [
                ("项目/finance/任意目录/x.md", "# test", "目标目录不支持"),
                ("项目/missing/需求规格/x.md", "# test", "未登记"),
                ("项目/finance/需求规格/" + "a" * 100 + "/" + ("b" * 100) + ".md", "# test", "200"),
                ("项目/finance/需求规格/x.md", "---\ntype: bug\n---\n# test", "不一致"),
                ("项目/finance/需求规格/x.md", "# test\npassword=ActualSecretValue12345", "凭据"),
                ("项目/finance/需求规格/x.md", "# test\n" + "kbm_" + "Z" * 43, "凭据"),
                ("共享知识/" + "kbm_" + "Z" * 43 + ".md", "# test", "凭据"),
                (
                    "项目/finance/故障案例/x.md",
                    "---\ntype: bug\nstatus: investigating\n---\n# unfinished",
                    "案例标题",
                ),
            ]:
                failed = await call(
                    c,
                    "kb_preview_save",
                    {"knowledge_path": COMPANY, "path": bad_path, "content": bad_body},
                    key,
                )
                assert failed["result"]["isError"]
                text = failed["result"]["content"][0]["text"]
                assert (
                    text != "Error executing tool kb_preview_save"
                    and message in text
                    and "ActualSecretValue12345" not in text
                )
            override = await call(
                c,
                "kb_preview_save",
                {"knowledge_path": "personal", "path": path, "content": raw},
                key,
            )
            assert (
                override["result"]["isError"]
                and "Key 不属于此公司" in override["result"]["content"][0]["text"]
            )
            shared = decode(
                await call(
                    c,
                    "kb_preview_save",
                    {
                        "path": "共享知识/接口/团队规范.md",
                        "content": "# 团队规范\n记录公共接口约定。",
                    },
                    key,
                )
            )
            decode(
                await call(
                    c,
                    "kb_save",
                    {
                        "path": shared["path"],
                        "content": shared["content"],
                        "preview_id": shared["preview_id"],
                    },
                    key,
                )
            )
            status = run(
                source,
                s.kb.root,
                s.inbox.root / COMPANY,
                tmp_path / "bridge",
                tmp_path / "status.json",
                info,
            )
            assert status["imported_notes"] == 2 and status["rejected_queue_entries"] == 0
            assert (await call(c, "kb_read", {"path": path}, key))["result"]["isError"]
            for candidate in (p, shared):
                detail = reviews.detail(s.tenants, "qa_admin", COMPANY, candidate["preview_id"])
                assert detail["mode"] == "create" and not detail["stale"]
                reviews.decide(
                    s.tenants,
                    "qa_admin",
                    COMPANY,
                    candidate["preview_id"],
                    "approve",
                    detail["proposal_sha256"],
                    "",
                )
            run(
                source,
                s.kb.root,
                s.inbox.root / COMPANY,
                tmp_path / "bridge",
                tmp_path / "status.json",
                info,
            )
            read = decode(await call(c, "kb_read", {"path": path}, key))
            assert read["sha256"] == hashlib.sha256(p["content"].encode()).hexdigest()
            assert decode(
                await call(c, "kb_search", {"project": "finance", "query": "保留原始需求正文"}, key)
            )["matches"]


def test_investigation_and_midnight_receipt_are_truthful(accounts, monkeypatch):
    s, _, _ = accounts
    before = dt.datetime(2026, 10, 26, 15, 59, 50, tzinfo=dt.UTC).timestamp()
    monkeypatch.setattr("devpilot.knowledge.tenants.time.time", lambda: before)
    path = "项目/finance/故障案例/排查进行中.md"
    body = "# 排查步骤\n已读日志，连接问题仍待复现。\n"
    p = s.tenants.preview("qa_admin", COMPANY, path, body)
    assert (
        "type: investigation" in p["content"]
        and "status: investigating" in p["content"]
        and "updated: 2026-10-26" in p["content"]
    )
    monkeypatch.setattr("devpilot.knowledge.tenants.time.time", lambda: before + 30)
    saved = s.tenants.save("qa_admin", COMPANY, path, body, p["preview_id"])
    assert saved["status"] == "queued"
    packet = s.tenants.incoming(COMPANY).raw(saved["path"]).decode()
    assert packet.endswith(p["content"]) and "2026-10-27" not in packet


def test_install_resolves_company_from_key_without_company_argument(monkeypatch):
    import sys

    from devpilot.clients import install
    from devpilot.clients.catalog import catalog

    data = catalog(ORIGIN, "personal", {"DevPilot": "DevPilot"})
    calls = []
    monkeypatch.setattr(sys, "argv", ["devpilot-client.py", "install"])
    monkeypatch.setattr(install, "user_env", lambda name: "")
    monkeypatch.setattr(install, "input_key", lambda: "Bearer kbm_" + "a" * 43)

    def fetch(company, authorization):
        assert company == "" and authorization == "Bearer kbm_" + "a" * 43
        return data

    monkeypatch.setattr(install, "fetch_catalog", fetch)
    monkeypatch.setattr(
        install, "configure", lambda args, result: calls.append((args.company, result))
    )
    install.main()
    assert calls == [("personal", data)]


def test_cursor_upgrade_retains_frontmatter_and_personal_rules():
    from devpilot.clients.install import BEGIN, END, cursor_rules

    before = '---\ndescription: Personal configuration\nglobs: "*.py"\nalwaysApply: false\n---\nBefore personal text\n'
    after = "\nAfter personal text\n"
    previous = before + BEGIN + "\nOld workflow\n" + END + after
    updated = cursor_rules(previous, "New workflow")
    assert updated == before + BEGIN + "\nNew workflow\n" + END + after


def test_preview_preserves_nested_custom_frontmatter(accounts):
    s, _, _ = accounts
    raw = "---\ndetails:\n  first:\n    name: one\n  second:\n    name: two\n---\n# 自定义需求\n需求正文。\n"
    p = s.tenants.preview("qa_admin", COMPANY, "项目/finance/需求规格/custom.md", raw)
    assert "    name: one\n" in p["content"] and "    name: two\n" in p["content"]
    assert "type: requirement" in p["content"]


def prepare_proposal(s, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    path = "00-知识库首页.md"
    old = "# 首页\n原始内容。\n"
    new = "# 首页\n已登记 finance。\n"
    (source / path).write_text(old)
    (s.kb.root / path).write_text(old)
    info = s.store.company("qa_admin", COMPANY)
    sha = hashlib.sha256(old.encode()).hexdigest()
    p = s.tenants.preview("qa_admin", COMPANY, path, new, sha)
    s.tenants.save("qa_admin", COMPANY, path, new, p["preview_id"], sha)
    bridge = tmp_path / "bridge"
    status = tmp_path / "status.json"
    run(source, s.kb.root, s.inbox.root / COMPANY, bridge, status, info)
    return source, path, old, new, p, info, bridge, status


@pytest.mark.asyncio
async def test_session_only_admin_reviews_publish_backup_and_retry(accounts, tmp_path):
    s, _, _ = accounts
    source, path, old, new, p, info, bridge, status = prepare_proposal(s, tmp_path)
    ident = p["preview_id"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        assert (await c.get("/api/admin/knowledge-reviews")).status_code == 401
        await login(c, username="qa_viewer")
        assert (await c.get("/api/admin/knowledge-reviews")).status_code == 403
        r = await login(c)
        h = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        assert (await c.get("/admin/reviews")).status_code == 200
        listed = (
            await c.get("/api/admin/knowledge-reviews", params={"knowledge_path": COMPANY})
        ).json()
        assert listed["entries"][0]["status"] == "pending_review"
        d = (
            await c.get(
                "/api/admin/knowledge-reviews/detail",
                params={"knowledge_path": COMPANY, "id": ident},
            )
        ).json()
        assert d["content"] == new and not d["stale"] and "-原始内容。" in d["diff"]
        args = {
            "knowledge_path": COMPANY,
            "id": ident,
            "decision": "approve",
            "original_sha256": d["original_sha256"],
            "proposal_sha256": d["proposal_sha256"],
        }
        assert (await c.post("/api/admin/knowledge-reviews/decision", json=args)).status_code == 403
        response = await c.post("/api/admin/knowledge-reviews/decision", headers=h, json=args)
        assert response.status_code == 200, response.text
        queued = response.json()
        assert (
            await c.post("/api/admin/knowledge-reviews/decision", headers=h, json=args)
        ).json() == queued
        denied = await c.post(
            "/api/admin/knowledge-reviews/decision", headers=h, json=dict(args, decision="reject")
        )
        assert denied.status_code == 400
        incoming = s.tenants.incoming(COMPANY)
        queued_path = "MCP收件箱/提交/" + queued["decision_id"] + ".md"
        packet = incoming.raw(queued_path).decode()
        result = run(source, s.kb.root, s.inbox.root / COMPANY, bridge, status, info)
        assert result["rejected_queue_entries"] == 0
        assert (source / path).read_text() == new and (s.kb.root / path).read_text() == new
        assert (source / ("MCP收件箱/原文备份/" + queued["decision_id"] + ".md")).read_text() == old
        d = reviews.detail(s.tenants, "qa_admin", COMPANY, ident)
        assert d["review"]["status"] == "applied"
        # Replaying the exact decision after a crash cannot replace a newer source.
        (source / path).write_text("Later administrator revision")
        incoming.save(queued_path, packet)
        run(source, s.kb.root, s.inbox.root / COMPANY, bridge, status, info)
        assert (source / path).read_text() == "Later administrator revision"
        s.store.configure_company("qa_platform", "personal", {"demo": "demo"})
        (s.kb.root.parent / "personal").mkdir()
        assert (
            await c.get(
                "/api/admin/knowledge-reviews/detail",
                params={"knowledge_path": "personal", "id": ident},
            )
        ).status_code == 400
        s.store.create_user(
            "replacement_owner", "Synthetic-QA-password-2026", "owner", COMPANY, s.store.identity(1)
        )
        s.store.set_user_enabled(
            s.store.identity(1),
            next(u["id"] for u in s.store.users() if u["username"] == "qa_admin"),
            False,
        )
        assert (
            await c.get("/api/admin/knowledge-reviews", params={"knowledge_path": COMPANY})
        ).status_code == 401


@pytest.mark.parametrize(
    "decision,conflict,status",
    [("approve", True, "version_conflict"), ("reject", False, "rejected")],
)
def test_review_conflicts_and_rejection_preserve_source(
    accounts, tmp_path, decision, conflict, status
):
    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    reviews.decide(
        s.tenants,
        "qa_admin",
        COMPANY,
        p["preview_id"],
        decision,
        data["proposal_sha256"],
        data["original_sha256"],
    )
    if conflict:
        (source / path).write_text("Changed while decision was queued")
    expected = (source / path).read_text()
    run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert (source / path).read_text() == expected
    assert (
        reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])["review"]["status"]
        == status
    )


@pytest.mark.parametrize("after_publication", [False, True])
def test_review_durable_outbox_recovers_same_decision(
    accounts, tmp_path, monkeypatch, after_publication
):
    from devpilot.knowledge.core import Knowledge

    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    original = Knowledge.save

    def crash(store, path, content, *args, **kwargs):
        if path.startswith("MCP收件箱/提交/") and '"operation": "review"' in content:
            with s.tenants.db() as db:
                row = db.execute("SELECT decision,result,packet FROM review_decisions").fetchone()
            assert (
                row[0] == "approve"
                and json.loads(row[1])["status"] == "pending_publication"
                and row[2] == content
            )
            if after_publication:
                original(store, path, content, *args, **kwargs)
            raise OSError("Synthetic crash between outbox intent and publication acknowledgement")
        return original(store, path, content, *args, **kwargs)

    monkeypatch.setattr(Knowledge, "save", crash)
    args = (s.tenants, "qa_admin", COMPANY, p["preview_id"])
    with pytest.raises(OSError):
        reviews.decide(*args, "approve", data["proposal_sha256"], data["original_sha256"])
    with pytest.raises(ValueError, match="已有审核决定"):
        reviews.decide(*args, "reject", data["proposal_sha256"], data["original_sha256"])
    pending = reviews.decision_state(s.tenants, COMPANY, p["preview_id"])
    assert pending["status"] == "pending_publication" and (source / path).read_text() == old
    monkeypatch.setattr(Knowledge, "save", original)
    reviews.recover_outbox(s.tenants)
    recovered = reviews.decide(*args, "approve", data["proposal_sha256"], data["original_sha256"])
    assert recovered["decision_id"] == pending["decision_id"] and recovered["status"] == "queued"
    assert len(list((s.inbox.root / COMPANY / "MCP收件箱/提交").glob("*.md"))) == 1
    run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert (source / path).read_text() == new
    assert (
        reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])["review"]["status"]
        == "applied"
    )


def test_review_source_replaced_before_history_crash_recovers(accounts, tmp_path, monkeypatch):
    from devpilot.knowledge.core import Knowledge

    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    decision = reviews.decide(
        s.tenants,
        "qa_admin",
        COMPANY,
        p["preview_id"],
        "approve",
        data["proposal_sha256"],
        data["original_sha256"],
    )
    original = Knowledge.save

    def crash(store, path, content, *args, **kwargs):
        if path.startswith(reviews.HISTORY):
            raise OSError("Synthetic crash before durable history")
        return original(store, path, content, *args, **kwargs)

    monkeypatch.setattr(Knowledge, "save", crash)
    with pytest.raises(OSError):
        run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert (source / path).read_text() == new
    assert (source / ("MCP收件箱/原文备份/" + decision["decision_id"] + ".md")).read_text() == old
    monkeypatch.setattr(Knowledge, "save", original)
    run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert (
        reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])["review"]["status"]
        == "applied"
    )


def test_review_validation_failure_has_terminal_status(accounts, tmp_path):
    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    reviews.decide(
        s.tenants,
        "qa_admin",
        COMPANY,
        p["preview_id"],
        "approve",
        data["proposal_sha256"],
        data["original_sha256"],
    )
    draft = source / (reviews.PENDING + p["preview_id"] + ".md")
    draft.write_text(draft.read_text() + "\nChanged after approval")
    result = run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert result["quarantined_queue_entries"] == 0 and (source / path).read_text() == old
    assert (
        reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])["review"]["status"]
        == "review_failed"
    )
    assert reviews.decision_state(s.tenants, COMPANY, p["preview_id"])["status"] == "review_failed"


def test_bad_backup_is_terminal_and_never_overwrites(accounts, tmp_path):
    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    d = reviews.decide(
        s.tenants,
        "qa_admin",
        COMPANY,
        p["preview_id"],
        "approve",
        data["proposal_sha256"],
        data["original_sha256"],
    )
    backup = source / ("MCP收件箱/原文备份/" + d["decision_id"] + ".md")
    backup.parent.mkdir(parents=True)
    backup.write_text("Wrong prior backup")
    result = run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert result["quarantined_queue_entries"] == 0 and (source / path).read_text() == old
    assert reviews.decision_state(s.tenants, COMPANY, p["preview_id"])["status"] == "review_failed"


def test_history_integrity_failure_retains_applied_status_and_deleted_draft(
    accounts, tmp_path, monkeypatch
):
    from devpilot.knowledge.core import Knowledge

    s, _, _ = accounts
    source, path, old, new, p, info, bridge, statusfile = prepare_proposal(s, tmp_path)
    data = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    reviews.decide(
        s.tenants,
        "qa_admin",
        COMPANY,
        p["preview_id"],
        "approve",
        data["proposal_sha256"],
        data["original_sha256"],
    )
    original = Knowledge.save

    def fail(store, path, content, *args, **kwargs):
        if path.startswith(reviews.HISTORY):
            raise ValueError("Synthetic deterministic history failure")
        return original(store, path, content, *args, **kwargs)

    monkeypatch.setattr(Knowledge, "save", fail)
    result = run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    assert result["quarantined_queue_entries"] == 0 and (source / path).read_text() == new
    assert reviews.decision_state(s.tenants, COMPANY, p["preview_id"])["status"] == "applied"
    (source / (reviews.PENDING + p["preview_id"] + ".md")).unlink()
    run(source, s.kb.root, s.inbox.root / COMPANY, bridge, statusfile, info)
    final = reviews.detail(s.tenants, "qa_admin", COMPANY, p["preview_id"])
    assert final["review"]["status"] == "applied" and "已移除" in final["content"]
    assert reviews.listing(s.tenants, "qa_admin", COMPANY)["entries"] == []


def test_new_candidate_reject_and_conflict_never_publish(accounts, tmp_path):
    s, _, _ = accounts
    company = COMPANY
    source = tmp_path / "source"
    source.mkdir()
    info = s.store.company("qa_admin", company)
    incoming = s.inbox.root / company
    bridge = tmp_path / "bridge"
    status = tmp_path / "status.json"
    for decision in ("reject", "conflict"):
        path = "项目/finance/故障案例/" + decision + ".md"
        p = s.tenants.preview("qa_admin", company, path, "# 排查\n问题原因尚未确认。\n")
        s.tenants.save("qa_admin", company, path, p["content"], p["preview_id"])
        run(source, s.kb.root, incoming, bridge, status, info)
        d = reviews.detail(s.tenants, "qa_admin", company, p["preview_id"])
        assert d["mode"] == "create" and d["original_sha256"] == "" and not d["stale"]
        reviews.decide(
            s.tenants,
            "qa_admin",
            company,
            p["preview_id"],
            "reject" if decision == "reject" else "approve",
            d["proposal_sha256"],
            "",
        )
        if decision == "conflict":
            dest = source / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("别人的新文档", encoding="utf-8")
        run(source, s.kb.root, incoming, bridge, status, info)
        result = reviews.detail(s.tenants, "qa_admin", company, p["preview_id"])
        assert result["review"]["status"] == (
            "rejected" if decision == "reject" else "version_conflict"
        )
        if decision == "reject":
            assert not (source / path).exists()
        else:
            assert (source / path).read_text(encoding="utf-8") == "别人的新文档"


def test_create_review_recovers_after_publish_before_history(accounts, tmp_path, monkeypatch):
    s, _, _ = accounts
    company = COMPANY
    source = tmp_path / "source"
    source.mkdir()
    incoming = s.inbox.root / company
    info = s.store.company("qa_admin", company)
    bridge = tmp_path / "bridge"
    status = tmp_path / "status.json"
    path = "项目/finance/故障案例/阶段记录.md"
    p = s.tenants.preview("qa_admin", company, path, "# 阶段记录\n已核对测试环境。\n")
    s.tenants.save("qa_admin", company, path, p["content"], p["preview_id"])
    run(source, s.kb.root, incoming, bridge, status, info)
    d = reviews.detail(s.tenants, "qa_admin", company, p["preview_id"])
    reviews.decide(
        s.tenants, "qa_admin", company, p["preview_id"], "approve", d["proposal_sha256"], ""
    )
    original = reviews.Knowledge.save
    fired = [False]

    def fail_once(self, name, content, *args, **kwargs):
        if name.startswith(reviews.HISTORY) and not fired[0]:
            fired[0] = True
            raise OSError("synthetic interruption")
        return original(self, name, content, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(reviews.Knowledge, "save", fail_once)
        with pytest.raises(OSError):
            run(source, s.kb.root, incoming, bridge, status, info)
    assert (source / path).read_text(encoding="utf-8") == p["content"]
    run(source, s.kb.root, incoming, bridge, status, info)
    assert (
        reviews.detail(s.tenants, "qa_admin", company, p["preview_id"])["review"]["status"]
        == "applied"
    )


@pytest.mark.asyncio
async def test_new_candidate_requires_owner_approval(accounts, tmp_path):
    s, _, _ = accounts
    company = COMPANY
    source = tmp_path / "source"
    source.mkdir()
    incoming = s.inbox.root / company
    info = s.store.company("qa_admin", company)
    bridge = tmp_path / "bridge"
    status = tmp_path / "status.json"
    path = "项目/finance/故障案例/现场线索.md"
    p = s.tenants.preview("qa_admin", company, path, "# 现场线索\n原因尚未验证。\n")
    s.tenants.save("qa_admin", company, path, p["content"], p["preview_id"])
    run(source, s.kb.root, incoming, bridge, status, info)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        h = await login(c, "qa_viewer")
        assert (
            await c.get("/api/admin/knowledge-reviews", params={"knowledge_path": company})
        ).status_code == 403
        signed = await login(c, "qa_admin")
        h = {"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]}
        response = await c.get(
            "/api/admin/knowledge-reviews/detail",
            params={"knowledge_path": company, "id": p["preview_id"]},
        )
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["mode"] == "create" and detail["submitter"] == "qa_admin"
        args = {
            "knowledge_path": company,
            "id": p["preview_id"],
            "decision": "approve",
            "proposal_sha256": detail["proposal_sha256"],
            "original_sha256": "",
        }
        assert (await c.post("/api/admin/knowledge-reviews/decision", json=args)).status_code == 403
        assert (
            await c.post("/api/admin/knowledge-reviews/decision", headers=h, json=args)
        ).status_code == 200
    run(source, s.kb.root, incoming, bridge, status, info)
    assert (s.kb.root / path).read_text(encoding="utf-8") == p["content"]


def test_legacy_queued_new_note_still_requires_review(accounts, tmp_path):
    s, _, _ = accounts
    company = COMPANY
    source = tmp_path / "source"
    source.mkdir()
    incoming = s.inbox.root / company
    info = s.store.company("qa_admin", company)
    bridge = tmp_path / "bridge"
    status = tmp_path / "status.json"
    path = "项目/finance/故障案例/旧客户端.md"
    p = s.tenants.preview("qa_admin", company, path, "# 旧客户端\n现象已观察，原因待确认。\n")
    saved = s.tenants.save("qa_admin", company, path, p["content"], p["preview_id"])
    queued = incoming / saved["path"]
    packet = queued.read_text(encoding="utf-8")
    head, body = packet.split(" -->\n", 1)
    meta = json.loads(head.removeprefix("<!-- WEN_KB_SUBMISSION "))
    meta.pop("submitter")
    queued.write_text(
        "<!-- WEN_KB_SUBMISSION " + json.dumps(meta, ensure_ascii=False) + " -->\n" + body,
        encoding="utf-8",
    )
    run(source, s.kb.root, incoming, bridge, status, info)
    assert not (source / path).exists()
    assert reviews.detail(s.tenants, "qa_admin", company, p["preview_id"])["mode"] == "create"
