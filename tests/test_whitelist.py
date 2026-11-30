import json

import httpx
import pytest

from devpilot.ai import catalog
from devpilot.ai.jobs import Jobs
from devpilot.ai.providers import InferenceError, Router
from test_models import queue

_IMPORTED_FIXTURES = (queue,)


def test_whitelist_validation(queue):
    config = queue.settings(
        {"magpie_models": ["devin/swe-2", "codex/gpt-6-luna"], "magpie_model": "codex/gpt-6-luna"}
    )
    assert config["magpie_models"] == ["devin/swe-2", "codex/gpt-6-luna"]
    assert (
        config["magpie_model"] == "codex/gpt-6-luna"
        and config["magpie_default_model"] == "codex/gpt-6-luna"
    )
    for bad in [
        {"magpie_models": []},
        {"magpie_models": "devin/swe-2"},
        {"magpie_models": ["a", "a"]},
        {"magpie_models": ["bad;model"]},
        {"magpie_models": ["x" * 201]},
        {"magpie_models": [f"m{i}" for i in range(51)]},
        {"magpie_models": ["devin/swe-2"], "magpie_model": "codex/gpt-6-luna"},
    ]:
        with pytest.raises(ValueError):
            queue.settings(bad)


def test_company_whitelist_isolated(queue):
    queue.settings({"magpie_models": ["company-a/model"], "magpie_model": "company-a/model"})
    other = queue.settings(company="别的公司")
    assert other["magpie_models"] == ["devin/swe-2"] and other["magpie_model"] == "devin/swe-2"
    other = queue.settings(
        {"magpie_models": ["company-b/model"], "magpie_model": "company-b/model"},
        company="别的公司",
    )
    assert other["magpie_models"] == ["company-b/model"]
    again = queue.settings()
    assert (
        again["magpie_models"] == ["company-a/model"] and again["magpie_model"] == "company-a/model"
    )
    assert queue.enabled_models("别的公司")["default"] == "company-b/model"
    with pytest.raises(ValueError, match="白名单"):
        queue.submit("alice", "ask", "q", company="别的公司", model="company-a/model")


def test_gateway_is_global_and_not_stored_per_company(queue):
    config = queue.settings(
        {"magpie_base_url": "http://127.0.0.1:9999", "magpie_api_style": "anthropic"}
    )
    assert (
        config["magpie_base_url"] == "http://127.0.0.1:9999"
        and config["magpie_api_style"] == "anthropic"
    )
    assert queue.settings(company="别的公司")["magpie_base_url"] == "http://127.0.0.1:9999"
    with queue.db() as db:
        data = json.loads(
            db.execute("SELECT value FROM company_settings WHERE company='acme-travel'").fetchone()[
                0
            ]
        )
        assert "magpie_base_url" not in data and "magpie_api_style" not in data
        row = db.execute(
            "SELECT ciphertext,revision FROM ai_secrets WHERE provider='magpie'"
        ).fetchone()
        assert (
            row
            and db.execute("SELECT 1 FROM company_secrets WHERE provider='magpie'").fetchone()
            is None
        )
    with pytest.raises(ValueError):
        queue.settings({"magpie_base_url": "https://8.8.8.8"})


def test_submit_model_enforces_whitelist_and_snapshots(queue):
    queue.settings(
        {
            "magpie_models": ["devin/swe-2", "devin/swe-2-flash"],
            "magpie_model": "devin/swe-2",
            "retries": 0,
        }
    )
    assert (
        queue.submit("alice", "ask", "q", model="devin/swe-2-flash")["model"] == "devin/swe-2-flash"
    )
    assert queue.submit("alice", "ask", "q")["model"] == "devin/swe-2"
    with pytest.raises(ValueError, match="白名单"):
        queue.submit("alice", "ask", "q", model="codex/gpt-6-luna")
    with pytest.raises(ValueError):
        queue.submit("alice", "ask", "q", model="x" * 201)
    with pytest.raises(ValueError):
        queue.submit("alice", "ask", "q", model="bad;model")
    # Worker uses the snapshot model even after the company default changes.
    queue.settings({"provider": "deepseek", "deepseek_api_key": "synthetic-deepseek-key"})
    with pytest.raises(ValueError, match="白名单"):
        queue.submit("alice", "ask", "q", model="devin/swe-2")
    queue.settings({"provider": "magpie"})
    job = queue.claim()
    while job and json.loads(job["config"]).get("magpie_model") != "devin/swe-2-flash":
        job = queue.claim()
    assert job, "没有找到使用 devin/swe-2-flash 快照的任务"
    queue.settings({"magpie_models": ["devin/swe-2"], "magpie_model": "devin/swe-2"})
    calls = []
    router = Router(
        queue,
        job,
        queue.directory,
        "policy",
        call=lambda provider, model, *a, **k: calls.append((provider, model)) or {"files": []},
    )
    assert router("answer", {}) == {"files": []} and calls == [("magpie", "devin/swe-2-flash")]
    snapshot = json.loads(job["config"])
    assert "magpie_models" not in snapshot and snapshot["magpie_default_model"] == "devin/swe-2"


def test_enabled_models_marks_missing_and_never_leaks(queue):
    queue.settings({"magpie_models": ["devin/swe-2", "gone/model"], "magpie_model": "devin/swe-2"})
    data = queue.enabled_models()
    assert (
        all(m["status"] == "unchecked" for m in data["models"]) and data["default"] == "devin/swe-2"
    )
    queue.save_models("magpie", {"models": [{"id": "devin/swe-2", "name": "SWE 2"}], "error": None})
    data = queue.enabled_models()
    assert [m["status"] for m in data["models"]] == ["available", "missing"]
    assert data["models"][0]["name"] == "SWE 2" and "test-magpie-key" not in json.dumps(data)
    queue.save_models("magpie", {"models": [], "error": "网关不可达"})
    assert [m["status"] for m in queue.enabled_models()["models"]] == ["unchecked", "unchecked"]
    # 目录是全局的，白名单是公司级的：别的公司看不到本公司的启用列表。
    assert [m["id"] for m in queue.enabled_models("别的公司")["models"]] == ["devin/swe-2"]


def test_catalog_refresh_stores_global_catalog(queue, monkeypatch):
    seen = []

    def respond(request):
        seen.append(request)
        assert str(request.url) == "http://127.0.0.1:3425/v1/models"
        assert request.headers["authorization"] == "Bearer test-magpie-key"
        return httpx.Response(
            200,
            json={"data": [{"id": "devin/swe-2"}, {"id": "codex/gpt-6-luna"}, {"id": "bad;model"}]},
        )

    original = httpx.Client
    monkeypatch.setattr(
        catalog.httpx, "Client", lambda **kw: original(**kw, transport=httpx.MockTransport(respond))
    )
    catalog.refresh_models(queue)
    entry = queue.models()["magpie"]
    assert entry["error"] is None and [m["id"] for m in entry["models"]] == [
        "devin/swe-2",
        "codex/gpt-6-luna",
    ]
    assert queue.models("别的公司")["magpie"]["models"] == entry["models"]  # 全局共享
    assert "deepseek" not in queue.models("别的公司")  # 其余目录仍按公司隔离


def test_fallback_to_default_only_for_missing_model(queue):
    queue.settings(
        {
            "magpie_models": ["devin/swe-2", "gone/model"],
            "magpie_model": "devin/swe-2",
            "fallback_enabled": True,
            "retries": 0,
        }
    )
    queue.submit("alice", "ask", "q", model="gone/model")
    job = queue.claim()
    calls = []

    def call(provider, model, *args, **kwargs):
        calls.append(model)
        if model == "gone/model":
            raise InferenceError("model_not_found: gone/model", provider)
        return {"files": []}

    router = Router(queue, job, queue.directory, "policy", call=call)
    assert router("answer", {}) == {"files": []} and calls == ["gone/model", "devin/swe-2"]
    assert router.model_used == "devin/swe-2"
    with queue.db() as db:
        assert db.execute(
            "SELECT 1 FROM events WHERE job_id=? AND kind='fallback'", (job["id"],)
        ).fetchone()
    # 关闭回退后不会自动换模型。
    queue.settings({"fallback_enabled": False})
    queue.submit("alice", "ask", "q", model="gone/model")
    job = queue.claim()
    calls.clear()
    with pytest.raises(InferenceError):
        Router(queue, job, queue.directory, "policy", call=call)("answer", {})
    assert calls == ["gone/model"]
    # 其他错误（如额度耗尽）即使在回退开启时也不会换模型。
    queue.settings({"fallback_enabled": True})
    queue.submit("alice", "ask", "q", model="gone/model")
    job = queue.claim()
    calls.clear()

    def quota(provider, model, *args, **kwargs):
        calls.append(model)
        raise InferenceError("insufficient_quota exceeded", provider)

    with pytest.raises(InferenceError):
        Router(queue, job, queue.directory, "policy", call=quota)("answer", {})
    assert calls == ["gone/model"]


def test_migration_moves_gateway_global_and_builds_whitelist(tmp_path):
    first = Jobs(tmp_path / "queue")
    with first.db() as db:
        db.execute("DELETE FROM ai_migrations WHERE id=2")
        db.execute(
            "INSERT INTO company_settings VALUES('公司X',?)",
            (
                json.dumps(
                    {
                        "provider": "magpie",
                        "magpie_model": "old/model",
                        "magpie_base_url": "http://127.0.0.1:7777",
                        "retries": 1,
                    }
                ),
            ),
        )
        db.execute(
            "INSERT INTO company_secrets VALUES('公司X','magpie',?,?)", ("fake-ciphertext", "rev-1")
        )
    migrated = Jobs(tmp_path / "queue")
    config = migrated.settings(company="公司X")
    assert config["magpie_models"] == ["old/model"] and config["magpie_model"] == "old/model"
    assert config["magpie_base_url"] == "http://127.0.0.1:7777" and config["retries"] == 1
    with migrated.db() as db:
        data = json.loads(
            db.execute("SELECT value FROM company_settings WHERE company='公司X'").fetchone()[0]
        )
        assert "magpie_base_url" not in data and data["magpie_models"] == ["old/model"]
        assert db.execute("SELECT value FROM settings WHERE id=1").fetchone() is not None
