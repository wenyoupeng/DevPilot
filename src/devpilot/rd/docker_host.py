"""Safe, host-side Docker adapter for the configured UAT execution host.

This module deliberately owns only command construction and lifecycle
bookkeeping.  It does not choose a Docker endpoint, network, build context,
user, timeout, or credentials.  The caller must provide those policy values.
Tests inject a subprocess-like runner; production/UAT integration must still
be explicitly authorized and separately verified.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import stat
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from .images import BuiltImage, ImageCatalog, ImageInputs, TaskContainer
from .storage import ConflictError

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_USER = re.compile(r"[1-9][0-9]*:[1-9][0-9]*\Z")
_FORBIDDEN_NETWORKS = {"host", "default"}
_FORBIDDEN_ARGS = {
    "--privileged",
    "--volume",
    "-v",
    "--device",
    "--pid=host",
    "--ipc=host",
    "--uts=host",
    "--network=host",
    "--network=default",
}
_SHELL_CHARS = set("&|<>;$`\r\n\x00")
_CONTAINER_ENV = frozenset(
    {
        "HOME",
        "CODEX_HOME",
        "PATH",
        "TMPDIR",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "SSL_CERT_FILE",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
    }
)
_SYSTEM_CA_BUNDLE = Path("/etc/ssl/certs/ca-certificates.crt")
_CREDENTIAL_TARGETS = frozenset(
    {"/rd-session/auth.json", "/rd-session/.local/share/devin/credentials.toml"}
)


def _attached_extra_options(qa_name, qa_discard_output, mount_system_ca, credential, policy):
    options = []
    if qa_name is not None:
        if (
            not re.fullmatch(r"devpilot-qa-[0-9a-f]{32}-app", qa_name)
            or credential
            or mount_system_ca
            or policy.network != "none"
        ):
            raise ValueError("验收容器标识或挂载无效")
        options.extend(("--name", qa_name, "--log-driver", "none"))
    elif qa_discard_output:
        raise ValueError("仅验收服务可以忽略容器标准输出")
    if mount_system_ca:
        if not _SYSTEM_CA_BUNDLE.is_file():
            raise DockerHostError("系统证书文件不可用")
        options.extend(
            [
                "--mount",
                f"type=bind,src={_SYSTEM_CA_BUNDLE},target={_SYSTEM_CA_BUNDLE},readonly",
                "--mount",
                f"type=bind,src={_SYSTEM_CA_BUNDLE.parent},target={_SYSTEM_CA_BUNDLE.parent},readonly",
            ]
        )
    if credential is not None:
        source, target = credential
        info = source.lstat()
        if (
            source.parent != Path("/dev/shm")
            or not re.fullmatch(r"devpilot-rd-[a-z0-9_-]+", source.name)
            or target not in _CREDENTIAL_TARGETS
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != cast(Any, os).getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("CLI 凭据仅可使用当前执行用户的临时只读挂载")
        options.extend(["--mount", f"type=bind,src={source},target={target},readonly"])
    if policy.memory_mb is not None:
        options.extend(["--memory", f"{policy.memory_mb}m"])
    if policy.pids_limit is not None:
        options.extend(["--pids-limit", str(policy.pids_limit)])
    return options


class DockerHostError(RuntimeError):
    """The configured Docker host rejected or failed a safe operation."""


@dataclass(frozen=True)
class DockerPolicy:
    """Explicit UAT policy required for every build and task container."""

    network: str
    build_network: str
    user: str
    workspace_root: Path
    build_timeout_seconds: int
    stop_timeout_seconds: int
    memory_mb: int | None = None
    pids_limit: int | None = None
    operation_timeout_seconds: int | None = None

    def validate(self) -> None:
        _network(self.network, "运行网络")
        _network(self.build_network, "构建网络")
        if not isinstance(self.user, str) or not _USER.fullmatch(self.user):
            raise ValueError("容器必须使用显式非 root 用户和组")
        if type(self.build_timeout_seconds) is not int or self.build_timeout_seconds < 1:
            raise ValueError("必须显式配置正的镜像构建超时")
        if type(self.stop_timeout_seconds) is not int or self.stop_timeout_seconds < 1:
            raise ValueError("必须显式配置正的容器停止超时")
        for limit in (self.memory_mb, self.pids_limit):
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("容器资源上限必须是明确的正整数")
        if self.operation_timeout_seconds is not None and (
            type(self.operation_timeout_seconds) is not int or self.operation_timeout_seconds < 1
        ):
            raise ValueError("Docker 元数据操作兜底超时必须是明确的正整数")
        _safe_directory(self.workspace_root, "工作区根目录", must_exist=False)


@dataclass(frozen=True)
class ContainerHandle:
    """Opaque Docker container identity returned by detached ``run``."""

    container_id: str
    image_digest: str
    workspace: Path

    @property
    def id(self) -> str:
        return self.container_id


@dataclass(frozen=True)
class ContainerState:
    container_id: str
    status: str
    exit_code: int | None


class AttachedContainer:
    """An attached Docker process with explicit checkpoint-before-stop handling."""

    def __init__(self, host, handle, process, policy, before_stop):
        self.host = host
        self.handle = handle
        self.process = process
        self.policy = policy
        self.before_stop = before_stop
        self._lines = queue.Queue(maxsize=128)
        self._input_closed = False
        if self.process.stdout is not None:
            threading.Thread(target=self._read, daemon=True).start()
        else:
            self._lines.put(b"")

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(256 * 1024 + 1)
                self._lines.put(line)
                if not line:
                    return
        except Exception as exc:
            self._lines.put(exc)

    def write(self, data: bytes) -> None:
        if not isinstance(data, bytes) or self._input_closed:
            raise DockerHostError("容器输入不可写")
        try:
            self.process.stdin.write(data)
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise DockerHostError("容器输入已关闭") from exc

    def readline(self, timeout: float | None = None) -> bytes | None:
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty:
            return None
        if isinstance(line, Exception):
            raise DockerHostError("容器输出读取失败") from line
        return cast(bytes | None, line)

    def close_input(self) -> None:
        if not self._input_closed:
            self._input_closed = True
            with contextlib.suppress(OSError, ValueError):
                self.process.stdin.close()

    def wait(self, timeout: float) -> int:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            raise ValueError("容器等待时间必须是正数")
        self.process.wait(timeout=timeout)
        state = self.host.inspect(self.handle)
        if state.status not in {"exited", "dead"} or state.exit_code is None:
            raise DockerHostError("容器尚未确认退出")
        return cast(int, state.exit_code)

    def stop_and_confirm(self):
        self.before_stop()
        state = self.host.inspect(self.handle)
        if state.status not in {"exited", "dead"}:
            state = self.host.stop_and_confirm(self.handle, policy=self.policy)
        self.close_input()
        return state


def _network(value: Any, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value):
        raise ValueError(f"{label}必须是显式安全网络名")
    if value.casefold() in _FORBIDDEN_NETWORKS:
        raise ValueError(f"{label}不能使用宿主或默认网络")
    return value


def _safe_arg(value: Any, label: str = "Docker参数") -> str:
    if not isinstance(value, str) or not value or any(char in _SHELL_CHARS for char in value):
        raise ValueError(f"{label}包含无效字符")
    return value


def _safe_name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f"{label}格式无效")
    return value


def _safe_directory(value: Any, label: str, *, must_exist: bool) -> Path:
    try:
        path = Path(value)
    except TypeError as exc:
        raise ValueError(f"{label}格式无效") from exc
    if not path.is_absolute():
        raise ValueError(f"{label}必须是绝对路径")
    probe = path
    for ancestor in (probe, *probe.parents):
        try:
            info = ancestor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x0400:
            raise ValueError(f"{label}不能经过符号链接或联接目录")
    if must_exist and (not path.exists() or not path.is_dir()):
        raise ValueError(f"{label}必须是目录")
    resolved = path.resolve(strict=False)
    if resolved.parent == resolved:
        raise ValueError(f"{label}不能是主机根目录")
    return resolved


def _inside(child: Path, root: Path, label: str) -> Path:
    try:
        child.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label}必须位于任务专用根目录内") from exc
    return child


def _relative_file(root: Path, name: str, label: str) -> Path:
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or ":" in name
        or name.startswith(("/", "\\"))
    ):
        raise ValueError(f"{label}必须是仓库内相对路径")
    relative = Path(name)
    if any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError(f"{label}必须是仓库内相对路径")
    candidate = _inside((root / relative).resolve(strict=False), root, label)
    if not candidate.is_file():
        raise ValueError(f"{label}必须是普通文件")
    _safe_directory(candidate.parent, label, must_exist=True)
    return candidate


def _relative_entry(root: Path, name: str, label: str) -> Path:
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or ":" in name
        or name.startswith(("/", "\\"))
    ):
        raise ValueError(f"{label}必须是仓库内相对路径")
    relative = Path(name)
    if any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError(f"{label}必须是仓库内相对路径")
    candidate = _inside((root / relative).resolve(strict=False), root, label)
    if not (candidate.is_file() or candidate.is_dir()):
        raise ValueError(f"{label}必须是普通文件或目录")
    _safe_directory(candidate.parent, label, must_exist=True)
    return candidate


def _output(result: Any) -> tuple[int, str, str]:
    """Read a subprocess.CompletedProcess-like fake without trusting output."""
    try:
        code = int(result.returncode)
    except (AttributeError, TypeError, ValueError) as exc:
        raise DockerHostError("Docker runner 未返回有效退出码") from exc
    stdout = getattr(result, "stdout", "")
    stderr = getattr(result, "stderr", "")
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", "replace")
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    if not isinstance(stdout, str) or not isinstance(stderr, str):
        raise DockerHostError("Docker runner 输出格式无效")
    return code, stdout, stderr


class DockerHost:
    """A no-shell Docker command adapter with an injectable process runner."""

    def __init__(
        self,
        command_prefix: Sequence[str],
        *,
        runner: Callable[..., Any] | None = None,
        popen: Callable[..., Any] | None = None,
        catalog: ImageCatalog | None = None,
        operation_timeout_seconds: int | None = None,
    ):
        if not command_prefix:
            raise ValueError("必须显式指定 Docker 命令前缀或隔离 endpoint")
        self.command_prefix = tuple(_safe_arg(item, "Docker命令前缀") for item in command_prefix)
        if any(
            item.casefold() in {"sh", "bash", "cmd", "powershell", "pwsh"}
            for item in self.command_prefix
        ):
            raise ValueError("Docker 命令前缀不能经过 shell")
        if any(
            item in _FORBIDDEN_ARGS
            or item == "--mount"
            or item.startswith(("--mount=", "--volume=", "--device="))
            for item in self.command_prefix
        ):
            raise ValueError("Docker 命令前缀包含禁止的特权或宿主资源参数")
        if operation_timeout_seconds is not None and (
            type(operation_timeout_seconds) is not int or operation_timeout_seconds < 1
        ):
            raise ValueError("Docker 元数据操作兜底超时必须是明确的正整数")
        self.runner = runner or subprocess.run
        self.popen = popen or subprocess.Popen
        self.catalog = catalog
        self.operation_timeout_seconds = operation_timeout_seconds

    def _call(
        self,
        args: Sequence[str],
        *,
        timeout: int | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
    ) -> tuple[int, str, str]:
        values = [_safe_arg(item) for item in (*self.command_prefix, *args)]
        try:
            options: dict[str, Any] = dict(
                shell=False,
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout if timeout is not None else self.operation_timeout_seconds,
            )
            if env is not None:
                options["env"] = env
            if stdin is not None:
                options["input"] = stdin
                options["encoding"] = "utf-8"
            result = self.runner(
                values,
                **options,
            )
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            raise DockerHostError("Docker 操作超时，旧进程必须先核对停止状态") from exc
        except OSError as exc:
            raise DockerHostError("Docker host 不可用") from exc
        code, stdout, stderr = _output(result)
        if code != 0:
            # Do not include Docker stderr: it can contain paths, registry
            # URLs, credentials or repository content.
            raise DockerHostError("Docker 操作失败")
        return code, stdout.strip(), stderr.strip()

    @staticmethod
    def _image_digest(value: str, label: str = "镜像 digest") -> str:
        if not isinstance(value, str) or not _DIGEST.fullmatch(value.strip()):
            raise DockerHostError(f"{label}不是可核验的 sha256 digest")
        return value.strip()

    def inspect_image(self, reference: str) -> str:
        reference = _safe_arg(reference, "镜像引用")
        _, stdout, _ = self._call(("image", "inspect", "--format={{.Id}}", reference))
        return self._image_digest(stdout)

    def is_internal_network(self, network: str) -> bool:
        name = _network(network, "运行网络")
        _, stdout, _ = self._call(("network", "inspect", "--format={{.Internal}}", name))
        return stdout == "true"

    def _build(self, inputs: ImageInputs, policy: DockerPolicy, context: Path, tag: str) -> str:
        policy.validate()
        root = _safe_directory(inputs.root, "镜像输入根目录", must_exist=True)
        context = _safe_directory(context, "Docker build context", must_exist=True)
        _inside(context, root, "Docker build context")
        dockerfile = _relative_file(root, inputs.dockerfile, "Dockerfile")
        _inside(dockerfile, context, "Dockerfile")
        for dependency in inputs.dependencies:
            _inside(_relative_entry(root, dependency, "依赖文件"), context, "依赖文件")
        tag = _safe_name(tag, "镜像临时 tag")
        self._call(
            (
                "build",
                "--network",
                policy.build_network,
                "--file",
                str(dockerfile),
                "--tag",
                tag,
                str(context),
            ),
            timeout=policy.build_timeout_seconds,
        )
        # Never trust build stdout.  Docker's image ID is the evidence used by
        # ImageCatalog and is checked again against the returned digest.
        return self.inspect_image(tag)

    def ensure_image(
        self,
        company: str,
        project_id: str,
        inputs: ImageInputs,
        *,
        policy: DockerPolicy,
        context: Path,
        retry: bool = False,
    ) -> BuiltImage:
        if self.catalog is None:
            raise ValueError("DockerHost.ensure_image 必须绑定 ImageCatalog")
        # Compute the hash before constructing the tag so a changed input can
        # never reuse a previous build's tag.  ImageCatalog repeats the hash
        # after build and rejects a build-time input mutation.
        input_hash = inputs.fingerprint()
        tag = "rd-build-" + input_hash
        return self.catalog.ensure(
            company,
            project_id,
            inputs,
            build=lambda request: self._build(request, policy, context, tag),
            inspect=self.inspect_image,
            retry=retry,
        )

    @staticmethod
    def _validate_run_args(args: Sequence[str], workspace: Path, policy: DockerPolicy) -> None:
        if any(
            arg in _FORBIDDEN_ARGS or arg.startswith(("--volume=", "--mount=", "--device="))
            for arg in args
        ):
            raise ValueError("容器参数包含特权、宿主网络、设备或额外挂载")
        mount_count = 0
        for index, arg in enumerate(args):
            if arg != "--mount":
                continue
            mount_count += 1
            if index + 1 >= len(args) or not args[index + 1].startswith("type=bind,"):
                raise ValueError("容器只允许任务工作区 bind mount")
            fields = dict(item.split("=", 1) for item in args[index + 1].split(",") if "=" in item)
            if fields.get("type") != "bind" or fields.get("target") != "/workspace":
                raise ValueError("容器只允许挂载到 /workspace")
            if Path(fields.get("src", "")).resolve(strict=False) != workspace:
                raise ValueError("容器挂载路径不是当前任务工作区")
        if mount_count != 1:
            raise ValueError("容器必须且只能挂载任务工作区")

    def run(
        self,
        image: BuiltImage,
        workspace: Path,
        command: Sequence[str],
        *,
        policy: DockerPolicy,
        name: str | None = None,
    ) -> ContainerHandle:
        policy.validate()
        image_digest = self._image_digest(image.digest)
        workspace = _safe_directory(workspace, "任务工作区", must_exist=True)
        root = _safe_directory(policy.workspace_root, "工作区根目录", must_exist=False)
        _inside(workspace, root, "任务工作区")
        if workspace == root:
            raise ValueError("任务工作区不能直接挂载整个工作区根目录")
        self.inspect_image(image_digest)
        command_tuple = tuple(_safe_arg(item, "容器执行参数") for item in command)
        args = TaskContainer(image, workspace, policy.network, policy.user).arguments(command_tuple)
        self._validate_run_args(args, workspace, policy)
        resource_args = []
        if policy.memory_mb is not None:
            resource_args += ["--memory", f"{policy.memory_mb}m"]
        if policy.pids_limit is not None:
            resource_args += ["--pids-limit", str(policy.pids_limit)]
        if name is not None:
            name = _safe_name(name, "容器名称")
            args = [args[0], "--name", name, *args[1:]]
        # TaskContainer already supplies the security flags.  Detached mode
        # is inserted immediately after `run`; no command is shell-encoded.
        args = [args[0], "--detach", *resource_args, *args[1:]]
        _, stdout, _ = self._call(args)
        container_id = stdout.splitlines()[0].strip() if stdout else ""
        if not _NAME.fullmatch(container_id):
            raise DockerHostError("Docker 未返回可核验的容器 ID")
        return ContainerHandle(container_id, image_digest, workspace)

    def start_attached(
        self,
        image: BuiltImage,
        workspace: Path,
        command: Sequence[str],
        *,
        policy: DockerPolicy,
        session_dir: Path,
        environment: Mapping[str, str],
        before_start: Callable[[ContainerHandle], None],
        before_stop: Callable[[], None],
        mount_system_ca: bool = False,
        credential: tuple[Path, str] | None = None,
        qa_name: str | None = None,
        qa_discard_output: bool = False,
    ) -> AttachedContainer:
        """Create and attach one CLI container without embedding values in argv."""
        policy.validate()
        image_digest = self._image_digest(image.digest)
        root = _safe_directory(policy.workspace_root, "工作区根目录", must_exist=True)
        workspace = _inside(
            _safe_directory(workspace, "任务工作区", must_exist=True), root, "任务工作区"
        )
        session = _inside(
            _safe_directory(session_dir, "会话目录", must_exist=True), root, "会话目录"
        )
        if workspace == root or session in (root, workspace):
            raise ValueError("工作区和会话目录必须各自独立")
        if workspace in session.parents or session in workspace.parents:
            raise ValueError("工作区和会话目录不能互相包含")
        git = _safe_directory(workspace / ".git", "Git 元数据", must_exist=True)
        for path in (workspace, session, git):
            if any(char in str(path) for char in (",", "\n", "\r")):
                raise ValueError("挂载路径格式无效")
        if not isinstance(environment, Mapping) or any(
            key not in _CONTAINER_ENV or not isinstance(value, str) or "\x00" in value
            for key, value in environment.items()
        ):
            raise ValueError("容器环境变量不在允许范围内")
        if type(mount_system_ca) is not bool:
            raise ValueError("系统证书挂载配置无效")
        if not callable(before_start) or not callable(before_stop):
            raise ValueError("必须配置启动和保存现场回调")
        self.inspect_image(image_digest)
        command_tuple = tuple(_safe_arg(item, "容器执行参数") for item in command)
        base = TaskContainer(image, workspace, policy.network, policy.user).arguments(command_tuple)
        self._validate_run_args(base, workspace, policy)
        options = [
            "--interactive",
            "--mount",
            f"type=bind,src={session},target=/rd-session",
            "--mount",
            f"type=bind,src={git},target=/workspace/.git,readonly",
        ]
        options.extend(
            _attached_extra_options(qa_name, qa_discard_output, mount_system_ca, credential, policy)
        )
        for name in sorted(environment):
            options.extend(["--env", name])
        child_env = dict(os.environ)
        child_env.update(environment)
        _, stdout, _ = self._call(["create", *options, *base[1:]], env=child_env)
        container_id = stdout.splitlines()[0].strip() if stdout else ""
        if not _NAME.fullmatch(container_id):
            raise DockerHostError("Docker 未返回可核验的容器 ID")
        handle = ContainerHandle(container_id, image_digest, workspace)
        try:
            before_start(handle)
        except BaseException:
            self._call(("rm", container_id))
            raise
        # Once registered, the Worker owns reconciliation. Keep the created
        # container inspectable if starting the Docker client fails.
        process = self.popen(
            [*self.command_prefix, "start", "--attach", "--interactive", container_id],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL if qa_discard_output else subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
        )
        return AttachedContainer(self, handle, process, policy, before_stop)

    def wait(self, handle: ContainerHandle, *, timeout: int | None = None) -> int:
        container_id = _safe_name(handle.container_id, "容器 ID")
        _, stdout, _ = self._call(("wait", container_id), timeout=timeout)
        try:
            return int(stdout)
        except (TypeError, ValueError) as exc:
            raise DockerHostError("Docker 未返回有效退出码") from exc

    def exists(self, handle: ContainerHandle) -> bool:
        container_id = _safe_name(handle.container_id, "容器 ID")
        _, stdout, _ = self._call(
            ("ps", "--all", "--quiet", "--no-trunc", "--filter", f"id={container_id}")
        )
        return container_id in {line.strip() for line in stdout.splitlines()}

    def inspect(self, handle: ContainerHandle) -> ContainerState:
        container_id = _safe_name(handle.container_id, "容器 ID")
        _, stdout, _ = self._call(("inspect", "--format={{json .State}}", container_id))
        try:
            state = json.loads(stdout)
        except (TypeError, ValueError) as exc:
            raise DockerHostError("Docker 容器状态不是有效 JSON") from exc
        if not isinstance(state, Mapping) or not isinstance(state.get("Status"), str):
            raise DockerHostError("Docker 容器状态缺少 Status")
        exit_code = state.get("ExitCode")
        if exit_code is not None and type(exit_code) is not int:
            raise DockerHostError("Docker 容器状态缺少有效 ExitCode")
        return ContainerState(container_id, state["Status"], exit_code)

    def stop(self, handle: ContainerHandle, *, policy: DockerPolicy) -> None:
        policy.validate()
        container_id = _safe_name(handle.container_id, "容器 ID")
        self._call(
            ("stop", "--time", str(policy.stop_timeout_seconds), container_id),
            timeout=policy.stop_timeout_seconds + 1,
        )

    def stop_and_confirm(self, handle: ContainerHandle, *, policy: DockerPolicy) -> ContainerState:
        self.stop(handle, policy=policy)
        self.wait(handle, timeout=policy.stop_timeout_seconds + 1)
        state = self.inspect(handle)
        if state.status not in {"exited", "dead"}:
            raise ConflictError("容器停止后仍未确认退出")
        return state

    def remove_stopped(self, handle: ContainerHandle) -> None:
        if self.inspect(handle).status not in {"exited", "dead", "created"}:
            raise ConflictError("只能移除尚未启动或已确认退出的任务容器")
        self._call(("rm", _safe_name(handle.container_id, "容器 ID")))

    @staticmethod
    def _qa_resource(run_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("验收轮次标识无效")
        return f"devpilot-qa-{run_id}"

    def qa_probe(
        self, run_id: str, image: BuiltImage, policy: DockerPolicy, script: str, payload: str
    ) -> str:
        """Run the host-owned probe with no repository mount or credentials."""
        name = self._qa_resource(run_id)
        policy.validate()
        _, mode, _ = self._call(("inspect", "--format={{.HostConfig.NetworkMode}}", name + "-app"))
        if mode != "none":
            raise DockerHostError("验收服务必须在无外网的容器中运行")
        _, stdout, _ = self._call(
            (
                "run",
                "--rm",
                "--interactive",
                "--name",
                name + "-probe",
                "--network",
                "container:" + name + "-app",
                "--user",
                policy.user,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                "32",
                "--memory",
                "128m",
                "--entrypoint",
                "python3",
                self._image_digest(image.digest),
                "-I",
                "-c",
                script,
            ),
            timeout=25,
            stdin=payload,
        )
        return stdout

    def remove_qa_resources(self, run_id: str, policy: DockerPolicy) -> None:
        name = self._qa_resource(run_id)
        for suffix in ("-probe", "-app"):
            target = name + suffix
            _, containers, _ = self._call(
                (
                    "ps",
                    "--all",
                    "--no-trunc",
                    "--filter",
                    f"name={target}",
                    "--format",
                    "{{.ID}} {{.Names}}",
                )
            )
            for entry in containers.splitlines():
                container, _, container_name = entry.partition(" ")
                if container_name != target:
                    continue
                handle = ContainerHandle(container, "", policy.workspace_root)
                try:
                    if self.inspect(handle).status not in {"exited", "dead", "created"}:
                        self.stop_and_confirm(handle, policy=policy)
                    if self.exists(handle):
                        self.remove_stopped(handle)
                except DockerHostError:
                    if self.exists(handle):
                        raise


__all__ = [
    "AttachedContainer",
    "ContainerHandle",
    "ContainerState",
    "DockerHost",
    "DockerHostError",
    "DockerPolicy",
]
