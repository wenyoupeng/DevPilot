"""Requirement intake classification and product context injection."""

import pytest
from tests.test_rd_profiles import ACTOR, COMPANY, PROJECT, SHA, bound, make_roles

from devpilot.rd.profiles import ProfileStore
from devpilot.rd.requirement_worker import INTAKE_SCHEMA, RequirementRoles

FIELDS_A = {
    "positioning": "订单履约中台",
    "capabilities": "- 创建订单\n- 信用占扣",
    "boundaries": "- 不做页面展示",
    "relations": "向结算项目提供订单语义",
}
FIELDS_B = {
    "positioning": "结算中心",
    "capabilities": "- 对账\n- 打款",
    "boundaries": "- 不创建订单",
    "relations": "消费订单语义",
}
PROJECT_B = "settlement"

RESULT = {
    "kind": "FEATURE",
    "project_id": PROJECT,
    "alternative_project_id": "",
    "cross_project": False,
    "reason": "创建订单属于订单项目能力",
}


def two_projects(tmp_path):
    store, requirements, repo = bound(tmp_path)
    repo_b = requirements.bind(
        COMPANY,
        "结算业务",
        PROJECT_B,
        "physical-settlement",
        "git@example.invalid:settlement.git",
        "main",
        SHA,
        {"source_count": 2, "paths": ["settle.py"], "technologies": ["py"], "manifests": []},
        initialized=False,
    )
    profiles = ProfileStore(requirements)
    profiles.save(COMPANY, PROJECT, ACTOR, {**FIELDS_A, "version": 0, "confirm": True})
    profiles.save(COMPANY, PROJECT_B, ACTOR, {**FIELDS_B, "version": 0, "confirm": True})
    return store, requirements, (repo, repo_b)


def test_intake_prompt_and_result(tmp_path, monkeypatch):
    _, requirements, _ = two_projects(tmp_path)
    roles = make_roles(requirements)
    captured = {}

    def infer(self, company, prompt, schema, cancelled):
        captured["prompt"] = prompt
        captured["schema"] = schema
        return dict(RESULT)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    result = roles.intake(
        COMPANY, ACTOR, "希望支持批量创建订单", {PROJECT: "订单", PROJECT_B: "结算"}
    )
    assert result == RESULT
    assert captured["schema"] is INTAKE_SCHEMA
    assert "批量创建订单" in captured["prompt"]
    assert "订单履约中台" in captured["prompt"] and "结算中心" in captured["prompt"]
    assert "订单" in captured["prompt"]


def test_intake_sanitizes_invalid_projects(tmp_path, monkeypatch):
    _, requirements, _ = two_projects(tmp_path)
    roles = make_roles(requirements)

    def infer(self, company, prompt, schema, cancelled):
        return {**RESULT, "project_id": "not-a-project", "alternative_project_id": PROJECT_B}

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    result = roles.intake(COMPANY, ACTOR, "需求")
    assert result["project_id"] == "" and result["alternative_project_id"] == PROJECT_B

    def duplicate(self, company, prompt, schema, cancelled):
        return {**RESULT, "alternative_project_id": PROJECT}

    monkeypatch.setattr(RequirementRoles, "infer", duplicate)
    assert roles.intake(COMPANY, ACTOR, "需求")["alternative_project_id"] == ""

    def wrong_kind(self, company, prompt, schema, cancelled):
        return {**RESULT, "kind": "MAYBE"}

    monkeypatch.setattr(RequirementRoles, "infer", wrong_kind)
    with pytest.raises(ValueError, match="类型无效"):
        roles.intake(COMPANY, ACTOR, "需求")

    def wrong_bool(self, company, prompt, schema, cancelled):
        return {**RESULT, "cross_project": "true"}

    monkeypatch.setattr(RequirementRoles, "infer", wrong_bool)
    with pytest.raises(ValueError, match="跨项目标记"):
        roles.intake(COMPANY, ACTOR, "需求")


def test_intake_returns_none_without_confirmed_profiles(tmp_path, monkeypatch):
    _, requirements, _ = two_projects(tmp_path)
    profiles = ProfileStore(requirements)
    for project in (PROJECT, PROJECT_B):
        row = profiles.get(COMPANY, project)
        with requirements.store._tx() as db:
            db.execute(
                "UPDATE rd_project_profiles SET status='draft' WHERE project_id=?", (project,)
            )
        assert row["project_id"] == project
    roles = make_roles(requirements)
    called = []

    def infer(self, company, prompt, schema, cancelled):
        called.append(prompt)
        return dict(RESULT)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    assert roles.intake(COMPANY, ACTOR, "需求") is None
    assert called == []


def test_intake_respects_authorization(tmp_path, monkeypatch):
    _, requirements, _ = two_projects(tmp_path)
    roles = RequirementRoles(
        requirements,
        make_roles(requirements).git,
        lambda _company, _actor, project: project != PROJECT_B,
    )
    captured = {}

    def infer(self, company, prompt, schema, cancelled):
        captured["prompt"] = prompt
        return {**RESULT, "project_id": PROJECT_B}

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    result = roles.intake(COMPANY, ACTOR, "需求")
    assert "结算中心" not in captured["prompt"]
    assert result["project_id"] == ""


def test_active_requirements_excludes_terminal(tmp_path):
    store, requirements, (repo, _) = two_projects(tmp_path)
    employee = store.save_employee(COMPANY, PROJECT, ACTOR, {})
    created = requirements.create(
        COMPANY,
        ACTOR,
        {
            "repo_id": repo["id"],
            "employee_id": employee["id"],
            "request_id": "req-active",
            "objective": "在途需求目标",
            "skip_pm": True,
            "scenarios": [
                {"type": "CLI", "public_expectation": "ok", "args": ["x"], "exit_code": 0}
            ],
        },
        lambda _: True,
    )
    rows = requirements.active_requirements(COMPANY, PROJECT)
    assert [row["objective"] for row in rows] == ["在途需求目标"]
    assert rows[0]["id"] == created["id"]

    with store._tx() as db:
        db.execute("UPDATE rd_requirements SET status='ARCHIVED' WHERE id=?", (created["id"],))
    assert requirements.active_requirements(COMPANY, PROJECT) == []
    assert requirements.active_requirements(COMPANY, PROJECT_B) == []


def test_product_context_includes_profiles_and_active(tmp_path, monkeypatch):
    store, requirements, (repo, _) = two_projects(tmp_path)
    employee = store.save_employee(COMPANY, PROJECT, ACTOR, {})
    requirements.create(
        COMPANY,
        ACTOR,
        {
            "repo_id": repo["id"],
            "employee_id": employee["id"],
            "request_id": "req-inflight",
            "objective": "在途需求目标",
            "skip_pm": True,
            "scenarios": [
                {"type": "CLI", "public_expectation": "ok", "args": ["x"], "exit_code": 0}
            ],
        },
        lambda _: True,
    )
    roles = make_roles(requirements)
    captured = {}

    def infer(self, company, prompt, schema, cancelled):
        captured["prompt"] = prompt
        return {"questions": []}

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    claim = {
        "company": COMPANY,
        "actor": ACTOR,
        "project_id": PROJECT,
        "objective": "新需求",
        "mode": "GREENFIELD",
        "reason": "",
        "summary": "{}",
        "inputs": "{}",
        "workspace_id": repo["workspace_id"],
    }
    roles.product(claim)
    prompt = captured["prompt"]
    assert "订单履约中台" in prompt and "结算中心" in prompt
    assert "在途需求目标" in prompt
    assert "project_profile" in prompt


def test_product_context_tolerates_missing_profile(tmp_path, monkeypatch):
    _, requirements, repo = bound(tmp_path)
    roles = make_roles(requirements)
    monkeypatch.setattr(RequirementRoles, "infer", lambda *args: {"questions": []})
    claim = {
        "company": COMPANY,
        "actor": ACTOR,
        "project_id": PROJECT,
        "objective": "新需求",
        "mode": "GREENFIELD",
        "reason": "",
        "summary": "{}",
        "inputs": "{}",
        "workspace_id": repo["workspace_id"],
    }
    assert roles.product(claim) == {"questions": []}
