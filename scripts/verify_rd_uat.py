"""Run a disposable real-Docker RD trace against an explicitly isolated UAT daemon."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import tempfile
from dataclasses import asdict
from functools import partial
from pathlib import Path

from devpilot.api.rd import PERSONAL_COMPANY, authorize_rd_project
from devpilot.auth.store import AuthStore
from devpilot.rd.delivery import (
    ExecutionIdentity,
    deliver_task_branch,
    knowledge_candidate,
    run_fixed_checks,
)
from devpilot.rd.docker_host import DockerHost, DockerPolicy
from devpilot.rd.images import ImageCatalog, ImageInputs, checkpoint_before_switch
from devpilot.rd.local_worker import LocalWorkspace
from devpilot.rd.storage import RdStore
from devpilot.rd.worker import NodeResult, SavedExecution, Worker


def _git(directory, *args, check=True):
    return subprocess.run(
        [
            "git",
            "-C",
            str(directory),
            "-c",
            "protocol.file.allow=always",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=check,
        text=True,
        capture_output=True,
        timeout=30,
    )


def _commit(directory, message):
    _git(directory, "add", "--all")
    _git(
        directory,
        "-c",
        "user.name=UAT fixture",
        "-c",
        "user.email=uat@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        message,
    )
    return _git(directory, "rev-parse", "HEAD").stdout.strip()


def _docker_command(docker, *args):
    return subprocess.run(
        [*docker, *args], check=True, text=True, capture_output=True, timeout=20
    ).stdout.strip()


def _run_container(host, history, workspace, policy, docker, command, context, *, read_logs=False):
    context.authorize()
    handle = host.run(history["image"], workspace, tuple(command), policy=policy)
    if "isolation" not in history:
        history["isolation"] = _check_isolation(partial(_docker_command, docker), handle, workspace)
    try:
        result = host.wait(handle, timeout=30)
    except Exception:
        host.stop_and_confirm(handle, policy=policy)
        host.remove_stopped(handle)
        raise
    stdout = partial(_docker_command, docker)("logs", handle.id) if read_logs else ""
    host.remove_stopped(handle)
    return result, stdout


def _execute(workspace, history, run_container, context):
    checkpoint = workspace / "uat-checkpoint.txt"
    if "paused" not in history:
        history["versions"] = _probe_versions(run_container, context)
        cwd_probe, _ = run_container(("/bin/busybox", "sh", "/workspace/stage.sh"), context)
        assert cwd_probe == 0
        assert checkpoint.exists()
        history["paused"] = True
        return NodeResult(
            pause_kind="missing_information",
            evidence={"message": "确认现场已保存，继续单任务验收"},
        )
    assert checkpoint.read_text(encoding="utf-8").strip() == "UAT checkpoint"
    context.authorize()
    history["sha"] = _commit(workspace, "UAT 容器写入并恢复的验收变更")
    return NodeResult(evidence={"sha": history["sha"], "execution": "container_diagnostic"})


def _identity(workspace, history):
    assert not _git(workspace, "status", "--porcelain").stdout.strip()
    return ExecutionIdentity(
        _git(workspace, "rev-parse", "HEAD").stdout.strip(),
        history["image"].digest,
        history["versions"]["codex"],
    )


def _checks(commands, run_container, identity, local, company, task_id, history, context):
    def run_check(command):
        assert command == commands[0]
        return run_container(tuple(command.split()), context)[0]

    result = run_fixed_checks(
        context.attempt["config"],
        identity=identity,
        execute=run_check,
        authorize=context.authorize,
    )
    report = local.artifacts.publish_bytes(
        company,
        task_id,
        "test_report",
        json.dumps(asdict(result)).encode(),
        lease_token=context.lease["fencing_token"],
    )
    history["checks"], history["report"] = result, report["id"]
    status, outcome = _check_verdict(result.passed)
    return NodeResult(
        status=status,
        outcome=outcome,
        evidence={"report_id": report["id"]},
    )


def _create_ref(workspace, remote, ref, sha):
    _git(workspace, "push", f"--force-with-lease={ref}:", remote.as_uri(), f"{sha}:{ref}")


def _delivery(baseline_sha, identity, commands, history, remote, workspace, task_id, context):
    options = dict(
        baseline_sha=baseline_sha,
        identity=identity,
        commands=commands,
        evidence=history["checks"],
        accepted=True,
        push_enabled=True,
        authorize=context.authorize,
        read_ref=lambda ref: _read_ref(remote, ref),
        create_ref=partial(_create_ref, workspace, remote),
    )
    result = deliver_task_branch(task_id, **options)
    assert result.status == "pushed"
    assert deliver_task_branch(task_id, **options).status == "already_present"
    history["delivery"] = result
    return NodeResult(
        evidence={
            "destination": "disposable_local_git_fixture",
            "remote_sha": result.remote_sha,
        }
    )


def _knowledge(task_id, history, company, local, context):
    candidate = knowledge_candidate(
        task_id, history["delivery"], history["checks"], history["report"]
    )
    artifact = local.artifacts.publish_bytes(
        company,
        task_id,
        "knowledge_candidate",
        candidate["content"].encode(),
        lease_token=context.lease["fencing_token"],
    )
    return NodeResult(
        pause_kind="knowledge_governance",
        evidence={"status": candidate["status"], "artifact_id": artifact["id"]},
    )


def _check_verdict(passed):
    return (
        "succeeded" if passed else "failed",
        None if passed else "verdict_failed",
    )


def _probe_versions(run_container, context):
    versions = {}
    for cli in ("codex", "devin"):
        exit_code, output = run_container((f"/usr/bin/{cli}", "--version"), context, read_logs=True)
        assert exit_code == 0 and cli in output.lower()
        versions[cli] = output.splitlines()[-1]
    return versions


def _drive_uat(worker, store, company, task_id, workspace):
    assert worker.run_once() == task_id
    first = store.task(company, task_id)
    assert (
        first["task"]["status"] == "waiting_info" and first["task"]["lease"]["status"] == "released"
    ), first["task"]["status"]
    (workspace / "uat-checkpoint.txt").unlink()
    store.decide(
        company,
        task_id,
        first["human_tasks"][-1]["id"],
        "uat_owner",
        {"decision": "provide_info", "feedback": "继续 UAT 诊断任务"},
    )
    assert worker.run_once() == task_id
    trace = store.task(company, task_id)
    assert trace["task"]["lease"]["fencing_token"] > first["task"]["lease"]["fencing_token"]
    assert (
        trace["task"]["delivery_status"] == "succeeded"
        and trace["task"]["lease"]["status"] == "released"
    )
    assert trace["human_tasks"][-1]["kind"] == "knowledge_governance"
    assert len(trace["nodes"]) == 9
    return first, trace


def _check_isolation(docker_command, handle, workspace):
    details = json.loads(docker_command("inspect", handle.id))[0]
    mounts = details["Mounts"]
    assert details["HostConfig"]["Privileged"] is False
    assert details["HostConfig"]["NetworkMode"] == "none"
    assert len(mounts) == 1 and mounts[0]["Destination"] == "/workspace"
    assert Path(mounts[0]["Source"]) == workspace
    return {"privileged": False, "network": "none", "workspace_mounts": 1}


def _read_ref(remote, ref):
    result = _git(remote, "show-ref", "--hash", "--verify", ref, check=False)
    if result.returncode == 1 or (result.returncode == 128 and "not a valid ref" in result.stderr):
        return None
    result.check_returncode()
    return result.stdout.strip()


def _image_dependencies(image_context):
    return tuple(
        path.relative_to(image_context).as_posix()
        for path in image_context.rglob("*")
        if path.is_file() and path.name != "Dockerfile"
    )


def _environment(
    context, host, company, project_id, inputs, policy, image_context, workspace, local, history
):
    context.authorize()
    first = host.ensure_image(company, project_id, inputs, policy=policy, context=image_context)
    same = host.ensure_image(company, project_id, inputs, policy=policy, context=image_context)
    assert not first.reused and same.reused and same.digest == first.digest
    fixture_input = image_context / "check-input.txt"
    original = fixture_input.read_bytes()
    old_container = host.run(first, workspace, ("/bin/busybox", "sleep", "120"), policy=policy)
    try:
        fixture_input.write_bytes(original + b"uat-dependency-change\n")
        changed = host.ensure_image(
            company, project_id, inputs, policy=policy, context=image_context
        )
        assert (
            not changed.reused
            and changed.input_hash != first.input_hash
            and changed.digest != first.digest
        )

        def save_and_stop():
            saved = local.suspend(context.task, context.lease)
            if not saved.checkpointed:
                return SavedExecution(False, False)
            stopped = host.stop_and_confirm(old_container, policy=policy)
            return SavedExecution(saved.checkpointed, stopped.status == "exited")

        assert checkpoint_before_switch(first, changed, save_and_stop=save_and_stop)
    finally:
        fixture_input.write_bytes(original)
    host.remove_stopped(old_container)
    history["image"] = changed
    history["previous_digest"] = first.digest
    return NodeResult(
        evidence={
            "image_digest": changed.digest,
            "input_hash": changed.input_hash,
            "reused": True,
            "previous_digest": first.digest,
            "previous_container_stopped": True,
        }
    )


def verify(root, docker, image_context):
    company = PERSONAL_COMPANY
    state = Path(tempfile.mkdtemp(prefix="task-trace-", dir=root))
    origin, remote = state / "origin", state / "fixture-remote.git"
    origin.mkdir()
    remote.mkdir()
    _git(origin, "init", "-b", "develop")
    _git(remote, "init", "--bare")
    (origin / "stage.sh").write_text(
        "printf '%s\\n' 'UAT checkpoint' > uat-checkpoint.txt\n", encoding="utf-8"
    )
    (origin / "checks.sh").write_text(
        "/bin/busybox test -s /workspace/uat-checkpoint.txt\n", encoding="utf-8"
    )
    baseline_sha = _commit(origin, "UAT 验收基线")

    auth = AuthStore(state / "auth", state / "unused.json")
    # Disposable test identities solely inside this fixture database.
    fixture_password = secrets.token_urlsafe(24)
    admin = auth.identity(auth.create_user("uat_admin", fixture_password, "admin"))
    auth.configure_company_with_git(
        "uat_admin",
        company,
        {"fixture": "UAT验收"},
        {"UAT验收": ["https://example.invalid/uat/fixture.git"]},
    )
    auth.create_user("uat_owner", fixture_password, "owner", company, admin)
    project_id = auth.registered_git_projects("uat_owner", company)[0]["id"]
    store = RdStore(state / "rd")
    settings = {
        "global_concurrency": 1,
        "idle_timeout_seconds": 180,
        "retry_limit": 0,
        "retention_days": 1,
        "allowed_executors": ["codex"],
        "allowed_models": ["uat-diagnostic"],
        "allowed_tools": [],
        "allowed_skills": [],
    }
    store.save_settings(company, settings)
    commands = ("/bin/busybox sh /workspace/checks.sh",)
    employee = store.save_employee(
        company,
        project_id,
        "uat_owner",
        {
            "memory": "",
            "prompt": "",
            "baseline_branch": "develop",
            "executor": "codex",
            "model": "uat-diagnostic",
            "tools": [],
            "skills": [],
            "check_commands": list(commands),
            "rework_limit": 0,
            "concurrency_limit": 1,
        },
    )
    task = store.create_task(
        company,
        employee["id"],
        "uat_owner",
        {
            "requirements": "在隔离 UAT 容器验证工作区、人工恢复和交付",
            "acceptance": "检查命令在 Docker 通过，提交写到本次验收的临时 Git 远端",
        },
    )
    task_id = task["id"]
    local = LocalWorkspace(store, project_id, origin)
    workspace = local.workspaces.tasks_root / task_id / "repo"
    host = DockerHost(docker, catalog=ImageCatalog(store))
    policy = DockerPolicy(
        "none",
        "none",
        f"{os.getuid()}:{os.getgid()}",
        local.workspaces.tasks_root,
        build_timeout_seconds=135,
        stop_timeout_seconds=6,
        memory_mb=192,
        pids_limit=64,
    )
    dependencies = _image_dependencies(image_context)
    inputs = ImageInputs(image_context, "Dockerfile", dependencies)
    history = {}

    run_container = partial(_run_container, host, history, workspace, policy, docker)
    identity = partial(_identity, workspace, history)
    worker = Worker(
        store,
        company,
        "uat-fixture",
        lease_seconds=60,
        grace_seconds=10,
        heartbeat_seconds=2,
        authorize=lambda name, actor, project: authorize_rd_project(auth, name, actor, project),
        handlers={
            "validate": lambda context: NodeResult(),
            "repository": local.repository,
            "environment": lambda context: _environment(
                context,
                host,
                company,
                project_id,
                inputs,
                policy,
                image_context,
                workspace,
                local,
                history,
            ),
            "execute": partial(_execute, workspace, history, run_container),
            "checks": partial(
                _checks, commands, run_container, identity, local, company, task_id, history
            ),
            "delivery": partial(
                _delivery, baseline_sha, identity, commands, history, remote, workspace, task_id
            ),
            "knowledge": partial(_knowledge, task_id, history, company, local),
            "cleanup": local.cleanup,
        },
        prepare=local.prepare,
        suspend=local.suspend,
    )
    first, trace = _drive_uat(worker, store, company, task_id, workspace)
    return {
        "task_id": task_id,
        "baseline_sha": baseline_sha,
        "delivery_sha": history["delivery"].remote_sha,
        "image_digest": history["image"].digest,
        "image_reuse_confirmed": True,
        "checks_exit_codes": history["checks"].exit_codes,
        "previous_digest": history["previous_digest"],
        "changed_digest_used_for_checks": True,
        "previous_container_stopped": True,
        "cli_versions": history["versions"],
        "cli_model_sessions": "not_run",
        "isolation": history["isolation"],
        "lease_generations": [
            first["task"]["lease"]["fencing_token"],
            trace["task"]["lease"]["fencing_token"],
        ],
        "git_destination": "disposable_local_git_fixture",
        "knowledge": "draft_pending_governance",
        "task_status": trace["task"]["status"],
    }


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--root", required=True, type=Path)
    ns = args.parse_args()
    root = ns.root.resolve(strict=True)
    if not root.name.startswith("devpilot-rd-uat-") or root.parent != Path("/tmp"):
        args.error("需要 /tmp 下已配置的专用 UAT 根目录")
    socket = root / "docker.sock"
    if not socket.is_socket():
        args.error("专用 UAT Docker socket 不存在")
    os.environ["DOCKER_CONFIG"] = str(root / "docker-config")
    result = verify(
        root,
        (str(root / "packages/usr/bin/docker"), "--host", "unix://" + str(socket)),
        root / "image-context",
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
