import json

import httpx
import pytest

from devpilot.ai.jobs import Jobs
from devpilot.auth.store import AuthStore
from devpilot.clients.catalog import VERSION, catalog
from test_admin import ORIGIN, basic, login
from test_http import call, headers
from test_workflow import case


def notes(s):
    for path, body in [
        ("项目/finance/故障案例/a.md", case()),
        ("项目/channel-integration/故障案例/b.md", "private docking needle"),
        ("共享知识/common.md", "shared needle"),
        ("项目/unregistered/故障案例/hidden.md", "unregistered secret needle"),
    ]:
        p = s.kb.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")


def test_company_member_sees_all_projects_and_shared(accounts):
    s, a, b = accounts
    notes(s)
    company, info, kb = s.tenants.scope("qa_viewer", "acme-travel")
    assert {"finance", "channel-integration"} <= set(info["projects"].values())
    assert {"项目/finance", "项目/channel-integration"} <= set(
        r["path"] for r in kb.listing("项目")["entries"]
    )
    assert "项目/unregistered" not in {r["path"] for r in kb.listing("项目")["entries"]}
    with pytest.raises(ValueError):
        kb.raw("项目/unregistered/故障案例/hidden.md")
    assert not kb.search("unregistered secret")["matches"]
    assert kb.search("needle")["matches"]
    assert kb.raw("项目/channel-integration/故障案例/b.md") and kb.raw("共享知识/common.md")
    assert any("/finance/" in path for path in kb._notes())
    restarted = AuthStore(s.store.path.parent, s.store.legacy_file)
    assert restarted.company("qa_viewer", company)["projects"] == info["projects"]


@pytest.mark.asyncio
async def test_mcp_key_company_write_and_revocation(accounts):
    s, a, b = accounts
    notes(s)
    account = {"id": b, "username": "qa_viewer", "role": "viewer"}
    key = s.store.create_key(account, "local")
    with s.store.db() as db:
        db.execute("UPDATE api_keys SET role='read' WHERE id=?", (key["id"],))
    assert s.store.bearer(key["token"])["role"] == "write"
    assert key["token"].encode() not in s.store.path.read_bytes()
    path = "项目/finance/故障案例/new.md"
    body = case().replace("Fixture case", "Unique key permission case")
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as c:
            assert (
                await c.post("/mcp", headers=dict(headers(), Authorization=basic()), json={})
            ).status_code == 401
            result = await call(
                c,
                "kb_preview_save",
                {"path": path, "content": body, "knowledge_path": "acme-travel"},
                key["token"],
            )
            receipt = json.loads(result["result"]["content"][0]["text"])["preview_id"]
            args = {
                "path": path,
                "content": body,
                "preview_id": receipt,
                "knowledge_path": "acme-travel",
            }
            assert not (await call(c, "kb_save", args, key["token"]))["result"].get("isError")
            s.store.revoke_key(account, key["id"])
            assert (
                await c.get(
                    "/client/connection?knowledge_path=acme-travel", headers=headers(key["token"])
                )
            ).status_code == 401


@pytest.mark.asyncio
async def test_account_api_permissions_keys_and_filtered_catalog(accounts):
    s, a, b = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        r = await login(c)
        h = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        assert (
            await c.post(
                "/api/admin/users/projects",
                headers=h,
                json={
                    "username": "qa_viewer",
                    "company": "acme-travel",
                    "projects": {"finance": "write"},
                },
            )
        ).status_code == 404
        assert (
            await c.post("/api/admin/keys", headers=h, json={"user_id": b, "name": "client"})
        ).status_code == 400
        r = await login(c, "qa_viewer")
        h["X-CSRF-Token"] = r.json()["csrf"]
        r = await c.post("/api/admin/keys", headers=h, json={"name": "client"})
        assert r.status_code == 200
        key = r.json()
        listing = (await c.get("/api/admin/keys?user_id=" + str(b))).json()
        assert (
            key["token"] not in json.dumps(listing)
            and listing["keys"][0]["username"] == "qa_viewer"
            and "role" not in listing["keys"][0]
        )
        await login(c, "qa_viewer")
        r = await login(c, "qa_viewer")
        h["X-CSRF-Token"] = r.json()["csrf"]
        assert (
            await c.post("/api/admin/companies/membership", headers=h, json={})
        ).status_code == 403
        assert (await c.get("/api/admin/keys?user_id=" + str(a))).status_code == 400
        r = await c.get(
            "/client/connection?knowledge_path=acme-travel", headers=headers(key["token"])
        )
        assert r.status_code == 200 and {"finance", "channel-integration"} <= set(
            r.json()["projects"].values()
        )
        assert VERSION in r.json()["workflow"] and "一次明确确认" in r.json()["workflow"]
        assert (
            await c.get(
                "/client/eval/settings",
                headers=dict(headers(key["token"]), **{"X-Knowledge-Path": "acme-travel"}),
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_key_eval_adapter_cannot_manage_settings_or_create_sessions(accounts):
    from urllib.parse import quote

    s, a, b = accounts
    key = s.store.create_key({"id": a, "username": "qa_admin", "role": "admin"}, "eval")
    h = dict(headers(key["token"]), **{"X-Knowledge-Path": quote("acme-travel")})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        r = await c.get("/client/eval/settings", headers=h)
        assert r.status_code == 200 and not r.headers.get("set-cookie")
        config = r.json()
        assert (
            await c.post("/client/eval/settings", headers=h, json={"provider": "magpie"})
        ).status_code == 403
        r = await c.post(
            "/client/eval/jobs",
            headers=h,
            json={
                "kind": "ask",
                "question": "isolated eval",
                "expected_config_revision": config["config_revision"],
            },
        )
        assert r.status_code == 200, r.text
        assert s.ai_jobs().result("qa_admin", r.json()["job_id"])["source"] == "eval"
        task_id = r.json()["job_id"]
        assert (await c.get("/client/eval/result?id=" + task_id, headers=h)).status_code == 200
        ordinary = s.ai_jobs().submit(
            "qa_admin",
            "ask",
            "ordinary chat",
            access_scope=s.store.access_scope("qa_admin", "acme-travel"),
        )
        assert (
            await c.get("/client/eval/result?id=" + ordinary["job_id"], headers=h)
        ).status_code == 403
        assert (await c.get("/api/admin/session")).json()["user"] is None
        with s.ai_jobs().db() as db:
            db.execute(
                "UPDATE jobs SET access_scope=? WHERE id=?",
                (
                    json.dumps(
                        {"projects": ["finance"], "shared_read": False, "unrestricted": False},
                        sort_keys=True,
                        ensure_ascii=False,
                    ),
                    task_id,
                ),
            )
        assert (await c.get("/client/eval/result?id=" + task_id, headers=h)).status_code == 400
        s.ai_jobs().cancel("qa_admin", ordinary["job_id"])
        s.ai_jobs().delete_conversation("qa_admin", ordinary["conversation_id"])
        assert not s.ai_jobs().conversations("qa_admin")
        assert (await c.get("/api/admin/users", headers=h)).status_code == 401
        assert (
            await c.get(
                "/client/connection?knowledge_path=" + quote("acme-travel"),
                headers=dict(h, Host="attacker.example"),
            )
        ).status_code == 421
        assert (
            await c.get(
                "/client/connection?knowledge_path=" + quote("acme-travel"),
                headers=dict(h, Origin="https://attacker.example"),
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_disabled_user_still_manageable(accounts):
    s, a, b = accounts
    s.store.set_user_enabled({"id": a, "role": "admin", "username": "qa_admin"}, b, False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        await login(c)
        assert (await c.get("/api/admin/session")).json()["user"]["id"] == a
        r = await c.get("/api/admin/users")
        assert r.status_code == 200 and len(r.json()["users"]) == 2


def test_new_accounts_get_company_access_and_old_grants_are_ignored(accounts):
    s, a, b = accounts
    s.store.create_user(
        "new_user", "Synthetic-password-only-2026", "viewer", "acme-travel", s.store.identity(1)
    )
    assert "finance" in s.store.company("new_user", "acme-travel")["projects"].values()
    with s.store.db() as db:
        db.execute("INSERT INTO project_access VALUES('qa_viewer','acme-travel','finance','read')")
    migrated = AuthStore(s.store.path.parent, s.store.legacy_file)
    assert (
        "channel-integration" in migrated.company("qa_viewer", "acme-travel")["projects"].values()
    )


def test_shared_marker_reserved_and_mapping_edit_preserves_company_access(accounts):
    s, a, b = accounts
    for mapping in ({"alias": "@shared"}, {"@shared": "finance"}):
        with pytest.raises(ValueError, match="保留"):
            s.store.configure_company("qa_platform", "acme-travel", mapping)
    mapping = s.store.companies()[0]["projects"]
    s.store.configure_company("qa_platform", "acme-travel", mapping)
    assert s.store.company("qa_admin", "acme-travel")["projects"] == mapping


def test_ai_history_hidden_after_project_mapping_change(accounts, tmp_path):
    s, _, _ = accounts
    jobs = Jobs(tmp_path / "queue")
    old = s.store.access_scope("qa_viewer", "acme-travel")
    task = jobs.submit("qa_viewer", "ask", "test", access_scope=old)
    jobs.authorize_scope("qa_viewer", "acme-travel", old, task["job_id"])
    mapping = s.store.companies()[0]["projects"]
    mapping["new"] = "new"
    s.store.configure_company("qa_platform", "acme-travel", mapping)
    new = s.store.access_scope("qa_viewer", "acme-travel")
    with pytest.raises(ValueError):
        jobs.authorize_scope("qa_viewer", "acme-travel", new, task["job_id"])
    with pytest.raises(ValueError):
        jobs.submit(
            "qa_viewer", "ask", "next", conversation_id=task["conversation_id"], access_scope=new
        )


def test_full_permission_account_can_continue_legacy_chat(accounts, tmp_path):
    s, _, _ = accounts
    jobs = Jobs(tmp_path / "queue")
    task = jobs.submit("qa_admin", "ask", "legacy question")
    claimed = jobs.claim()
    jobs.finish(
        claimed["id"], result={"markdown": "legacy answer"}, claim_token=claimed["claim_token"]
    )
    scope = s.store.access_scope("qa_admin", "acme-travel")
    jobs.authorize_scope("qa_admin", "acme-travel", scope, task["job_id"])
    next_task = jobs.submit(
        "qa_admin", "ask", "continue", conversation_id=task["conversation_id"], access_scope=scope
    )
    row = jobs.claim()
    assert row["id"] == next_task["job_id"] and "legacy answer" in row["context"]


def test_installer_rejects_basic_and_keeps_personal_rules():
    from devpilot.clients.install import key_auth, managed

    with pytest.raises(ValueError):
        key_auth(basic())
    data = catalog(ORIGIN, "acme-travel", {"finance": "finance"})
    original = "个人偏好：回答简洁。\n"
    assert managed(original, data["workflow"]).startswith(original)
    assert "Bearer Key" in data["workflow"] and all("轻量检索" in r for r in data["rules"].values())
