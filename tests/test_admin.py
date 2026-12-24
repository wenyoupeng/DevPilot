import base64
import json

import httpx
import pytest

from conftest import accounts
from test_http import headers

__all__ = ["accounts"]

PASS = "Synthetic-QA-password-2026"
ORIGIN = "https://demo.example.com"


def basic(username="qa_admin", password=PASS):
    return "Basic " + base64.b64encode((username + ":" + password).encode()).decode()


async def login(c, username="qa_admin", password=PASS):
    return await c.post(
        "/api/admin/login",
        headers={"Origin": ORIGIN},
        json={"username": username, "password": password},
    )


@pytest.mark.asyncio
async def test_login_security_and_accounts(accounts):
    s, a, b = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        assert (await c.get("/api/admin/overview")).status_code == 401
        assert (
            await c.post("/api/admin/login", json={"username": "qa_admin", "password": PASS})
        ).status_code == 403
        r = await login(c, password="bad")
        assert r.status_code == 401
        r = await login(c)
        assert r.status_code == 200
        cookie = r.headers["set-cookie"]
        assert (
            "__Host-kb_admin=" in cookie
            and "Secure" in cookie
            and "HttpOnly" in cookie
            and "SameSite=strict" in cookie
        )
        assert "password" not in r.json()["user"]
        csrf = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        assert (await c.get("/api/admin/overview")).status_code == 200
        assert (
            await c.post("/api/admin/logout", headers={"Origin": ORIGIN}, json={})
        ).status_code == 403
        assert (
            await c.post("/api/admin/users/enabled", headers=csrf, json={"id": a, "enabled": False})
        ).status_code == 400
        assert (
            await c.post("/api/admin/users/enabled", headers=csrf, json={"id": b, "enabled": False})
        ).status_code == 200
        assert s.store.basic(basic("qa_viewer")[6:], "test") is None
        assert (await c.post("/api/admin/logout", headers=csrf, json={})).status_code == 200
        assert (await c.get("/api/admin/overview")).status_code == 401
    assert PASS.encode() not in s.store.path.read_bytes()


@pytest.mark.asyncio
async def test_key_only_mcp_and_revocation(accounts):
    s, a, b = accounts
    async with (
        s.mcp.session_manager.run(),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c,
    ):
        admin = {"id": a, "role": "admin", "username": "qa_admin"}
        viewer_account = {"id": b, "role": "viewer", "username": "qa_viewer"}
        h = headers(s.store.create_key(admin, "test")["token"])
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "kb_read", "arguments": {"path": "00-知识库首页.md"}},
        }
        assert (
            await c.post("/mcp", headers=headers("unbound-legacy-token"), json=request)
        ).status_code == 401
        assert (
            await c.post("/mcp", headers=dict(h, Authorization=basic()), json=request)
        ).status_code == 401
        assert (await c.post("/mcp", headers=h, json=request)).status_code == 200
        assert (await c.post("/mcp", headers=h, json=request)).status_code == 200
        viewer = headers(s.store.create_key(viewer_account, "test")["token"])
        write = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "kb_save", "arguments": {"path": "new.md", "content": "x"}},
        }
        r = await c.post("/mcp", headers=viewer, json=write)
        assert r.json()["result"]["isError"]
        s.store.set_user_enabled({"id": a, "role": "admin", "username": "qa_admin"}, b, False)
        assert (await c.post("/mcp", headers=viewer, json=request)).status_code == 401
        s.store.change_password(a, PASS, "Changed-Synthetic-password-2026")
        assert (await c.post("/mcp", headers=h, json=request)).status_code == 200
        assert (
            await c.post(
                "/mcp",
                headers=dict(h, Authorization=basic(password="Changed-Synthetic-password-2026")),
                json=request,
            )
        ).status_code == 401
    events = s.store.events()
    assert any(x["action"] == "kb_read" for x in events)
    assert PASS not in json.dumps(events) and "knowledge example" not in json.dumps(events)


@pytest.mark.asyncio
async def test_viewer_csrf_and_tools(accounts):
    s, _a, _b = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        r = await login(c, "qa_viewer")
        h = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        assert (await c.get("/api/admin/users")).status_code == 403
        assert (
            await c.post(
                "/api/admin/tool",
                headers=h,
                json={
                    "name": "kb_save",
                    "arguments": {"path": "x.md", "content": "x"},
                    "confirmed": True,
                },
            )
        ).status_code == 400
        r = await c.post(
            "/api/admin/tool",
            headers=h,
            json={"name": "kb_read", "arguments": {"path": "00-知识库首页.md"}},
        )
        assert r.json()["result"]["content"] == "knowledge example"
        assert (
            await c.post(
                "/api/admin/tool",
                headers=h,
                json={"name": "kb_read", "arguments": {"path": "../outside.md"}},
            )
        ).status_code == 400
        r = await c.post(
            "/api/admin/tool",
            headers=dict(h, Origin="https://evil.example"),
            json={"name": "kb_list"},
        )
        assert r.status_code == 403
        assert (await c.get("/admin/", headers={"Host": "evil.example"})).status_code == 421
        assert (
            await c.post("/api/admin/tool", headers=h, content=b"x" * (768 * 1024 + 1))
        ).status_code == 413


def test_persistent_failure_limit(accounts):
    s, _a, _b = accounts
    for _ in range(10):
        assert s.store.verify_password("qa_admin", "bad", "limited-ip") is None
    with pytest.raises(ValueError, match="尝试次数过多"):
        s.store.verify_password("qa_admin", PASS, "limited-ip")
    assert s.store.verify_password("qa_admin", PASS, "different-ip")


def test_role_and_reset_immediately_affect_basic(accounts):
    s, a, b = accounts
    actor = {"id": a, "role": "admin", "username": "qa_admin"}
    assert s.store.basic(basic("qa_viewer")[6:], "ip")["role"] == "read"
    s.store.set_user_role(s.store.identity(1), b, "owner")
    assert s.store.basic(basic("qa_viewer")[6:], "ip")["role"] == "read"
    s.store.reset_password(s.store.identity(1), b, "Replacement-Synthetic-password-2026")
    assert s.store.basic(basic("qa_viewer")[6:], "ip") is None
    assert s.store.basic(basic("qa_viewer", "Replacement-Synthetic-password-2026")[6:], "ip")
    with pytest.raises(ValueError):
        s.store.set_user_role(actor, a, "viewer")


def test_basic_normalized_bucket(accounts):
    s, a, _b = accounts
    first = s.store.basic(basic("qa_admin")[6:], "ip")
    variant = s.store.basic(basic("  QA_ADMIN  ")[6:], "ip")
    assert first["bucket"] == variant["bucket"] == "user:" + str(a)
    assert len(s.store.basic_cache) == 1


def test_password_race_cannot_create_cached_access_or_session(accounts, monkeypatch):
    s, _a, _b = accounts
    original = s.store.verify_password

    def racing(*args, **kwargs):
        user = original(*args, **kwargs)
        if user:
            with s.store.db() as db:
                db.execute("UPDATE users SET enabled=0 WHERE id=?", (user["id"],))
        return user

    monkeypatch.setattr(s.store, "verify_password", racing)
    assert s.store.basic(basic()[6:], "race") is None
    with s.store.db() as db:
        db.execute("UPDATE users SET enabled=1")
    assert s.store.login("qa_admin", PASS, "race") is None


def test_self_password_change_cannot_overwrite_concurrent_reset(accounts, monkeypatch):
    from devpilot.auth import store as admin_auth

    s, a, _b = accounts
    original = admin_auth.password_hash

    def concurrent(new):
        result = original(new)
        with s.store.db() as db:
            db.execute("UPDATE users SET password=? WHERE id=?", ("concurrent-reset", a))
        return result

    monkeypatch.setattr(admin_auth, "password_hash", concurrent)
    with pytest.raises(ValueError, match="已改变"):
        s.store.change_password(a, PASS, "New-synthetic-password-2026")
    with s.store.db() as db:
        assert (
            db.execute("SELECT password FROM users WHERE id=?", (a,)).fetchone()[0]
            == "concurrent-reset"
        )


def test_concurrent_admin_disable_preserves_one_administrator(accounts):
    from concurrent.futures import ThreadPoolExecutor

    s, _, _ = accounts
    platform = s.store.identity(1)
    other = s.store.create_user("other_platform", PASS, "admin", actor=platform)
    actor_a = platform
    actor_b = s.store.identity(other)

    def disable(actor, target):
        try:
            s.store.set_user_enabled(actor, target, False)
            return True
        except ValueError:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda pair: disable(*pair), [(actor_a, other), (actor_b, platform["id"])])
        )
    assert results.count(True) == 1
    with s.store.db() as db:
        assert (
            db.execute("SELECT count(*) FROM users WHERE role='admin' AND enabled=1").fetchone()[0]
            == 1
        )


def test_index_scripts_allowed_by_asset_whitelist():
    """Every /admin/<file> script or stylesheet in index.html must be servable."""
    import re
    from pathlib import Path

    pkg = Path(__file__).resolve().parents[1] / "src" / "devpilot"
    refs = set(
        re.findall(
            r'(?:src|href)="/admin/([\w.-]+)"',
            (pkg / "web" / "index.html").read_text(encoding="utf-8"),
        )
    )
    allowed = set(
        re.findall(
            r"""['"]([\w.-]+\.(?:js|css|png|svg))['"]""",
            (pkg / "api" / "admin.py").read_text(encoding="utf-8"),
        )
    )
    assert refs <= allowed, "index.html references assets missing from the admin whitelist: %s" % (
        refs - allowed
    )
    missing = [name for name in refs if not (pkg / "web" / name).exists()]
    assert not missing, f"index.html references assets that do not exist: {missing}"


@pytest.mark.asyncio
async def test_admin_full_access_flag_unlocks_company_business(accounts, monkeypatch):
    headers_base = {"Origin": ORIGIN}
    service = accounts[0]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.app), base_url=ORIGIN
    ) as c:
        r = await login(c, username="qa_platform")
        assert r.status_code == 200
        assert r.json()["admin_full_access"] is False
        company_header = {"X-Knowledge-Path": "acme-travel"}
        # 默认职责分离:平台管理员业务接口被拒
        denied = await c.get("/api/admin/connection", headers={**headers_base, **company_header})
        assert denied.status_code == 403
        monkeypatch.setenv("DEVPILOT_ADMIN_FULL_ACCESS", "1")
        session = await c.get("/api/admin/session", headers=headers_base)
        assert session.json()["admin_full_access"] is True
        allowed = await c.get("/api/admin/connection", headers={**headers_base, **company_header})
        assert allowed.status_code == 200
        # 知识检索不再因会员资格缺失败(评审修复:tenants.scope 回落)
        kb = await c.post(
            "/api/admin/tool",
            headers={**headers_base, **company_header, "X-CSRF-Token": r.json()["csrf"]},
            json={"name": "kb_search", "arguments": {"query": "验收"}},
        )
        assert kb.status_code == 200, kb.text
        monkeypatch.delenv("DEVPILOT_ADMIN_FULL_ACCESS")
        denied_again = await c.get(
            "/api/admin/connection", headers={**headers_base, **company_header}
        )
        assert denied_again.status_code == 403
