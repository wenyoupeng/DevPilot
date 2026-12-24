"""部署级 LLM 网关推理入口：配置后 embedding/rerank 经网关代理，进程零密钥。"""

import pytest

from devpilot.knowledge import vectors


@pytest.fixture()
def gateway_env(monkeypatch):
    monkeypatch.setenv("KB_GATEWAY_BASE_URL", "http://llm-gateway:3000/v1")
    monkeypatch.setenv("KB_GATEWAY_API_KEY", "sk-internal-token")
    return vectors


def test_gateway_endpoint_unset(monkeypatch):
    monkeypatch.delenv("KB_GATEWAY_BASE_URL", raising=False)
    monkeypatch.delenv("KB_GATEWAY_API_KEY", raising=False)
    assert vectors.gateway_endpoint() == ("", "")


def test_gateway_endpoint_partial_unset(monkeypatch):
    monkeypatch.setenv("KB_GATEWAY_BASE_URL", "http://llm-gateway:3000/v1")
    monkeypatch.delenv("KB_GATEWAY_API_KEY", raising=False)
    assert vectors.gateway_endpoint() == ("", "")


def test_gateway_endpoint_set(gateway_env):
    base, token = vectors.gateway_endpoint()
    assert base == "http://llm-gateway:3000/v1"
    assert token == "sk-internal-token"


def test_embed_routes_through_gateway(gateway_env, monkeypatch):
    calls = {}

    def fake_post(url, payload, key, timeout):
        calls.update(url=url, key=key, model=payload["model"])
        return {
            "data": [
                {"index": i, "embedding": [0.1] * vectors.DIM} for i in range(len(payload["input"]))
            ]
        }

    monkeypatch.setattr(vectors, "_post", fake_post)
    out = vectors.embed_texts("ignored-company-key", ["你好", "世界"])
    assert len(out) == 2
    assert calls["url"] == "http://llm-gateway:3000/v1/embeddings"
    assert calls["key"] == "sk-internal-token"


def test_embed_direct_without_gateway(monkeypatch):
    monkeypatch.delenv("KB_GATEWAY_BASE_URL", raising=False)
    monkeypatch.delenv("KB_GATEWAY_API_KEY", raising=False)
    calls = {}

    def fake_post(url, payload, key, timeout):
        calls.update(url=url, key=key)
        return {"data": [{"index": 0, "embedding": [0.1] * vectors.DIM}]}

    monkeypatch.setattr(vectors, "_post", fake_post)
    vectors.embed_texts("company-bailian-key", ["你好"])
    assert calls["url"] == vectors.EMBED_URL
    assert calls["key"] == "company-bailian-key"


def test_rerank_gateway_uses_openai_style_payload(gateway_env, monkeypatch):
    calls = {}

    def fake_post(url, payload, key, timeout):
        calls.update(url=url, payload=payload, key=key)
        return {
            "results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]
        }

    monkeypatch.setattr(vectors, "_post", fake_post)
    scores = vectors.rerank_texts("ignored", "查询", ["文档A", "文档B"])
    assert calls["url"] == "http://llm-gateway:3000/v1/rerank"
    assert calls["key"] == "sk-internal-token"
    assert calls["payload"]["query"] == "查询"
    assert calls["payload"]["documents"] == ["文档A", "文档B"]
    assert "input" not in calls["payload"]
    assert scores == [0.1, 0.9]


def test_rerank_direct_uses_dashscope_native_payload(monkeypatch):
    monkeypatch.delenv("KB_GATEWAY_BASE_URL", raising=False)
    monkeypatch.delenv("KB_GATEWAY_API_KEY", raising=False)
    calls = {}

    def fake_post(url, payload, key, timeout):
        calls.update(url=url, payload=payload, key=key)
        return {"output": {"results": [{"index": 0, "relevance_score": 0.7}]}}

    monkeypatch.setattr(vectors, "_post", fake_post)
    scores = vectors.rerank_texts("bailian-key", "查询", ["文档A"])
    assert calls["url"] == vectors.RERANK_URL
    assert calls["payload"]["input"]["query"] == "查询"
    assert scores == [0.7]


def test_embed_query_available_via_gateway_without_company_key(gateway_env, monkeypatch):
    monkeypatch.setattr(vectors, "bailian_key", lambda company: "")
    monkeypatch.setattr(vectors, "embed_texts", lambda key, texts, timeout: [[0.2] * vectors.DIM])
    vec = vectors.embed_query("任何公司", "查询")
    assert len(vec) == vectors.DIM


def test_embed_query_unavailable_without_key_or_gateway(monkeypatch):
    monkeypatch.delenv("KB_GATEWAY_BASE_URL", raising=False)
    monkeypatch.delenv("KB_GATEWAY_API_KEY", raising=False)
    monkeypatch.setattr(vectors, "bailian_key", lambda company: "")
    with pytest.raises(vectors.BailianUnavailable):
        vectors.embed_query("任何公司", "查询")


def test_gateway_mode_never_touches_decryption(gateway_env, monkeypatch):
    def explode(company):
        raise AssertionError("网关模式不应读取公司密钥")

    monkeypatch.setattr(vectors, "bailian_key", explode)
    monkeypatch.setattr(vectors, "embed_texts", lambda key, texts, timeout: [[0.2] * vectors.DIM])
    vec = vectors.embed_query("任何公司", "查询")
    assert len(vec) == vectors.DIM
    embedder = vectors.make_embedder("任何公司")
    assert embedder(["x"]) == [[0.2] * vectors.DIM]
