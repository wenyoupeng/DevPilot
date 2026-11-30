import argparse
import json
from pathlib import Path

import httpx
import pytest

from devpilot.ai.jobs import Jobs
from devpilot.clients.catalog import catalog
from test_admin import ORIGIN, login
from test_http import headers


def personal(s):
    s.store.configure_company("qa_platform", "personal", {})
    root = s.kb.root.parent / "personal"
    root.mkdir()
    (root / "00-知识库首页.md").write_text("personal only")
    (s.inbox.root / "personal").mkdir()
    return root


@pytest.mark.asyncio
async def test_company_endpoint_key_and_parameter_binding(accounts):
    s, a, b = accounts
    personal(s)
    owner = {"id": a, "username": "qa_admin", "role": "admin"}
    old = s.store.create_key(owner, "original")
    pid = s.store.create_user(
        "personal_owner", "Synthetic-QA-password-2026", "owner", "personal", s.store.identity(1)
    )
    new = s.store.create_key(s.store.identity(pid), "personal", "personal")
    ident = s.store.company_id("personal")
    endpoint = "/mcp/" + ident
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "kb_read", "arguments": {"path": "00-知识库首页.md"}},
    }
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as c:
            r = await c.post(endpoint, headers=headers(new["token"]), json=request)
            assert r.status_code == 200 and not r.json()["result"].get("isError"), r.text
            assert (
                await c.post(endpoint, headers=headers(old["token"]), json=request)
            ).status_code == 403
            common = await c.post("/mcp", headers=headers(new["token"]), json=request)
            assert common.status_code == 200 and not common.json()["result"].get("isError")
            assert "personal only" in common.text
            request["params"]["arguments"]["knowledge_path"] = "acme-travel"
            r = await c.post(endpoint, headers=headers(new["token"]), json=request)
            assert r.json()["result"]["isError"]
            r = await c.get(
                "/client/connection?knowledge_path=acme-travel", headers=headers(new["token"])
            )
            assert r.status_code == 403
            await login(c, "qa_viewer")
            assert [
                r["name"] for r in (await c.get("/api/admin/companies")).json()["companies"]
            ] == ["acme-travel"]
            assert (
                await c.get("/api/admin/overview", headers={"X-Knowledge-Path": "personal"})
            ).status_code == 403


def test_company_models_secrets_and_revision_independent(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    master = tmp_path / "master"
    master.write_bytes(Fernet.generate_key())
    master.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(master))
    q = Jobs(tmp_path / "queue")
    company = "personal"
    original = q.settings({"provider": "deepseek", "deepseek_api_key": "synthetic-company-one-key"})
    assert (
        not q.settings(company=company)["configured"]
        and not q.settings(company=company)["deepseek_key_configured"]
    )
    with pytest.raises(ValueError, match="配置当前公司"):
        q.submit("alice", "ask", "test", company=company)
    other = q.settings(
        {"provider": "magpie", "magpie_model": "personal-model", "magpie_api_key": "k"}, company
    )
    assert other["config_revision"] != original["config_revision"]
    with pytest.raises(ValueError):
        q.api_key(original["credential_revision"], company)
    assert q.api_key(original["credential_revision"]) == "synthetic-company-one-key"
    q.settings({"provider": "deepseek", "deepseek_api_key": "synthetic-company-two-key"}, company)
    q.settings({"provider": "magpie", "magpie_api_key": "k", "clear_deepseek_key": True}, company)
    restarted = Jobs(tmp_path / "queue")
    assert not restarted.settings(company=company)["deepseek_key_configured"]
    assert restarted.settings()["deepseek_key_configured"]
    q.save_models("deepseek", {"models": [{"id": "original"}]})
    assert not q.models(company)
    q.request_models(company)
    assert q.take_model_request() == company and not q.take_model_request()


def test_two_client_profiles_coexist(tmp_path, monkeypatch, win_registry):
    import tomllib

    from devpilot.clients import install

    home = tmp_path / "home"
    home.mkdir()
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("APPDATA", str(app))
    for name in ("CODEX_HOME", "DEVPILOT_CLIENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(install.shutil, "which", lambda _: None)
    for company in ("acme-travel", "personal"):
        install.configure(
            argparse.Namespace(repo=None, company=company, replace_legacy=False),
            catalog(ORIGIN, company, {}),
        )
    data = json.loads((app / "DevPilot/client.json").read_text(encoding="utf-8"))
    assert set(data["profiles"]) == {"acme-travel", "personal"}
    assert len({r["credential_env"] for r in data["profiles"].values()}) == 2
    cfg = tomllib.loads((home / ".codex/config.toml").read_text())
    assert len(cfg["mcp_servers"]) == 2
    assert len(json.loads((home / ".cursor/mcp.json").read_text())["mcpServers"]) == 2


def test_reinstall_migrates_legacy_client_entries(tmp_path, monkeypatch, win_registry):
    import hashlib
    import tomllib

    from devpilot.clients import install

    home = tmp_path / "home"
    home.mkdir()
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("APPDATA", str(app))
    monkeypatch.setattr(install.shutil, "which", lambda _: None)
    company = "acme-travel"
    endpoint = ORIGIN + "/mcp/" + hashlib.sha256(company.encode()).hexdigest()[:16]
    codex = home / ".codex"
    codex.mkdir()
    (codex / "config.toml").write_text(
        '[mcp_servers.wen_kb]\nurl = "'
        + endpoint
        + '"\nenv_http_headers = { Authorization = "WEN_KB_MCP_AUTH" }\n',
        encoding="utf-8",
    )
    cursor = home / ".cursor"
    cursor.mkdir()
    (cursor / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "wen_kb": {
                        "url": endpoint,
                        "headers": {"Authorization": "${env:WEN_KB_MCP_AUTH}"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess

    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    rules = repo / ".cursor/rules"
    rules.mkdir(parents=True)
    legacy_rule = rules / "wen-knowledge.mdc"
    legacy_rule.write_text(
        "before\n" + install.LEGACY_BEGIN + "\nold\n" + install.LEGACY_END + "\nafter\n",
        encoding="utf-8",
    )
    install.configure(
        argparse.Namespace(repo=repo, company=company, replace_legacy=False),
        catalog(ORIGIN, company, {}),
    )
    codex_servers = tomllib.loads((codex / "config.toml").read_text())["mcp_servers"]
    assert "devpilot_kb" in codex_servers and "wen_kb" not in codex_servers
    assert codex_servers["devpilot_kb"]["env_http_headers"]["Authorization"] == "DEVPILOT_MCP_AUTH"
    cursor_servers = json.loads((cursor / "mcp.json").read_text())["mcpServers"]
    assert "devpilot_kb" in cursor_servers and "wen_kb" not in cursor_servers
    migrated_rule = rules / "devpilot-knowledge.mdc"
    assert migrated_rule.exists() and not legacy_rule.exists()
    rule_text = migrated_rule.read_text(encoding="utf-8")
    assert install.BEGIN in rule_text and install.LEGACY_BEGIN not in rule_text
    profile_data = json.loads((app / "DevPilot/client.json").read_text(encoding="utf-8"))
    assert profile_data["profiles"][company]["credential_env"] == "DEVPILOT_MCP_AUTH"
    assert profile_data["profiles"][company]["service_name"] == "devpilot_kb"


def test_root_storage_registry_validates_structure_without_fixed_private_roots(
    tmp_path, monkeypatch
):
    from devpilot.knowledge.storage import repositories

    path = tmp_path / "storage.json"
    data = {
        "acme-travel": {"repo": "/opt/devpilot/knowledge-base"},
        "personal": {"repo": "/opt/devpilot/personal-knowledge-base"},
    }
    path.write_text(json.dumps(data))
    path.chmod(0o644)
    monkeypatch.setenv("KB_STORAGE_FILE", str(path))
    assert set(repositories()) == {"acme-travel", "personal"}
    for invalid in ("relative/path", "/tmp/../arbitrary", ""):
        data["personal"]["repo"] = invalid
        path.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            repositories()
    path.write_text(json.dumps({"personal": {"repo": "/opt/devpilot/personal-knowledge-base"}}))
    assert set(repositories()) == {"personal"}


def test_personal_sync_rejects_foreign_namespace(tmp_path):
    import subprocess

    from devpilot.sync.engine import SyncError, check_namespace

    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "personal").mkdir()
    (tmp_path / "personal/a.md").write_text("personal")
    check_namespace(tmp_path, "personal")
    (tmp_path / "acme-travel").mkdir()
    (tmp_path / "acme-travel/a.md").write_text("work")
    with pytest.raises(SyncError):
        check_namespace(tmp_path, "personal")


def test_legacy_key_migrates_only_to_original_company(accounts):
    from devpilot.auth.store import AuthStore

    s, a, b = accounts
    key = s.store.create_key({"id": a, "username": "qa_admin", "role": "admin"}, "legacy")
    with s.store.db() as db:
        db.execute("ALTER TABLE api_keys DROP COLUMN company")
    restarted = AuthStore(s.store.path.parent, s.store.legacy_file)
    assert restarted.bearer(key["token"])["company"] == "acme-travel"


def test_personal_repository_first_push_and_repeat(tmp_path, monkeypatch):
    import subprocess

    from devpilot.sync import engine

    remote = tmp_path / "remote.git"
    repo = tmp_path / "personal"
    state = tmp_path / "state"
    state.mkdir()

    def command(*args):
        return (
            subprocess.run(["git", *map(str, args)], check=True, capture_output=True)
            .stdout.decode()
            .strip()
        )

    command("init", "--bare", "--initial-branch=main", remote)
    command("init", "--initial-branch=main", repo)
    command("-C", repo, "config", "user.name", "Synthetic QA")
    command("-C", repo, "config", "user.email", "qa@example.invalid")
    command("-C", repo, "remote", "add", "origin", remote)
    (repo / "personal").mkdir()
    (repo / "personal/00-知识库首页.md").write_text("# personal", encoding="utf-8")
    real = engine.git

    def routed(path, *args, **kwargs):
        if args[:2] == ("remote", "get-url"):
            return subprocess.CompletedProcess(
                args, 0, b"git@example.com:acme/personal-knowledge-base.git\n", b""
            )
        return real(path, *args, **kwargs)

    monkeypatch.setattr(engine, "git", routed)
    head = engine.synchronize(
        repo.resolve(),
        "main",
        state,
        "personal",
        expected_repository="personal-knowledge-base",
        namespace="personal",
    )
    assert command("--git-dir", remote, "rev-parse", "main") == head
    assert (
        engine.synchronize(
            repo.resolve(),
            "main",
            state,
            "personal",
            expected_repository="personal-knowledge-base",
            namespace="personal",
        )
        == head
    )
    assert not (repo / "acme-travel").exists()
