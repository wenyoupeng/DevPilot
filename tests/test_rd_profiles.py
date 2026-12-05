"""Project capability profiles: migration, versioning, staleness and draft generation."""

import json
import shutil
import sqlite3
import subprocess

import pytest

from devpilot.rd.profiles import ProfileStore, profile_fields
from devpilot.rd.requirement_git import RequirementGit
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.requirements import RequirementStore
from devpilot.rd.storage import SCHEMA_VERSION, ConflictError, RdStore
from devpilot.rd.workspace import WorkspaceManager

COMPANY = "personal"
ACTOR = "owner"
PROJECT = "sample"
SHA = "a" * 40
MOVED = "b" * 40

FIELDS = {
    "positioning": "订单履约中台",
    "capabilities": "- 创建订单\n- 信用占扣",
    "boundaries": "- 不做页面展示",
    "relations": "向结算项目提供订单语义",
}


def bound(tmp_path, sha=SHA):
    store = RdStore(tmp_path / "rd")
    requirements = RequirementStore(store)
    repo = requirements.bind(
        COMPANY,
        "业务",
        PROJECT,
        "physical",
        "git@example.invalid:sample.git",
        "main",
        sha,
        {"source_count": 3, "paths": ["app.py"], "technologies": ["py"], "manifests": []},
        initialized=False,
    )
    return store, requirements, repo


def profiles(requirements) -> ProfileStore:
    return ProfileStore(requirements)


def test_migration_is_additive_and_recovers_from_v6(tmp_path):
    store = RdStore(tmp_path / "rd")
    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"rd_project_profiles", "rd_project_profile_versions"} <= tables

    requirements = RequirementStore(store)
    profiles(requirements).save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": 0, "confirm": True})

    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE rd_project_profiles")
        db.execute("DROP TABLE rd_project_profile_versions")
        db.execute("PRAGMA user_version=6")
    reopened = RdStore(tmp_path / "rd")
    with sqlite3.connect(reopened.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.execute("SELECT COUNT(*) FROM rd_project_profiles").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM rd_requirements").fetchone()[0] == 0


def test_save_conflict_status_and_version_history(tmp_path):
    _, requirements, _ = bound(tmp_path)
    store = profiles(requirements)
    saved = store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": 0})
    assert saved["version"] == 1 and saved["status"] == "draft"
    assert saved["based_on_sha"] == SHA and saved["stale"] is False

    with pytest.raises(ConflictError, match="重新读取"):
        store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": 0})
    with pytest.raises(ValueError, match="版本号"):
        store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": "1"})
    with pytest.raises(ValueError, match="项目定位"):
        store.save(COMPANY, PROJECT, ACTOR, {"positioning": 1, "version": 1})
    with pytest.raises(ValueError, match="确认标记"):
        store.save(COMPANY, PROJECT, ACTOR, {"version": 1, "confirm": "yes"})
    with pytest.raises(ValueError, match="未知字段"):
        store.save(COMPANY, PROJECT, ACTOR, {"version": 1, "capabilitie": "拼写错误"})

    confirmed = store.save(COMPANY, PROJECT, "reviewer", {**FIELDS, "version": 1, "confirm": True})
    assert confirmed["version"] == 2 and confirmed["status"] == "confirmed"
    history = store.versions(COMPANY, PROJECT)
    assert [row["version"] for row in history] == [1, 2]
    assert json.loads(history[-1]["config_json"])["status"] == "confirmed"
    assert history[-1]["actor"] == "reviewer"
    with pytest.raises(KeyError):
        store.get(COMPANY, "unknown-project")


def test_staleness_follows_repository_head(tmp_path):
    _, requirements, repo = bound(tmp_path)
    store = profiles(requirements)
    saved = store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": 0, "confirm": True})
    assert saved["stale"] is False and saved["head_sha"] == SHA

    requirements.refresh_repository(COMPANY, repo["id"], MOVED, {"source_count": 4})
    stale = store.get(COMPANY, PROJECT)
    assert stale["stale"] is True
    assert stale["head_sha"] == MOVED and stale["based_on_sha"] == SHA

    saved_again = store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": stale["version"]})
    assert saved_again["stale"] is False and saved_again["based_on_sha"] == MOVED

    with pytest.raises(ValueError, match="提交编号"):
        requirements.refresh_repository(COMPANY, repo["id"], "not-a-sha", {})
    with pytest.raises(KeyError):
        requirements.refresh_repository(COMPANY, "missing-repo", SHA, {})
    with pytest.raises(KeyError):
        requirements.refresh_repository("other-company", repo["id"], SHA, {})


def test_profile_fields_validation():
    assert profile_fields({}) == {key: "" for key in FIELDS}
    with pytest.raises(ValueError, match="未知字段"):
        profile_fields({"positioning": "x", "extra": "y"})
    with pytest.raises(ValueError, match="控制字符"):
        profile_fields({"capabilities": "bad\x00value"})
    with pytest.raises(ValueError, match="能力清单"):
        profile_fields({"capabilities": "x" * 8001})
    assert profile_fields({"positioning": None})["positioning"] == ""


def make_roles(requirements):
    git = RequirementGit(requirements, WorkspaceManager(requirements.store.root / "workspaces"))
    return RequirementRoles(requirements, git, lambda *_: True)


def test_archived_specs_only_reads_public_spec(tmp_path):
    _, requirements, repo = bound(tmp_path)
    store = requirements.store
    employee = store.save_employee(COMPANY, PROJECT, ACTOR, {})
    requirement = requirements.create(
        COMPANY,
        ACTOR,
        {
            "repo_id": repo["id"],
            "employee_id": employee["id"],
            "request_id": "req-1",
            "objective": "增加验收入口",
            "skip_pm": True,
            "scenarios": [
                {"type": "CLI", "public_expectation": "入口正确", "args": ["x"], "exit_code": 0}
            ],
        },
        lambda _: True,
    )
    assert requirements.archived_specs(COMPANY, PROJECT) == []
    with store._tx() as db:
        db.execute("UPDATE rd_requirements SET status='ARCHIVED' WHERE id=?", (requirement["id"],))
    specs = requirements.archived_specs(COMPANY, PROJECT)
    assert len(specs) == 1 and "增加验收入口" in specs[0]
    active = requirements.create(
        COMPANY,
        ACTOR,
        {
            "repo_id": repo["id"],
            "employee_id": employee["id"],
            "request_id": "req-2",
            "objective": "未归档需求",
            "skip_pm": True,
            "scenarios": [
                {"type": "CLI", "public_expectation": "入口正确", "args": ["x"], "exit_code": 0}
            ],
        },
        lambda _: True,
    )
    assert active["status"] == "SPEC_APPROVED"
    assert len(requirements.archived_specs(COMPANY, PROJECT)) == 1
    assert requirements.archived_specs(COMPANY, "other-project") == []


def test_profile_draft_context_and_output_validation(tmp_path, monkeypatch):
    _, requirements, repo = bound(tmp_path)
    roles = make_roles(requirements)
    docs = requirements.store.root / "business-docs" / repo["workspace_id"]
    docs.mkdir(parents=True)
    (docs / "overview.md").write_text("项目负责订单履约", encoding="utf-8")

    captured = {}

    def infer(self, company, prompt, schema, cancelled):
        captured["prompt"] = prompt
        captured["schema"] = schema
        return dict(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    draft = roles.profile_draft(COMPANY, ACTOR, PROJECT)
    assert draft == FIELDS
    assert "订单履约" in captured["prompt"] and "app.py" in captured["prompt"]
    assert set(captured["schema"]["required"]) == set(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", lambda *args: {**FIELDS, "extra": "噪声"})
    with pytest.raises(ValueError, match="未知字段：extra"):
        roles.profile_draft(COMPANY, ACTOR, PROJECT)
    monkeypatch.setattr(RequirementRoles, "infer", lambda *args: {"positioning": 42})
    with pytest.raises(ValueError):
        roles.profile_draft(COMPANY, ACTOR, PROJECT)


def test_profile_draft_repairs_schema_violation_once(tmp_path, monkeypatch):
    _, requirements, _ = bound(tmp_path)
    roles = make_roles(requirements)
    prompts = []

    def infer(self, company, prompt, schema, cancelled):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {**FIELDS, "analysis": "模型多输出了分析说明"}
        return dict(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    assert roles.profile_draft(COMPANY, ACTOR, PROJECT) == FIELDS
    assert len(prompts) == 2
    assert "未知字段：analysis" in prompts[1]
    assert "不要输出解释、Markdown 或任何其他字段" in prompts[1]


def test_infer_removes_internal_usage_metadata_from_structured_contract(monkeypatch):
    class FakeJobs:
        def __init__(self, root):
            pass

        def settings(self, company):
            return {
                "provider": "magpie",
                "magpie_model": "test-model",
                "magpie_credential_revision": 0,
            }

        def api_key(self, revision, company, provider):
            return "test-key"

    monkeypatch.setattr("devpilot.rd.requirement_worker.Jobs", FakeJobs)
    monkeypatch.setattr(
        "devpilot.rd.requirement_worker.invoke_api",
        lambda *args, **kwargs: {**FIELDS, "_usage": {"total_tokens": 3}},
    )
    roles = RequirementRoles(None, None, lambda company, actor, project: True)
    assert roles.infer("personal", "prompt", {}, lambda: False) == FIELDS


def test_profile_draft_requires_repository_and_authorization(tmp_path):
    store = RdStore(tmp_path / "rd")
    requirements = RequirementStore(store)
    roles = make_roles(requirements)
    with pytest.raises(ConflictError, match="尚未绑定仓库"):
        roles.profile_draft(COMPANY, ACTOR, PROJECT)

    _, requirements, _ = bound(tmp_path)
    denying = RequirementRoles(
        requirements,
        RequirementGit(requirements, WorkspaceManager(requirements.store.root / "workspaces")),
        lambda *_: False,
    )
    with pytest.raises(PermissionError, match="授权"):
        denying.profile_draft(COMPANY, ACTOR, PROJECT)


def run_git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=False)


def test_project_digest_reads_selected_repository_files(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git executable is unavailable")
    source = tmp_path / "source"
    source.mkdir()
    (source / "README.md").write_text("订单项目\n" + "a" * 7000, encoding="utf-8")
    (source / "package.json").write_text('{"name":"orders"}', encoding="utf-8")
    (source / "docs").mkdir()
    (source / "docs" / "a.md").write_text("架构说明", encoding="utf-8")
    (source / "docs" / "b.txt").write_text("不应入选", encoding="utf-8")
    (source / "node_modules").mkdir()
    (source / "node_modules" / "x").mkdir()
    (source / "node_modules" / "x" / "README.md").write_text("依赖说明", encoding="utf-8")
    (source / "src").mkdir()
    (source / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    run_git(source, "init", "-b", "main")
    run_git(source, "config", "user.email", "test@example.invalid")
    run_git(source, "config", "user.name", "Test")
    run_git(source, "add", ".")
    run_git(source, "commit", "-m", "initial")
    sha = run_git(source, "rev-parse", "HEAD").stdout.decode("ascii").strip()

    store = RdStore(tmp_path / "rd")
    requirements = RequirementStore(store)
    target = requirements.store.root / "requirement-bases" / (sha + ".git")
    target.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "clone", "--bare", str(source), str(target)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(target), "update-ref", "refs/heads/baseline", sha],
        check=True,
        capture_output=True,
    )

    git = RequirementGit(requirements, WorkspaceManager(requirements.store.root / "workspaces"))
    digest = git.project_digest(sha)
    assert "README.md" in digest and "package.json" in digest and "docs/a.md" in digest
    assert "node_modules/x/README.md" not in digest and "docs/b.txt" not in digest
    assert len(digest["README.md"]) <= 6000
    assert "架构说明" in digest["docs/a.md"]


def test_profile_draft_includes_repository_files_and_survives_digest_errors(tmp_path, monkeypatch):
    _, requirements, _ = bound(tmp_path)
    roles = make_roles(requirements)
    captured = {}

    def infer(self, company, prompt, schema, cancelled):
        captured["prompt"] = prompt
        return dict(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    monkeypatch.setattr(
        RequirementGit,
        "project_digest",
        lambda self, sha: {"README.md": "订单履约中台说明"},
    )
    assert roles.profile_draft(COMPANY, ACTOR, PROJECT) == FIELDS
    assert "订单履约中台说明" in captured["prompt"]

    def failing_digest(self, sha):
        raise ConflictError("基线不一致")

    monkeypatch.setattr(RequirementGit, "project_digest", failing_digest)
    assert roles.profile_draft(COMPANY, ACTOR, PROJECT) == FIELDS
