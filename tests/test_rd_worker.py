"""Local Git and SQLite exercise the phase-C worker without remote services."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from devpilot.api.rd import authorize_rd_project
from devpilot.auth.store import AuthStore
from devpilot.rd import RdStore
from devpilot.rd.delivery import ExecutionIdentity, deliver_task_branch, run_fixed_checks
from devpilot.rd.docker_host import DockerHost, DockerPolicy
from devpilot.rd.docker_worker import DockerExecution
from devpilot.rd.images import ImageCatalog, ImageInputs
from devpilot.rd.local_worker import LocalWorkspace
from devpilot.rd.queue import LeaseQueue
from devpilot.rd.worker import ExecutionContext, NodePause, NodeResult, SavedExecution, Worker

COMPANY = "personal"
PASSWORD = "fixture-password-only-2026"


def fixture(tmp_path):
    auth = AuthStore(tmp_path / "auth", tmp_path / "unused.json")
    admin = auth.identity(auth.create_user("fixture_admin", PASSWORD, "admin"))
    auth.configure_company_with_git(
        admin["username"],
        COMPANY,
        {"fixture": "示例"},
        {"示例": ["https://example.invalid/project/fixture.git"]},
    )
    auth.create_user("fixture_owner", PASSWORD, "owner", COMPANY, admin)
    project_id = auth.registered_git_projects("fixture_owner", COMPANY)[0]["id"]
    origin = tmp_path / "origin"
    origin.mkdir()

    def run_git(*args):
        return subprocess.run(["git", "-C", str(origin), *args], check=True, capture_output=True)

    run_git("init", "-b", "develop")
    (origin / "tracked.txt").write_text("baseline\n", encoding="utf-8")
    (origin / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (origin / "requirements.txt").write_text("# fixture\n", encoding="utf-8")
    run_git("add", "tracked.txt", "Dockerfile", "requirements.txt")
    run_git(
        "-c",
        "user.name=QA",
        "-c",
        "user.email=qa@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "test baseline",
    )
    sha = run_git("rev-parse", "HEAD").stdout.decode().strip()
    store = RdStore(tmp_path / "rd")
    store.save_settings(
        COMPANY,
        {
            "global_concurrency": 1,
            "idle_timeout_seconds": 60,
            "retry_limit": 0,
            "retention_days": 1,
            "allowed_executors": ["codex"],
            "allowed_models": ["fixture"],
            "allowed_tools": [],
            "allowed_skills": [],
        },
    )
    employee = store.save_employee(
        COMPANY,
        project_id,
        "fixture_owner",
        {
            "memory": "",
            "prompt": "",
            "baseline_branch": "develop",
            "executor": "codex",
            "model": "fixture",
            "tools": [],
            "skills": [],
            "check_commands": ["pytest"],
            "rework_limit": 0,
            "concurrency_limit": 1,
        },
    )
    task = store.create_task(
        COMPANY,
        employee["id"],
        "fixture_owner",
        {
            "requirements": "核验本地工作区",
            "acceptance": "从独立 clone 保存并恢复未跟踪文件",
        },
    )
    return auth, store, task["id"], project_id, origin, sha


def test_separate_worker_process_clones_then_stops_at_unconfigured_environment(tmp_path):
    auth, store, task_id, project_id, origin, sha = fixture(tmp_path)
    pythonpath = str(Path(__file__).resolve().parents[1] / "src")
    process = subprocess.run(
        [
            sys.executable,
            "-m",
            "devpilot.rd.local_worker",
            "--auth-dir",
            str(auth.path.parent),
            "--rd-dir",
            str(store.root),
            "--origin",
            str(origin),
            "--project-id",
            project_id,
            "--holder",
            "fixture-worker",
            "--lease-seconds",
            "30",
            "--grace-seconds",
            "5",
            "--heartbeat-seconds",
            "1",
            "--idle-wait",
            "1",
            "--once",
        ],
        env=dict(os.environ, PYTHONPATH=pythonpath),
        capture_output=True,
        timeout=30,
    )
    assert process.returncode == 0, process.stderr
    trace = store.task(COMPANY, task_id)
    assert trace["task"]["status"] == "waiting_approval"
    assert trace["human_tasks"][0]["return_node"] == "environment"
    evidence = next(
        event["payload"]["result"]
        for event in trace["events"]
        if event["node"] == "repository" and event["kind"] == "attempt_finished"
    )
    assert evidence["baseline_sha"] == sha and evidence["task_branch"] == "rd/" + task_id
    assert "workspace_snapshot" in {item["kind"] for item in trace["artifacts"]}
    assert LeaseQueue(store).lease(COMPANY, task_id)["status"] == "released"


def test_worker_does_not_release_without_a_checkpoint(tmp_path):
    auth, store, task_id, project_id, origin, _sha = fixture(tmp_path)
    local = LocalWorkspace(store, project_id, origin)

    def unavailable_checkpoint(task, lease):
        return SavedExecution(False, False)

    worker = Worker(
        store,
        COMPANY,
        "fixture-worker",
        lease_seconds=30,
        grace_seconds=5,
        heartbeat_seconds=1,
        authorize=lambda company, actor, project: authorize_rd_project(
            auth, company, actor, project
        ),
        handlers={"validate": lambda context: NodeResult(), "repository": local.repository},
        prepare=local.prepare,
        suspend=unavailable_checkpoint,
    )
    assert worker.run_once() == task_id
    trace = store.task(COMPANY, task_id)
    assert trace["task"]["current_node"] == "environment"
    assert any(event["kind"] == "checkpoint_blocked" for event in trace["events"])
    assert LeaseQueue(store).lease(COMPANY, task_id)["status"] == "active"


def test_worker_reconciles_quarantined_lease_and_resumes_task(tmp_path):
    auth, store, task_id, project_id, origin, _sha = fixture(tmp_path)
    local = LocalWorkspace(store, project_id, origin)
    queue = LeaseQueue(store)
    lease = queue.claim_next(COMPANY, "dead-worker", lease_seconds=30, grace_seconds=5)
    assert lease["task_id"] == task_id
    store.begin_attempt(
        COMPANY,
        task_id,
        node="validate",
        auth_check=lambda company, actor, project: authorize_rd_project(
            auth, company, actor, project
        ),
        lease=lease,
    )
    queue.recover_expired(COMPANY, now=queue.clock() + 60)
    assert queue.lease(COMPANY, task_id)["status"] == "quarantined"
    assert [row["task_id"] for row in queue.quarantined(COMPANY)] == [task_id]
    # The backend refuses reconciliation while nothing resumable exists.
    assert local.reconcile({"task_id": task_id, "company": COMPANY}) is False

    worker = Worker(
        store,
        COMPANY,
        "fixture-worker",
        lease_seconds=30,
        grace_seconds=5,
        heartbeat_seconds=1,
        authorize=lambda company, actor, project: authorize_rd_project(
            auth, company, actor, project
        ),
        handlers={"validate": lambda context: NodeResult(), "repository": local.repository},
        prepare=local.prepare,
        suspend=local.suspend,
        reconcile=local.reconcile,
    )
    worker.reconcile_quarantined()
    assert queue.lease(COMPANY, task_id)["status"] == "quarantined"

    task_dir = local.workspaces.tasks_root / task_id
    task_dir.mkdir(parents=True)
    marker = task_dir / "workspace.json"
    marker.write_text("{}", encoding="utf-8")
    assert local.reconcile({"task_id": task_id, "company": COMPANY}) is True
    marker.unlink()

    worker.reconcile = lambda lease: True
    worker.reconcile_quarantined()
    released = queue.lease(COMPANY, task_id)
    assert released["status"] == "released" and released["quarantine_reason"] == "reconciled"
    assert store.task(COMPANY, task_id)["task"]["status"] == "queued"

    assert worker.run_once() == task_id
    trace = store.task(COMPANY, task_id)
    assert trace["task"]["status"] == "waiting_approval"
    assert trace["task"]["lease"]["fencing_token"] > lease["fencing_token"]
    fenced = next(
        attempt
        for attempt in trace["attempts"]
        if attempt["node"] == "validate" and attempt["attempt_no"] == 1
    )
    assert fenced["status"] == "failed" and "已停止" in fenced["error"]


def test_same_task_trace_with_real_local_git_and_execution_protocol_fixtures(tmp_path):
    auth, store, task_id, project_id, origin, sha = fixture(tmp_path)
    local = LocalWorkspace(store, project_id, origin)
    repo = local.workspaces.tasks_root / task_id / "repo"
    catalog = ImageCatalog(store)
    checks = []
    digest = "sha256:" + "a" * 64

    def git(*args):
        return (
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
            .stdout.decode()
            .strip()
        )

    def identity():
        return ExecutionIdentity(git("rev-parse", "HEAD"), digest, "protocol fixture")

    def environment(context):
        ready = catalog.ensure(
            COMPANY,
            project_id,
            ImageInputs(repo, "Dockerfile", ("requirements.txt",)),
            build=lambda inputs: digest,
            inspect=lambda image: image,
        )
        return NodeResult(evidence={"source": "protocol_fixture", "digest": ready.digest})

    def execute(context):
        untracked = repo / "checkpoint.txt"
        if not context.task.get("lease") or not local.artifacts.list(COMPANY, task_id):
            untracked.write_text("回到同一任务", encoding="utf-8")
            return NodeResult(pause_kind="sql_feedback", evidence={"sql": "SELECT 1"})
        assert untracked.read_text(encoding="utf-8") == "回到同一任务"
        context.authorize()
        git("add", "checkpoint.txt")
        git(
            "-c",
            "user.name=QA",
            "-c",
            "user.email=qa@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-m",
            "fixture change",
        )
        return NodeResult(evidence={"source": "protocol_fixture", "sha": identity().sha})

    def fixed_checks(context):
        evidence = run_fixed_checks(
            context.attempt["config"],
            identity=identity,
            execute=lambda command: 0,
            authorize=context.authorize,
        )
        checks.append(evidence)
        report = local.artifacts.publish_bytes(
            COMPANY,
            task_id,
            "test_report",
            b"check protocol fixture only",
            lease_token=context.lease["fencing_token"],
        )
        return NodeResult(
            evidence={
                "source": "protocol_fixture",
                "sha": evidence.identity.sha,
                "image_digest": digest,
                "report_id": report["id"],
            }
        )

    def delivery(context):
        result = deliver_task_branch(
            task_id,
            baseline_sha=sha,
            identity=identity,
            commands=("pytest",),
            evidence=checks[-1],
            accepted=True,
            push_enabled=False,
            authorize=context.authorize,
        )
        assert result.status == "not_pushed"
        return NodeResult(
            status="skipped", evidence={"delivery_status": result.status, "reason": result.reason}
        )

    worker = Worker(
        store,
        COMPANY,
        "fixture-worker",
        lease_seconds=60,
        grace_seconds=5,
        heartbeat_seconds=1,
        authorize=lambda company, actor, project: authorize_rd_project(
            auth, company, actor, project
        ),
        handlers={
            "validate": lambda context: NodeResult(),
            "repository": local.repository,
            "environment": environment,
            "execute": execute,
            "checks": fixed_checks,
            "delivery": delivery,
            "knowledge": lambda context: NodeResult(
                status="skipped", evidence={"reason": "代码未推送，等待实际交付"}
            ),
            "cleanup": local.cleanup,
        },
        prepare=local.prepare,
        suspend=local.suspend,
    )
    assert worker.run_once() == task_id
    waiting = store.task(COMPANY, task_id)
    assert waiting["task"]["status"] == "waiting_user"
    assert waiting["task"]["lease"]["status"] == "released"
    # Rehearse the documented consistent backup while the fixture worker is idle.
    restored_root = tmp_path / "restored"
    restored_root.mkdir()
    with (
        closing(sqlite3.connect(store.path)) as source,
        closing(sqlite3.connect(restored_root / store.path.name)) as backup,
    ):
        source.backup(backup)
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        backup.execute("DROP TABLE rd_image_builds")
        backup.execute("PRAGMA user_version=4")
        backup.commit()
    shutil.copytree(store.root / "artifacts", restored_root / "artifacts")
    shutil.copytree(store.root / "workspaces", restored_root / "workspaces")
    restored_store = RdStore(restored_root)
    restored_local = LocalWorkspace(restored_store, project_id, origin)
    restored_trace = restored_store.task(COMPANY, task_id)
    assert restored_trace["task"]["status"] == waiting["task"]["status"]
    assert restored_trace["human_tasks"][0]["id"] == waiting["human_tasks"][0]["id"]
    assert restored_local.workspaces.reopen(task_id)["baseline_sha"] == sha
    restored_local.prepare(restored_trace["task"], restored_trace["task"]["lease"])
    assert (restored_local.workspaces.tasks_root / task_id / "repo" / "checkpoint.txt").is_file()
    (repo / "checkpoint.txt").unlink()
    store.decide(
        COMPANY,
        task_id,
        waiting["human_tasks"][0]["id"],
        "fixture_owner",
        {"decision": "sql_executed", "feedback": "测试反馈，未执行真实 SQL"},
    )
    assert worker.run_once() == task_id
    trace = store.task(COMPANY, task_id)
    assert trace["task"]["status"] == "succeeded"
    assert trace["task"]["delivery_status"] == trace["task"]["knowledge_status"] == "skipped"
    assert trace["task"]["lease"]["fencing_token"] > waiting["task"]["lease"]["fencing_token"]
    assert trace["human_tasks"][0]["feedback_source"] == "user_feedback"
    assert len(trace["nodes"]) == 9 and checks[0].identity.sha != sha
    print(
        json.dumps(
            {
                "task_id": task_id,
                "baseline_sha": sha,
                "nodes": len(trace["nodes"]),
                "task_state": trace["task"]["status"],
                "feedback_source": "user_feedback",
                "lease_generations": [
                    waiting["task"]["lease"]["fencing_token"],
                    trace["task"]["lease"]["fencing_token"],
                ],
                "delivery": "not_pushed",
                "knowledge": "skipped",
                "restored_fixture": True,
                "docker_and_cli": "protocol_fixture",
            }
        )
    )


def test_node_pause_suspends_attempt_and_releases_lease(tmp_path):
    auth, store, task_id, project_id, origin, _sha = fixture(tmp_path)
    local = LocalWorkspace(store, project_id, origin)

    def paused(context):
        raise NodePause("execution_unavailable", {"message": "fixture pause"})

    worker = Worker(
        store,
        COMPANY,
        "fixture-worker",
        lease_seconds=30,
        grace_seconds=5,
        heartbeat_seconds=1,
        authorize=lambda company, actor, project: authorize_rd_project(
            auth, company, actor, project
        ),
        handlers={"validate": paused},
        prepare=local.prepare,
        suspend=local.suspend,
    )
    assert worker.run_once() == task_id
    trace = store.task(COMPANY, task_id)
    assert trace["task"]["status"] == "waiting_approval"
    attempt = next(item for item in trace["attempts"] if item["node"] == "validate")
    assert attempt["status"] == "paused"
    human = trace["human_tasks"][0]
    assert human["status"] == "open" and human["kind"] == "execution_unavailable"
    assert human["context"] == {"message": "fixture pause"}
    assert human["return_node"] == "validate"
    assert LeaseQueue(store).lease(COMPANY, task_id)["status"] == "released"


def test_image_build_failure_pauses_then_explicit_retry_rebuilds(tmp_path):
    project = tmp_path / "image-context"
    project.mkdir()
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (project / "requirements.txt").write_text("one", encoding="utf-8")
    store = RdStore(tmp_path / "rd")
    digest = "sha256:" + "b" * 64
    builds = []
    healthy = {"build": False}

    def runner(argv, **kwargs):
        if "build" in argv:
            builds.append(argv)
            return SimpleNamespace(returncode=0 if healthy["build"] else 1, stdout="", stderr="")
        if "image" in argv and "inspect" in argv:
            return SimpleNamespace(returncode=0, stdout=digest + "\n", stderr="")
        raise AssertionError(argv)

    host = DockerHost(("docker",), runner=runner, catalog=ImageCatalog(store))
    worker = object.__new__(DockerExecution)
    worker.local = SimpleNamespace(project_id="fixture")
    worker.inputs = ImageInputs(project, "Dockerfile", ("requirements.txt",))
    worker.policy = DockerPolicy(
        network="none",
        build_network="none",
        user="1000:1000",
        workspace_root=tmp_path,
        build_timeout_seconds=30,
        stop_timeout_seconds=5,
    )
    worker.context = project
    worker.host = host
    context = ExecutionContext(
        task={"company": COMPANY, "id": "task-fixture"},
        attempt={},
        lease={},
        progress=lambda kind, payload: None,
        authorize=lambda: None,
        stop_requested=lambda: False,
    )
    with pytest.raises(NodePause) as paused:
        worker._image(context)
    assert paused.value.kind == "execution_unavailable"
    assert paused.value.evidence["message"].startswith("任务镜像不可用")
    with store._db() as db:
        row = db.execute("SELECT status FROM rd_image_builds").fetchone()
    assert row["status"] == "failed"

    healthy["build"] = True
    rebuilt = worker._image(context)
    assert rebuilt.digest == digest and not rebuilt.reused
    assert len(builds) == 2


def _delivery_context(project_id):
    return ExecutionContext(
        task={"company": COMPANY, "id": "task-fixture"},
        attempt={"config": {"effective": {"project_id": project_id}}},
        lease={},
        progress=lambda kind, payload: None,
        authorize=lambda: None,
        stop_requested=lambda: False,
    )


def test_delivery_url_worker_project_uses_configured_remote(tmp_path):
    worker = object.__new__(DockerExecution)
    worker.local = SimpleNamespace(project_id="worker-project", sources_root=tmp_path / "sources")
    worker.delivery_remote = {"url": "git@example.com:acme/devpilot.git"}
    worker._git = lambda *args, **kwargs: pytest.fail("Worker 自身项目不应读取项目源克隆")
    assert (
        worker._delivery_url(_delivery_context("worker-project"))
        == "git@example.com:acme/devpilot.git"
    )


def test_delivery_url_other_project_reads_source_origin(tmp_path):
    worker = object.__new__(DockerExecution)
    worker.local = SimpleNamespace(project_id="worker-project", sources_root=tmp_path / "sources")
    worker.delivery_remote = {"url": "git@example.com:acme/devpilot.git"}
    source = worker.local.sources_root / "other-project"
    (source / ".git").mkdir(parents=True)
    worker._git = lambda args, cwd, *, check=True: "git@example.com:acme/one-page-resume.git"
    assert (
        worker._delivery_url(_delivery_context("other-project"))
        == "git@example.com:acme/one-page-resume.git"
    )


def test_delivery_url_other_project_rejects_non_ssh_origin(tmp_path):
    worker = object.__new__(DockerExecution)
    worker.local = SimpleNamespace(project_id="worker-project", sources_root=tmp_path / "sources")
    worker.delivery_remote = {"url": "git@example.com:acme/devpilot.git"}
    source = worker.local.sources_root / "other-project"
    (source / ".git").mkdir(parents=True)
    worker._git = lambda args, cwd, *, check=True: "https://gitee.com/x/y.git"
    with pytest.raises(NodePause) as paused:
        worker._delivery_url(_delivery_context("other-project"))
    assert paused.value.kind == "execution_unavailable"


def test_delivery_url_other_project_missing_source_clone(tmp_path):
    worker = object.__new__(DockerExecution)
    worker.local = SimpleNamespace(project_id="worker-project", sources_root=tmp_path / "sources")
    worker.delivery_remote = {"url": "git@example.com:acme/devpilot.git"}
    worker._git = lambda *args, **kwargs: pytest.fail("源克隆不存在时不应调用 git")
    with pytest.raises(NodePause) as paused:
        worker._delivery_url(_delivery_context("other-project"))
    assert paused.value.kind == "execution_unavailable"


def test_tool_gateway_config_no_longer_blocks_execution_but_skills_still_do():
    worker = object.__new__(DockerExecution)
    worker.offline_fixture = True
    assert (
        worker._execution_unavailable_reason({"executor": "codex", "tools": ["git"]}, None, None)
        is None
    )
    assert "Skills" in worker._execution_unavailable_reason(
        {"executor": "codex", "tools": ["git"], "skills": ["demo"]}, None, None
    )
