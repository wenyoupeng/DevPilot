"""Execution-plan DAG validation and durable persistence contracts."""

import pytest

from devpilot.rd.execution_plans import (
    parallelism_width,
    topological_order,
    validate_executable_plan,
    validate_execution_plan,
)
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.storage import ConflictError
from test_rd_requirements import CASE, COMPANY, create, setup


def item(key, dependencies=None, scopes=None, acceptance=None, executor="implementation"):
    return {
        "key": key,
        "title": key.replace("-", " ").title(),
        "objective": "完成 " + key + " 子任务",
        "executor": executor,
        "depends_on": dependencies or [],
        "write_scope": scopes or [],
        "acceptance": acceptance or ["SPEC-01"],
    }


def plan(items, summary="测试执行计划"):
    return {"schema_version": 1, "summary": summary, "items": items}


def test_execution_plan_accepts_parallel_dag_with_disjoint_write_scopes():
    value = plan(
        [
            item("api", scopes=["src/api"], acceptance=["SPEC-01"]),
            item("ui", scopes=["src/web"], acceptance=["SPEC-02"]),
            item(
                "verify",
                dependencies=["api", "ui"],
                scopes=[],
                acceptance=["SPEC-01", "SPEC-02"],
                executor="verification",
            ),
        ]
    )
    result = validate_execution_plan(value, valid_spec_ids={"SPEC-01", "SPEC-02"})
    assert topological_order(result) == ["api", "ui", "verify"]
    assert parallelism_width(result) == 2


@pytest.mark.parametrize(
    ("items", "message"),
    [
        (
            [
                item("a", scopes=["src"]),
                item("b", scopes=["src/domain"]),
            ],
            "写入范围不能重叠",
        ),
        (
            [item("a"), item("b")],
            "必须声明写入范围",
        ),
        (
            [
                item("a", dependencies=["b"], scopes=["src/a"]),
                item("b", dependencies=["a"], scopes=["src/b"]),
            ],
            "存在环",
        ),
        (
            [item("a", dependencies=["missing"], scopes=["src/a"])],
            "未知子任务",
        ),
        (
            [item("a", scopes=["src/a"], acceptance=["SPEC-99"])],
            "未知 SPEC-ID",
        ),
    ],
)
def test_execution_plan_rejects_unsafe_or_invalid_dags(items, message):
    with pytest.raises(ValueError, match=message):
        validate_execution_plan(plan(items), valid_spec_ids={"SPEC-01"})


def test_execution_plan_rejects_protected_write_scope():
    with pytest.raises(ValueError, match="保护路径"):
        validate_execution_plan(
            plan([item("api", scopes=["src/protected"])]),
            valid_spec_ids={"SPEC-01"},
            protected=["src/protected/config.py"],
        )


def test_publish_persists_legacy_plan_for_existing_fixed_workflow(tmp_path):
    local, repo, employee, _ = setup(tmp_path)
    req = create(local, repo, employee)
    detail = local.requirements.detail(COMPANY, req["id"])
    execution_plan = detail["execution_plan"]
    assert execution_plan["planner"] == "legacy-fixed-workflow"
    assert execution_plan["parallelism_width"] == 1
    assert [entry["key"] for entry in execution_plan["items"]] == ["feature"]
    assert execution_plan["items"][0]["acceptance"] == ["SPEC-01"]
    assert execution_plan["topological_order"] == ["feature"]


def test_publish_persists_legacy_bootstrap_chain_for_greenfield(tmp_path):
    local, repo, employee, _ = setup(tmp_path, empty=True)
    req = create(local, repo, employee)
    execution_plan = local.requirements.detail(COMPANY, req["id"])["execution_plan"]
    assert [entry["key"] for entry in execution_plan["items"]] == ["bootstrap", "feature"]
    assert execution_plan["items"][1]["depends_on"] == ["bootstrap"]
    assert execution_plan["parallelism_width"] == 1


def test_execution_plan_is_durable_idempotent_and_immutable_per_revision(tmp_path):
    local, repo, employee, _ = setup(tmp_path)
    req = create(local, repo, employee, skip=False, request_id="custom-plan")
    revision = local.requirements.detail(COMPANY, req["id"])["revision"]
    custom = validate_execution_plan(
        plan(
            [
                item("api", scopes=["src/api"], acceptance=["SPEC-01"]),
                item("ui", scopes=["src/web"], acceptance=["SPEC-01"]),
            ]
        ),
        valid_spec_ids={"SPEC-01"},
    )
    saved = local.requirements.save_execution_plan(
        COMPANY,
        req["id"],
        revision,
        custom,
        valid_spec_ids={"SPEC-01"},
        protected=["protected"],
    )
    same = local.requirements.save_execution_plan(
        COMPANY,
        req["id"],
        revision,
        custom,
        valid_spec_ids={"SPEC-01"},
        protected=["protected"],
    )
    assert same["id"] == saved["id"]
    changed = dict(custom)
    changed["summary"] = "不同计划"
    with pytest.raises(ConflictError, match="不可变"):
        local.requirements.save_execution_plan(
            COMPANY,
            req["id"],
            revision,
            changed,
            valid_spec_ids={"SPEC-01"},
            protected=["protected"],
        )
    detail = local.requirements.detail(COMPANY, req["id"])["execution_plan"]
    assert detail["parallelism_width"] == 2
    assert {entry["key"] for entry in detail["items"]} == {"api", "ui"}


def test_execution_plan_requires_complete_acceptance_coverage():
    with pytest.raises(ValueError, match="未覆盖验收条件"):
        validate_execution_plan(
            plan([item("api", scopes=["src/api"], acceptance=["SPEC-01"])]),
            valid_spec_ids={"SPEC-01", "SPEC-02"},
        )


def approved_claim(local, req_id):
    claim = local.requirements.claim_pm(COMPANY)
    assert claim is not None
    local.requirements.finish_pm(claim, {"questions": []})
    local.requirements.approve(
        COMPANY,
        req_id,
        {
            "revision": 0,
            "answers": [],
            "scenarios": [CASE, dict(CASE, public_expectation="第二验收")],
        },
    )
    return local.requirements.claim_pm(COMPANY)


def test_plan_driven_publish_creates_dag_orders_with_scoped_holdout(tmp_path):
    local, repo, employee, _ = setup(tmp_path)
    req = create(local, repo, employee, skip=False, request_id="plan-driven")
    claim = approved_claim(local, req["id"])
    assert claim is not None
    custom = validate_execution_plan(
        plan(
            [
                item("api", scopes=["src/api"], acceptance=["SPEC-01"]),
                item(
                    "docs",
                    dependencies=["api"],
                    scopes=["docs"],
                    acceptance=["SPEC-02"],
                    executor="documentation",
                ),
            ]
        ),
        valid_spec_ids={"SPEC-01", "SPEC-02"},
    )
    local.requirements.finish_pm(
        claim,
        {"spec": "实现两个验收条件", "scenarios": []},
        execution_plan=custom,
        planner="execution-planner",
    )
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["execution_plan"]["planner"] == "execution-planner"
    assert [order["plan_item_key"] for order in detail["orders"]] == ["api", "docs"]
    # DAG dispatch: no linear dependency chain; roots carry the frozen requirement
    # base and dependents get their integration base materialized at dispatch time.
    assert all(order["dependency"] is None for order in detail["orders"])
    assert (
        detail["orders"][0]["base_sha"]
        == local.requirements.detail(COMPANY, req["id"])["orders"][0]["base_sha"]
    )
    assert detail["orders"][0]["base_sha"]
    assert detail["orders"][1]["base_sha"] is None
    manifest = next(
        path.name for path in local.requirements.folder(req["id"]).iterdir() if path.is_dir()
    )
    first = dict(detail["orders"][0], manifest=manifest, req_id=req["id"])
    second = dict(detail["orders"][1], manifest=manifest, req_id=req["id"])
    assert [case["spec_id"] for case in local.requirements.holdout(first)] == ["SPEC-01"]
    assert [case["spec_id"] for case in local.requirements.holdout(second)] == [
        "SPEC-01",
        "SPEC-02",
    ]


def test_execution_planner_prompt_uses_public_acceptance_refs_without_hidden_inputs(tmp_path):
    local, _, _, _ = setup(tmp_path)
    roles = RequirementRoles(local.requirements, local.requirement_git, lambda *_: True)
    prompts = []

    def fake_infer(company, prompt, schema, cancelled):
        prompts.append(prompt)
        return plan([item("feature", acceptance=["SPEC-01"])])

    roles.infer = fake_infer
    claim = {
        "company": COMPANY,
        "actor": "owner",
        "project_id": "sample",
        "objective": "增加入口",
        "mode": "EXISTING",
        "summary": "{}",
        "protected": '["protected"]',
    }
    result = roles.execution_plan(claim, "公开规范", [dict(CASE, spec_id="SPEC-01")])
    assert result["items"][0]["key"] == "feature"
    assert CASE["args"][0] not in prompts[0]
    assert "SPEC-01" in prompts[0] and CASE["public_expectation"] in prompts[0]


def test_planner_failure_falls_back_to_explicit_legacy_plan(tmp_path):
    local, repo, employee, _ = setup(tmp_path)
    req = create(local, repo, employee, skip=False, request_id="planner-fallback")
    claim = approved_claim(local, req["id"])
    assert claim is not None
    roles = RequirementRoles(local.requirements, local.requirement_git, lambda *_: True)
    roles.product = lambda _claim: {"spec": "实现两个验收条件", "scenarios": []}

    def fail_plan(*_args):
        raise ValueError("规划输出不完整")

    roles.execution_plan = fail_plan
    local.requirements.finish_pm(claim, None)
    roles.maintain(COMPANY)
    execution_plan = local.requirements.detail(COMPANY, req["id"])["execution_plan"]
    assert execution_plan["planner"] == "legacy-fallback"
    assert "规划器输出不可用" in execution_plan["error"]
    assert [entry["key"] for entry in execution_plan["items"]] == ["feature"]


def test_greenfield_executable_plan_must_start_with_bootstrap():
    with pytest.raises(ValueError, match="bootstrap"):
        validate_executable_plan(
            plan([item("feature", acceptance=["SPEC-01"])]),
            valid_spec_ids={"SPEC-01"},
            require_bootstrap=True,
        )
