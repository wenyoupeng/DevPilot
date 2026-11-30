"""D/E protocol tests with synthetic build, CLI and remote responses."""

import json
import os

import pytest

from devpilot.rd import ConflictError, RdStore
from devpilot.rd.delivery import (
    CheckEvidence,
    ExecutionIdentity,
    checks_hash,
    deliver_task_branch,
    knowledge_candidate,
    run_fixed_checks,
)
from devpilot.rd.executors import CodexProtocol, DevinAcpProtocol
from devpilot.rd.images import (
    BuiltImage,
    ImageCatalog,
    ImageInputs,
    TaskContainer,
    checkpoint_before_switch,
)
from devpilot.rd.worker import SavedExecution

IMAGE_A = "sha256:" + "a" * 64
IMAGE_B = "sha256:" + "b" * 64
IDENTITY = ExecutionIdentity("a" * 40, IMAGE_A, "fixture CLI")
TASK = "1" * 32
COMMANDS = ("pytest -q",)


def test_image_reuses_equal_content_and_blocks_failed_rebuild(tmp_path):
    catalog = ImageCatalog(RdStore(tmp_path / "store"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    dep = project / "requirements.txt"
    dep.write_text("one", encoding="utf-8")
    inputs = ImageInputs(project, "Dockerfile", ("requirements.txt",))
    built = []

    def builder(request):
        built.append(request.fingerprint())
        return IMAGE_A if len(built) == 1 else IMAGE_B

    def ensure(build=builder, **kwargs):
        return catalog.ensure(
            "personal", "project", inputs, build=build, inspect=lambda digest: digest, **kwargs
        )

    first = ensure()
    os.utime(dep, None)
    assert ensure().reused and len(built) == 1
    dep.write_text("two", encoding="utf-8")

    def failed(_):
        raise OSError("fixture build error")

    with pytest.raises(OSError):
        ensure(failed)
    with pytest.raises(ConflictError, match="构建失败"):
        ensure()
    next_image = ensure(retry=True)
    assert next_image.digest != first.digest and next_image.input_hash != first.input_hash
    with pytest.raises(ConflictError, match="保存和停止"):
        checkpoint_before_switch(
            first, next_image, save_and_stop=lambda: SavedExecution(False, True)
        )
    assert checkpoint_before_switch(
        first, next_image, save_and_stop=lambda: SavedExecution(True, True)
    )


def test_cli_activity_drops_raw_commands_thoughts_and_sensitive_payloads():
    codex = CodexProtocol.event(
        json.dumps(
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "status": "completed",
                    "command": "sensitive",
                    "aggregated_output": "sensitive",
                    "exit_code": 0,
                },
            }
        )
    )
    assert codex.progress and codex.kind == "cli_command"
    assert codex.payload == {
        "provider": "codex",
        "phase": "completed",
        "status": "completed",
        "exit_code": 0,
    }
    assert (
        CodexProtocol.event('{"type":"item.completed","item":{"type":"reasoning","text":"hidden"}}')
        is None
    )
    assert CodexProtocol.event('{"type":"thread.started"}') is None
    assert not CodexProtocol.event('{"type":"error","message":"sensitive"}').progress
    assert DevinAcpProtocol.event('{"method":"session/request_permission"}').requires_human
    assert (
        DevinAcpProtocol.event(
            json.dumps(
                {
                    "method": "session/update",
                    "params": {
                        "update": {"sessionUpdate": "agent_thought_chunk", "text": "hidden"}
                    },
                }
            )
        )
        is None
    )
    assert "resume" in CodexProtocol.arguments("codex", "model", session_id="opaque-session")
    assert DevinAcpProtocol.arguments("devin", "model") == ["devin", "acp", "--model", "model"]
    assert "--model" not in CodexProtocol.arguments("codex", "default", session_id="opaque-session")
    assert DevinAcpProtocol.arguments("devin", "default") == ["devin", "acp"]


def test_container_arguments_use_only_the_task_workspace_and_require_explicit_policy(tmp_path):
    image = BuiltImage("a" * 64, IMAGE_A, False)
    options = TaskContainer(image, tmp_path, "none", "1000:1000").arguments(("codex", "exec"))
    assert "--privileged" not in options
    assert options.count("--mount") == 1 and "docker.sock" not in " ".join(options)
    assert options[-3:] == [IMAGE_A, "codex", "exec"]
    with pytest.raises(ValueError, match="网络"):
        TaskContainer(image, tmp_path, "host", "1000:1000").arguments(("codex",))


def test_checks_bind_execution_identity_and_delivery_requires_authorization():
    config = {"effective": {"check_commands": list(COMMANDS)}}
    calls = []
    check = run_fixed_checks(
        config,
        identity=lambda: IDENTITY,
        execute=lambda cmd: calls.append(cmd) or 0,
        authorize=lambda: None,
    )
    assert check.identity == IDENTITY and check.passed and calls == list(COMMANDS)
    replacement = ExecutionIdentity(IDENTITY.sha, IMAGE_B, IDENTITY.cli_version)
    with pytest.raises(ConflictError, match="环境发生变化"):
        values = iter([IDENTITY, IDENTITY, replacement])
        run_fixed_checks(
            config, identity=lambda: next(values), execute=lambda _: 0, authorize=lambda: None
        )
    base = dict(
        baseline_sha="b" * 40,
        identity=lambda: IDENTITY,
        commands=COMMANDS,
        evidence=check,
        accepted=True,
        authorize=lambda: None,
    )
    assert deliver_task_branch(TASK, push_enabled=False, **base).status == "not_pushed"
    assert (
        deliver_task_branch(
            TASK, push_enabled=True, **{**base, "identity": lambda: replacement}
        ).status
        == "blocked"
    )
    assert (
        deliver_task_branch(
            TASK, push_enabled=True, **{**base, "baseline_sha": IDENTITY.sha}
        ).status
        == "skipped"
    )
    assert (
        deliver_task_branch(TASK, push_enabled=True, **{**base, "accepted": False}).status
        == "blocked"
    )


def test_delivery_reply_loss_is_reconciled_and_knowledge_keeps_governance():
    remote = {}
    calls = []

    def create(ref, sha):
        calls.append(ref)
        remote[ref] = sha
        raise TimeoutError("fixture response loss")

    evidence = CheckEvidence(IDENTITY, checks_hash(COMMANDS), (0,))
    options = dict(
        baseline_sha="b" * 40,
        identity=lambda: IDENTITY,
        commands=COMMANDS,
        evidence=evidence,
        accepted=True,
        push_enabled=True,
        authorize=lambda: None,
        read_ref=remote.get,
        create_ref=create,
    )
    result = deliver_task_branch(TASK, **options)
    assert result.status == "pushed"
    assert deliver_task_branch(TASK, **options).status == "already_present"
    assert len(calls) == 1
    assert (
        knowledge_candidate(TASK, result, evidence, "fixture-report")["status"]
        == "awaiting_governance"
    )
