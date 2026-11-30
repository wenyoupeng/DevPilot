import json

import httpx
import pytest
from cryptography.fernet import Fernet

from devpilot.ai.chat_completions import invoke_api
from devpilot.ai.jobs import Jobs
from devpilot.ai.providers import InferenceError, Router, redact
from test_admin import ORIGIN, accounts, login
from test_http import service
from test_models import response_stream

_IMPORTED_FIXTURES = (accounts, service)


@pytest.fixture
def queue(tmp_path, monkeypatch):
    master = tmp_path / "master.key"
    master.write_bytes(Fernet.generate_key())
    master.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(master))
    monkeypatch.setenv("KB_AI_UNLIMITED_OWNERS", "alice")
    return Jobs(tmp_path / "queue")


def test_separate_provider_company_keys_snapshot_and_rotation(queue):
    deepseek = queue.settings(
        {"provider": "deepseek", "deepseek_api_key": "synthetic-deepseek-key"}
    )
    config = queue.settings(
        {
            "provider": "zhipu",
            "zhipu_model": "glm-4.7-flash",
            "zhipu_api_key": "synthetic-zhipu-key",
        }
    )
    assert config["deepseek_key_configured"] and config["zhipu_key_configured"]
    assert config["credential_revision"] == config["zhipu_credential_revision"]
    assert queue.api_key(deepseek["credential_revision"]) == "synthetic-deepseek-key"
    for company, provider in [("acme-travel", "deepseek"), ("personal", "zhipu")]:
        with pytest.raises(ValueError):
            queue.api_key(config["credential_revision"], company, provider)
    queued = queue.submit("alice", "ask", "test")
    job = queue.claim()
    snapshot = json.loads(job["config"])
    assert (
        queued["provider"] == "zhipu"
        and snapshot["credential_revision"] == config["credential_revision"]
    )
    assert (
        b"synthetic-zhipu-key" not in queue.path.read_bytes()
        and "synthetic-zhipu-key" not in json.dumps(config)
    )
    newer = queue.settings({"zhipu_api_key": "synthetic-zhipu-replacement"})
    assert newer["config_revision"] != config["config_revision"]
    with pytest.raises(ValueError, match="更换"):
        queue.api_key(snapshot["credential_revision"], provider="zhipu")
    with pytest.raises(ValueError):
        queue.settings({"clear_zhipu_key": True})
    assert queue.settings()["zhipu_key_configured"]  # Failed clears roll back atomically.
    queue.settings({"provider": "deepseek", "clear_zhipu_key": True})
    assert (
        not queue.settings()["zhipu_key_configured"] and queue.settings()["deepseek_key_configured"]
    )


@pytest.mark.parametrize(
    "kind,extra",
    [
        ("ask", {}),
        ("daily", {"start_date": "2026-10-26", "end_date": "2026-10-26", "work_notes": "测试日报"}),
        ("ask", {"source": "eval"}),
    ],
)
def test_every_job_uses_selected_model_and_correct_secret(queue, kind, extra):
    queue.settings(
        {
            "provider": "zhipu",
            "zhipu_model": "glm-4.7",
            "zhipu_api_key": "synthetic-glm-key",
            "retries": 0,
        }
    )
    queue.submit("alice", kind, "test", **extra)
    job = queue.claim()
    calls = []

    def call(provider, model, *args, **kwargs):
        calls.append((provider, model, kwargs["api_key"]))
        return {"files": []}

    router = Router(queue, job, queue.directory, "policy", call=call)
    router("select", {"properties": {"files": {}}})
    router("answer", {})
    assert calls == [("zhipu", "glm-4.7", "synthetic-glm-key")] * 2
    assert "synthetic-glm-key" not in json.dumps(router.attempts)


def test_internal_inference_uses_same_company_setting_without_worker_changes(queue):
    config = queue.settings(
        {"provider": "zhipu", "zhipu_api_key": "synthetic-inbox-key"}, "personal"
    )
    with queue.db() as db:
        snapshot = Jobs._settings(db, "personal")

    class InternalJobs:
        def cancelled(self, _):
            return False

        def event(self, *_):
            pass

        def __getattr__(self, name):
            return getattr(queue, name)

    calls = []

    def call(provider, model, *args, **kwargs):
        calls.append((provider, kwargs["api_key"]))
        return {"verdict": "推荐"}

    router = Router(
        InternalJobs(),
        {"id": "inbox-test", "company": "personal", "config": json.dumps(snapshot)},
        queue.directory,
        "policy",
        call=call,
    )
    assert router.credential_revision == config["credential_revision"]
    assert router("test", {}) == {"verdict": "推荐"} and calls == [("zhipu", "synthetic-inbox-key")]


def test_official_sse_handles_split_utf8_and_schema(tmp_path):
    events = []

    class Split(httpx.SyncByteStream):
        def __iter__(self):
            for byte in response_stream(json.dumps({"markdown": "连接正常"}, ensure_ascii=False)):
                yield bytes([byte])

    def transport(request):
        payload = json.loads(request.content)
        assert request.url == httpx.URL("https://open.bigmodel.cn/api/paas/v4/chat/completions")
        assert request.headers["authorization"] == "Bearer synthetic-live-key"
        assert "synthetic-live-key" not in request.content.decode() and "tools" not in payload
        assert payload["response_format"] == {"type": "json_object"} and payload["thinking"] == {
            "type": "disabled"
        }
        return httpx.Response(200, stream=Split())

    result = invoke_api(
        "zhipu",
        "glm-4.7-flash",
        "test",
        {"type": "object", "required": ["markdown"]},
        lambda: False,
        lambda _, v: events.append(v),
        api_key="synthetic-live-key",
        transport=httpx.MockTransport(transport),
    )
    assert result == {"markdown": "连接正常"} and "".join(v["text"] for v in events) == "连接正常"


@pytest.mark.parametrize(
    "status,business,expected,retryable",
    [
        (401, "1000", "auth_failed", False),
        (429, "1113", "quota_exhausted", False),
        (429, "1308", "quota_exhausted", False),
        (429, "1309", "quota_exhausted", False),
        (429, "1311", "model_unavailable", False),
        (429, "1313", "fair_usage_restricted", False),
        (429, "1315", "model_unavailable", False),
        (429, "1302", "rate_limited", True),
        (400, "1211", "model_unavailable", False),
        (503, "1200", "network", True),
    ],
)
def test_official_business_errors_are_classified_without_secret(
    tmp_path, status, business, expected, retryable
):
    secret = "synthetic-private-glm-key"
    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            status,
            json={"error": {"code": business, "message": secret}},
            headers={"retry-after": "3"},
        )
    )
    with pytest.raises(InferenceError) as error:
        invoke_api(
            "zhipu",
            "glm-4.7-flash",
            "test",
            {},
            lambda: False,
            lambda *_: None,
            api_key=secret,
            transport=transport,
        )
    assert error.value.code == expected and error.value.retryable == retryable
    assert error.value.provider_code == business and secret not in json.dumps(error.value.public())
    assert error.value.retry_after == 3


@pytest.mark.parametrize(
    "business,expected,retryable",
    [
        ("1302", "rate_limited", True),
        ("1305", "rate_limited", True),
        ("1313", "fair_usage_restricted", False),
        ("1000", "auth_failed", False),
        ("1113", "quota_exhausted", False),
    ],
)
def test_sse_business_codes_are_classified_independently_of_http_200(
    tmp_path, business, expected, retryable
):
    raw = (
        "data: " + json.dumps({"error": {"code": business, "message": "upstream failure"}}) + "\n\n"
    ).encode()
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=raw))
    with pytest.raises(InferenceError) as error:
        invoke_api(
            "zhipu",
            "glm-4.7-flash",
            "test",
            {},
            lambda: False,
            lambda *_: None,
            api_key="synthetic-glm-key",
            transport=transport,
        )
    assert (
        error.value.code == expected
        and error.value.retryable == retryable
        and error.value.provider_code == business
    )


def test_router_preserves_fair_usage_code_and_does_not_retry(queue):
    from devpilot.ai.chat_completions import response_error

    queue.settings({"provider": "zhipu", "zhipu_api_key": "synthetic-glm-key", "retries": 2})
    queue.submit("alice", "ask", "test")
    job = queue.claim()
    calls = []

    def call(*args, **kwargs):
        calls.append(1)
        raise response_error(
            "zhipu",
            429,
            json.dumps({"error": {"code": "1313", "message": "restricted"}}),
            "synthetic-glm-key",
        )

    with pytest.raises(InferenceError) as error:
        Router(queue, job, queue.directory, "policy", call=call)("answer", {})
    assert (
        calls == [1] and error.value.code == "fair_usage_restricted" and not error.value.retryable
    )
    assert error.value.provider_code == "1313"


@pytest.mark.parametrize("finish,done", [("length", True), ("stop", False)])
def test_truncation_is_not_accepted(tmp_path, finish, done):
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, content=response_stream("{}", finish, done))
    )
    with pytest.raises(InferenceError):
        invoke_api(
            "zhipu",
            "glm-4.7-flash",
            "test",
            {},
            lambda: False,
            lambda *_: None,
            api_key="synthetic-glm-key",
            transport=transport,
        )


def test_catalog_is_truthfully_documented_not_an_account_permission_list(
    queue, tmp_path, monkeypatch
):
    from devpilot.ai import catalog

    monkeypatch.setattr(catalog, "fetch_models", lambda *a, **k: [{"id": "synthetic-model"}])
    catalog.refresh_models(queue, "personal")
    result = queue.models("personal")["zhipu"]
    assert result["source"] == "official_docs" and result["error"] is None
    assert any(m["id"] == "glm-4.7-flash" for m in result["models"])
    assert queue.models()["magpie"]["models"]  # magpie 目录是部署级全局配置，跨公司共享
    assert not {
        k: v for k, v in queue.models().items() if k != "magpie"
    }  # No cross-company catalog leak.


def test_deepseek_catalog_uses_deepseek_secret_while_zhipu_is_selected(
    queue, tmp_path, monkeypatch
):
    from devpilot.ai import catalog

    queue.settings(
        {
            "provider": "zhipu",
            "zhipu_api_key": "synthetic-glm-key",
            "deepseek_api_key": "synthetic-ds-key",
            "clear_magpie_key": True,
        }
    )
    original = httpx.Client

    def respond(request):
        assert request.url == httpx.URL("https://api.deepseek.com/models")
        assert request.headers["authorization"] == "Bearer synthetic-ds-key"
        return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})

    monkeypatch.setattr(
        catalog.httpx, "Client", lambda **kw: original(**kw, transport=httpx.MockTransport(respond))
    )
    catalog.refresh_models(queue)
    assert queue.models()["deepseek"]["error"] is None


@pytest.mark.asyncio
async def test_admin_can_configure_zhipu_and_clear_independently(accounts, tmp_path, monkeypatch):
    master = tmp_path / "master"
    master.write_bytes(Fernet.generate_key())
    master.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(master))
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        signed = await login(client, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]}
        assert (
            await client.post("/api/admin/ai/settings", headers=headers, json={"provider": "zhipu"})
        ).status_code == 403
        signed = await login(client, "qa_platform")
        headers["X-CSRF-Token"] = signed.json()["csrf"]
        headers["X-Knowledge-Path"] = "acme-travel"
        data = {
            "provider": "zhipu",
            "zhipu_api_key": "synthetic-web-glm-key",
            "deepseek_api_key": "synthetic-web-ds-key",
        }
        response = await client.post("/api/admin/ai/settings", headers=headers, json=data)
        assert response.status_code == 200, response.text
        assert (
            response.json()["zhipu_key_configured"] and response.json()["deepseek_key_configured"]
        )
        assert (
            "synthetic-web-" not in response.text
            and "synthetic-web-"
            not in (await client.get("/api/admin/ai/settings?knowledge_path=acme-travel")).text
        )
        assert (
            await client.post(
                "/api/admin/ai/settings",
                headers=headers,
                json={"provider": "deepseek", "clear_zhipu_key": True},
            )
        ).status_code == 200
        assert not (await client.get("/api/admin/ai/settings?knowledge_path=acme-travel")).json()[
            "zhipu_key_configured"
        ]


def test_redact_zhipu_key_format():
    sample = "a" * 32 + "." + "Z" * 16
    assert sample not in redact("upstream diagnostic " + sample)
