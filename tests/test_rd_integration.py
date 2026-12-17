"""Durable integration of multi-parent execution-plan branches."""

import subprocess
from pathlib import Path

import pytest

from devpilot.rd.execution_plans import validate_executable_plan
from devpilot.rd.integration import PlanIntegrator, canonical_merge_inputs, merge_fingerprint
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.storage import ConflictError
from devpilot.rd.workspace import WorkspaceError
from test_rd_execution_plans import approved_claim, item, plan
from test_rd_requirements import COMPANY, commit, create, setup


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def branch_commit(
    tmp_path: Path, remote: Path, name: str, files: dict[str, str]
) -> tuple[Path, str]:
    workspace = tmp_path / name
    git(tmp_path, "clone", "-q", str(remote), str(workspace))
    for relative, content in files.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    commit(workspace)
    return workspace, git(workspace, "rev-parse", "HEAD")


def publish_parallel_plan(local, repo, employee, request_id: str):
    req = create(local, repo, employee, skip=False, request_id=request_id)
    claim = approved_claim(local, req["id"])
    assert claim is not None
    custom = validate_executable_plan(
        plan(
            [
                item("api", scopes=["src/api"], acceptance=["SPEC-01"]),
                item("ui", scopes=["src/web"], acceptance=["SPEC-02"]),
                item(
                    "docs",
                    dependencies=["api", "ui"],
                    scopes=["docs"],
                    acceptance=["SPEC-01", "SPEC-02"],
                    executor="documentation",
                ),
            ]
        ),
        valid_spec_ids={"SPEC-01", "SPEC-02"},
    )
    local.requirements.finish_pm(
        claim,
        {"spec": "实现 API、UI 并汇总文档", "scenarios": []},
        execution_plan=custom,
        planner="execution-planner",
    )
    return local.requirements.detail(COMPANY, req["id"])


def mark_verified(local, detail, shas: dict[str, str]) -> None:
    with local.requirements.store._tx() as db:
        for order in detail["orders"]:
            key = order["plan_item_key"]
            if key in shas:
                db.execute(
                    "UPDATE rd_work_orders SET status='VERIFIED',delivered_sha=? WHERE id=?",
                    (shas[key], order["id"]),
                )


def test_multi_parent_dependencies_merge_into_durable_idempotent_result(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "integrate-parallel")
    api_work, api_sha = branch_commit(
        tmp_path, remote, "api-work", {"src/api/app.py": "print('api')\n"}
    )
    ui_work, ui_sha = branch_commit(
        tmp_path, remote, "ui-work", {"src/web/page.js": "console.log('ui')\n"}
    )
    local.requirement_git.pin(api_work, api_sha)
    local.requirement_git.pin(ui_work, ui_sha)
    mark_verified(local, detail, {"api": api_sha, "ui": ui_sha})

    integrator = PlanIntegrator(local.requirements, local.requirement_git, local.workspaces)
    result = integrator.arbitrate_dependencies(
        COMPANY, detail["id"], detail["revision"], "docs", repo["head_sha"]
    )
    again = integrator.arbitrate_dependencies(
        COMPANY, detail["id"], detail["revision"], "docs", repo["head_sha"]
    )

    assert result["status"] == "merged"
    assert result["merge_sha"]
    assert again["id"] == result["id"]
    assert again["merge_sha"] == result["merge_sha"]
    assert [entry["key"] for entry in result["inputs"]] == ["api", "ui"]
    merge_repo = Path(result["outcome"]["merge_repo"])
    assert merge_repo.is_dir()
    assert git(merge_repo, "rev-parse", "refs/heads/integration") == result["merge_sha"]
    assert git(merge_repo, "show", result["merge_sha"] + ":src/api/app.py") == "print('api')"
    assert git(merge_repo, "show", result["merge_sha"] + ":src/web/page.js") == "console.log('ui')"


def test_dependency_merge_requires_verified_upstream(tmp_path):
    local, repo, employee, _remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "integrate-unverified")
    integrator = PlanIntegrator(local.requirements, local.requirement_git, local.workspaces)

    with pytest.raises(ConflictError, match="尚未验收"):
        integrator.arbitrate_dependencies(
            COMPANY, detail["id"], detail["revision"], "docs", repo["head_sha"]
        )


def test_scope_violation_is_persisted_as_deterministic_arbitration_result(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "integrate-violation")
    api_work, api_sha = branch_commit(
        tmp_path, remote, "api-violating-work", {"docs/escape.md": "escape\n"}
    )
    ui_work, ui_sha = branch_commit(
        tmp_path, remote, "ui-valid-work", {"src/web/page.js": "console.log('ui')\n"}
    )
    local.requirement_git.pin(api_work, api_sha)
    local.requirement_git.pin(ui_work, ui_sha)
    mark_verified(local, detail, {"api": api_sha, "ui": ui_sha})

    integrator = PlanIntegrator(local.requirements, local.requirement_git, local.workspaces)
    result = integrator.arbitrate_dependencies(
        COMPANY, detail["id"], detail["revision"], "docs", repo["head_sha"]
    )
    again = integrator.arbitrate_dependencies(
        COMPANY, detail["id"], detail["revision"], "docs", repo["head_sha"]
    )

    assert result["status"] == "scope_violation"
    assert result["merge_sha"] == ""
    assert result["outcome"]["violations"] == {"api": ["docs/escape.md"]}
    assert again["id"] == result["id"]


def test_canonical_merge_inputs_are_sorted_and_fingerprint_stable():
    first = [
        {"key": "ui", "sha": "b" * 40, "write_scope": ["src/web"]},
        {"key": "api", "sha": "a" * 40, "write_scope": ["src/api"]},
    ]
    second = list(reversed(first))
    assert canonical_merge_inputs(first) == canonical_merge_inputs(second)
    assert merge_fingerprint(first) == merge_fingerprint(second)


def roles_with_integrator(local) -> RequirementRoles:
    integrator = PlanIntegrator(local.requirements, local.requirement_git, local.workspaces)
    return RequirementRoles(local.requirements, local.requirement_git, lambda *_: True, integrator)


def pending_keys(local, req_id: str) -> dict[str, dict]:
    return {
        order["plan_item_key"]: order
        for order in local.requirements.pending(COMPANY)
        if order["req_id"] == req_id
    }


def test_parallel_roots_are_ready_together_and_convergent_leaf_waits(tmp_path):
    local, repo, employee, _remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "dag-readiness")

    ready = pending_keys(local, detail["id"])
    assert sorted(ready) == ["api", "ui"]
    # Roots carry the frozen requirement base; the convergent leaf has no base yet.
    assert all(order["base_sha"] == order["requirement_base_sha"] for order in ready.values())
    leaf = next(order for order in detail["orders"] if order["plan_item_key"] == "docs")
    assert leaf["base_sha"] is None


def test_multi_parent_base_materializes_through_merge_arbitration(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "dag-materialize")
    api_work, api_sha = branch_commit(
        tmp_path, remote, "api-work", {"src/api/app.py": "print('api')\n"}
    )
    ui_work, ui_sha = branch_commit(
        tmp_path, remote, "ui-work", {"src/web/page.js": "console.log('ui')\n"}
    )
    local.requirement_git.pin(api_work, api_sha)
    local.requirement_git.pin(ui_work, ui_sha)
    mark_verified(local, detail, {"api": api_sha, "ui": ui_sha})

    ready = pending_keys(local, detail["id"])
    assert sorted(ready) == ["docs"]
    order = ready["docs"]
    assert not order["base_sha"]

    roles = roles_with_integrator(local)
    assert roles._prepare_dag_base(order) is True

    merged = local.requirements.detail(COMPANY, detail["id"])
    leaf = next(item for item in merged["orders"] if item["plan_item_key"] == "docs")
    assert leaf["base_sha"]
    assert leaf["base_sha"] not in {api_sha, ui_sha}
    # The materialized base is reachable through RequirementGit for downstream dispatch.
    pinned = local.requirement_git.checked(leaf["base_sha"])
    assert git(pinned, "show", leaf["base_sha"] + ":src/api/app.py") == "print('api')"
    assert git(pinned, "show", leaf["base_sha"] + ":src/web/page.js") == "console.log('ui')"

    # A second preparation round is a no-op rather than a conflicting re-freeze.
    refreshed = pending_keys(local, detail["id"])
    assert "docs" not in refreshed or refreshed["docs"]["base_sha"] == leaf["base_sha"]


def test_single_parent_base_is_the_parent_delivered_sha(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    req = create(local, repo, employee, skip=False, request_id="dag-single-parent")
    claim = approved_claim(local, req["id"])
    assert claim is not None
    custom = validate_executable_plan(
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
        {"spec": "线性依赖", "scenarios": []},
        execution_plan=custom,
        planner="execution-planner",
    )
    detail = local.requirements.detail(COMPANY, req["id"])
    api_work, api_sha = branch_commit(
        tmp_path, remote, "api-work", {"src/api/app.py": "print('api')\n"}
    )
    local.requirement_git.pin(api_work, api_sha)
    mark_verified(local, detail, {"api": api_sha})

    ready = pending_keys(local, detail["id"])
    assert sorted(ready) == ["docs"]
    roles = roles_with_integrator(local)
    assert roles._prepare_dag_base(ready["docs"]) is True
    merged = local.requirements.detail(COMPANY, detail["id"])
    leaf = next(item for item in merged["orders"] if item["plan_item_key"] == "docs")
    assert leaf["base_sha"] == api_sha


def test_scope_violation_escalates_requirement_instead_of_dispatching(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    detail = publish_parallel_plan(local, repo, employee, "dag-violation")
    api_work, api_sha = branch_commit(
        tmp_path,
        remote,
        "api-work",
        {"src/api/app.py": "print('api')\n", "src/web/page.js": "escape\n"},
    )
    ui_work, ui_sha = branch_commit(
        tmp_path, remote, "ui-work", {"src/web/page.js": "console.log('ui')\n"}
    )
    local.requirement_git.pin(api_work, api_sha)
    local.requirement_git.pin(ui_work, ui_sha)
    mark_verified(local, detail, {"api": api_sha, "ui": ui_sha})

    ready = pending_keys(local, detail["id"])
    roles = roles_with_integrator(local)
    assert roles._prepare_dag_base(ready["docs"]) is False

    with local.requirements.store._db() as db:
        row = db.execute(
            "SELECT status,reason FROM rd_requirements WHERE id=?", (detail["id"],)
        ).fetchone()
    assert row["status"] == "ESCALATED_TO_HUMAN"
    assert "scope_violation" in row["reason"]
    # Nothing may be dispatched while escalation is unresolved.
    assert pending_keys(local, detail["id"]) == {}


def test_ensure_materializes_missing_base_mirror_after_remote_head_moves(tmp_path):
    local, _repo, _employee, remote = setup(tmp_path)
    workspace = tmp_path / "advance"
    git(tmp_path, "clone", "-q", str(remote), str(workspace))
    (workspace / "feature.txt").write_text("x\n", encoding="utf-8")
    commit(workspace)
    git(workspace, "push", str(remote), "HEAD:refs/heads/main")
    sha = git(workspace, "rev-parse", "HEAD")
    assert not local.requirement_git.path(sha).is_dir()
    mirror = local.requirement_git.ensure(sha, str(remote), None)
    assert mirror.is_dir()
    assert local.requirement_git.checked(sha) == mirror
    assert local.requirement_git.ensure(sha, str(remote), None) == mirror


def test_ensure_rejects_sha_missing_on_remote(tmp_path):
    local, _repo, _employee, remote = setup(tmp_path)
    with pytest.raises(WorkspaceError):
        local.requirement_git.ensure("0" * 40, str(remote), None)
