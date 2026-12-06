"""Execution-plan DAG validation and durable persistence contracts."""

import pytest

from devpilot.rd.execution_plans import (
    parallelism_width,
    topological_order,
    validate_execution_plan,
)
from devpilot.rd.storage import ConflictError
from test_rd_requirements import COMPANY, create, setup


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
