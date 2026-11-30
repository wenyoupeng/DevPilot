"""The Docker host adapter is tested with a subprocess-shaped fake only."""

import io
import json
import os
from dataclasses import dataclass

import pytest

from devpilot.rd.docker_host import DockerHost, DockerHostError, DockerPolicy
from devpilot.rd.images import ImageCatalog, ImageInputs
from devpilot.rd.storage import RdStore

DIGEST = "sha256:" + "a" * 64


@dataclass
class Result:
    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


def policy(root, *, network="none", build_network="none"):
    return DockerPolicy(
        network=network,
        build_network=build_network,
        user="1000:1000",
        workspace_root=root,
        build_timeout_seconds=30,
        stop_timeout_seconds=5,
    )


def test_build_uses_explicit_context_hash_and_actual_image_id(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (project / "requirements.txt").write_text("one", encoding="utf-8")
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        if "build" in argv:
            return Result()
        if "image" in argv and "inspect" in argv:
            return Result(stdout=DIGEST + "\n")
        raise AssertionError(argv)

    store = RdStore(tmp_path / "rd")
    host = DockerHost(
        ("docker", "--context", "uat-fixture"), runner=runner, catalog=ImageCatalog(store)
    )
    inputs = ImageInputs(project, "Dockerfile", ("requirements.txt",))
    built = host.ensure_image(
        "personal", "fixture", inputs, policy=policy(tmp_path), context=project
    )
    assert built.digest == DIGEST and not built.reused
    build = next(argv for argv, _ in calls if "build" in argv)
    assert "--network" in build and build[build.index("--network") + 1] == "none"
    assert str(project) == build[-1]
    assert all(kwargs["shell"] is False for _, kwargs in calls)

    calls.clear()
    cached = host.ensure_image(
        "personal", "fixture", inputs, policy=policy(tmp_path), context=project
    )
    assert cached.reused and len(calls) == 1
    assert calls[0][0][3:5] == ["image", "inspect"]
    assert calls[0][0][-1] == DIGEST

    (project / "requirements.txt").write_text("two", encoding="utf-8")
    changed = host.ensure_image(
        "personal", "fixture", inputs, policy=policy(tmp_path), context=project
    )
    assert not changed.reused
    assert sum("build" in argv for argv, _ in calls) == 1


def test_build_accepts_directory_dependency_and_rejects_missing(tmp_path):
    project = tmp_path / "project"
    runtime = project / "runtime-root" / "usr" / "bin"
    runtime.mkdir(parents=True)
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (runtime / "git").write_text("git-binary", encoding="utf-8")
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if "build" in argv:
            return Result()
        if "image" in argv and "inspect" in argv:
            return Result(stdout=DIGEST + "\n")
        raise AssertionError(argv)

    host = DockerHost(("docker",), runner=runner, catalog=ImageCatalog(RdStore(tmp_path / "rd")))
    inputs = ImageInputs(project, "Dockerfile", ("runtime-root",))
    built = host.ensure_image(
        "personal", "fixture", inputs, policy=policy(tmp_path), context=project
    )
    assert built.digest == DIGEST and not built.reused
    assert any("build" in argv for argv in calls)

    missing = ImageInputs(project, "Dockerfile", ("no-such-entry",))
    with pytest.raises(ValueError, match="依赖文件必须是普通文件或目录"):
        host._build(missing, policy(tmp_path), project, "rd-build-missing")


def test_run_is_detached_and_stop_wait_inspect_is_controllable(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / ("f" * 32)
    workspace.mkdir(parents=True)
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1:3] == ["image", "inspect"]:
            return Result(stdout=DIGEST)
        if argv[1] == "run":
            return Result(stdout="container123\n")
        if argv[1] == "stop":
            return Result()
        if argv[1] == "wait":
            return Result(stdout="0\n")
        if argv[1] == "inspect":
            return Result(stdout=json.dumps({"Status": "exited", "ExitCode": 0}))
        raise AssertionError(argv)

    host = DockerHost(("docker",), runner=runner)
    image = type("Image", (), {"digest": DIGEST})()
    handle = host.run(
        image, workspace, ("codex", "exec", "--json"), policy=policy(root), name="task-fixture"
    )
    assert handle.container_id == "container123"
    run = next(argv for argv, _ in calls if argv[1] == "run")
    assert "--detach" in run and "--privileged" not in run
    assert "docker.sock" not in " ".join(run)
    assert run.count("--mount") == 1
    state = host.stop_and_confirm(handle, policy=policy(root))
    assert state.status == "exited" and state.exit_code == 0
    assert all(kwargs["shell"] is False for _, kwargs in calls)


def test_policy_and_mount_boundaries_reject_host_wide_execution(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / ("e" * 32)
    workspace.mkdir(parents=True)
    host = DockerHost(("docker",), runner=lambda *args, **kwargs: Result(stdout=DIGEST))
    image = type("Image", (), {"digest": DIGEST})()

    with pytest.raises(ValueError, match="宿主或默认网络"):
        host.run(image, workspace, ("sh",), policy=policy(root, network="host"))
    with pytest.raises(ValueError, match="整个工作区根目录"):
        host.run(image, root, ("sh",), policy=policy(root))
    with pytest.raises(ValueError, match="shell"):
        DockerHost(("cmd", "/c", "docker"), runner=lambda *args, **kwargs: Result())


def test_invalid_actual_image_id_is_not_accepted(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")

    def runner(argv, **kwargs):
        if argv[1] == "build":
            return Result()
        return Result(stdout="not-a-digest")

    host = DockerHost(("docker",), runner=runner, catalog=ImageCatalog(RdStore(tmp_path / "rd")))
    inputs = ImageInputs(project, "Dockerfile", ())
    with pytest.raises(DockerHostError, match="digest"):
        host.ensure_image("personal", "fixture", inputs, policy=policy(tmp_path), context=project)


def test_fingerprint_covers_directory_contents(tmp_path):
    project = tmp_path / "project"
    runtime = project / "runtime-root" / "usr" / "bin"
    runtime.mkdir(parents=True)
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (runtime / "git").write_text("git-binary", encoding="utf-8")

    def fingerprint():
        return ImageInputs(project, "Dockerfile", ("runtime-root",)).fingerprint()

    baseline = fingerprint()
    assert fingerprint() == baseline
    (runtime / "git").write_text("git-binary-v2", encoding="utf-8")
    assert fingerprint() != baseline
    (runtime / "git").write_text("git-binary", encoding="utf-8")
    assert fingerprint() == baseline
    (runtime / "python3").write_text("python-binary", encoding="utf-8")
    assert fingerprint() != baseline


def _symlink(link, target, *, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except OSError:
        pytest.skip("当前平台不允许创建符号链接")


def test_fingerprint_covers_link_targets(tmp_path):
    project = tmp_path / "project"
    runtime = project / "runtime-root" / "usr" / "bin"
    runtime.mkdir(parents=True)
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    (runtime / "git").write_text("git-binary", encoding="utf-8")
    _symlink(runtime / "sh", "busybox")

    def fingerprint():
        return ImageInputs(project, "Dockerfile", ("runtime-root",)).fingerprint()

    baseline = fingerprint()
    (runtime / "sh").unlink()
    _symlink(runtime / "sh", "python3")
    assert fingerprint() != baseline
    (runtime / "sh").unlink()
    _symlink(runtime / "sh", "busybox")
    assert fingerprint() == baseline


def test_fingerprint_rejects_empty_directory_and_symlinked_input(tmp_path):
    project = tmp_path / "project"
    (project / "runtime-root").mkdir(parents=True)
    (project / "Dockerfile").write_text("FROM fixture", encoding="utf-8")
    with pytest.raises(ValueError, match="目录为空"):
        ImageInputs(project, "Dockerfile", ("runtime-root",)).fingerprint()
    (project / "runtime-root" / "file").write_text("one", encoding="utf-8")
    link = project / "linked"
    _symlink(link, project / "runtime-root", directory=True)
    with pytest.raises(ValueError, match="符号链接"):
        ImageInputs(project, "Dockerfile", ("linked",)).fingerprint()


def test_attached_container_scopes_mounts_environment_and_checkpoint(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / "task" / "repo"
    session = root / "task" / "session"
    (workspace / ".git").mkdir(parents=True)
    session.mkdir()
    calls, actions = [], []
    container_state = {"status": "running", "exit_code": None}

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[1:3] == ["image", "inspect"]:
            return Result(stdout=DIGEST)
        if argv[1] == "create":
            return Result(stdout="taskcontainer")
        if argv[1] == "inspect":
            return Result(
                stdout=json.dumps(
                    {"Status": container_state["status"], "ExitCode": container_state["exit_code"]}
                )
            )
        if argv[1] == "stop":
            actions.append("stop")
            container_state.update(status="exited", exit_code=0)
            return Result()
        if argv[1] == "wait":
            return Result(stdout="0")
        raise AssertionError(argv)

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO(b'{"type":"thread.started"}\n')

        def wait(self, timeout):
            return 0

    def popen(argv, **kwargs):
        actions.append("start")
        assert argv[1:] == ["start", "--attach", "--interactive", "taskcontainer"]
        assert kwargs["shell"] is False
        return Process()

    host = DockerHost(("docker",), runner=runner, popen=popen)
    image = type("Image", (), {"digest": DIGEST})()
    transport = host.start_attached(
        image,
        workspace,
        ("codex", "exec"),
        policy=policy(root),
        session_dir=session,
        environment={"HOME": "/rd-session", "HTTPS_PROXY": "http://172.28.0.1:8080"},
        before_start=lambda handle: actions.append("authorized"),
        before_stop=lambda: actions.append("saved"),
    )
    create, options = next(call for call in calls if call[0][1] == "create")
    assert "--interactive" in create
    assert "http://172.28.0.1:8080" not in create
    assert options["env"]["HTTPS_PROXY"] == "http://172.28.0.1:8080"
    assert any("target=/workspace/.git,readonly" in part for part in create)
    assert any("target=/rd-session" in part for part in create)
    assert transport.readline(timeout=1) == b'{"type":"thread.started"}\n'
    assert transport.readline(timeout=1) == b""
    transport.write(b"task")
    assert transport.process.stdin.getvalue() == b"task"
    state = transport.stop_and_confirm()
    assert state.status == "exited" and state.exit_code == 0
    assert transport.wait(1) == 0
    assert actions == ["authorized", "start", "saved", "stop"]


def test_attached_wait_rejects_unconfirmed_exit(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / "task" / "repo"
    session = root / "task" / "session"
    (workspace / ".git").mkdir(parents=True)
    session.mkdir()

    def runner(argv, **kwargs):
        if argv[1:3] == ["image", "inspect"]:
            return Result(stdout=DIGEST)
        if argv[1] == "create":
            return Result(stdout="taskcontainer")
        if argv[1] == "inspect":
            return Result(stdout=json.dumps({"Status": "running", "ExitCode": 0}))
        raise AssertionError(argv)

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO()

        def wait(self, timeout):
            return 0

    host = DockerHost(("docker",), runner=runner, popen=lambda *args, **kwargs: Process())
    image = type("Image", (), {"digest": DIGEST})()
    attached = host.start_attached(
        image,
        workspace,
        ("codex", "exec"),
        policy=policy(root),
        session_dir=session,
        environment={},
        before_start=lambda handle: None,
        before_stop=lambda: None,
    )
    with pytest.raises(DockerHostError, match="尚未确认退出"):
        attached.wait(1)


def test_attached_start_failure_retains_registered_container_for_recovery(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / "task" / "repo"
    session = root / "task" / "session"
    (workspace / ".git").mkdir(parents=True)
    session.mkdir()
    registered = []
    removed = []

    def runner(argv, **kwargs):
        if argv[1:3] == ["image", "inspect"]:
            return Result(stdout=DIGEST)
        if argv[1] == "create":
            return Result(stdout="taskcontainer")
        if argv[1] == "inspect":
            return Result(stdout='{"Status":"created","ExitCode":0}')
        if argv[1] == "rm":
            removed.append(argv[2])
            return Result()
        raise AssertionError(argv)

    def popen(*args, **kwargs):
        raise OSError("docker client unavailable")

    host = DockerHost(("docker",), runner=runner, popen=popen)
    image = type("Image", (), {"digest": DIGEST})()
    with pytest.raises(OSError, match="docker client unavailable"):
        host.start_attached(
            image,
            workspace,
            ("codex", "exec"),
            policy=policy(root),
            session_dir=session,
            environment={},
            before_start=registered.append,
            before_stop=lambda: None,
        )
    assert not removed and len(registered) == 1
    host.remove_stopped(registered[0])
    assert removed == ["taskcontainer"]


def test_attached_failed_checkpoint_keeps_container_running(tmp_path):
    root = tmp_path / "workspaces"
    workspace = root / "task" / "repo"
    session = root / "task" / "session"
    (workspace / ".git").mkdir(parents=True)
    session.mkdir()
    calls = []

    def runner(argv, **kwargs):
        calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            return Result(stdout=DIGEST)
        if argv[1] == "create":
            return Result(stdout="taskcontainer")
        raise AssertionError(argv)

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO()

    def cannot_save():
        raise OSError("snapshot failure")

    host = DockerHost(("docker",), runner=runner, popen=lambda *args, **kwargs: Process())
    image = type("Image", (), {"digest": DIGEST})()
    attached = host.start_attached(
        image,
        workspace,
        ("codex", "exec"),
        policy=policy(root),
        session_dir=session,
        environment={},
        before_start=lambda handle: None,
        before_stop=cannot_save,
    )
    with pytest.raises(OSError, match="snapshot failure"):
        attached.stop_and_confirm()
    assert not any("stop" in call for call in calls)
