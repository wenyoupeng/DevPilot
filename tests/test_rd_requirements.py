"""Exercise requirement control, Git and the managed Worker with synthetic QA evidence."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from devpilot.rd.delivery import CheckEvidence, ExecutionIdentity, checks_hash
from devpilot.rd.docker_host import DockerPolicy
from devpilot.rd.docker_worker import DockerExecution
from devpilot.rd.local_worker import LocalWorkspace
from devpilot.rd.pull_requests import (
    PullRequestAutomation,
    PullRequestHandle,
    PullRequestProviderError,
    PullRequestService,
    PullRequestSpec,
    PullRequestStore,
)
from devpilot.rd.queue import LeaseQueue
from devpilot.rd.requirement_contract import changed_protected, sanitized_repro
from devpilot.rd.requirement_qa import RequirementQA, acceptance_items
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.requirements import APPROVAL_SECONDS
from devpilot.rd.storage import ConflictError, RdStore
from devpilot.rd.worker import NodeResult, Worker

COMPANY = "personal"
ACTOR = "owner"
PROJECT = "sample"
PRIVATE = "synthetic-private-fixture-value-12345"
CASE = {"type": "CLI", "public_expectation": "入口正确处理参数", "args": [PRIVATE], "exit_code": 0}


class FakePullRequestProvider:
    name = "fake"

    def __init__(self):
        self.calls: list[PullRequestSpec] = []
        self.existing: dict[tuple[str, str], PullRequestHandle] = {}

    def create_or_reuse(self, spec: PullRequestSpec) -> PullRequestHandle:
        self.calls.append(spec)
        key = (spec.repository, spec.head_branch)
        if key not in self.existing:
            self.existing[key] = PullRequestHandle(
                number=str(len(self.existing) + 1),
                url="https://example.invalid/pulls/" + str(len(self.existing) + 1),
                state="open",
                head_sha=spec.head_sha,
            )
        return self.existing[key]

    def get(self, spec: PullRequestSpec, number: str) -> PullRequestHandle:
        handle = self.existing.get((spec.repository, spec.head_branch))
        if handle is None or handle.number != number:
            raise PullRequestProviderError("PR 不存在")
        return handle


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def commit(root: Path) -> None:
    git(root, "add", "--all")
    git(
        root,
        "-c",
        "user.name=QA",
        "-c",
        "user.email=qa@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "本地验收样本",
    )


def setup(tmp_path: Path, *, empty: bool = False):
    store = RdStore(tmp_path / "rd")
    store.save_settings(
        COMPANY,
        dict(
            global_concurrency=1,
            idle_timeout_seconds=60,
            retry_limit=0,
            retention_days=2,
            allowed_executors=["codex"],
            allowed_models=["fixture"],
            allowed_tools=[],
            allowed_skills=[],
        ),
    )
    employee = store.save_employee(
        COMPANY,
        PROJECT,
        ACTOR,
        dict(
            baseline_branch="main",
            executor="codex",
            model="fixture",
            memory="",
            prompt="",
            tools=[],
            skills=[],
            check_commands=["test"],
            rework_limit=0,
            concurrency_limit=1,
        ),
    )
    remote = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    if not empty:
        source = tmp_path / "seed"
        git(tmp_path, "init", "-b", "main", str(source))
        (source / "app.py").write_text("print('ready')\n", encoding="utf-8")
        commit(source)
        git(source, "push", str(remote), "HEAD:refs/heads/main")
    local = LocalWorkspace(store, PROJECT, remote)
    branch, sha, summary, initialized = local.requirement_git.inspect(
        str(remote), None, "main", initialize=empty
    )
    repo = local.requirements.bind(
        COMPANY,
        "业务",
        PROJECT,
        "physical",
        str(remote),
        branch,
        sha,
        summary,
        initialized=initialized,
    )
    return local, repo, employee, remote


def create(local, repo, employee, *, skip=True, request_id="submission-1"):
    return local.requirements.create(
        COMPANY,
        ACTOR,
        dict(
            repo_id=repo["id"],
            employee_id=employee["id"],
            request_id=request_id,
            objective="增加验收入口",
            skip_pm=skip,
            scenarios=[CASE] if skip else [],
            protected_paths=["protected"],
        ),
        lambda _: True,
    )


def test_repo_lock_idempotency_and_holdout_visibility(tmp_path):
    local, repo, employee, remote = setup(tmp_path)
    other = local.requirements.bind(
        COMPANY,
        "并行业务",
        PROJECT,
        "physical",
        str(remote),
        "main",
        repo["head_sha"],
        repo["capability_summary"],
        initialized=False,
    )
    req = create(local, repo, employee)
    assert req["status"] == "SPEC_APPROVED" and req["mode"] == "EXISTING"
    assert PRIVATE not in json.dumps(req, ensure_ascii=False)
    assert req["id"] == create(local, repo, employee)["id"]
    with pytest.raises(ConflictError, match="仓库已有"):
        create(local, other, employee, request_id="submission-2")
    with (
        local.requirements.initializing("physical"),
        pytest.raises(ConflictError, match="初始化"),
        local.requirements.initializing("physical"),
    ):
        pytest.fail("第二个仓库绑定已获得初始化资格")
    local.requirements.control(COMPANY, req["id"], "cancel")
    local.requirements.expire(COMPANY)
    assert create(local, other, employee, request_id="submission-2")["repo_id"] == other["id"]


def test_empty_git_seed_and_staged_diff_cover_untracked_and_rename(tmp_path):
    local, repo, _, remote = setup(tmp_path, empty=True)
    assert repo["is_bootstrapped"] and repo["capability_summary"]["source_count"] == 0
    assert set(git(remote, "ls-tree", "--name-only", "main").splitlines()) == {
        ".gitignore",
        "README.md",
    }
    assert local.requirement_git.inspect(str(remote), None, "main")[1] == repo["head_sha"]
    record = local.workspaces.prepare(
        "a" * 32, local.requirement_git.checked(repo["head_sha"]), "baseline"
    )
    work = Path(record["workspace"])
    (work / ".github" / "workflows").mkdir(parents=True)
    (work / ".github" / "workflows" / "new.yml").write_text("name: sample", encoding="utf-8")
    git(work, "mv", "README.md", "RENAMED.md")
    git(work, "add", "--all")
    staged = local.requirement_git.stage_paths(work, repo["head_sha"])
    assert staged == {"README.md", "RENAMED.md", ".github/workflows/new.yml"}
    assert changed_protected(staged, [], bootstrap=True)
    assert changed_protected({"agents.md"}, [], bootstrap=False)


def test_product_card_expiry_and_confirmed_answers(tmp_path):
    local, repo, employee, _ = setup(tmp_path, empty=True)
    clock = [100.0]
    local.requirements.clock = lambda: clock[0]
    req = create(local, repo, employee, skip=False)
    claim = local.requirements.claim_pm(COMPANY)
    assert claim is not None
    with pytest.raises(ValueError, match="空仓"):
        local.requirements.finish_pm(claim, {"questions": []})
    cards = {
        "questions": [
            dict(
                category="TECH_STACK", question="技术栈", options=["Python", "Go"], recommended="2"
            ),
            dict(category="DELIVERY", question="交付形态", options=["CLI"], recommended="1"),
        ]
    }
    local.requirements.finish_pm(claim, cards)
    current = local.requirements.detail(COMPANY, req["id"])
    assert current["deadline"] == clock[0] + APPROVAL_SECONDS
    local.requirements.approve(
        COMPANY,
        req["id"],
        {
            "revision": 0,
            "answers": [
                {"question_id": "Q1", "selected_option_id": "1"},
                {"question_id": "Q2", "selected_option_id": "1"},
            ],
            "scenarios": [CASE],
        },
    )
    final = local.requirements.claim_pm(COMPANY)
    assert final is not None
    local.requirements.finish_pm(final, {"spec": "实现已确认的入口", "scenarios": []})
    detail = local.requirements.detail(COMPANY, req["id"])
    assert "技术栈 → Python" in detail["spec"] and PRIVATE not in detail["spec"]
    assert [item["kind"] for item in detail["orders"]] == ["BOOTSTRAP", "FEATURE"]
    local.requirements.control(COMPANY, req["id"], "cancel")
    local.requirements.expire(COMPANY)
    next_req = create(local, repo, employee, skip=False, request_id="next")
    local.requirements.finish_pm(local.requirements.claim_pm(COMPANY), cards)
    clock[0] += APPROVAL_SECONDS
    local.requirements.expire(COMPANY)
    assert local.requirements.detail(COMPANY, next_req["id"])["status"] == "EXPIRED"


class FixtureDocker:
    def __init__(self, exit_codes):
        self.exit_codes = iter(exit_codes)
        self.resources: set[str] = set()

    def start_attached(self, image, scratch, command, **options):
        assert scratch.name == "qa-scratch" and (scratch / ".git").is_dir()
        assert not (scratch / "holdout_scenarios.json").exists()
        assert options["policy"].network == "none"
        name = options["qa_name"].removeprefix("devpilot-qa-").removesuffix("-app")
        self.resources.add(name)
        options["before_start"](SimpleNamespace(id=name))
        return SimpleNamespace(
            close_input=lambda: None,
            readline=lambda **kwargs: b"",
            wait=lambda **kwargs: next(self.exit_codes),
        )

    def remove_qa_resources(self, run_id, policy):
        self.resources.discard(run_id)


@pytest.mark.parametrize(("greenfield", "rework"), [(False, False), (False, True), (True, False)])
def test_managed_worker_full_delivery(tmp_path, greenfield, rework):
    local, repo, employee, remote = setup(tmp_path, empty=greenfield)
    store = local.artifacts.store
    req = create(local, repo, employee)

    def authorize(*_):
        return True

    roles = RequirementRoles(local.requirements, local.requirement_git, authorize)
    runtime = object.__new__(DockerExecution)
    runtime.local, runtime.store = local, store
    runtime.requirements, runtime.requirement_git = local.requirements, local.requirement_git
    runtime.delivery_remote, runtime.remote = None, remote
    pull_provider = FakePullRequestProvider()
    runtime.pull_request_provider = pull_provider
    image = SimpleNamespace(digest="sha256:" + "a" * 64)
    runtime._image = lambda *_: image
    host = FixtureDocker([0, 0, 0, 0] if greenfield else ([1, 0] if rework else [0]))
    policy = DockerPolicy(
        network="none",
        build_network="none",
        user="1000:1000",
        workspace_root=local.workspaces.tasks_root,
        build_timeout_seconds=30,
        stop_timeout_seconds=5,
    )
    profile = {
        "cli": ["python3", "app.py"],
        "bootstrap": {"install": ["true"], "check": ["true"], "smoke": ["true"]},
    }
    runtime.requirement_qa = RequirementQA(
        local.requirements, local.requirement_git, host, policy, {PROJECT: profile}
    )
    fixed: dict[str, tuple[CheckEvidence, str]] = {}
    runtime._identity = lambda context, image: ExecutionIdentity(
        git(runtime._workspace(context.task["id"]), "rev-parse", "HEAD"), image.digest, "fixture"
    )
    runtime._check_evidence = lambda task: fixed[task["id"]]

    def execute(context):
        order = local.requirements.order(context.task["id"])
        workspace = runtime._workspace(context.task["id"])
        local.requirements.mark_running(
            order,
            context.lease["fencing_token"],
            local.workspaces.reopen(context.task["id"])["baseline_sha"],
        )
        if order["kind"] == "BOOTSTRAP":
            (workspace / "AGENTS.md").write_text("# 项目约定\n", encoding="utf-8")
        else:
            if greenfield:
                assert (workspace / "AGENTS.md").exists()
            (workspace / "app.py").write_text(f"print({order['retry_count']})\n", encoding="utf-8")
        commit(workspace)
        return NodeResult()

    def checks(context):
        identity = runtime._identity(context, image)
        evidence = CheckEvidence(identity, checks_hash(("test",)), (0,))
        fixed[context.task["id"]] = (evidence, identity.sha)
        return runtime._verify_requirement(
            context, local.requirements.order(context.task["id"]), image, identity.sha
        )

    worker = Worker(
        store,
        COMPANY,
        "fixture",
        lease_seconds=30,
        grace_seconds=5,
        heartbeat_seconds=1,
        authorize=authorize,
        prepare=local.prepare,
        suspend=local.suspend,
        handlers={
            "validate": lambda _: NodeResult(),
            "repository": local.repository,
            "environment": lambda _: NodeResult(),
            "execute": execute,
            "checks": checks,
            "delivery": runtime.delivery,
            "knowledge": runtime.knowledge,
            "cleanup": local.cleanup,
        },
    )
    for _ in range(3):
        roles.maintain(COMPANY)
        worker.run_once()
        detail = local.requirements.detail(COMPANY, req["id"])
        if detail["delivery_approval"]:
            break
    approval = detail["delivery_approval"]
    assert approval is not None, detail
    assert detail["status"] == "AWAITING_DELIVERY_APPROVAL" and not host.resources
    assert not git(remote, "branch", "--list", "rd/*")
    store.decide(COMPANY, approval["task_id"], approval["id"], ACTOR, {"decision": "approve"})
    worker.run_once()
    ready = local.requirements.detail(COMPANY, req["id"])
    assert ready["status"] == "READY_FOR_MERGE", ready
    feature = ready["orders"][-1]
    assert int(rework) == feature["retry_count"]
    assert git(remote, "rev-parse", "refs/heads/" + ready["branch"]) == feature["delivered_sha"]
    pull_request = PullRequestStore(store).by_task(COMPANY, feature["task_id"])
    assert pull_request is not None
    assert pull_request["state"] == "open" and pull_request["number"] == "1"
    assert pull_request["head_branch"] == ready["branch"]
    assert pull_request["head_sha"] == feature["delivered_sha"]
    assert pull_provider.calls[0].base_branch == "main"
    assert pull_provider.calls[0].repository == "uat://git-fixture"
    detail_pr = ready["pull_requests"][0]
    assert detail_pr["number"] == "1" and detail_pr["state"] == "open"
    assert detail_pr["url"].startswith("https://example.invalid/")
    assert PRIVATE not in json.dumps(store.task(COMPANY, approval["task_id"]), ensure_ascii=False)
    with pytest.raises(ConflictError, match="尚未确认进入目标分支"):
        local.requirements.archive_verified_merge(COMPANY, req["id"])
    assert local.requirements.detail(COMPANY, req["id"])["status"] == "READY_FOR_MERGE"

    merging = tmp_path / "merging"
    git(tmp_path, "clone", str(remote), str(merging))
    git(merging, "config", "user.email", "reviewer@example.invalid")
    git(merging, "config", "user.name", "reviewer")
    git(merging, "merge", "--no-edit", "origin/" + ready["branch"])
    git(merging, "push", "origin", "HEAD:main")
    merged = git(remote, "rev-parse", "refs/heads/main")

    key = (pull_provider.calls[0].repository, pull_provider.calls[0].head_branch)
    provider_pr = pull_provider.existing[key]
    pull_provider.existing[key] = PullRequestHandle(
        number=provider_pr.number,
        url=provider_pr.url,
        state="merged",
        head_sha=provider_pr.head_sha,
    )
    automation = PullRequestAutomation(
        PullRequestService(PullRequestStore(store), pull_provider), local.requirements
    )
    result = automation.reconcile(COMPANY)
    assert result["pull_requests"][0]["state"] == "merged"
    assert result["merge_backfill"] == [
        {
            "pull_request_id": pull_request["id"],
            "requirement_id": req["id"],
            "archived": True,
            "error": "",
            "head_sha": merged,
        }
    ]
    assert local.requirements.detail(COMPANY, req["id"])["status"] == "ARCHIVED"
    with pytest.raises(ConflictError, match="不支持此操作"):
        local.requirements.control(COMPANY, req["id"], "confirm-merge")

    from devpilot.rd.profiles import ProfileStore

    changes = ProfileStore(local.requirements).list_changes(COMPANY)
    assert len(changes) == 1 and changes[0]["source"] == "requirement"
    assert changes[0]["source_id"] == req["id"] and changes[0]["sha"] == feature["delivered_sha"]
    assert changes[0]["merge_verified"] is True and changes[0]["status"] == "pending"
    repos = local.requirements.repositories(COMPANY)
    assert repos[0]["head_sha"] == merged


def test_reaper_attempt_caps_are_kept_in_sqlite(tmp_path):
    local, repo, employee, _ = setup(tmp_path)
    store = local.artifacts.store
    req = create(local, repo, employee)
    RequirementRoles(local.requirements, local.requirement_git, lambda *_: True).maintain(COMPANY)
    now = [1000.0]
    queue = LeaseQueue(store, clock=lambda: now[0])
    for _ in range(3):
        lease = queue.claim_next(COMPANY, "fixture", lease_seconds=10, grace_seconds=1)
        assert lease is not None
        store.begin_attempt(COMPANY, lease["task_id"], lease=lease, auth_check=lambda *_: True)
        now[0] += 15
        assert len(queue.recover_expired(COMPANY)) == 1
        queue.reconcile(lease, process_stopped=True, workspace_reconciled=True)
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["status"] == "ESCALATED_TO_HUMAN"
    assert detail["orders"][0]["infra_retry_count"] == 2

    task_id = detail["orders"][0]["task_id"]
    human = store.task(COMPANY, task_id)["human_tasks"][-1]
    assert human["kind"] == "retry_exhausted"
    store.decide(COMPANY, task_id, human["id"], "fixture_owner", {"decision": "resume"})
    lease = queue.claim_next(COMPANY, "fixture", lease_seconds=10, grace_seconds=1)
    assert lease is not None
    order = local.requirements.order(task_id)
    assert order is not None and order["status"] == "BLOCKED"
    local.requirements.mark_running(order, lease["fencing_token"], order["base_sha"])
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["status"] == "DEV_IN_PROGRESS"
    assert detail["orders"][0]["status"] == "DEV_RUNNING"
    assert detail["orders"][0]["infra_retry_count"] == 0


def test_structured_evidence_default_fail_and_private_overlap():
    cases = [{**CASE, "spec_id": "SPEC-01"}]
    assert acceptance_items(cases, [{"spec_id": "SPEC-01", "code": 0, "matched": True}])[0][
        "passed"
    ]
    assert not acceptance_items(cases, [{"spec_id": "SPEC-01", "code": False, "matched": True}])[0][
        "passed"
    ]
    for evidence in ([], [{"spec_id": "SPEC-01"}] * 2):
        with pytest.raises(ValueError, match="证据"):
            acceptance_items(cases, evidence)
    report = dict(
        method_or_entry="入口",
        input_summary=PRIVATE,
        expected_behavior="接受文本",
        actual_error="返回失败",
    )
    with pytest.raises(ValueError, match="私有"):
        sanitized_repro(report, "确认文本处理", cases)
    assert sanitized_repro(report, "公开样例 " + PRIVATE, cases) == report


def test_mark_running_recovers_awaiting_human_approval_after_resume(tmp_path):
    """人工 resume 后需求处于 AWAITING_HUMAN_APPROVAL 时开发必须能继续。

    升级人工的需求经 control(resume) 修订后进入 AWAITING_HUMAN_APPROVAL，
    而人工单 resume 决策本身已经表达了继续开发的意图；mark_running 不能把
    这种状态误判为"工单已停止"，否则任务陷入无声的租约过期循环。
    """
    local, repo, employee, _ = setup(tmp_path)
    store = local.artifacts.store
    req = create(local, repo, employee)
    RequirementRoles(local.requirements, local.requirement_git, lambda *_: True).maintain(COMPANY)
    now = [1000.0]
    queue = LeaseQueue(store, clock=lambda: now[0])
    for _ in range(3):
        lease = queue.claim_next(COMPANY, "fixture", lease_seconds=10, grace_seconds=1)
        assert lease is not None
        store.begin_attempt(COMPANY, lease["task_id"], lease=lease, auth_check=lambda *_: True)
        now[0] += 15
        assert len(queue.recover_expired(COMPANY)) == 1
        queue.reconcile(lease, process_stopped=True, workspace_reconciled=True)
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["status"] == "ESCALATED_TO_HUMAN"

    task_id = detail["orders"][0]["task_id"]
    human = store.task(COMPANY, task_id)["human_tasks"][-1]
    assert human["kind"] == "retry_exhausted"
    store.decide(COMPANY, task_id, human["id"], "fixture_owner", {"decision": "resume"})
    # 需求级 resume 把规格送回审批态（revision 不变），模拟事故中的状态错位。
    local.requirements.control(COMPANY, req["id"], "resume")
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["status"] == "AWAITING_HUMAN_APPROVAL"

    lease = queue.claim_next(COMPANY, "fixture", lease_seconds=10, grace_seconds=1)
    assert lease is not None
    order = local.requirements.order(task_id)
    assert order is not None and order["status"] == "BLOCKED"
    local.requirements.mark_running(order, lease["fencing_token"], order["base_sha"])
    detail = local.requirements.detail(COMPANY, req["id"])
    assert detail["status"] == "DEV_IN_PROGRESS"
    assert detail["orders"][0]["status"] == "DEV_RUNNING"
    assert detail["orders"][0]["infra_retry_count"] == 0
