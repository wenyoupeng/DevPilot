"""Stage B routes exercised through actual sessions and isolated SQLite stores."""

import contextvars
import os
from urllib.parse import quote

import httpx
import pytest

from devpilot.api.admin import AdminWeb
from devpilot.api.rd import authorize_rd_project
from devpilot.auth.store import AuthStore
from devpilot.rd import RdStore
from devpilot.rd.artifacts import ArtifactStore
from devpilot.rd.requirements import RequirementStore

ORIGIN = "http://127.0.0.1"
PERSONAL = "personal"
PASSWORD = "Synthetic-RD-Demo-Password-2026"
RD = "/api/admin/rd/"


@pytest.fixture
def rd_app(tmp_path, monkeypatch):
    if os.name == "nt":
        monkeypatch.setattr(os, "geteuid", lambda: -1, raising=False)
    monkeypatch.setenv("KB_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("KB_RD_ROOT", str(tmp_path / "rd"))
    monkeypatch.setenv("KB_SKILLS_OUTBOX", str(tmp_path / "skills-outbox"))
    monkeypatch.delenv("KB_SKILLS_REQUIRE_PINNED", raising=False)
    monkeypatch.setattr("devpilot.rd.catalog._executor_options", lambda: [])
    auth = AuthStore(tmp_path / "state", tmp_path / "unused.json")
    platform = auth.create_user("rd_platform", PASSWORD, "admin")
    actor = auth.identity(platform)
    auth.configure_company_with_git(
        actor["username"],
        PERSONAL,
        {"sample": "演示项目"},
        {"演示项目": ["https://example.invalid/example/sample.git"]},
    )
    auth.create_user("rd_owner", PASSWORD, "owner", PERSONAL, actor)
    auth.create_user("rd_backup_owner", PASSWORD, "owner", PERSONAL, actor)
    auth.create_user("rd_member", PASSWORD, "viewer", PERSONAL, actor)
    auth.create_user("rd_other_owner", PASSWORD, "owner", "acme-travel", actor)
    web = AdminWeb(
        None,
        auth,
        {},
        contextvars.ContextVar("role"),
        ORIGIN,
        lambda: {},
        None,
        contextvars.ContextVar("principal"),
    )
    project_id = auth.registered_git_projects("rd_owner", PERSONAL)[0]["id"]
    return web, auth, actor, project_id


def client(web):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url=ORIGIN)


async def login(browser, username, company=PERSONAL):
    response = await browser.post(
        "/api/admin/login",
        headers={"Origin": ORIGIN},
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    browser.headers["X-Knowledge-Path"] = quote(company)
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf"]}


async def test_rd_routes_require_personal_owner_and_csrf(rd_app):
    web, _, _, project_id = rd_app
    async with client(web) as browser:
        assert (await browser.get(RD + "employees")).status_code == 401
        assert (await browser.get(RD + "options")).status_code == 401
        for username, company in [
            ("rd_member", PERSONAL),
            ("rd_other_owner", "acme-travel"),
            ("rd_platform", PERSONAL),
        ]:
            headers = await login(browser, username, company)
            assert (await browser.get(RD + "employees")).status_code == 403
            assert (await browser.get(RD + "options")).status_code == 403
            assert (
                await browser.post(RD + "settings", headers=headers, json={})
            ).status_code == 403
        headers = await login(browser, "rd_owner")
        response = await browser.get(RD + "employees")
        assert response.status_code == 200, response.text
        assert response.json() == {
            "employees": [],
            "projects": [{"id": project_id, "name": "演示项目"}],
        }
        assert (
            await browser.get(RD + "employees", params={"knowledge_path": "acme-travel"})
        ).status_code == 403
        assert (
            await browser.post(
                RD + "employees", headers={"Origin": ORIGIN}, json={"project_id": project_id}
            )
        ).status_code == 403
        assert (
            await browser.post(RD + "employees", headers=headers, json={"project_id": "missing"})
        ).status_code == 403


async def test_requirement_routes_are_opt_in_and_keep_holdout_private(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    employee = store.save_employee(PERSONAL, project_id, "rd_owner", {})
    repo = RequirementStore(store).bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    private = "仅供判分的合成样本"
    payload = {
        "repo_id": repo["id"],
        "employee_id": employee["id"],
        "request_id": "new-requirement",
        "objective": "验收入口",
        "skip_pm": True,
        "scenarios": [
            {
                "type": "API",
                "public_expectation": "健康接口应响应",
                "method": "GET",
                "path": "/health",
                "status": 200,
                "json_equals": private,
            }
        ],
    }
    monkeypatch.delenv("RD_REQUIREMENT_COMPANIES", raising=False)
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        assert (await browser.get(RD + "requirements")).json() == {"enabled": False}
        monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")
        assert (await browser.get(RD + "requirements")).json()["repositories"][0]["id"] == repo[
            "id"
        ]
        assert (
            await browser.post(RD + "requirements", headers={"Origin": ORIGIN}, json=payload)
        ).status_code == 403
        created = await browser.post(RD + "requirements", headers=headers, json=payload)
        assert created.status_code == 200, created.text
        detail = created.json()["requirement"]
        assert detail["status"] == "SPEC_APPROVED" and private not in created.text
        repeated = await browser.post(RD + "requirements", headers=headers, json=payload)
        assert repeated.json()["requirement"]["id"] == detail["id"]
        assert (
            await browser.post(
                RD + "requirements", headers=headers, json={**payload, "request_id": "second"}
            )
        ).status_code == 409
        await login(browser, "rd_member")
        assert (await browser.get(RD + "requirements/" + detail["id"])).status_code == 403


async def test_detected_options_and_defaults_work_without_saving_platform_first(
    rd_app, monkeypatch
):
    web, _, _, project_id = rd_app
    checks = ["python -m pytest"]

    def catalog(projects, *, skills, project_paths=None):
        assert projects == [
            {
                "id": project_id,
                "name": "演示项目",
                "remotes": ["https://example.invalid/example/sample.git"],
            }
        ]
        assert project_paths == {}
        return {
            "executors": [{"id": "codex", "models": [{"id": "default"}]}],
            "tools": [],
            "skills": list(skills),
            "projects": [
                {"id": project_id, "default_branch": "main", "checks": [{"commands": checks}]}
            ],
        }

    monkeypatch.setattr("devpilot.api.rd.discover_catalog", catalog)
    monkeypatch.setattr(web.skills, "listing", lambda *args, **kw: {"items": [{"slug": "review"}]})
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        options = (await browser.get(RD + "options")).json()
        assert options["skills"] == [{"slug": "review"}]
        assert options["defaults"]["employee"]["model"] == "default"
        assert options["defaults"]["settings"]["global_concurrency"] == 1
        with pytest.raises(KeyError):
            RdStore().settings(PERSONAL)
        response = await browser.post(
            RD + "employees", headers=headers, json={"project_id": project_id}
        )
        assert response.status_code == 200, response.text
        employee = response.json()["employee"]
        assert (employee["baseline_branch"], employee["executor"], employee["model"]) == (
            "main",
            "codex",
            "default",
        )
        assert employee["check_commands"] == checks
        response = await browser.post(
            RD + f"employees/{employee['id']}/tasks",
            headers=headers,
            json={"requirements": "检查项目配置", "acceptance": "检查通过"},
        )
        assert response.json()["task"]["status"] == "queued"
        await browser.post(RD + "settings", headers=headers, json={"allowed_executors": []})
        assert (await browser.get(RD + "options")).json()["defaults"]["employee"][
            "executor"
        ] is None
        assert RdStore().settings(PERSONAL)["allowed_executors"] == []


async def test_rd_employee_task_timeline_and_project_revocation(rd_app):
    web, auth, _, project_id = rd_app
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        assert (await browser.get(RD + "settings")).status_code == 200
        employee = {
            "project_id": project_id,
            "memory": "人工维护：先读验收条件",
            "baseline_branch": "develop",
        }
        response = await browser.post(RD + "employees", headers=headers, json=employee)
        assert response.status_code == 200, response.text
        employee_id = response.json()["employee"]["id"]
        response = await browser.post(RD + "employees", headers=headers, json=employee)
        assert response.json()["employee"]["id"] == employee_id
        path = RD + "employees/" + employee_id
        detail = (await browser.get(path)).json()
        assert detail["employee"]["project_name"] == "演示项目"
        memory = detail["memory"]
        assert memory["semantic"]["sources"][0]["configured"] is True
        assert memory["procedural"]["sources"][0]["configured"] is False
        assert memory["episodic"]["sources"][0]["kind"] == "rd_events"
        assert any("不会自动改写长期记忆" in item for item in memory["boundaries"])
        task = {
            "requirements": "补齐接口测试",
            "acceptance": "本地接口测试通过",
            "request_id": "test-request-1",
        }
        response = await browser.post(path + "/tasks", headers=headers, json=task)
        assert response.status_code == 200, response.text
        task_id = response.json()["task"]["id"]
        response = await browser.post(path + "/tasks", headers=headers, json=task)
        assert response.json()["task"]["id"] == task_id
        updated_memory = (await browser.get(path)).json()["memory"]
        event_source = next(
            item for item in updated_memory["episodic"]["sources"] if item["kind"] == "rd_events"
        )
        assert event_source["count"] >= 1
        assert updated_memory["episodic"]["recent_tasks"][0]["id"] == task_id
        task_path = RD + "tasks/" + task_id
        snapshot = (await browser.get(task_path)).json()
        assert snapshot["task"]["id"] == task_id
        assert snapshot["task"]["status"] == "waiting_info"
        assert len(snapshot["nodes"]) == 9
        page = await browser.get(task_path + "/timeline", params={"limit": 1})
        assert page.status_code == 200 and len(page.json()["events"]) == 1
        assert (
            await browser.get(task_path + "/timeline", params={"after": "abc"})
        ).status_code == 400
        assert (await browser.get(RD + "tasks/unknown")).status_code == 404
        cancelled = await browser.post(task_path + "/cancel", headers=headers, json={})
        assert cancelled.status_code == 200 and cancelled.json()["task"]["status"] == "cancelled"

        auth.configure_git_aliases("rd_owner", PERSONAL, {})
        assert (await browser.get(path)).json()["employee"]["project_authorized"] is False
        assert (
            await browser.post(path + "/tasks", headers=headers, json={**task, "request_id": "new"})
        ).status_code == 403


async def test_rd_protocol_revalidates_registered_remote_and_accepts_user_sql_feedback(rd_app):
    web, auth, _, project_id = rd_app
    rd = RdStore()
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        employee = {
            "project_id": project_id,
            "memory": "",
            "prompt": "",
            "baseline_branch": "develop",
            "executor": "codex",
            "model": "dev",
            "tools": [],
            "skills": [],
            "check_commands": ["pytest"],
            "rework_limit": 0,
            "concurrency_limit": 1,
        }
        response = await browser.post(RD + "employees", headers=headers, json=employee)
        assert response.status_code == 200, response.text
        employee_id = response.json()["employee"]["id"]
        settings = {
            "global_concurrency": 1,
            "idle_timeout_seconds": 60,
            "retry_limit": 0,
            "retention_days": 1,
            "allowed_executors": ["codex"],
            "allowed_models": ["dev"],
            "allowed_tools": [],
            "allowed_skills": [],
        }
        assert (
            await browser.post(RD + "settings", headers=headers, json=settings)
        ).status_code == 200
        response = await browser.post(
            RD + f"employees/{employee_id}/tasks",
            headers=headers,
            json={"requirements": "生成待执行 SQL", "acceptance": "收到用户反馈"},
        )
        task = response.json()["task"]
        assert task["status"] == "queued"
        human = rd.request_human(
            PERSONAL, task["id"], kind="sql_feedback", context={"sql": "SELECT 1"}
        )
        path = RD + f"tasks/{task['id']}/human/{human['id']}/decision"
        response = await browser.post(
            path, headers=headers, json={"decision": "sql_executed", "feedback": "手动完成"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["task"]["human_tasks"][0]["feedback_source"] == "user_feedback"
        auth.configure_git_aliases("rd_owner", PERSONAL, {})
        with pytest.raises(PermissionError, match="授权"):
            rd.begin_attempt(
                PERSONAL,
                task["id"],
                auth_check=lambda company, actor, project: authorize_rd_project(
                    auth, company, actor, project
                ),
            )


async def test_rd_role_changes_invalidate_existing_session(rd_app):
    web, auth, admin, _ = rd_app
    async with client(web) as browser:
        await login(browser, "rd_owner")
        assert (await browser.get(RD + "employees")).status_code == 200
        account = next(row for row in auth.users() if row["username"] == "rd_owner")
        auth.set_user_role(admin, account["id"], "viewer")
        assert (await browser.get(RD + "employees")).status_code == 401
        await login(browser, "rd_owner")
        assert (await browser.get(RD + "employees")).status_code == 403


async def test_rd_public_artifact_is_task_scoped_and_session_authenticated(rd_app):
    web, _, _, project_id = rd_app
    store = RdStore()
    employee = store.save_employee(PERSONAL, project_id, "rd_owner", {})
    task = store.create_task(
        PERSONAL,
        employee["id"],
        "rd_owner",
        {
            "requirements": "检查文档",
            "acceptance": "保存检查证据",
        },
    )
    artifacts = ArtifactStore(store)
    report = artifacts.publish_bytes(PERSONAL, task["id"], "test_report", b"local test report")
    private = artifacts.publish_bytes(PERSONAL, task["id"], "workspace_snapshot", b"internal")
    task_path = RD + "tasks/" + task["id"]
    async with client(web) as browser:
        assert (await browser.get(task_path + "/artifacts/" + report["id"])).status_code == 401
        await login(browser, "rd_member")
        assert (await browser.get(task_path + "/artifacts/" + report["id"])).status_code == 403
        await login(browser, "rd_owner")
        detail = (await browser.get(task_path)).json()
        assert {item["id"]: item["downloadable"] for item in detail["artifacts"]} == {
            report["id"]: True,
            private["id"]: False,
        }
        response = await browser.get(task_path + "/artifacts/" + report["id"])
        assert response.status_code == 200 and response.content == b"local test report"
        assert "attachment" in response.headers["content-disposition"]
        assert (await browser.get(task_path + "/artifacts/" + private["id"])).status_code == 404
        assert (await browser.get(RD + "tasks/other/artifacts/" + report["id"])).status_code == 404
    assert artifacts.metadata(PERSONAL, task["id"], report["id"])["ref_count"] == 0


async def test_rd_project_refresh_reports_row_and_audit_does_not_break_route(rd_app):
    web, _, _, project_id = rd_app
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        response = await browser.post(
            RD + f"projects/{project_id}/refresh", headers=headers, json={}
        )
        assert response.status_code == 200, response.text
        row = response.json()["project"]
        assert row["id"] == project_id
        assert row["name"] == "演示项目"
        assert row["status"] == "no_ssh_remote"
        assert row["branches"] == []
        bulk = await browser.post(RD + "projects/refresh", headers=headers, json={})
        assert bulk.status_code == 200, bulk.text
        assert bulk.json()["skipped"] == ["演示项目"]
        assert bulk.json()["projects"][0]["status"] == "no_ssh_remote"


async def test_account_git_project_rows_probe_and_pull_are_project_scoped(rd_app, monkeypatch):
    web, auth, _, project_id = rd_app
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        response = await browser.get("/api/admin/git-projects", params={"name": PERSONAL})
        assert response.status_code == 200, response.text
        row = response.json()["projects"][0]
        assert row["id"] == project_id and row["name"] == "演示项目"
        assert row["rd_enabled"] is True and row["status"] == "no_ssh_remote"

        auth.configure_git_aliases(
            "rd_owner", PERSONAL, {"演示项目": ["git@example.invalid:team/sample.git"]}
        )
        monkeypatch.setattr(
            "devpilot.rd.sources.probe_remote",
            lambda url, remote: {
                "ok": True,
                "empty": False,
                "branches": ["develop", "main"],
                "default_branch": "main",
                "error": "",
            },
        )
        response = await browser.post(
            "/api/admin/git-projects/probe",
            headers=headers,
            json={"name": PERSONAL, "project": "演示项目"},
        )
        assert response.status_code == 200, response.text
        row = response.json()["project"]
        assert row["connectivity"] == "ok"
        assert row["remote_branches"] == ["develop", "main"]
        assert row["remote_default_branch"] == "main"

        def failed_clone(root, project, url, remote):
            raise RuntimeError("SSH 认证失败")

        monkeypatch.setattr("devpilot.rd.sources.ensure_clone", failed_clone)
        response = await browser.post(
            "/api/admin/git-projects/pull",
            headers=headers,
            json={"name": PERSONAL, "project": "演示项目"},
        )
        assert response.status_code == 200, response.text
        row = response.json()["project"]
        assert row["status"] == "failed" and row["error"] == "SSH 认证失败"


async def test_profile_routes_versioning_staleness_and_authorization(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    repo = RequirementStore(store).bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    monkeypatch.delenv("RD_REQUIREMENT_COMPANIES", raising=False)
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        assert (await browser.get(RD + "profiles")).json() == {"enabled": False}
        assert (await browser.get(RD + "profiles/x")).status_code == 404
        monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")
        assert (await browser.get(RD + "profiles")).json() == {"enabled": True, "profiles": []}

        fields = {
            "positioning": "订单履约中台",
            "capabilities": "- 创建订单",
            "boundaries": "- 不做页面",
            "relations": "向结算项目提供语义",
        }
        saved = await browser.post(
            RD + f"profiles/{project_id}",
            headers=headers,
            json={**fields, "version": 0, "confirm": True},
        )
        assert saved.status_code == 200, saved.text
        profile = saved.json()["profile"]
        assert profile["status"] == "confirmed" and profile["version"] == 1
        assert profile["stale"] is False and profile["based_on_sha"] == "a" * 40
        assert profile["project_name"] == "演示项目"

        conflict = await browser.post(
            RD + f"profiles/{project_id}", headers=headers, json={**fields, "version": 0}
        )
        assert conflict.status_code == 409
        invalid = await browser.post(
            RD + f"profiles/{project_id}", headers=headers, json={"version": 1, "positioning": 1}
        )
        assert invalid.status_code == 400
        missing = await browser.post(
            RD + "profiles/not-a-project", headers=headers, json={**fields, "version": 0}
        )
        assert missing.status_code == 403

        RequirementStore(store).refresh_repository(
            PERSONAL, repo["id"], "b" * 40, {"source_count": 2}
        )
        listing = (await browser.get(RD + "profiles")).json()["profiles"]
        assert len(listing) == 1
        assert listing[0]["stale"] is True and listing[0]["head_sha"] == "b" * 40

        await login(browser, "rd_member")
        assert (await browser.get(RD + "profiles")).status_code == 403
        assert (
            await browser.post(RD + f"profiles/{project_id}", headers=headers, json={})
        ).status_code == 403


async def test_profile_draft_route_returns_model_fields_and_failures(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    RequirementStore(store).bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")
    fields = {
        "positioning": "定位",
        "capabilities": "能力",
        "boundaries": "边界",
        "relations": "衔接",
    }

    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        monkeypatch.setattr(
            "devpilot.rd.requirement_worker.RequirementRoles.infer",
            lambda *args: dict(fields),
        )
        created = await browser.post(RD + f"profiles/{project_id}/draft", headers=headers, json={})
        assert created.status_code == 200, created.text
        assert created.json() == {"draft": fields, "version": 0}

        from devpilot.ai.providers import InferenceError

        def failing(*args):
            raise InferenceError("API Key 未配置", "magpie")

        monkeypatch.setattr("devpilot.rd.requirement_worker.RequirementRoles.infer", failing)
        failed = await browser.post(RD + f"profiles/{project_id}/draft", headers=headers, json={})
        assert failed.status_code == 502 and "API Key" in failed.json()["error"]

        monkeypatch.setattr(
            "devpilot.rd.requirement_worker.RequirementRoles.infer",
            lambda *args: {"positioning": 42},
        )
        rejected = await browser.post(RD + f"profiles/{project_id}/draft", headers=headers, json={})
        assert rejected.status_code == 502 and "校验" in rejected.json()["error"]

        unknown = await browser.post(RD + "profiles/not-a-project/draft", headers=headers, json={})
        assert unknown.status_code == 403


async def test_intake_route_classification_and_failures(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    requirements = RequirementStore(store)
    requirements.bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")

    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        result = {
            "kind": "FEATURE",
            "project_id": project_id,
            "alternative_project_id": "",
            "cross_project": False,
            "reason": "属于该项目能力范围",
        }
        monkeypatch.setattr(
            "devpilot.rd.requirement_worker.RequirementRoles.infer",
            lambda *args: dict(result),
        )
        empty = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "批量创建订单"}
        )
        assert empty.status_code == 200, empty.text
        assert empty.json()["intake"] is None and "画像" in empty.json()["message"]

        from devpilot.rd.profiles import ProfileStore

        ProfileStore(requirements).save(
            PERSONAL,
            project_id,
            "rd_owner",
            {
                "positioning": "订单履约中台",
                "capabilities": "- 创建订单",
                "boundaries": "- 不做页面",
                "relations": "向结算项目提供语义",
                "version": 0,
                "confirm": True,
            },
        )
        classified = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "批量创建订单"}
        )
        assert classified.status_code == 200, classified.text
        intake = classified.json()["intake"]
        assert intake["kind"] == "FEATURE" and intake["project_id"] == project_id
        assert intake["project_name"] == "演示项目" and intake["reason"]

        unknown = await browser.post(RD + "requirements/intake", headers=headers, json={"text": ""})
        assert unknown.status_code == 400

        from devpilot.ai.providers import InferenceError

        def failing(*args):
            raise InferenceError("API Key 未配置", "magpie")

        monkeypatch.setattr("devpilot.rd.requirement_worker.RequirementRoles.infer", failing)
        failed = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "需求"}
        )
        assert failed.status_code == 502 and "API Key" in failed.json()["error"]

        monkeypatch.setattr(
            "devpilot.rd.requirement_worker.RequirementRoles.infer",
            lambda *args: {**result, "kind": "MAYBE"},
        )
        rejected = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "需求"}
        )
        assert rejected.status_code == 502 and "校验" in rejected.json()["error"]

        await login(browser, "rd_member")
        denied = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "需求"}
        )
        assert denied.status_code == 403

    monkeypatch.delenv("RD_REQUIREMENT_COMPANIES", raising=False)
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        disabled = await browser.post(
            RD + "requirements/intake", headers=headers, json={"text": "需求"}
        )
        assert disabled.status_code == 404


async def test_profile_changes_routes_and_authorization(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    requirements = RequirementStore(store)
    requirements.bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")
    from devpilot.rd.profiles import ProfileStore

    profiles = ProfileStore(requirements)
    change = profiles.create_change(PERSONAL, project_id, "requirement", "req-1", "a" * 40, True)
    profiles.fill_proposal(
        change["id"],
        {
            "positioning": "订单履约中台",
            "capabilities": "- 创建订单",
            "boundaries": "- 不做页面",
            "relations": "向结算项目提供语义",
        },
    )

    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        listing = await browser.get(RD + "profile-changes", headers=headers)
        assert listing.status_code == 200, listing.text
        rows = listing.json()["changes"]
        assert len(rows) == 1 and rows[0]["status"] == "pending"
        assert rows[0]["project_name"] == "演示项目"
        assert rows[0]["proposed"]["positioning"] == "订单履约中台"

        invalid = await browser.post(
            RD + f"profile-changes/{change['id']}", headers=headers, json={"action": "maybe"}
        )
        assert invalid.status_code == 400
        missing = await browser.post(
            RD + "profile-changes/not-a-change", headers=headers, json={"action": "accept"}
        )
        assert missing.status_code in {400, 404}

        accepted = await browser.post(
            RD + f"profile-changes/{change['id']}", headers=headers, json={"action": "accept"}
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["change"]["status"] == "accepted"
        profile = profiles.get(PERSONAL, project_id)
        assert profile["status"] == "confirmed" and profile["version"] == 1
        assert profile["positioning"] == "订单履约中台"

        replay = await browser.post(
            RD + f"profile-changes/{change['id']}", headers=headers, json={"action": "accept"}
        )
        assert replay.status_code == 409

        await login(browser, "rd_member")
        assert (await browser.get(RD + "profile-changes", headers=headers)).status_code == 403


async def test_verification_runs_hide_scenario_details(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    requirements = RequirementStore(store)
    repo = requirements.bind(
        PERSONAL,
        "需求试点",
        project_id,
        "sample",
        "git@example.invalid:sample.git",
        "main",
        "a" * 40,
        {"source_count": 1},
        initialized=False,
    )
    monkeypatch.setenv("RD_REQUIREMENT_COMPANIES", "personal")
    employee = store.save_employee(PERSONAL, project_id, "rd_owner", {})
    requirement = requirements.create(
        PERSONAL,
        "rd_owner",
        {
            "repo_id": repo["id"],
            "employee_id": employee["id"],
            "request_id": "req-runs",
            "objective": "验收入口",
            "skip_pm": True,
            "scenarios": [
                {"type": "CLI", "public_expectation": "ok", "args": ["x"], "exit_code": 0}
            ],
        },
        lambda _: True,
    )
    import json as jsonlib

    report = {
        "action": "rework",
        "scenarios": [
            {"spec_id": "s1", "passed": True, "observed_code": 0, "executed": True},
            {"spec_id": "s2", "passed": False, "observed_code": 1, "executed": True},
        ],
        "hidden": {"input": "SECRET-INPUT", "assertion": "SECRET-ASSERT"},
    }
    folder = requirements.folder(requirement["id"]) / "m1" / "reports"
    folder.mkdir(parents=True)
    (folder / "r1.json").write_text(jsonlib.dumps(report), encoding="utf-8")
    import sqlite3 as sqlite

    with sqlite.connect(store.path) as db:
        db.execute("PRAGMA foreign_keys=OFF")
        order = db.execute(
            "SELECT id FROM rd_work_orders WHERE req_id=? ORDER BY rowid LIMIT 1",
            (requirement["id"],),
        ).fetchone()
        assert order, "create() 应已建立工单"
        db.execute(
            "INSERT INTO rd_verification_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "run-1",
                order[0],
                "attempt-1",
                "task-1",
                "c" * 40,
                "image:1",
                "FAILED",
                "m1/reports/r1.json",
                "CODE_DEFECT",
                None,
                1000.0,
                1060.0,
            ),
        )

    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        listing = await browser.get(RD + "verification-runs", headers=headers)
        assert listing.status_code == 200, listing.text
        payload = listing.json()
        assert payload["enabled"] is True and len(payload["runs"]) == 1
        run = payload["runs"][0]
        assert run["objective"] == "验收入口" and run["status"] == "FAILED"
        assert run["category"] == "CODE_DEFECT" and run["project_name"] == "演示项目"
        assert run["scenarios"] == [
            {"spec_id": "s1", "passed": True, "executed": True},
            {"spec_id": "s2", "passed": False, "executed": True},
        ]
        raw = listing.text
        assert "SECRET-INPUT" not in raw and "SECRET-ASSERT" not in raw and "rework" not in raw

        denied = await browser.post(RD + "verification-runs", headers=headers, json={})
        assert denied.status_code == 405

        await login(browser, "rd_member")
        assert (await browser.get(RD + "verification-runs", headers=headers)).status_code == 403


@pytest.mark.anyio
async def test_memory_candidates_are_reviewed_through_employee_route(rd_app):
    web, _, _, project_id = rd_app
    store = RdStore(os.environ["KB_RD_ROOT"])
    employee = store.save_employee(PERSONAL, project_id, "rd_owner", {})
    task = store.create_task(
        PERSONAL,
        employee["id"],
        "rd_owner",
        {"requirements": "提炼记忆", "acceptance": "候选进入人工审核"},
    )
    candidate = store.create_memory_candidate(
        PERSONAL,
        employee["id"],
        task["id"],
        "semantic",
        "项目只通过 SSH 交付",
        [{"type": "task", "id": task["id"]}],
    )
    async with client(web) as browser:
        headers = await login(browser, "rd_owner")
        detail = (await browser.get(RD + "employees/" + employee["id"])).json()
        assert detail["memory"]["candidates"][0]["id"] == candidate["id"]
        assert detail["memory"]["semantic"]["sources"][1]["count"] == 0
        response = await browser.post(
            RD + "employees/" + employee["id"] + "/memory-candidates/" + candidate["id"],
            headers=headers,
            json={"action": "accept"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["candidate"]["status"] == "accepted"
        detail = (await browser.get(RD + "employees/" + employee["id"])).json()
        assert detail["memory"]["candidates"] == []
        assert detail["memory"]["semantic"]["sources"][1]["count"] == 1
        assert detail["memory"]["accepted_items"][0]["id"] == candidate["id"]
        response = await browser.post(
            RD + "employees/" + employee["id"] + "/memory-candidates/" + candidate["id"],
            headers=headers,
            json={"action": "revoke"},
        )
        assert response.status_code == 200, response.text
        detail = (await browser.get(RD + "employees/" + employee["id"])).json()
        assert detail["memory"]["accepted_items"] == []
        assert detail["memory"]["semantic"]["sources"][1]["count"] == 0


async def test_rd_workspace_opens_for_full_access_platform_admin(rd_app, monkeypatch):
    web, _, _, project_id = rd_app
    async with client(web) as browser:
        await login(browser, "rd_platform")
        assert (await browser.get(RD + "employees")).status_code == 403
        monkeypatch.setenv("DEVPILOT_ADMIN_FULL_ACCESS", "1")
        response = await browser.get(RD + "employees")
        assert response.status_code == 200, response.text
        assert response.json() == {
            "employees": [],
            "projects": [{"id": project_id, "name": "演示项目"}],
        }
        # header 缺失时 query 指定非 personal 公司仍然拒绝
        del browser.headers["X-Knowledge-Path"]
        assert (
            await browser.get(RD + "employees", params={"knowledge_path": "acme-travel"})
        ).status_code == 403
        browser.headers["X-Knowledge-Path"] = quote(PERSONAL)
        monkeypatch.delenv("DEVPILOT_ADMIN_FULL_ACCESS")
        assert (await browser.get(RD + "employees")).status_code == 403
