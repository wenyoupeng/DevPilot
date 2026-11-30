import hashlib
import importlib
import json
import sys

import httpx
import pytest

TOKENS: dict[str, str] = {}


@pytest.fixture
def service(tmp_path, monkeypatch):
    TOKENS.clear()
    root = tmp_path / "notes"
    root.mkdir()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "acme-travel").mkdir()
    (root / "00-知识库首页.md").write_text("knowledge example")
    (root / "test.md").write_text("unregistered root note")
    auth = tmp_path / "auth.json"
    auth.write_text(
        json.dumps(
            {
                "credentials": [
                    {"sha256": hashlib.sha256(b"read-token").hexdigest(), "role": "read"},
                    {"sha256": hashlib.sha256(b"write-token").hexdigest(), "role": "write"},
                ]
            }
        )
    )
    monkeypatch.setenv("KB_ROOT", str(root))
    monkeypatch.setenv("KB_INBOX", str(inbox))
    monkeypatch.setenv("KB_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("KB_AI_QUEUE", str(tmp_path / "queue"))
    monkeypatch.setenv("KB_AUTH_FILE", str(auth))
    monkeypatch.setenv("KB_LEGACY_BEARER", "1")
    sys.modules.pop("devpilot.api.server", None)
    return importlib.import_module("devpilot.api.server")


def headers(token="read-token"):
    return {
        "Authorization": "Bearer " + TOKENS.get(token, token),
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }


async def call(client, name, args=None, token="read-token"):
    r = await client.post(
        "/mcp",
        headers=headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_auth_and_protocol(service):
    pid = service.store.create_user("http_platform", "Synthetic-http-password-2026", "admin")
    uid = service.store.create_user(
        "http_member",
        "Synthetic-http-password-2026",
        "viewer",
        "acme-travel",
        service.store.identity(pid),
    )
    TOKENS["read-token"] = service.store.create_key(service.store.identity(uid), "read")["token"]
    TOKENS["write-token"] = service.store.create_key(service.store.identity(uid), "write")["token"]
    async with service.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service.app), base_url="http://127.0.0.1:18765"
        ) as c:
            health = await c.get("/healthz")
            assert health.status_code == 200 and health.json()["service"] == "devpilot"
            unauthenticated = await c.post("/mcp", json={})
            assert (
                unauthenticated.status_code == 401
                and unauthenticated.headers["WWW-Authenticate"] == 'Bearer realm="devpilot"'
            )
            assert (await c.post("/mcp", headers=headers("wrong"), json={})).status_code == 401
            listed = await c.post(
                "/mcp", headers=headers(), json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
            assert listed.status_code == 200, listed.text
            names = {t["name"] for t in listed.json()["result"]["tools"]}
            assert names == {
                "kb_list",
                "kb_resolve_project",
                "kb_search",
                "kb_read",
                "kb_preview_save",
                "kb_confirm_save",
                "kb_save",
                "kb_sync_status",
                "kb_propose_update",
            }
            data = await call(c, "kb_read", {"path": "00-知识库首页.md"})
            assert not data["result"].get("isError")
            assert (await call(c, "kb_read", {"path": "test.md"}))["result"]["isError"]
            denied = await call(c, "kb_save", {"path": "new.md", "content": "x"})
            assert denied["result"]["isError"]
            from test_workflow import case

            path = "项目/finance/故障案例/BUG-test.md"
            content = case()
            preview = await call(
                c, "kb_preview_save", {"path": path, "content": content}, "write-token"
            )
            receipt = json.loads(preview["result"]["content"][0]["text"])["preview_id"]
            saved = await call(
                c,
                "kb_save",
                {"path": path, "content": content, "preview_id": receipt},
                "write-token",
            )
            assert not saved["result"].get("isError")
            queued = list((service.inbox.root / "acme-travel" / "MCP收件箱" / "提交").glob("*.md"))
            assert len(queued) == 1 and queued[0].read_text().endswith(content)
            assert not (service.kb.root / path).exists()
            before = service.kb.raw("00-知识库首页.md")
            denied_overwrite = await call(
                c,
                "kb_save",
                {"path": "test.md", "content": "no", "preview_id": receipt},
                "write-token",
            )
            assert denied_overwrite["result"]["isError"]
            assert service.kb.raw("00-知识库首页.md") == before
            denied_path = await call(c, "kb_read", {"path": "../outside.md"})
            assert denied_path["result"]["isError"]
            hostile = headers()
            hostile["Host"] = "attacker.example"
            r = await c.post("/mcp", headers=hostile, json={})
            assert r.status_code == 421
            hostile = headers()
            hostile["Origin"] = "https://attacker.example"
            r = await c.post("/mcp", headers=hostile, json={})
            assert r.status_code == 403
            assert (
                await c.post("/mcp", headers=headers(), content=b"x" * (768 * 1024 + 1))
            ).status_code == 413


@pytest.mark.asyncio
async def test_unauthenticated_traffic_does_not_exhaust_valid_quota(service):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.app), base_url="http://127.0.0.1:18765"
    ) as c:
        for _ in range(125):
            assert (await c.post("/mcp", json={})).status_code == 401
        assert not service.app.request_windows


def test_bounded_and_validated_status(service, tmp_path, monkeypatch):
    path = tmp_path / "sync.json"
    monkeypatch.setattr(service, "STATUS", str(path))
    service.principal.set("legacy_status")
    service.legacy_principal.set(True)
    for text in ["null", "[]", '{"observed_at": "oops"}', '{"observed_at": null}', "x" * 65537]:
        path.write_text(text)
        assert service.kb_sync_status()["snapshot_stale"]
    path.unlink()
    other = tmp_path / "outside.json"
    other.write_text('{"observed_at": 1}')
    path.symlink_to(other)
    assert service.kb_sync_status()["snapshot_stale"]
