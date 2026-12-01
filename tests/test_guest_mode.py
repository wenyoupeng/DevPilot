"""Guest demo mode: whitelist enforcement, tenant isolation, rate limits and normal-role regression.

These tests avoid POSIX-only knowledge filesystem operations so they run on every OS.
"""

import hashlib
import importlib
import json
import sys

import httpx
import pytest

PASS = "Synthetic-QA-password-2026"
ORIGIN = "https://demo.example.com"


@pytest.fixture
def service(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    root.mkdir()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "acme-travel").mkdir()
    (root / "00-知识库首页.md").write_text("knowledge example")
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps({"credentials": []}))
    monkeypatch.setenv("KB_ROOT", str(root))
    monkeypatch.setenv("KB_INBOX", str(inbox))
    monkeypatch.setenv("KB_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("KB_AI_QUEUE", str(tmp_path / "queue"))
    monkeypatch.setenv("KB_AUTH_FILE", str(auth))
    monkeypatch.delenv("DEMO_GUEST_MODE", raising=False)
    monkeypatch.delenv("DEMO_GUEST_DAILY_IP_LIMIT", raising=False)
    monkeypatch.delenv("DEMO_GUEST_DAILY_GLOBAL_LIMIT", raising=False)
    monkeypatch.delenv("DEMO_GUEST_DAILY_TOKEN_LIMIT", raising=False)
    monkeypatch.delenv("DEMO_GUEST_COMPANIES", raising=False)
    sys.modules.pop("devpilot.api.server", None)
    module = importlib.import_module("devpilot.api.server")
    pid = module.store.create_user("qa_platform", PASS, "admin")
    module.store.configure_company(
        "qa_platform", "acme-travel", {"order-core": "order-core", "finance": "finance"}
    )
    module.store.configure_company("qa_platform", "acme-hotel", {"channel-hub": "channel-hub"})
    actor = module.store.identity(pid)
    owner = module.store.create_user("qa_owner", PASS, "owner", "acme-travel", actor)
    viewer = module.store.create_user("qa_viewer", PASS, "viewer", "acme-travel", actor)
    return module, owner, viewer


async def login(c, username="qa_viewer", password=PASS):
    return await c.post(
        "/api/admin/login",
        headers={"Origin": ORIGIN},
        json={"username": username, "password": password},
    )


async def guest_login(c, company=None):
    body = {} if company is None else {"company": company}
    return await c.post("/api/admin/guest/login", headers={"Origin": ORIGIN}, json=body)


def csrf_headers(data):
    return {"Origin": ORIGIN, "X-CSRF-Token": data["csrf"]}


@pytest.mark.asyncio
async def test_mode_off(service):
    module, _owner, _viewer = service
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        assert (await guest_login(c)).status_code == 404
        data = (await c.get("/api/admin/session")).json()
        assert data["guest_mode"] is False and data["user"] is None
        c.cookies.set("devpilot_guest", "forged-token")
        forged = await c.get("/api/admin/companies")
        c.cookies.clear()
        assert forged.status_code == 401


@pytest.mark.asyncio
async def test_login_companies_and_switch(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        session = (await c.get("/api/admin/session")).json()
        assert session["guest_mode"] is True
        r = await guest_login(c)
        assert r.status_code == 200
        data = r.json()
        assert data["user"]["role"] == "guest" and data["user"]["company"] == "acme-travel"
        assert (
            data["user"]["username"].startswith("guest_")
            and data["user"]["account_type"] == "guest"
        )
        assert data["guest"]["company"] == "acme-travel"
        assert data["guest"]["companies"] == ["acme-travel", "acme-hotel"]
        assert data["guest"]["remaining"] == 10
        cookie = r.headers["set-cookie"]
        assert "devpilot_guest=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert (await guest_login(c, "acme-hotel")).status_code == 200
        assert (await guest_login(c, "unknown-co")).status_code == 403
        assert (await guest_login(c, "personal")).status_code == 403

        fresh = httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN)
        async with fresh as c2:
            r = await guest_login(c2)
            first_actor = r.json()["user"]["username"]
            first_cookie = (
                r.cookies.get("devpilot_guest")
                or r.headers["set-cookie"].split("devpilot_guest=")[1].split(";")[0]
            )
            r2 = await guest_login(c2, "acme-hotel")
            assert r2.status_code == 200
            assert r2.json()["user"]["username"] != first_actor
            assert r2.json()["user"]["company"] == "acme-hotel"
            # The replaced token is invalid; the new one works.
            old = httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN)
            old.cookies.set("devpilot_guest", first_cookie)
            async with old as c3:
                assert (await c3.get("/api/admin/guest/status")).status_code == 401
            assert (await c2.get("/api/admin/guest/status")).status_code == 200


@pytest.mark.asyncio
async def test_session_guest_identity(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        assert (await guest_login(c)).status_code == 200
        data = (await c.get("/api/admin/session")).json()
        assert data["user"]["role"] == "guest" and data["guest"]["company"] == "acme-travel"
        assert data["csrf"]
        # A normal session always takes precedence over the guest cookie.
        r = await login(c)
        assert r.status_code == 200
        data = (await c.get("/api/admin/session")).json()
        assert data["user"]["username"] == "qa_viewer" and data["user"]["role"] == "viewer"
        assert "guest" not in data


FORBIDDEN_GET = [
    "overview",
    "search-details",
    "keys",
    "users",
    "retrieval/settings",
    "retrieval/index",
    "git-projects",
    "eval/runs",
    "connection",
    "connection/installer",
    "ai/settings",
    "ai/models",
    "ai/connection",
    "proxy/status",
    "rd/tasks",
    "rd/employees",
    "rd/settings",
    "prompts",
    "todos",
    "companies/membership",
]
FORBIDDEN_POST = [
    ("companies", {"name": "acme-travel", "projects": {}}),
    ("companies/membership", {}),
    ("users", {"username": "x", "password": "y", "role": "viewer"}),
    ("keys", {"name": "k"}),
    ("keys/revoke", {"id": "x"}),
    ("password", {"current": "x", "password": "y"}),
    ("retrieval/index", {"operation": "rebuild"}),
    ("retrieval/settings", {"retrieval": {}}),
    ("git-projects/probe", {"name": "acme-travel"}),
    ("tool", {"name": "kb_save", "arguments": {"path": "a.md", "content": "x"}, "confirmed": True}),
    (
        "tool",
        {
            "name": "kb_propose_update",
            "arguments": {"path": "a.md", "content": "x", "preview_id": "p"},
            "confirmed": True,
        },
    ),
    ("tool", {"name": "kb_preview_save", "arguments": {"path": "a.md", "content": "x"}}),
    ("tool", {"name": "kb_resolve_project", "arguments": {}}),
    ("tool", {"name": "kb_sync_status", "arguments": {}}),
    ("tool", {"name": "unknown_tool", "arguments": {}}),
    ("rd/tasks", {"employee_id": "x"}),
    ("rd/employees", {"project_id": "x"}),
    ("rd/settings", {}),
    ("eval/runs", {}),
    ("proxy/select", {}),
    ("prompts", {}),
    ("todos", {}),
    ("ai/jobs", {"kind": "daily", "question": "", "source": "chat"}),
    ("ai/jobs", {"kind": "weekly", "question": "", "source": "chat"}),
    ("ai/jobs", {"kind": "ask", "question": "x", "source": "eval"}),
    ("ai/jobs", {"kind": "skill_factory", "question": "x", "source": "skill_factory"}),
]


@pytest.mark.asyncio
async def test_forbidden_actions(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        r = await guest_login(c)
        headers = csrf_headers(r.json())
        for action in FORBIDDEN_GET:
            response = await c.get("/api/admin/" + action)
            assert response.status_code in (403, 404, 405), (action, response.status_code)
            if response.status_code == 403:
                assert response.json().get("guest") is True, action
        for action, body in FORBIDDEN_POST:
            response = await c.post("/api/admin/" + action, headers=headers, json=body)
            assert response.status_code in (403, 404, 405), (action, response.status_code)
            if response.status_code == 403:
                assert response.json().get("guest") is True, action
        # Cross-company knowledge_path is refused in headers, body and query.
        assert (
            await c.get("/api/admin/companies", headers={"X-Knowledge-Path": "acme-hotel"})
        ).status_code == 403
        response = await c.post(
            "/api/admin/tool",
            headers=headers,
            json={"name": "kb_list", "arguments": {}, "knowledge_path": "acme-hotel"},
        )
        assert response.status_code == 403
        assert (await c.get("/api/admin/ai/jobs?knowledge_path=acme-hotel")).status_code == 403
        # SkillTraffic never honors the guest cookie: unchanged 401 before admin dispatch.
        for action in ("skills/catalog", "skills/create", "skill-factory/tasks"):
            assert (await c.get("/api/admin/" + action)).status_code == 401
            assert (
                await c.post("/api/admin/" + action, headers=headers, json={})
            ).status_code == 401
        # CSRF is enforced for guest POSTs.
        bad = await c.post(
            "/api/admin/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": "wrong"}, json={}
        )
        assert bad.status_code == 403


@pytest.mark.asyncio
async def test_allowed_reads_and_tools(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        r = await guest_login(c)
        headers = csrf_headers(r.json())
        status = (await c.get("/api/admin/guest/status")).json()
        assert status["user"]["role"] == "guest" and status["guest"]["remaining"] == 10
        companies = (await c.get("/api/admin/companies")).json()
        assert [row["name"] for row in companies["companies"]] == ["acme-travel"]
        assert companies["all_companies"] == []
        models = await c.get("/api/admin/ai/enabled-models")
        assert models.status_code == 200

        class FakeScope:
            def listing(self, directory, offset, limit):
                return {"entries": [], "directory": directory}

            def search(self, query, limit, project, doc_type, config=None):
                return {"matches": [], "query": query}

            def read(self, path, start_line, line_count):
                return {"content": "x", "sha256": "0" * 64}

        original = module.tenants.guest_scope

        def fake_scope(actor, company):
            company, info, _ = original(actor, company)
            return company, info, FakeScope()

        monkeypatch.setattr(module.tenants, "guest_scope", fake_scope)
        for name, args in [
            ("kb_list", {"directory": ""}),
            ("kb_search", {"query": "超时", "limit": 5}),
            ("kb_read", {"path": "00-知识库首页.md"}),
        ]:
            response = await c.post(
                "/api/admin/tool", headers=headers, json={"name": name, "arguments": args}
            )
            assert response.status_code == 200, (name, response.text)
            assert response.json()["result"]
        # Archives are served to guests.
        listing = (await c.get("/api/admin/rd/demo-archives")).json()
        assert len(listing["archives"]) >= 2
        ident = listing["archives"][0]["id"]
        full = await c.get("/api/admin/rd/demo-archives/" + ident)
        assert full.status_code == 200
        archive = full.json()["archive"]
        assert (
            archive["demo_archive"] is True
            and archive["nodes"]
            and archive["wiretap"]
            and archive["diff"]
        )
        assert (await c.get("/api/admin/rd/demo-archives/no-such-archive")).status_code == 404


@pytest.mark.asyncio
async def test_rate_limits_and_normal_bypass(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    monkeypatch.setenv("DEMO_GUEST_DAILY_IP_LIMIT", "2")
    monkeypatch.setenv("DEMO_GUEST_DAILY_GLOBAL_LIMIT", "3")
    calls = []
    original_submit = module.Jobs.submit

    def counting_submit(*args, **kwargs):
        calls.append(args[1])
        return original_submit(*args, **kwargs)

    monkeypatch.setattr(module.Jobs, "submit", counting_submit)
    transport = httpx.ASGITransport(app=module.app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as c:
        r = await guest_login(c)
        assert r.json()["guest"]["remaining"] == 2
        headers = csrf_headers(r.json())
        for attempt in (1, 2):
            response = await c.post(
                "/api/admin/ai/jobs",
                headers=headers,
                json={"kind": "ask", "question": "测试问题" + str(attempt), "source": "chat"},
            )
            assert response.status_code == 200, response.text
        assert len(calls) == 2 and all(actor.startswith("guest_") for actor in calls)
        response = await c.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "第三次", "source": "chat"},
        )
        assert response.status_code == 429 and len(calls) == 2
        assert "用完" in response.json()["error"] and response.json()["guest"]["remaining"] == 0
    # A different IP consumes the shared global valve: 2 used, one more allowed globally.
    transport2 = httpx.ASGITransport(app=module.app, client=("203.0.113.8", 1234))
    async with httpx.AsyncClient(transport=transport2, base_url=ORIGIN) as c2:
        r = await guest_login(c2)
        assert r.json()["guest"]["remaining"] == 1
        headers2 = csrf_headers(r.json())
        response = await c2.post(
            "/api/admin/ai/jobs",
            headers=headers2,
            json={"kind": "ask", "question": "全局第三", "source": "chat"},
        )
        assert response.status_code == 200
        response = await c2.post(
            "/api/admin/ai/jobs",
            headers=headers2,
            json={"kind": "ask", "question": "全局第四", "source": "chat"},
        )
        assert response.status_code == 429 and len(calls) == 3
    # Normal users are unaffected by guest limits even beyond the caps.
    transport3 = httpx.ASGITransport(app=module.app, client=("203.0.113.7", 1234))
    async with httpx.AsyncClient(transport=transport3, base_url=ORIGIN) as c3:
        r = await login(c3)
        headers3 = csrf_headers(r.json())
        response = await c3.post(
            "/api/admin/ai/jobs",
            headers=headers3,
            json={"kind": "ask", "question": "普通账号提问", "source": "chat"},
        )
        assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_refund_on_submit_failure(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    transport = httpx.ASGITransport(app=module.app, client=("203.0.113.9", 1234))
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as c:
        r = await guest_login(c)
        headers = csrf_headers(r.json())
        before = r.json()["guest"]["remaining"]
        response = await c.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "", "source": "chat"},
        )
        assert response.status_code == 400
        status = (await c.get("/api/admin/guest/status")).json()
        assert status["guest"]["remaining"] == before


@pytest.mark.asyncio
async def test_daily_token_cap(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    monkeypatch.setenv("DEMO_GUEST_DAILY_TOKEN_LIMIT", "100")
    transport = httpx.ASGITransport(app=module.app, client=("203.0.113.10", 1234))
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as c:
        r = await guest_login(c)
        headers = csrf_headers(r.json())
        first = await c.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "首问", "source": "chat"},
        )
        assert first.status_code == 200, first.text
        import time as time_module

        result = json.dumps({"answer": "示例", "usage": {"total_tokens": 150}}, ensure_ascii=False)
        with module.ai_jobs().db() as db:
            db.execute(
                "UPDATE jobs SET status='done',finished=?,result=? WHERE id=?",
                (time_module.time(), result, first.json()["job_id"]),
            )
        # A normal user's finished job with usage must not count toward the guest cap.
        normal = module.ai_jobs().submit(
            "qa_owner", "ask", "普通账号问题", company="acme-travel", source="chat"
        )
        with module.ai_jobs().db() as db:
            db.execute(
                "UPDATE jobs SET status='done',finished=?,result=? WHERE id=?",
                (time_module.time(), result, normal["job_id"]),
            )
        remaining_before = (await c.get("/api/admin/guest/status")).json()["guest"]["remaining"]
        second = await c.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "再问", "source": "chat"},
        )
        assert second.status_code == 429 and "用量" in second.json()["error"]
        # The ask valve is refunded when the token cap refuses the request.
        assert (await c.get("/api/admin/guest/status")).json()["guest"][
            "remaining"
        ] == remaining_before


@pytest.mark.asyncio
async def test_idor_isolation(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")

    async def make_guest(client_addr):
        transport = httpx.ASGITransport(app=module.app, client=(client_addr, 1234))
        c = httpx.AsyncClient(transport=transport, base_url=ORIGIN)
        r = await guest_login(c)
        assert r.status_code == 200
        return c, csrf_headers(r.json()), r.json()["user"]["username"]

    c_a, _headers_a, actor_a = await make_guest("203.0.113.11")
    c_b, headers_b, actor_b = await make_guest("203.0.113.12")
    if True:
        jobs = module.ai_jobs()
        scope = {"projects": ["finance", "order-core"], "shared_read": True, "unrestricted": True}
        job_a = jobs.submit(
            actor_a, "ask", "访客A的问题", "", "", "", "", "", "acme-travel", "chat", "", scope
        )
        job_b = jobs.submit(
            actor_b, "ask", "访客B的问题", "", "", "", "", "", "acme-travel", "chat", "", scope
        )
        job_user = jobs.submit(
            "qa_viewer",
            "ask",
            "普通用户的问题",
            "",
            "",
            "",
            "",
            "",
            "acme-travel",
            "chat",
            "",
            scope,
        )
        assert job_a["conversation_id"] != job_b["conversation_id"]

        async def denied(client, headers, method, path, body=None):
            if method == "get":
                response = await client.get(path)
            else:
                response = await client.post(path, headers=headers, json=body or {})
            assert response.status_code in (400, 403, 404), (
                path,
                response.status_code,
                response.text,
            )
            return response

        # Guest B cannot read or mutate guest A's or the normal user's jobs/conversations.
        for victim in (job_a, job_user):
            jid, conv = victim["job_id"], victim["conversation_id"]
            await denied(c_b, headers_b, "get", "/api/admin/ai/result?id=" + jid)
            await denied(c_b, headers_b, "get", "/api/admin/ai/history?id=" + conv)
            await denied(c_b, headers_b, "get", "/api/admin/ai/events?id=" + jid)
            await denied(c_b, headers_b, "post", "/api/admin/ai/cancel", {"id": jid})
            await denied(
                c_b,
                headers_b,
                "post",
                "/api/admin/ai/conversations/title",
                {"id": conv, "title": "x"},
            )
            await denied(c_b, headers_b, "post", "/api/admin/ai/conversations/delete", {"id": conv})
        # Own job remains readable for A.
        own = await c_a.get("/api/admin/ai/result?id=" + job_a["job_id"])
        assert own.status_code == 200 and own.json()["job_id"] == job_a["job_id"]
        # Listings contain only the caller's own rows.
        listed_b = (await c_b.get("/api/admin/ai/jobs")).json()["jobs"]
        assert {row["job_id"] for row in listed_b} == {job_b["job_id"]}
        convs_b = (await c_b.get("/api/admin/ai/conversations")).json()["conversations"]
        assert {row["id"] for row in convs_b} == {job_b["conversation_id"]}


@pytest.mark.asyncio
async def test_guest_scope_isolation(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    session = module.guests.create("acme-travel", "203.0.113.20")
    actor = session["actor"]
    company, _info, _kb = module.tenants.guest_scope(actor, "acme-travel")
    assert company == "acme-travel"
    with pytest.raises(ValueError):
        module.tenants.guest_scope(actor, "acme-hotel")
    with pytest.raises(ValueError):
        module.tenants.retrieval_scope("guest_" + "0" * 24, "acme-travel")
    with pytest.raises(ValueError):
        module.tenants.guest_scope("not-a-guest", "acme-travel")
    # retrieval_scope follows the guest binding, and rejects the other company.
    scoped = module.tenants.retrieval_scope(actor, "acme-travel")
    assert scoped[0] == "acme-travel"
    with pytest.raises(ValueError):
        module.tenants.retrieval_scope(actor, "acme-hotel")
    # Mode off: the guest actor no longer resolves, and normal accounts are unchanged.
    monkeypatch.delenv("DEMO_GUEST_MODE")
    with pytest.raises(ValueError):
        module.tenants.retrieval_scope(actor, "acme-travel")
    member_scope = module.tenants.retrieval_scope("qa_viewer", "acme-travel")
    assert member_scope[0] == "acme-travel"
    with pytest.raises(ValueError):
        module.tenants.retrieval_scope("qa_viewer", "acme-hotel")
    module.guests.revoke(session["token"])


@pytest.mark.asyncio
async def test_normal_roles_regression_with_mode_on(service, monkeypatch):
    module, _owner, _viewer = service
    monkeypatch.setenv("DEMO_GUEST_MODE", "true")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN
    ) as c:
        # Normal login still works and normal payloads only gain the additive guest_mode field.
        r = await login(c, "qa_owner")
        assert r.status_code == 200
        headers_owner = csrf_headers(r.json())
        companies = await c.get("/api/admin/companies")
        assert companies.status_code == 200
        names = [row["name"] for row in companies.json()["companies"]]
        assert names == ["acme-travel"]
        submit = await c.post(
            "/api/admin/ai/jobs",
            headers=headers_owner,
            json={"kind": "ask", "question": "普通管理员提问", "source": "chat"},
        )
        assert submit.status_code == 200, submit.text
        job_id = submit.json()["job_id"]
        result = await c.get("/api/admin/ai/result?id=" + job_id)
        assert result.status_code == 200
        assert (await c.get("/api/admin/users")).status_code == 200
        # Admin-only routes keep their role enforcement: viewer cannot list users.
        c2 = httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN)
        async with c2:
            r2 = await login(c2, "qa_viewer")
            assert r2.status_code == 200
            assert (await c2.get("/api/admin/users")).status_code in (400, 403)
        # A forged guest cookie alongside no normal session is still rejected when invalid.
        c3 = httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url=ORIGIN)
        c3.cookies.set("devpilot_guest", hashlib.sha256(b"forged").hexdigest())
        async with c3:
            assert (await c3.get("/api/admin/companies")).status_code == 401
        # The guest demo archive route does not exist for normal company users.
        normal = await c.get("/api/admin/rd/demo-archives")
        assert normal.status_code in (400, 403, 404)
