import json
import socket

import httpx
import pytest

from devpilot.ai import connection_test, custom_endpoint
from devpilot.ai.chat_completions import invoke_api
from devpilot.ai.providers import Router
from test_admin import accounts
from test_http import service
from test_models import queue, response_stream

_IMPORTED_FIXTURES = (accounts, service, queue)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "https" + "://" + "user:pass@example.com/v1",
        "https://127.0.0.1/v1",
        "https://example.com/v1?key=secret",
        "https://example.com/v1/../private",
        "https://example.com/v1#fragment",
    ],
)
def test_invalid_custom_base(url):
    with pytest.raises(ValueError):
        custom_endpoint.normalize_base(url)


def test_dns_must_be_public_and_ip_is_pinned(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    url, host, sni = custom_endpoint.pinned_endpoint(
        "https://api.example.com/v1/", "chat/completions"
    )
    assert (url, host, sni) == (
        "https://93.184.216.34/v1/chat/completions",
        "api.example.com",
        "api.example.com",
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError):
        custom_endpoint.pinned_endpoint("https://api.example.com/v1", "models")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443)),
        ],
    )
    with pytest.raises(ValueError):
        custom_endpoint.pinned_endpoint("https://api.example.com/v1", "models")


def test_custom_connection_and_inference_use_pinned_host(monkeypatch, tmp_path):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    seen = []

    def respond(req):
        seen.append(req)
        assert req.headers["host"] == "api.example.com"
        assert req.extensions["sni_hostname"] == "api.example.com"
        assert req.url.host == "93.184.216.34"
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "org/Model-1", "name": "untrusted name"}]}
            )
        body = json.loads(req.content)
        if body["stream"]:
            assert "thinking" not in body and "response_format" not in body
            return httpx.Response(200, content=response_stream(json.dumps({"markdown": "ok"})))
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    original = httpx.Client
    monkeypatch.setattr(
        connection_test.httpx,
        "Client",
        lambda **kw: original(**dict(kw, transport=httpx.MockTransport(respond))),
    )
    body = {
        "provider": "custom",
        "base_url": "https://api.example.com/v1",
        "api_key": "synthetic-custom-key",
        "operation": "models",
    }
    assert connection_test.check(None, "company", body)["models"] == [
        {"id": "org/Model-1", "name": "org/Model-1"}
    ]
    body.update(operation="test", model="org/Model-1")
    assert connection_test.check(None, "company", body)["ok"]
    result = invoke_api(
        "custom",
        "org/Model-1",
        "test",
        {"type": "object", "required": ["markdown"]},
        lambda: False,
        lambda *_: None,
        api_key="synthetic-custom-key",
        base_url="https://api.example.com/v1",
    )
    assert result["markdown"] == "ok" and len(seen) == 3


def test_custom_config_company_secret_snapshot_and_router(queue):
    data = {
        "provider": "custom",
        "custom_base_url": "https://api.example.com/v1/",
        "custom_model": "org/Model-1",
        "custom_api_key": "synthetic-custom-key",
        "retries": 0,
    }
    config = queue.settings(data, "personal")
    assert (
        config["custom_base_url"] == "https://api.example.com/v1"
        and config["custom_key_configured"]
    )
    assert "synthetic-custom-key" not in json.dumps(config)
    assert not queue.settings(company="其他公司")["custom_key_configured"]
    queue.submit("alice", "ask", "test", company="personal")
    job = queue.claim()
    calls = []

    def call(provider, model, *args, **kwargs):
        calls.append((provider, model, kwargs["base_url"], kwargs["api_key"]))
        return {"files": []}

    router = Router(queue, job, queue.directory, "policy", call=call)
    assert router("test", {"properties": {"files": {}}}) == {"files": []}
    assert calls == [
        ("custom", "org/Model-1", "https://api.example.com/v1", "synthetic-custom-key")
    ]
    queue.settings({"custom_api_key": "synthetic-new-key"}, "personal")
    with pytest.raises(ValueError):
        queue.api_key(config["credential_revision"], "personal", "custom")


@pytest.mark.asyncio
async def test_admin_can_configure_and_test_custom(accounts, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    from test_admin import ORIGIN, login

    keyfile = tmp_path / "master.key"
    keyfile.write_bytes(Fernet.generate_key())
    keyfile.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(keyfile))
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    original = httpx.Client

    def respond(req):
        assert req.headers["authorization"] == "Bearer " + "synthetic-web-custom-key"
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(
        connection_test.httpx,
        "Client",
        lambda **kw: original(**dict(kw, transport=httpx.MockTransport(respond))),
    )
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        signed = await login(client, "qa_platform")
        headers = {
            "Origin": ORIGIN,
            "X-CSRF-Token": signed.json()["csrf"],
            "X-Knowledge-Path": "acme-travel",
        }
        body = {
            "provider": "custom",
            "custom_base_url": "https://api.example.com/v1",
            "custom_model": "glm-5.3",
            "custom_api_key": "synthetic-web-custom-key",
        }
        saved = await client.post("/api/admin/ai/settings", headers=headers, json=body)
        assert (
            saved.status_code == 200
            and saved.json()["custom_key_configured"]
            and "synthetic-web-custom-key" not in saved.text
        )
        tested = await client.post(
            "/api/admin/ai/connection",
            headers=headers,
            json={
                "provider": "custom",
                "operation": "test",
                "model": "glm-5.3",
                "base_url": "https://api.example.com/v1",
            },
        )
        assert (
            tested.status_code == 200
            and tested.json()["ok"]
            and "synthetic-web-custom-key" not in tested.text
        )
