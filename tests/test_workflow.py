"""Cross-client workflow authorization, preview integrity, retrieval and onboarding contracts."""

import argparse
import hashlib
import json
import os
from pathlib import Path

import httpx
import pytest

from devpilot.clients.catalog import TOOLS, VERSION, catalog
from devpilot.clients.install import BEGIN, END, managed
from devpilot.knowledge.core import Knowledge
from test_admin import ORIGIN, login


def case(project="finance"):
    return f"""---
type: bug
project: {project}
title: Fixture case
status: resolved
created: 2026-10-21
updated: 2026-10-21
---
# 测试案例
## 现象
隔离测试中的连接池超时。
## 根因
虚构的连接未释放，已通过隔离断言验证。
## 排查步骤
读取测试日志并比较连接数。
## 解决方案
关闭连接并重跑隔离测试。
## 验证结果
pytest fixture returned success；这是虚构验证数据。
## 适用范围
仅本测试夹具，不用于生产判断。
## 来源
tests/test_workflow.py fixture
"""


def test_preview_binds_exact_owner_company_content_and_is_idempotent(accounts):
    s, _, _ = accounts
    t = s.tenants
    path = "项目/finance/故障案例/BUG-fixture.md"
    body = case()
    preview = t.preview("qa_admin", "", path, body)
    ident = preview["preview_id"]
    for owner, content in [("qa_viewer", body), ("qa_admin", body + "changed")]:
        with pytest.raises(ValueError):
            t.save(owner, "", path, content, ident)
    first = t.save("qa_admin", "", path, body, ident)
    assert t.save("qa_admin", "", path, body, ident) == first
    assert not (s.kb.root / path).exists()
    assert (s.inbox.root / "acme-travel" / first["path"]).read_text().endswith(body)


def test_expiry_proposal_original_preserved_and_version_conflict(accounts):
    s, _, _ = accounts
    t = s.tenants
    path = "项目/finance/故障案例/BUG-old.md"
    body = case()
    (s.kb.root / path).parent.mkdir(parents=True)
    (s.kb.root / path).write_text(body)
    sha = hashlib.sha256(body.encode()).hexdigest()
    preview = t.preview("qa_admin", "", path, body + "\nUpdated", sha)
    result = t.save("qa_admin", "", path, body + "\nUpdated", preview["preview_id"], sha)
    assert "待审稿" in result["target_path"] and s.kb.raw(path) == body.encode()
    newer = t.preview("qa_admin", "", path, body + "\nOther", sha)
    (s.kb.root / path).write_text(body + "new")
    with pytest.raises(ValueError, match="改变"):
        t.save("qa_admin", "", path, body + "\nOther", newer["preview_id"], sha)
    new = "项目/finance/故障案例/BUG-new.md"
    exp = t.preview("qa_admin", "", new, body)
    with t.db() as db:
        db.execute("UPDATE receipts SET expires=0 WHERE id=?", (exp["preview_id"],))
    with pytest.raises(ValueError, match="过期"):
        t.save("qa_admin", "", new, body, exp["preview_id"])


@pytest.mark.parametrize(
    "path,body",
    [
        ("其他/随意.md", case()),
        ("项目/unknown/故障案例/x.md", case()),
        ("项目/finance/故障案例/x.md", case().replace("status: resolved", "status: 待验证")),
        ("项目/finance/故障案例/x.md", case().replace("## 根因", "## 猜测")),
        ("项目/finance/故障案例/x.md", case() + "\npassword=ActualSecretValue12345"),
        ("../outside.md", case()),
    ],
)
def test_strict_new_write_schema_and_secrets(accounts, path, body):
    with pytest.raises(ValueError):
        accounts[0].tenants.preview("qa_admin", "", path, body)


def test_company_acl_revoke_survives_restart_and_scopes_receipts(accounts):
    from devpilot.auth.store import AuthStore

    s, _, _ = accounts
    s.store.configure_company("qa_platform", "测试公司", {"finance": "finance"})
    (s.kb.root.parent / "测试公司").mkdir()
    (s.inbox.root / "测试公司").mkdir()
    with pytest.raises(ValueError):
        s.tenants.scope("qa_viewer", "测试公司")
    s.store.create_user(
        "test_company_member",
        "Synthetic-QA-password-2026",
        "viewer",
        "测试公司",
        s.store.identity(1),
    )
    s.tenants.scope("test_company_member", "测试公司")
    path = "项目/finance/故障案例/x.md"
    p = s.tenants.preview("qa_admin", "acme-travel", path, case())
    with pytest.raises(ValueError):
        s.tenants.save("qa_admin", "测试公司", path, case(), p["preview_id"])
    s.store.set_user_enabled(
        s.store.identity(1),
        next(u["id"] for u in s.store.users() if u["username"] == "qa_viewer"),
        False,
    )
    restarted = AuthStore(s.store.path.parent, s.store.legacy_file)
    with pytest.raises(ValueError):
        restarted.company("qa_viewer", "acme-travel")


def test_search_cross_line_chinese_scope_rank_and_delete(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    state = tmp_path / "state"
    kb = Knowledge(root, state)
    for path, text in [
        ("项目/finance/故障案例/连接池超时.md", "连接池\n导致请求超时\nstatus: resolved"),
        ("项目/other/故障案例/超时.md", "连接池超时"),
        ("共享知识/网络.md", "网络 timeout"),
    ]:
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    rows = kb.search("连接池 超时", project="finance")["matches"]
    assert rows[0]["path"].startswith("项目/finance/") and not any(
        "/other/" in r["path"] for r in rows
    )
    assert rows[0]["line"] and rows[0]["sha256"] and rows[0]["reason"]
    (root / "项目/finance/故障案例/连接池超时.md").unlink()
    assert not kb.search("连接池", project="finance")["matches"]


def test_shared_catalog_and_managed_rules_preserve_custom():
    data = catalog(ORIGIN, "acme-travel", {"finance": "finance"})
    assert "kb_resolve_project" in data["tools"] and all(
        VERSION in rule for rule in data["rules"].values()
    )
    original = "Keep existing custom rules\n"
    updated = managed(original, data["workflow"])
    assert updated.startswith(original) and managed(updated, data["workflow"]) == updated
    assert updated.count(BEGIN) == updated.count(END) == 1
    with pytest.raises(ValueError):
        managed(BEGIN + " broken", data["workflow"])


def test_ai_company_context_cannot_cross_conversation(tmp_path):
    from devpilot.ai.jobs import Jobs

    jobs = Jobs(tmp_path / "queue")
    first = jobs.submit("alice", "ask", "question", company="acme-travel")
    with pytest.raises(ValueError):
        jobs.history("alice", first["conversation_id"], "测试公司")
    with pytest.raises(ValueError):
        jobs.result("alice", first["job_id"], company="测试公司")
    assert not jobs.conversations("alice", "测试公司")
    with pytest.raises(ValueError):
        jobs.submit(
            "alice", "ask", "other", conversation_id=first["conversation_id"], company="测试公司"
        )


def test_importer_revalidates_queue_and_reconciles_crash_retries(accounts, tmp_path):
    from devpilot.knowledge.export import run

    s, _, _ = accounts
    t = s.tenants
    info = s.store.company("qa_admin", "acme-travel")
    source = tmp_path / "source"
    source.mkdir()
    path = "项目/finance/故障案例/crash.md"
    body = case()
    p = t.preview("qa_admin", "", path, body)
    t.save("qa_admin", "", path, body, p["preview_id"])
    incoming = s.inbox.root / "acme-travel"
    (incoming / "unapproved.md").write_text("password=ActualSecretMustNotImport123")
    status = run(source, s.kb.root, incoming, tmp_path / "bridge", tmp_path / "status.json", info)
    assert status["rejected_queue_entries"] == 1 and not (source / path).exists()
    from devpilot.knowledge import reviews

    detail = reviews.detail(t, "qa_admin", "acme-travel", p["preview_id"])
    reviews.decide(
        t, "qa_admin", "acme-travel", p["preview_id"], "approve", detail["proposal_sha256"], ""
    )
    run(source, s.kb.root, incoming, tmp_path / "bridge", tmp_path / "status.json", info)
    assert (source / path).read_text() == body
    assert not (source / "unapproved.md").exists()
    with t.db() as db:
        db.execute("UPDATE receipts SET result=NULL WHERE id=?", (p["preview_id"],))
    assert t.save("qa_admin", "", path, body, p["preview_id"])["status"] == "already_present"
    sha = hashlib.sha256(body.encode()).hexdigest()
    proposal = t.preview("qa_admin", "", path, body + "\nUpdated", sha)
    t.save("qa_admin", "", path, body + "\nUpdated", proposal["preview_id"], sha)
    run(source, s.kb.root, incoming, tmp_path / "bridge", tmp_path / "status.json", info)
    with t.db() as db:
        db.execute("UPDATE receipts SET result=NULL WHERE id=?", (proposal["preview_id"],))
    t.save("qa_admin", "", path, body + "\nUpdated", proposal["preview_id"], sha)
    run(source, s.kb.root, incoming, tmp_path / "bridge", tmp_path / "status.json", info)
    assert len(list((source / "MCP收件箱/待审稿").glob("*.md"))) == 2
    assert not (source / "MCP收件箱/冲突稿").exists()


def test_username_prefix_never_grants_company_permission(accounts, monkeypatch):
    s, _, _ = accounts
    monkeypatch.setenv("KB_LEGACY_BEARER", "1")
    s.store.configure_company("qa_platform", "其他公司", {})
    s.store.create_user(
        "legacy_evil", "Synthetic-QA-password-2026", "viewer", "其他公司", s.store.identity(1)
    )
    with pytest.raises(ValueError):
        s.tenants.scope("legacy_evil", "acme-travel")


def test_multi_company_requires_explicit_namespace(accounts):
    s, _, _ = accounts
    s.store.configure_company("qa_platform", "测试公司", {"finance": "finance"})
    assert s.tenants.scope("qa_admin", "")[0] == "acme-travel"
    with pytest.raises(ValueError):
        s.tenants.scope("qa_platform", "")


@pytest.mark.asyncio
async def test_connection_catalog_company_api_and_seven_tools(accounts):
    s, _, _ = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        assert (await c.get("/api/admin/connection")).status_code == 401
        r = await login(c)
        headers = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        data = (await c.get("/api/admin/connection")).json()
        assert data["tools"] == TOOLS and data["version"] == VERSION
        assert (await c.get("/api/admin/connection/installer")).status_code == 200
        assert (
            await c.post(
                "/api/admin/companies", headers=headers, json={"name": "../bad", "projects": {}}
            )
        ).status_code == 403
        assert (
            await c.get("/api/admin/overview", headers={"X-Knowledge-Path": "unregistered"})
        ).status_code == 403
        s.store.configure_company("qa_platform", "测试公司", {"finance": "finance"})
        assert (await c.post("/api/admin/logout", headers=headers, json={})).status_code == 200


@pytest.mark.parametrize(
    "value",
    [
        "token: ActualSecretValue12345",
        "secret: ActualSecretValue12345",
        "client_secret=ActualSecretValue12345",
        "refresh_token: ActualSecretValue12345",
        "private_key: ActualSecretValue12345",
        "credential: ActualSecretValue12345",
        "AKIA" + "ABCDEFGHIJKLMNOP",
        "Authorization: Bearer abcdefghijklmnop",
        "api_token: abcdefghijklmnop",
        "AWS_SECRET_ACCESS_KEY=abcdefghijklmnopqrstuvwxyz1234567890",
        '"token": "ActualSecretValue12345"',
    ],
)
def test_secret_fields_rejected(value):
    from devpilot.sync.engine import sensitive_text

    assert sensitive_text(value)


def test_preview_quota_is_per_owner_and_expired_receipts_reclaimed(accounts):
    s, _, _ = accounts
    t = s.tenants
    path = "项目/finance/故障案例/BUG-quota.md"
    body = case()
    for _ in range(30):
        t.preview("qa_viewer", "", path, body)
    with pytest.raises(ValueError, match="账号预览"):
        t.preview("qa_viewer", "", path, body)
    assert t.preview("qa_admin", "", path, body)["preview_id"]
    with t.db() as db:
        db.execute("UPDATE receipts SET expires=0 WHERE owner='qa_viewer'")
    assert t.preview("qa_viewer", "", path, body)["preview_id"]


def test_sse_carries_explicit_company():
    source = (Path(__file__).parents[1] / "src/devpilot/web/ai.js").read_text(encoding="utf-8")
    assert "'&knowledge_path='+encodeURIComponent(currentCompany)" in source


def test_client_install_restores_files_after_partial_failure(tmp_path, monkeypatch):
    from devpilot.clients import install

    old = tmp_path / "existing.md"
    old.write_text("user-owned rules", encoding="utf-8")
    new = tmp_path / "new.md"
    backup = tmp_path / "backup"
    backup.mkdir()

    def failing(args, data):
        install.write(old, "managed replacement", backup)
        install.write(new, "new rule", backup)
        raise ValueError("synthetic installation failure")

    monkeypatch.setattr(install, "_configure", failing)
    with pytest.raises(ValueError, match="synthetic"):
        install.configure(None, {})
    assert old.read_text(encoding="utf-8") == "user-owned rules"
    assert not new.exists()


@pytest.mark.parametrize("prefix", ["ghp_", "gho_", "ghu_", "ghs_", "ghr_"])
def test_github_credentials_rejected(prefix):
    from devpilot.sync.engine import sensitive_text

    assert sensitive_text(prefix + "SyntheticCredential1234567890")


def test_devin_inherited_cursor_http_gets_explicit_user_bridge(tmp_path, monkeypatch, win_registry):
    import subprocess

    from devpilot.clients import install

    home = tmp_path / "home"
    home.mkdir()
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    monkeypatch.setenv("APPDATA", str(app))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(install.shutil, "which", lambda name: "devin")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(
            command, 0, b"Server: devpilot_kb\n URL: https://demo.example.com/mcp", b""
        )

    monkeypatch.setattr(install.subprocess, "run", run)
    data = catalog("https://demo.example.com", "acme-travel", {"finance": "finance"})
    install.configure(
        argparse.Namespace(repo=None, company="acme-travel", replace_legacy=False), data
    )
    assert any(
        c[1:5] == ["mcp", "add", "--scope", "user"]
        and c[-3:] == ["bridge", "--company", "acme-travel"]
        for c in calls
    )


def test_installed_helper_uses_colocated_profile_when_appdata_differs(tmp_path, monkeypatch):
    from devpilot.clients import install

    package = tmp_path / "LocalCache" / "Roaming" / "DevPilot"
    package.mkdir(parents=True)
    script = package / "devpilot-client.py"
    script.write_text("# installed helper", encoding="utf-8")
    expected = {"version": VERSION, "knowledge_path": "acme-travel"}
    (package / "client.json").write_text(json.dumps(expected), encoding="utf-8")
    monkeypatch.setattr(install, "__file__", str(script))
    monkeypatch.setenv("APPDATA", str(tmp_path / "ordinary-roaming"))
    monkeypatch.delenv("DEVPILOT_CLIENT", raising=False)
    assert install.profile() == expected


def test_registered_client_path_locates_profile_independently_of_appdata(tmp_path, monkeypatch):
    from devpilot.clients import install

    root = tmp_path / "registered" / "DevPilot"
    root.mkdir(parents=True)
    (root / "client.json").write_text(
        json.dumps({"knowledge_path": "acme-travel"}), encoding="utf-8"
    )
    monkeypatch.setattr(install, "user_env", lambda name: os.environ.get(name, ""))
    monkeypatch.setenv("DEVPILOT_CLIENT", str(root / "devpilot-client.py"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "other"))
    assert install.home_dir() == root
    assert install.profile()["knowledge_path"] == "acme-travel"


def test_legacy_registered_client_path_remains_readable(tmp_path, monkeypatch):
    from devpilot.clients import install

    root = tmp_path / "registered" / "WenKnowledge"
    root.mkdir(parents=True)
    (root / "client.json").write_text(
        json.dumps({"knowledge_path": "acme-travel"}), encoding="utf-8"
    )
    monkeypatch.setattr(install, "user_env", lambda name: os.environ.get(name, ""))
    monkeypatch.delenv("DEVPILOT_CLIENT", raising=False)
    monkeypatch.setenv("WEN_KB_CLIENT", str(root / "devpilot-client.py"))
    assert install.home_dir() == root
    assert install.profile()["knowledge_path"] == "acme-travel"


def test_legacy_workflow_block_is_replaced_without_duplication():
    data = catalog(ORIGIN, "acme-travel", {"finance": "finance"})
    legacy = "before\n<!-- WEN_KB_WORKFLOW_BEGIN -->\nold\n<!-- WEN_KB_WORKFLOW_END -->\nafter\n"
    updated = managed(legacy, data["workflow"])
    assert updated.count(BEGIN) == updated.count(END) == 1
    assert (
        "WEN_KB_WORKFLOW" not in updated
        and updated.startswith("before\n")
        and updated.endswith("after\n")
    )


def test_colocated_invalid_profile_never_falls_back_to_other_company(tmp_path, monkeypatch):
    from devpilot.clients import install

    package = tmp_path / "DevPilot"
    package.mkdir()
    script = package / "devpilot-client.py"
    script.write_text("# helper", encoding="utf-8")
    (package / "client.json").write_text("{invalid", encoding="utf-8")
    other = tmp_path / "other" / "DevPilot"
    other.mkdir(parents=True)
    (other / "client.json").write_text(json.dumps({"knowledge_path": "其他公司"}), encoding="utf-8")
    monkeypatch.setattr(install, "__file__", str(script))
    monkeypatch.setenv("APPDATA", str(other.parent))
    with pytest.raises(json.JSONDecodeError):
        install.profile()


@pytest.mark.parametrize(
    "registered", ["relative/DevPilot/devpilot-client.py", "/tmp/unrelated/helper.py"]
)
def test_invalid_registered_client_path_is_rejected(registered, monkeypatch):
    from devpilot.clients import install

    monkeypatch.setattr(install, "user_env", lambda name: os.environ.get(name, ""))
    monkeypatch.setenv("DEVPILOT_CLIENT", registered)
    with pytest.raises(ValueError, match="DEVPILOT_CLIENT"):
        install.home_dir()
