import json

import httpx
import pytest
from cryptography.fernet import Fernet

from devpilot.ai.catalog import model_rows
from devpilot.ai.deepseek import invoke_deepseek
from devpilot.ai.jobs import Jobs
from devpilot.ai.providers import InferenceError, Router
from test_admin import ORIGIN, login


@pytest.fixture
def queue(tmp_path, monkeypatch):
    key = tmp_path / "master.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(key))
    monkeypatch.setenv("KB_AI_UNLIMITED_OWNERS", "alice")
    return Jobs(tmp_path / "queue")


def test_secret_encrypted_not_in_snapshot_and_rotation_revokes(queue):
    secret = "synthetic-test-key-for-deepseek"
    config = queue.settings(
        {"provider": "deepseek", "deepseek_model": "deepseek-flash", "deepseek_api_key": secret}
    )
    assert config["deepseek_key_configured"] and secret not in json.dumps(config)
    job = queue.submit(
        "alice", "ask", "test", source="eval", expected_config_revision=config["config_revision"]
    )
    row = queue.claim()
    snapshot = json.loads(row["config"])
    assert secret not in row["config"] and secret.encode() not in queue.path.read_bytes()
    assert queue.api_key(snapshot["credential_revision"]) == secret
    assert (
        job["model"] == "deepseek-flash"
        and queue.result("alice", job["job_id"])["provider"] == "deepseek"
    )
    newer = queue.settings({"deepseek_api_key": "synthetic-replacement-key"})
    assert newer["config_revision"] != config["config_revision"]
    with pytest.raises(ValueError, match="更换"):
        queue.api_key(snapshot["credential_revision"])
    with pytest.raises(ValueError, match="变化"):
        queue.submit(
            "alice",
            "ask",
            "test",
            source="eval",
            expected_config_revision=config["config_revision"],
        )
    cleared = queue.settings(
        {"provider": "magpie", "magpie_api_key": "m", "clear_deepseek_key": True}
    )
    assert not cleared["deepseek_key_configured"]


@pytest.mark.parametrize("provider", ["magpie", "deepseek", "zhipu"])
def test_explicit_provider_model_used_at_all_stages(queue, provider):
    values = {
        "provider": provider,
        "fallback_enabled": False,
        "retries": 0,
        "magpie_model": "my-magpie",
        "zhipu_model": "my-zhipu",
        "deepseek_model": "my-deepseek",
        provider + "_api_key": "synthetic-key-for-" + provider,
    }
    queue.settings(values)
    queue.submit("alice", "ask", "test")
    job = queue.claim()
    calls = []

    def call(engine, model, *args, **kwargs):
        calls.append((engine, model))
        return {"files": []}

    router = Router(queue, job, queue.directory, "policy", call=call)
    router("select", {"properties": {"files": {}}})
    router("answer", {})
    assert calls == [(provider, "my-" + provider)] * 2


def test_strict_choice_does_not_fall_back(queue):
    queue.settings(
        {"provider": "magpie", "magpie_api_key": "m", "fallback_enabled": False, "retries": 0}
    )
    queue.submit("alice", "ask", "test")
    job = queue.claim()
    calls = []

    def fail(provider, *args, **kwargs):
        calls.append(provider)
        raise InferenceError("quota exhausted", provider)

    with pytest.raises(InferenceError):
        Router(queue, job, queue.directory, "policy", call=fail)("answer", {})
    assert calls == ["magpie"]


def test_configuration_snapshot_and_compare_and_swap(queue):
    old = queue.settings()
    queue.submit("alice", "ask", "test")
    queue.settings(
        {
            "provider": "deepseek",
            "deepseek_api_key": "synthetic-deepseek-key",
            "deepseek_model": "another-model",
            "expected_config_revision": old["config_revision"],
        }
    )
    with pytest.raises(ValueError, match="刷新"):
        queue.settings({"provider": "magpie", "expected_config_revision": old["config_revision"]})
    job = queue.claim()
    assert json.loads(job["config"])["provider"] == "magpie"
    for bad in [
        {"provider": "shell"},
        {"provider": "codex"},
        {"provider": "devin"},
        {"codex_model": "x"},
        {"devin_model": "x"},
        {"deepseek_model": "bad;curl"},
        {"provider": "zhipu"},
        {"magpie_base_url": "https://example.com"},
    ]:
        with pytest.raises(ValueError):
            queue.settings(bad)


def test_legacy_codex_devin_settings_read_as_magpie(queue):
    with queue.db() as db:
        db.execute(
            "UPDATE company_settings SET value=? WHERE company='acme-travel'",
            (
                json.dumps(
                    {
                        "provider": "codex",
                        "codex_model": "gpt-6-luna",
                        "devin_model": "swe-2-high",
                        "retries": 1,
                    }
                ),
            ),
        )
    config = queue.settings()
    assert (
        config["provider"] == "magpie"
        and "codex_model" not in config
        and "devin_model" not in config
    )
    assert config["retries"] == 1
    # A historical job snapshot with a CLI provider also routes to magpie.
    submitted = queue.submit("alice", "ask", "test")
    with queue.db() as db:
        db.execute(
            "UPDATE jobs SET config=? WHERE id=?",
            (json.dumps({"provider": "devin", "devin_model": "swe-2-high"}), submitted["job_id"]),
        )
    assert queue.result("alice", submitted["job_id"])["provider"] == "magpie"
    job = queue.claim()
    router = Router(queue, job, queue.directory, "policy", call=lambda *a, **k: {"files": []})
    assert router.provider == "magpie" and router.config["magpie_model"] == "devin/swe-2"


def response_stream(content, finish="stop", done=True):
    frames = []
    for chunk in (content[:12], content[12:]):
        frames.append(
            "data: "
            + json.dumps({"choices": [{"delta": {"content": chunk}, "finish_reason": None}]})
            + "\n\n"
        )
    frames.append(
        "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}) + "\n\n"
    )
    if done:
        frames.append("data: [DONE]\n\n")
    return "".join(frames).encode()


def test_deepseek_stream_json_and_no_tool_or_key_in_content(tmp_path):
    seen = []
    events = []

    def transport(request):
        body = json.loads(request.content)
        seen.append(body)
        assert request.url == httpx.URL("https://api.deepseek.com/chat/completions")
        assert "synthetic-test-key" not in request.content.decode() and "tools" not in body
        return httpx.Response(200, content=response_stream(json.dumps({"markdown": "你好，世界"})))

    result = invoke_deepseek(
        "deepseek",
        "deepseek-flash",
        "test",
        {"type": "object", "required": ["markdown"]},
        lambda: False,
        lambda kind, payload: events.append(payload),
        api_key="synthetic-test-key",
        transport=httpx.MockTransport(transport),
    )
    assert result["markdown"] == "你好，世界" and "".join(e["text"] for e in events) == "你好，世界"
    assert seen[0]["thinking"] == {"type": "disabled"} and seen[0]["response_format"] == {
        "type": "json_object"
    }


@pytest.mark.parametrize(
    "status,finish,done",
    [(401, "stop", True), (429, "stop", True), (200, "length", True), (200, "stop", False)],
)
def test_deepseek_errors_do_not_leak_key(tmp_path, status, finish, done):
    key = "synthetic-private-key"
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            status, content=response_stream("{}", finish, done) if status == 200 else key.encode()
        )
    )
    with pytest.raises(InferenceError) as error:
        invoke_deepseek(
            "deepseek",
            "model",
            "test",
            {},
            lambda: False,
            lambda *_: None,
            api_key=key,
            transport=transport,
        )
    assert key not in str(error.value)
    if status == 401:
        assert error.value.code == "auth_failed"
    if status == 429:
        assert error.value.code == "rate_limited"


def test_model_catalog_whitelist():
    assert model_rows(
        [
            {"id": "gpt-6-luna", "name": "Luna"},
            {"id": "bad;curl"},
            {"id": "valid", "secret": "never-export"},
        ]
    ) == [{"id": "gpt-6-luna", "name": "Luna"}, {"id": "valid", "name": "valid"}]


def test_connection_uses_unsaved_or_company_key_and_never_saves(monkeypatch):
    from devpilot.ai import connection_test

    company = "personal"
    saved = "synthetic-saved-key"
    fresh = "synthetic-unsaved-key"

    class FakeJobs:
        def settings(self, company):
            return {
                "deepseek_key_configured": company == "personal",
                "deepseek_credential_revision": "revision",
            }

        def api_key(self, revision, company, provider):
            assert (revision, company, provider) == ("revision", "personal", "deepseek")
            return saved

    queue = FakeJobs()
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "deepseek-chat"}, {"id": "bad;model"}]}
            )
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    original = httpx.Client
    monkeypatch.setattr(
        connection_test.httpx,
        "Client",
        lambda **kw: original(**kw, transport=httpx.MockTransport(respond)),
    )
    result = connection_test.check(
        queue,
        company,
        {"provider": "deepseek", "operation": "test", "model": "deepseek-chat", "api_key": fresh},
    )
    assert result["ok"] and requests[-1].headers["authorization"] == "Bearer " + fresh
    result = connection_test.check(
        queue, company, {"provider": "deepseek", "operation": "models", "api_key": ""}
    )
    assert result["models"] == [{"id": "deepseek-chat", "name": "deepseek-chat"}]
    assert requests[-1].headers["authorization"] == "Bearer " + saved
    with pytest.raises(ValueError):
        connection_test.check(
            queue,
            "另一公司",
            {"provider": "deepseek", "operation": "test", "model": "deepseek-chat"},
        )


def test_connection_errors_do_not_expose_key(monkeypatch):
    from devpilot.ai import connection_test

    key = "synthetic-private-key"
    original = httpx.Client
    monkeypatch.setattr(
        connection_test.httpx,
        "Client",
        lambda **kw: original(
            **kw, transport=httpx.MockTransport(lambda request: httpx.Response(401, text=key))
        ),
    )
    result = connection_test.check(
        None,
        "personal",
        {"provider": "zhipu", "operation": "test", "model": "glm-4.7-flash", "api_key": key},
    )
    assert (
        not result["ok"]
        and "401" in result["message"]
        and "标准 API Key" in result["message"]
        and key not in json.dumps(result)
    )
    with pytest.raises(ValueError):
        connection_test.check(
            None,
            "personal",
            {"provider": "zhipu", "operation": "test", "model": "bad;model", "api_key": key},
        )


def test_idempotent_submit_preserves_model_snapshot(queue):
    queue.settings(
        {
            "provider": "deepseek",
            "deepseek_model": "chosen-model",
            "deepseek_api_key": "synthetic-key",
        }
    )
    first = queue.submit("alice", "ask", "test", request_id="retry-same-request")
    queue.settings({"provider": "magpie", "magpie_api_key": "m"})
    again = queue.submit("alice", "ask", "test", request_id="retry-same-request")
    assert again["job_id"] == first["job_id"]
    assert (again["provider"], again["model"], again["config_revision"]) == (
        "deepseek",
        "chosen-model",
        first["config_revision"],
    )


@pytest.mark.asyncio
async def test_model_settings_admin_only_key_never_returned(accounts, tmp_path, monkeypatch):
    key = tmp_path / "master.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(key))
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        signed = await login(client, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]}
        assert (await client.get("/api/admin/ai/models")).status_code == 403
        assert (
            await client.post(
                "/api/admin/ai/connection", headers=headers, json={"provider": "deepseek"}
            )
        ).status_code == 403
        assert (
            await client.post(
                "/api/admin/ai/settings", headers=headers, json={"provider": "magpie"}
            )
        ).status_code == 403
        signed = await login(client, "qa_platform")
        headers["X-CSRF-Token"] = signed.json()["csrf"]
        headers["X-Knowledge-Path"] = "acme-travel"
        secret = "synthetic-web-deepseek-key"
        r = await client.post(
            "/api/admin/ai/settings",
            headers=headers,
            json={"provider": "deepseek", "deepseek_api_key": secret},
        )
        assert r.status_code == 200, r.text
        assert r.json()["deepseek_key_configured"] and secret not in r.text
        assert (
            secret
            not in (await client.get("/api/admin/ai/settings?knowledge_path=acme-travel")).text
        )
        assert (await client.get("/admin/models.js")).status_code == 200


@pytest.mark.asyncio
async def test_magpie_whitelist_http_flow(accounts, tmp_path, monkeypatch):
    key = tmp_path / "master.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(key))
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        admin = await login(client, "qa_platform")
        ah = {
            "Origin": ORIGIN,
            "X-CSRF-Token": admin.json()["csrf"],
            "X-Knowledge-Path": "acme-travel",
        }
        r = await client.post(
            "/api/admin/ai/settings",
            headers=ah,
            json={
                "provider": "magpie",
                "magpie_api_key": "synthetic-magpie",
                "magpie_models": ["devin/swe-2", "devin/swe-2-flash"],
                "magpie_model": "devin/swe-2-flash",
            },
        )
        assert r.status_code == 200, r.text
        assert (
            r.json()["magpie_models"] == ["devin/swe-2", "devin/swe-2-flash"]
            and r.json()["magpie_model"] == "devin/swe-2-flash"
        )
        assert "synthetic-magpie" not in r.text
        # 普通成员也能读取本公司启用列表（用于发送按钮旁的模型选择）。
        viewer = await login(client, "qa_viewer")
        vh = {
            "Origin": ORIGIN,
            "X-CSRF-Token": viewer.json()["csrf"],
            "X-Knowledge-Path": ah["X-Knowledge-Path"],
        }
        enabled = (await client.get("/api/admin/ai/enabled-models", headers=vh)).json()
        assert enabled["default"] == "devin/swe-2-flash" and [
            m["id"] for m in enabled["models"]
        ] == [
            "devin/swe-2",
            "devin/swe-2-flash",
        ]
        assert "synthetic-magpie" not in json.dumps(enabled)
        for body, ok in [
            ({"kind": "ask", "question": "模型白名单", "model": "devin/swe-2"}, 200),
            ({"kind": "ask", "question": "模型白名单"}, 200),
            ({"kind": "ask", "question": "模型白名单", "model": "not-in-whitelist"}, 400),
        ]:
            r = await client.post("/api/admin/ai/jobs", headers=vh, json=body)
            assert r.status_code == ok, (r.status_code, r.text)
        assert (
            await client.post(
                "/api/admin/ai/jobs",
                headers=vh,
                json={"kind": "ask", "question": "x", "model": "bad;model"},
            )
        ).status_code == 400
        # 另一公司看不到本公司白名单。
        from urllib.parse import quote

        with server.store.db() as db:
            db.execute("INSERT OR IGNORE INTO companies(name,projects) VALUES('隔离公司','{}')")
        await login(client, "qa_platform")
        other = await client.get(
            "/api/admin/ai/enabled-models", headers={**ah, "X-Knowledge-Path": quote("隔离公司")}
        )
        assert other.status_code == 200, other.text
        assert [m["id"] for m in other.json()["models"]] == ["devin/swe-2"]
