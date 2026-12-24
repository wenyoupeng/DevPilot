import inspect
import json

import httpx
import pytest

from devpilot.ai import catalog, connection_test, magpie
from devpilot.ai.chat_completions import invoke_api
from devpilot.ai.providers import InferenceError, Router, settings
from test_models import queue, response_stream

_IMPORTED_FIXTURES = (queue,)

SCHEMA = {"type": "object", "required": ["markdown"]}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("http://127.0.0.1:3425", "http://127.0.0.1:3425"),
        ("http://127.0.0.1:3425/", "http://127.0.0.1:3425"),
        ("http://127.0.0.1:3425/v1", "http://127.0.0.1:3425"),
        ("http://127.0.0.1:3425/v1/", "http://127.0.0.1:3425"),
        ("https://localhost:3425", "https://localhost:3425"),
        ("http://[::1]:3425", "http://[::1]:3425"),
        ("http://127.0.0.99:1", "http://127.0.0.99:1"),
        ("http://127.0.0.1:3425/gateway/v1", "http://127.0.0.1:3425/gateway"),
        ("http://llm-gateway:3000", "http://llm-gateway:3000"),
        ("http://magpie:3425/v1", "http://magpie:3425"),
        ("https://magpie:3425", "https://magpie:3425"),
    ],
)
def test_magpie_base_normalization(value, expected):
    assert magpie.normalize_base(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "ftp://127.0.0.1",
        "http://example.com",
        "http://10.0.0.1",
        "http://192.168.1.1",
        "http://169.254.169.254/latest",
        "http://[::2]:3425",
        "http://user@127.0.0.1",
        "http://127.0.0.1:3425?token=x",
        "http://127.0.0.1:3425/#frag",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:3425/../etc",
        "x" * 300,
        "http://localhost.evil.com",
        "http://evil.com",
        "http://magpie.internal",
        "http://172.18.0.5",
        "http://3232235521",
        "http://0xc0a80001",
        "http://10",
        "http://2130706433",
    ],
)
def test_magpie_base_rejects_non_loopback_or_malformed(value):
    with pytest.raises(ValueError):
        magpie.normalize_base(value)


def test_magpie_settings_fields_and_key_minimum(queue):
    config = queue.settings(
        {
            "provider": "magpie",
            "magpie_api_key": "k",
            "magpie_model": "devin/swe-2-flash",
            "magpie_base_url": "http://127.0.0.1:3425/v1",
            "magpie_api_style": "anthropic",
        }
    )
    assert config["magpie_base_url"] == "http://127.0.0.1:3425" and config["magpie_key_configured"]
    assert config["magpie_key_hint"] != "k" and config["magpie_key_hint"].startswith("…")
    for bad in [
        {"magpie_api_style": "grpc"},
        {"magpie_base_url": "https://8.8.8.8"},
        {"magpie_base_url": "http://127.0.0.1:0"},
        {"magpie_model": "bad model"},
        {"provider": "magpie", "magpie_base_url": ""},
    ]:
        with pytest.raises(ValueError):
            settings(bad)


def test_magpie_openai_sse_schema_and_incremental_markdown(tmp_path):
    seen = []
    events = []

    def transport(request):
        body = json.loads(request.content)
        seen.append(body)
        assert str(request.url) == "http://127.0.0.1:3425/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer magpie"
        assert body["response_format"] == {"type": "json_object"}
        assert "thinking" not in body and "tools" not in body and body["stream"] is True
        assert "gateway-secret" not in request.content.decode()
        return httpx.Response(200, content=response_stream(json.dumps({"markdown": "你好，世界"})))

    result = invoke_api(
        "magpie",
        "devin/swe-2",
        "test",
        SCHEMA,
        lambda: False,
        lambda kind, payload: events.append(payload),
        api_key="magpie",
        base_url="http://127.0.0.1:3425",
        transport=httpx.MockTransport(transport),
    )
    assert result["markdown"] == "你好，世界" and "".join(e["text"] for e in events) == "你好，世界"
    assert len(seen) == 1


def test_magpie_response_format_rejected_retries_without_it(tmp_path):
    bodies = []

    def transport(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "response_format is not supported by this upstream"}},
            )
        return httpx.Response(200, content=response_stream(json.dumps({"markdown": "ok"})))

    result = invoke_api(
        "magpie",
        "devin/swe-2",
        "test",
        SCHEMA,
        lambda: False,
        lambda *_: None,
        api_key="magpie",
        base_url="http://127.0.0.1:3425",
        transport=httpx.MockTransport(transport),
    )
    assert result["markdown"] == "ok" and len(bodies) == 2
    assert "response_format" in bodies[0] and "response_format" not in bodies[1]


def anthropic_stream(text, stop="end_turn", final=True):
    frames = [
        "data: "
        + json.dumps({"type": "message_start", "message": {"model": "devin/swe-2"}})
        + "\n\n"
    ]
    frames.append("data: " + json.dumps({"type": "content_block_start", "index": 0}) + "\n\n")
    for chunk in (text[:10], text[10:]):
        if chunk:
            frames.append(
                "data: "
                + json.dumps(
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": chunk}}
                )
                + "\n\n"
            )
    frames.append("data: " + json.dumps({"type": "content_block_stop", "index": 0}) + "\n\n")
    frames.append(
        "data: " + json.dumps({"type": "message_delta", "delta": {"stop_reason": stop}}) + "\n\n"
    )
    if final:
        frames.append("data: " + json.dumps({"type": "message_stop"}) + "\n\n")
    return "".join(frames).encode()


def test_magpie_anthropic_sse_headers_schema_and_deltas(tmp_path):
    events = []

    def transport(request):
        body = json.loads(request.content)
        assert str(request.url) == "http://127.0.0.1:3425/v1/messages"
        assert (
            request.headers["x-api-key"] == "gateway-key"
            and request.headers["anthropic-version"] == "2023-06-01"
        )
        assert "authorization" not in request.headers
        assert (
            body["max_tokens"] == 8192 and body["stream"] is True and body["model"] == "devin/swe-2"
        )
        return httpx.Response(
            200, content=anthropic_stream(json.dumps({"markdown": "已完成"}, ensure_ascii=False))
        )

    result = invoke_api(
        "magpie",
        "devin/swe-2",
        "test",
        SCHEMA,
        lambda: False,
        lambda kind, payload: events.append(payload),
        api_key="gateway-key",
        base_url="http://127.0.0.1:3425",
        api_style="anthropic",
        transport=httpx.MockTransport(transport),
    )
    assert result == {"markdown": "已完成"} and "".join(e["text"] for e in events) == "已完成"


@pytest.mark.parametrize(
    "status,stop,final",
    [(401, "end_turn", True), (200, "max_tokens", True), (200, "end_turn", False)],
)
def test_magpie_anthropic_errors_and_truncation_rejected(tmp_path, status, stop, final):
    key = "synthetic-private-gateway-key"
    if status == 200:
        response = httpx.Response(200, content=anthropic_stream("{}", stop, final))
    else:
        response = httpx.Response(
            status, json={"error": {"type": "authentication_error", "message": "bad key " + key}}
        )
    with pytest.raises(InferenceError) as error:
        invoke_api(
            "magpie",
            "devin/swe-2",
            "test",
            SCHEMA,
            lambda: False,
            lambda *_: None,
            api_key=key,
            base_url="http://127.0.0.1:3425",
            api_style="anthropic",
            transport=httpx.MockTransport(lambda _: response),
        )
    assert key not in str(error.value)
    if status == 401:
        assert (
            error.value.code == "auth_failed"
            and error.value.provider_code == "authentication_error"
        )


@pytest.mark.parametrize("style", ["openai", "anthropic"])
def test_magpie_cancel_timeout_and_key_redaction(tmp_path, style):
    key = "synthetic-private-gateway-key"
    with pytest.raises(InferenceError, match="取消"):
        invoke_api(
            "magpie",
            "devin/swe-2",
            "test",
            SCHEMA,
            lambda: True,
            lambda *_: None,
            api_key=key,
            base_url="http://127.0.0.1:3425",
            api_style=style,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"data: {}\n\n")),
        )

    def timeout_transport(_):
        raise httpx.ReadTimeout("synthetic timeout")

    with pytest.raises(InferenceError) as error:
        invoke_api(
            "magpie",
            "devin/swe-2",
            "test",
            SCHEMA,
            lambda: False,
            lambda *_: None,
            api_key=key,
            base_url="http://127.0.0.1:3425",
            api_style=style,
            transport=httpx.MockTransport(timeout_transport),
        )
    assert error.value.code == "timeout"
    transport = httpx.MockTransport(
        lambda _: httpx.Response(401, json={"error": {"message": "invalid key " + key}})
    )
    with pytest.raises(InferenceError) as error:
        invoke_api(
            "magpie",
            "devin/swe-2",
            "test",
            SCHEMA,
            lambda: False,
            lambda *_: None,
            api_key=key,
            base_url="http://127.0.0.1:3425",
            api_style=style,
            transport=transport,
        )
    assert key not in str(error.value)


def test_magpie_connection_test_and_models_listing(queue, monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "GET":
            assert str(request.url) == "http://127.0.0.1:3425/v1/models"
            return httpx.Response(200, json={"data": [{"id": "devin/swe-2"}, {"id": "bad;model"}]})
        assert str(request.url).endswith(("/v1/chat/completions", "/v1/messages"))
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"content": [{"type": "text", "text": "OK"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    original = httpx.Client
    monkeypatch.setattr(
        connection_test.httpx,
        "Client",
        lambda **kw: original(**kw, transport=httpx.MockTransport(respond)),
    )
    result = connection_test.check(
        queue, "acme-travel", {"provider": "magpie", "operation": "models"}
    )
    assert result["ok"] and [m["id"] for m in result["models"]] == ["devin/swe-2"]
    result = connection_test.check(
        queue,
        "acme-travel",
        {"provider": "magpie", "operation": "test", "model": "devin/swe-2", "api_style": "openai"},
    )
    assert result["ok"] and requests[-1].headers["authorization"] == "Bearer test-magpie-key"
    result = connection_test.check(
        queue,
        "acme-travel",
        {
            "provider": "magpie",
            "operation": "test",
            "model": "devin/swe-2",
            "api_style": "anthropic",
        },
    )
    assert result["ok"] and requests[-1].headers["x-api-key"] == "test-magpie-key"
    with pytest.raises(ValueError):
        connection_test.check(
            queue, "acme-travel", {"provider": "magpie", "operation": "test", "model": "bad;model"}
        )
    with pytest.raises(ValueError):
        connection_test.check(
            queue,
            "acme-travel",
            {
                "provider": "magpie",
                "operation": "test",
                "model": "devin/swe-2",
                "base_url": "http://10.1.2.3",
            },
        )


def test_magpie_catalog_refresh_uses_saved_key(queue, monkeypatch):
    seen = []

    def respond(request):
        seen.append(request)
        assert str(request.url) == "http://127.0.0.1:3425/v1/models"
        assert request.headers["authorization"] == "Bearer test-magpie-key"
        return httpx.Response(
            200, json={"data": [{"id": "devin/swe-2"}, {"id": "devin/swe-2-flash"}]}
        )

    original = httpx.Client
    monkeypatch.setattr(
        catalog.httpx, "Client", lambda **kw: original(**kw, transport=httpx.MockTransport(respond))
    )
    catalog.refresh_models(queue)
    entry = queue.models()["magpie"]
    assert entry["error"] is None and [m["id"] for m in entry["models"]] == [
        "devin/swe-2",
        "devin/swe-2-flash",
    ]


def test_router_uses_snapshot_and_never_spawns_subprocess(queue):
    import devpilot.ai.catalog as model_catalog
    import devpilot.ai.chat_completions as transport
    import devpilot.ai.providers as providers

    for module in (providers, transport, model_catalog):
        assert "Popen" not in inspect.getsource(module)
    queue.settings({"provider": "magpie", "magpie_model": "devin/swe-2-flash", "retries": 0})
    submitted = queue.submit("alice", "ask", "test")
    queue.settings(
        {
            "provider": "deepseek",
            "deepseek_model": "later-model",
            "deepseek_api_key": "synthetic-later-key",
        }
    )
    job = queue.claim()
    snapshot = json.loads(job["config"])
    assert snapshot["provider"] == "magpie" and snapshot["magpie_model"] == "devin/swe-2-flash"
    assert submitted["config_revision"] != queue.settings()["config_revision"]
    calls = []

    def call(provider, model, *args, **kwargs):
        calls.append((provider, model, kwargs["base_url"], kwargs["api_style"], kwargs["api_key"]))
        return {"files": []}

    router = Router(queue, job, queue.directory, "policy", call=call)
    assert router("answer", {}) == {"files": []}
    assert calls == [
        ("magpie", "devin/swe-2-flash", "http://127.0.0.1:3425", "openai", "test-magpie-key")
    ]
    with queue.db() as db:
        assert not db.execute(
            "SELECT 1 FROM events WHERE job_id=? AND kind='fallback'", (job["id"],)
        ).fetchone()
