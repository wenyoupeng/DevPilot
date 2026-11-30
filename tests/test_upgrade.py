import json
import time

import httpx
import pytest

from devpilot.ai.evidence import confidence
from devpilot.ai.jobs import Jobs
from devpilot.ai.providers import InferenceError, Router, markdown_prefix, redact, settings
from test_admin import ORIGIN, login


def task(jobs, owner="alice", **kwargs):
    return jobs.submit(owner, "ask", question="故障怎么查？", **kwargs)


def test_idempotency_private_conversations_and_context(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    first = task(jobs, request_id="request-123456")
    assert task(jobs, request_id="request-123456")["job_id"] == first["job_id"]
    with pytest.raises(ValueError, match="待处理"):
        task(jobs, conversation_id=first["conversation_id"])
    with pytest.raises(ValueError, match="无权"):
        task(jobs, "bobby", conversation_id=first["conversation_id"])
    jobs.claim()
    jobs.finish(first["job_id"], result={"markdown": "旧回答，不应当作证据"})
    second = task(jobs, conversation_id=first["conversation_id"])
    context = json.loads(jobs.claim()["context"])
    assert context[0]["answer"] == "旧回答，不应当作证据"
    assert len(jobs.history("alice", first["conversation_id"])["messages"]) == 2
    with pytest.raises(ValueError):
        jobs.history("bobby", first["conversation_id"])
    with pytest.raises(ValueError):
        jobs.result("bobby", second["job_id"], admin=True)
    assert not jobs.listing("bobby", admin=True)


def test_snapshot_replay_cancel_and_finish_race(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    job = task(jobs)
    ident = job["job_id"]
    jobs.claim()
    jobs.event(ident, "delta", {"text": "片段一"})
    snap = jobs.events("alice", ident)
    assert snap[0]["payload"]["text"] == "片段一"
    cursor = snap[0]["seq"]
    jobs.event(ident, "delta", {"text": "片段二"})
    assert jobs.events("alice", ident, cursor)[0]["payload"]["text"] == "片段二"
    jobs.event(ident, "reset", {})
    assert jobs.events("alice", ident)[0]["payload"]["text"] == ""
    jobs.cancel("alice", ident)
    jobs.finish(ident, result={"markdown": "late"})
    assert jobs.result("alice", ident)["status"] == "cancelled"
    with pytest.raises(ValueError):
        jobs.events("bobby", ident)


def test_stale_completion_and_claim_token_cannot_overwrite_terminal_result(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs)
    claimed = jobs.claim()
    assert not jobs.finish(
        created["job_id"], result={"markdown": "wrong lease"}, claim_token="wrong"
    )
    with jobs.db() as db:
        db.execute("UPDATE jobs SET started=?", (time.time() - 1000,))
    jobs.claim()
    assert not jobs.finish(
        created["job_id"], result={"markdown": "late result"}, claim_token=claimed["claim_token"]
    )
    assert jobs.result("alice", created["job_id"])["status"] == "failed"


def test_cancel_after_completion_does_not_emit_cancelled(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs)
    claimed = jobs.claim()
    jobs.finish(created["job_id"], result={"markdown": "done"}, claim_token=claimed["claim_token"])
    jobs.cancel("alice", created["job_id"])
    with jobs.db() as db:
        assert not db.execute("SELECT 1 FROM events WHERE kind='cancelled'").fetchone()
    assert jobs.result("alice", created["job_id"])["status"] == "done"


def test_cancelled_job_rejects_late_sse_events(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs)
    jobs.claim()
    jobs.cancel("alice", created["job_id"])
    assert jobs.event(created["job_id"], "delta", {"text": "late"}) is False
    assert jobs.event(created["job_id"], "stage", {"stage": "late"}) is False
    with jobs.db() as db:
        assert not db.execute("SELECT 1 FROM events WHERE kind IN ('delta','stage')").fetchone()


def test_retention(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    job = task(jobs)
    jobs.claim()
    jobs.finish(job["job_id"], result={})
    with jobs.db() as db:
        db.execute("UPDATE jobs SET created=?", (time.time() - 31 * 86400,))
        db.execute("UPDATE conversations SET updated=?", (time.time() - 31 * 86400,))
    assert jobs.conversations("alice") == []
    with pytest.raises(ValueError):
        jobs.result("alice", job["job_id"])


def test_legacy_job_migration_visible_without_merging_users(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    a = task(jobs)
    jobs.claim()
    jobs.finish(a["job_id"], result={"markdown": "旧答案"})
    with jobs.db() as db:
        db.execute("UPDATE jobs SET conversation_id=''")
        db.execute("DELETE FROM conversations")
    migrated = Jobs(tmp_path / "queue")
    history = migrated.history("alice", a["job_id"])
    assert history["messages"][0]["result"]["markdown"] == "旧答案"
    assert migrated.conversations("bobby") == []


def test_conversation_rename_is_private_and_bounded(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs)
    renamed = jobs.rename("alice", created["conversation_id"], "  排障笔记\n  连接池  ")
    assert renamed["title"] == "排障笔记 连接池"
    with pytest.raises(ValueError):
        jobs.rename("bobby", created["conversation_id"], "越权标题")
    for title in ["", None, "x" * 61, "bad\x00title", "\u200b", "spoof\u202etitle"]:
        with pytest.raises(ValueError):
            jobs.rename("alice", created["conversation_id"], title)
    assert jobs.history("alice", created["conversation_id"])["title"] == "排障笔记 连接池"


@pytest.mark.asyncio
async def test_rename_http_csrf_owner_and_new_asset(accounts):
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        login_response = await login(client, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": login_response.json()["csrf"]}
        created = (
            await client.post(
                "/api/admin/ai/jobs", headers=headers, json={"kind": "ask", "question": "x"}
            )
        ).json()
        payload = {"id": created["conversation_id"], "title": "新的会话名称"}
        assert (
            await client.post(
                "/api/admin/ai/conversations/title", json=payload, headers={"Origin": ORIGIN}
            )
        ).status_code == 403
        assert (
            await client.post("/api/admin/ai/conversations/title", json=payload, headers=headers)
        ).json()["title"] == "新的会话名称"
        assert (await client.get("/admin/ui.js")).status_code == 200
        await client.post("/api/admin/logout", headers=headers, json={})
        admin = await login(client)
        headers["X-CSRF-Token"] = admin.json()["csrf"]
        assert (
            await client.post("/api/admin/ai/conversations/title", json=payload, headers=headers)
        ).status_code == 400


def test_deleted_conversation_is_private_inaccessible_and_keeps_quota(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs, request_id="delete-request-1")
    ident = created["conversation_id"]
    with pytest.raises(ValueError):
        jobs.delete_conversation("bobby", ident)
    with pytest.raises(ValueError, match="停止"):
        jobs.delete_conversation("alice", ident)
    jobs.cancel("alice", created["job_id"])
    jobs.delete_conversation("alice", ident)
    assert jobs.conversations("alice") == [] and jobs.listing("alice") == []
    for action in [
        lambda: jobs.history("alice", ident),
        lambda: jobs.rename("alice", ident, "x"),
        lambda: jobs.result("alice", created["job_id"]),
        lambda: jobs.events("alice", created["job_id"]),
        lambda: task(jobs, conversation_id=ident),
        lambda: task(jobs, request_id="delete-request-1"),
    ]:
        with pytest.raises(ValueError):
            action()
    with jobs.db() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    with pytest.raises(ValueError):
        jobs.delete_conversation("alice", ident)
    assert Jobs(tmp_path / "queue").conversations("alice") == []


def test_delete_rejects_running_job_and_preserves_other_conversations(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    a = task(jobs)
    b = task(jobs, "bobby")
    claimed = jobs.claim()
    with pytest.raises(ValueError, match="停止"):
        jobs.delete_conversation("alice", a["conversation_id"])
    jobs.finish(a["job_id"], result={"markdown": "done"}, claim_token=claimed["claim_token"])
    jobs.delete_conversation("alice", a["conversation_id"])
    assert jobs.history("bobby", b["conversation_id"])["messages"][0]["job_id"] == b["job_id"]


def test_delete_schema_migration_keeps_existing_history(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    created = task(jobs)
    jobs.cancel("alice", created["job_id"])
    with jobs.db() as db:
        db.execute("ALTER TABLE conversations DROP COLUMN deleted_at")
    migrated = Jobs(tmp_path / "queue")
    assert (
        migrated.history("alice", created["conversation_id"])["messages"][0]["status"]
        == "cancelled"
    )
    migrated.delete_conversation("alice", created["conversation_id"])
    assert migrated.conversations("alice") == []
    assert task(migrated)["conversation_id"] != created["conversation_id"]


@pytest.mark.asyncio
async def test_delete_http_requires_csrf_and_owner(accounts):
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        logged = await login(client, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": logged.json()["csrf"]}
        created = (
            await client.post(
                "/api/admin/ai/jobs", headers=headers, json={"kind": "ask", "question": "x"}
            )
        ).json()
        payload = {"id": created["conversation_id"]}
        for invalid in [[], {}, None, 12, "not-an-id"]:
            assert (
                await client.post(
                    "/api/admin/ai/conversations/delete", json={"id": invalid}, headers=headers
                )
            ).status_code == 400
        assert (
            await client.post(
                "/api/admin/ai/conversations/delete", json=payload, headers={"Origin": ORIGIN}
            )
        ).status_code == 403
        assert (
            await client.post("/api/admin/ai/conversations/delete", json=payload, headers=headers)
        ).status_code == 400
        await client.post("/api/admin/ai/cancel", json={"id": created["job_id"]}, headers=headers)
        await client.post("/api/admin/logout", headers=headers, json={})
        logged = await login(client)
        headers["X-CSRF-Token"] = logged.json()["csrf"]
        assert (
            await client.post("/api/admin/ai/conversations/delete", json=payload, headers=headers)
        ).status_code == 400
        await client.post("/api/admin/logout", headers=headers, json={})
        logged = await login(client, "qa_viewer")
        headers["X-CSRF-Token"] = logged.json()["csrf"]
        assert (
            await client.post("/api/admin/ai/conversations/delete", json=payload, headers=headers)
        ).json()["ok"]
        assert (
            await client.get("/api/admin/ai/history?id=" + created["conversation_id"])
        ).status_code == 400


@pytest.mark.asyncio
async def test_sse_deleted_conversation_closes_and_releases():
    from devpilot.api.stream import response

    class Gone:
        def events(self, *args):
            raise ValueError("unavailable")

    released = []
    reply = response(Gone(), "alice", "id", 0, lambda: True, lambda: released.append(True))
    chunks = [chunk async for chunk in reply.body_iterator]
    assert chunks == ["event: unavailable\ndata: {}\n\n"] and released == [True]


@pytest.mark.parametrize(
    "message,code,retryable",
    [
        ("UsageLimitExceeded", "quota_exhausted", False),
        ("insufficient_quota", "quota_exhausted", False),
        ("429 rate_limit", "rate_limited", True),
        ("401 unauthorized", "auth_failed", False),
        ("model not found", "model_unavailable", False),
        ("connection reset", "network", True),
        ("response timed out", "timeout", True),
        ("unknown failure", "unknown", False),
    ],
)
def test_error_classification(message, code, retryable):
    e = InferenceError(message, "magpie", 2)
    assert (e.code, e.retryable) == (code, retryable)


def test_redaction_and_incremental_json():
    text = redact(
        "Bearer abcsecret https://host/auth?token=hidden password=secret api_key=sk-secret"
    )
    assert all(x not in text for x in ["abcsecret", "https://host", "password=secret", "sk-secret"])
    text = redact(
        '{"access_token":"raw-access-secret","refresh_token":"raw-refresh-secret","password":"raw-pw-secret"}'
    )
    assert not any(x in text for x in ["raw-access-secret", "raw-refresh-secret", "raw-pw-secret"])
    assert markdown_prefix('{"markdown":"你\\n好\\u4e2') == "你\n好"
    assert markdown_prefix('{"markdown":"你\\n好\\u4e2d"}') == "你\n好中"
    assert markdown_prefix('{"markdown":"\\ud83d\\ude00"}') == "😀"
    assert markdown_prefix('{"files":[1]}') == ""


def test_same_provider_retry_and_no_takeover(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    jobs.settings({"retries": 2, "fallback_enabled": True})
    task(jobs)
    job = jobs.claim()
    calls = []

    def call(provider, model, prompt, *args, **kwargs):
        calls.append((provider, model))
        if len(calls) == 1:
            raise InferenceError("connection reset", "magpie", 1)
        return {"files": []}

    router = Router(jobs, job, tmp_path, "policy", call=call, sleep=lambda _: None)
    assert router("answer", {}) == {"files": []}
    assert [c[0] for c in calls] == ["magpie", "magpie"]
    assert router.attempts[0]["status"] == "failed" and router.attempts[1]["status"] == "done"
    with jobs.db() as db:
        assert not db.execute(
            "SELECT 1 FROM events WHERE job_id=? AND kind='fallback'", (job["id"],)
        ).fetchone()


def test_quota_error_is_terminal_without_takeover(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    jobs.settings({"retries": 2, "fallback_enabled": True})
    task(jobs)
    job = jobs.claim()
    calls = []

    def fail(provider, *args, **kwargs):
        calls.append(provider)
        raise InferenceError("quota exhausted", "magpie", 1)

    router = Router(jobs, job, tmp_path, "policy", call=fail, sleep=lambda _: None)
    with pytest.raises(InferenceError):
        router("answer", {})
    assert calls == ["magpie"]


def test_bounded_retries_and_double_failure(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    task(jobs)
    job = jobs.claim()
    calls = []

    def fail(provider, *args, **kwargs):
        calls.append(provider)
        raise InferenceError("network error", provider)

    router = Router(jobs, job, tmp_path, "policy", call=fail, sleep=lambda _: None)
    with pytest.raises(InferenceError):
        router("answer", {})
    assert calls == ["magpie", "magpie", "magpie"]


def test_configuration_validation_and_evidence():
    for value in [
        {"magpie_model": "x;curl bad"},
        {"retries": 9},
        {"binary": "sh"},
        {"provider": "codex"},
        {"provider": "devin"},
        {"codex_model": "x"},
        {"magpie_api_style": "grpc"},
        {"magpie_base_url": "https://10.0.0.1"},
    ]:
        with pytest.raises(ValueError):
            settings(value)
    assert confidence([], [], [], False)["level"] == "low"
    c = confidence([{"truncated": True}], [{}], [], False, True)
    assert c["level"] == "medium" and not c["human_reviewed"] and len(c["reasons"]) >= 3


@pytest.mark.asyncio
async def test_sse_auth_replay_settings_and_owner_isolation(accounts):
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        assert (await client.get("/api/admin/ai/events?id=invalid")).status_code == 401
        signed = await login(client, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]}
        assert (await client.get("/api/admin/ai/settings")).status_code == 403
        response = await client.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "你好", "request_id": "request-test-123"},
        )
        job = response.json()
        queue = server.ai_jobs()
        queue.claim()
        queue.event(job["job_id"], "delta", {"text": "内容"})
        queue.finish(job["job_id"], result={"markdown": "最终结果"})
        streamed = await client.get("/api/admin/ai/events?id=" + job["job_id"])
        assert (
            streamed.status_code == 200 and "text/event-stream" in streamed.headers["content-type"]
        )
        assert "event: complete" in streamed.text and "event: snapshot" in streamed.text
        assert (
            await client.get("/api/admin/ai/history?id=" + job["conversation_id"])
        ).status_code == 200
        await client.post("/api/admin/logout", headers=headers, json={})
        await login(client)
        assert (
            await client.get("/api/admin/ai/history?id=" + job["conversation_id"])
        ).status_code == 400
        assert (await client.get("/api/admin/ai/events?id=" + job["job_id"])).status_code == 400


@pytest.mark.asyncio
async def test_legacy_revocation_is_enforced_by_mcp_gate(accounts, monkeypatch):
    from test_http import headers

    server, admin_id, _ = accounts
    monkeypatch.setenv("KB_LEGACY_BEARER", "1")
    async with server.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
        ) as client:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            assert (
                await client.post("/mcp", headers=headers("write-token"), json=request)
            ).status_code == 200
            server.store.revoke_key(
                server.store.identity(admin_id),
                server.store.keys(admin_id, company="acme-travel")[0]["id"],
            )
            assert (
                await client.post("/mcp", headers=headers("write-token"), json=request)
            ).status_code == 401
