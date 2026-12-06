"""Run configured R&D projects through the normal Worker entry point."""

from __future__ import annotations

import itertools
import json
import logging
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
from dataclasses import asdict, replace
from pathlib import Path

from devpilot.agents.memory import MemoryItem, MemoryLayer, render_memory_context

from .cli_runtime import (
    CliPermissionRequired,
    CliResumeUnsupported,
    CliRuntime,
    CliRuntimeError,
    CliToolApprovalRequired,
)
from .delivery import (
    CheckEvidence,
    DeliveryResult,
    ExecutionIdentity,
    deliver_task_branch,
    knowledge_candidate,
    run_fixed_checks,
)
from .docker_host import ContainerHandle, DockerHost, DockerHostError, DockerPolicy
from .gitee_pull_requests import GiteePullRequestProvider
from .images import ImageCatalog, ImageInputs
from .pull_requests import (
    PullRequestAutomation,
    PullRequestProviderError,
    PullRequestService,
    PullRequestSpec,
    PullRequestStore,
)
from .requirement_contract import changed_protected, conflict_report
from .requirement_qa import RequirementQA
from .storage import ConflictError, _loads
from .tool_gateway import ToolGateway
from .worker import NodePause, NodeResult, SavedExecution

LOG = logging.getLogger(__name__)
_TRACE_LIMIT = 32 * 1024 * 1024
_SSH_REMOTE = re.compile(r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._~/-]+")


def _clip_text(text, limit):
    text = str(text or "").replace("\r", "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _one_line(text, limit):
    return " ".join(_clip_text(text, limit * 4).split())[:limit]


class _WireTap:
    """Record every byte crossing the CLI transport into the task trace file."""

    def __init__(self, transport, stream, meta):
        self._inner, self._stream = transport, stream
        self._recorded = 0
        self._truncated = False
        self._write({"dir": "meta", **meta})

    @property
    def handle(self):
        return self._inner.handle

    def _write(self, record):
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        self._stream.write(line)
        self._stream.flush()
        self._recorded += len(line)

    def _record(self, direction, data):
        if self._truncated:
            return
        if self._recorded >= _TRACE_LIMIT:
            self._write({"dir": "meta", "truncated": True})
            self._truncated = True
            return
        self._write(
            {
                "t": time.time(),
                "dir": direction,
                "data": bytes(data).decode("utf-8", errors="replace"),
            }
        )

    def write(self, data):
        self._record("out", data)
        self._inner.write(data)

    def readline(self, timeout):
        line = self._inner.readline(timeout)
        if line:
            self._record("in", line)
        return line

    def close_input(self):
        self._write({"t": time.time(), "dir": "ctrl", "op": "close_input"})
        self._inner.close_input()

    def wait(self, timeout):
        try:
            code = self._inner.wait(timeout)
        except (TimeoutError, subprocess.TimeoutExpired):
            raise
        self._write({"t": time.time(), "dir": "ctrl", "op": "exit", "code": code})
        return code

    def stop_and_confirm(self):
        self._write({"t": time.time(), "dir": "ctrl", "op": "stop_and_confirm"})
        self._inner.stop_and_confirm()


class DockerExecution:
    def __init__(self, local, config_file):
        config = json.loads(config_file.read_text(encoding="utf-8"))
        self.local, self.store = local, local.artifacts.store
        self.config = config
        self.enrollment = config_file.parent.resolve() / "cli-enrollment"
        docker = Path(config["docker"])
        socket = Path(config["socket"])
        if (
            not docker.is_absolute()
            or not docker.is_file()
            or not socket.is_absolute()
            or not socket.is_socket()
        ):
            raise ValueError("需要可核对的本机 Docker 程序及专用 Unix socket")
        self.context = Path(config["image_context"])
        self.inputs = ImageInputs(self.context, config["dockerfile"], tuple(config["dependencies"]))
        self.policy = DockerPolicy(workspace_root=local.workspaces.tasks_root, **config["policy"])
        self.policy.validate()
        self.host = DockerHost(
            (str(docker), "--host", "unix://" + str(socket)),
            catalog=ImageCatalog(self.store),
            operation_timeout_seconds=self.policy.operation_timeout_seconds,
        )
        self.requirements = local.requirements
        self.requirement_git = local.requirement_git
        profiles = config.get("requirement_qa_profiles", {})
        if not isinstance(profiles, dict) or not all(
            isinstance(item, dict) for item in profiles.values()
        ):
            raise ValueError("需求 QA 配置必须按项目登记")
        self.requirement_qa = RequirementQA(
            self.requirements, self.requirement_git, self.host, self.policy, profiles
        )
        self.offline_fixture = config.get("offline_fixture", False)
        if type(self.offline_fixture) is not bool:
            raise ValueError("必须明确指定是否使用验收替身")
        self.execution_timeout = config["execution_timeout_seconds"]
        if type(self.execution_timeout) is not int or self.execution_timeout < 1:
            raise ValueError("必须配置正的 CLI 执行超时")
        if self.offline_fixture and (
            self.policy.network != "none" or self.policy.build_network != "none"
        ):
            raise ValueError("离线验收替身必须使用无网络容器")
        self.remote = self._validate_uat_fixture(config, config_file)
        self.delivery_remote = self._validate_delivery_remote(
            config.get("delivery_remote"), self.remote
        )
        if self.delivery_remote is not None:
            self.requirements.merge_check_ssh_command = (
                f"ssh -i {shlex.quote(str(self.delivery_remote['key']))}"
                f" -o UserKnownHostsFile={shlex.quote(str(self.delivery_remote['known_hosts']))}"
                " -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes"
            )
        self.pull_request_provider = self._validate_pull_request_provider(
            config.get("pull_request_provider")
        )
        self.pull_request_poll_seconds = self._validate_pull_request_poll_seconds(
            config.get("pull_request_poll_seconds", 60)
        )
        self.pull_request_automation = None
        if self.pull_request_provider is not None:
            service = PullRequestService(PullRequestStore(self.store), self.pull_request_provider)
            self.pull_request_automation = PullRequestAutomation(service, self.requirements)

    def _validate_uat_fixture(self, config, config_file):
        if not config.get("uat_git_fixture"):
            return None
        root = config_file.parent.resolve(strict=True)
        remote = Path(config["uat_git_fixture"]).resolve(strict=True)
        if (
            root == remote
            or not remote.is_relative_to(root)
            or not root.is_relative_to(Path("/tmp"))
        ):
            raise ValueError("验收 Git 远端必须位于配置所在的临时隔离目录中")
        if self._git(["rev-parse", "--is-bare-repository"], remote) != "true":
            raise ValueError("验收 Git 远端必须是裸仓库")
        return remote

    def _validate_delivery_remote(self, delivery, existing_remote):
        if delivery is None:
            return None
        if existing_remote is not None:
            raise ValueError("验收远端与真实交付远端不能同时配置")
        if not isinstance(delivery, dict):
            raise ValueError("交付远端配置必须是对象")
        url = delivery.get("url")
        if not isinstance(url, str) or not _SSH_REMOTE.fullmatch(url):
            raise ValueError("交付远端必须是明确的 SSH 地址")
        key = Path(delivery.get("ssh_key", ""))
        known_hosts = Path(delivery.get("known_hosts", ""))
        for value, label in ((key, "交付私钥"), (known_hosts, "交付主机指纹")):
            if not value.is_absolute() or not value.is_file() or value.is_symlink():
                raise ValueError(f"{label}必须是已核对的本机普通文件")
        info = key.stat()
        if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid():
            raise ValueError("交付私钥必须归 Worker 用户所有且权限为 0600")
        return {"url": url, "key": key, "known_hosts": known_hosts}

    def _validate_pull_request_poll_seconds(self, value):
        if type(value) is not int or not 10 <= value <= 3600:
            raise ValueError("PR polling 间隔必须是 10 到 3600 秒的整数")
        return value

    def _validate_pull_request_provider(self, config):
        if config is None:
            return None
        if not isinstance(config, dict) or config.get("type") != "gitee":
            raise ValueError("PR provider 配置必须明确为 gitee")
        token_file = Path(config.get("token_file", ""))
        if not token_file.is_absolute() or not token_file.is_file() or token_file.is_symlink():
            raise ValueError("Gitee token 必须是已核对的本机普通文件")
        info = token_file.stat()
        if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid():
            raise ValueError("Gitee token 必须归 Worker 用户所有且权限为 0600")
        token = token_file.read_text(encoding="utf-8").strip()
        api_base = config.get("api_base", "https://gitee.com/api/v5")
        if api_base != "https://gitee.com/api/v5":
            raise ValueError("最小版本只允许官方 Gitee API 地址，防止 token 被配置到未审计域名")
        return GiteePullRequestProvider(token, api_base=api_base)

    @property
    def handlers(self):
        return {
            "environment": self.environment,
            "execute": self.execute,
            "checks": self.checks,
            "delivery": self.delivery,
            "knowledge": self.knowledge,
            "cleanup": self.cleanup,
        }

    def _git(self, args, cwd, *, check=True):
        result = self.local.workspaces._run(args, cwd=cwd, check=check, timeout=30)
        return result.stdout.decode("ascii", errors="replace").strip()

    def _workspace(self, task_id):
        return self.local.workspaces.tasks_root / task_id / "repo"

    def _current(self, context):
        if context.stop_requested():
            context.authorize()
            raise ConflictError("任务已取消或停止")
        context.authorize()

    def _publish(self, context, kind, value):
        return self.local.artifacts.publish_bytes(
            context.task["company"],
            context.task["id"],
            kind,
            json.dumps(value, ensure_ascii=False).encode(),
            lease_token=context.lease["fencing_token"],
        )

    def _artifact(self, task, kind):
        company, task_id = task["company"], task["id"]
        items = self.local.artifacts.list(company, task_id)
        row = next(
            (
                item
                for item in reversed(items)
                if item["kind"] == kind and item["status"] == "available"
            ),
            None,
        )
        if row is None:
            return None, None
        with self.local.artifacts.open(company, task_id, row["id"]) as stream:
            return json.load(stream), row["id"]

    def _image(self, context):
        self._current(context)
        try:
            image = self.host.ensure_image(
                context.task["company"],
                self.local.project_id,
                self.inputs,
                policy=self.policy,
                context=self.context,
                retry=True,
            )
        except (ValueError, DockerHostError) as error:
            self._current(context)  # 取消/停止/失租优先于镜像问题
            raise NodePause(
                "execution_unavailable",
                {"message": f"任务镜像不可用：{error}。修复后选择「继续执行」会重新构建"},
            ) from error
        self._current(context)
        return image

    def environment(self, context):
        image = self._image(context)
        return NodeResult(
            evidence={
                "image_digest": image.digest,
                "input_hash": image.input_hash,
                "reused": image.reused,
            }
        )

    def _profile(self, provider):
        name = {"codex": "codex/auth.json", "devin": "devin/.local/share/devin/credentials.toml"}[
            provider
        ]
        file_name = self.enrollment / name
        try:
            info = file_name.lstat()
        except FileNotFoundError:
            return None
        if (
            file_name.resolve() != file_name
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("UAT 登录文件必须是 Worker 所有的私有文件，权限为 0600")
        if not 1 <= info.st_size <= 64 * 1024:
            raise ValueError("执行器凭据文件大小不正确")
        return file_name

    def _session_dir(self, task, name):
        path = self._workspace(task["id"]).parent / name
        path.mkdir(mode=0o700, exist_ok=True)
        if path.is_symlink() or not path.is_dir():
            raise ConflictError("任务会话目录异常")
        return path

    def _start(
        self,
        context,
        image,
        argv,
        *,
        session,
        environment,
        policy,
        mount_system_ca=False,
        login=None,
    ):
        task = context.task
        workspace = self._workspace(task["id"])
        marker = workspace.parent / "active-container.json"
        if marker.exists():
            raise ConflictError("上一任务容器尚待确认退出")

        credential = None
        if login is not None:
            source, target = login
            # Docker's configuration records the mount path, while the
            # credential bytes live only in the operator file and temporary RAM.
            with source.open("rb") as stream:
                data = stream.read(64 * 1024 + 1)
            if not data or len(data) > 64 * 1024:
                raise ValueError("CLI 登录文件大小不正确")
            with tempfile.NamedTemporaryFile(
                prefix="devpilot-rd-", dir="/dev/shm", delete=False
            ) as private:
                private.write(data)
                credential = (Path(private.name), target)

        def before_start(handle):
            self._current(context)
            self.local.workspaces._write_json(
                marker,
                {
                    "id": handle.id,
                    "image_digest": image.digest,
                    "credential": str(credential[0]) if credential else None,
                },
            )

        try:
            return self.host.start_attached(
                image,
                workspace,
                argv,
                policy=policy,
                session_dir=session,
                environment=environment,
                before_start=before_start,
                before_stop=lambda: self.local.suspend(task, context.lease),
                mount_system_ca=mount_system_ca,
                credential=credential,
            )
        except BaseException:
            if not marker.exists() and credential is not None:
                credential[0].unlink(missing_ok=True)
            raise

    def _remove(self, task, handle):
        marker = self._workspace(task["id"]).parent / "active-container.json"
        entry = json.loads(marker.read_text(encoding="utf-8"))
        if entry["id"] != handle.id:
            raise ConflictError("容器记录发生变化")
        self.host.remove_stopped(handle)
        self._clear_marker(marker, entry)

    @staticmethod
    def _clear_marker(marker, entry):
        if entry.get("credential"):
            private = Path(entry["credential"])
            if private.parent != Path("/dev/shm") or not re.fullmatch(
                r"devpilot-rd-[a-z0-9_-]+", private.name
            ):
                raise ConflictError("临时凭据记录异常")
            private.unlink(missing_ok=True)
        marker.unlink()

    def _trace(self, context, name):
        directory = self._workspace(context.task["id"]).parent / "traces"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / f"{context.attempt['id']}-{name}.jsonl"
        return path, path.open("ab")

    def _publish_trace(self, context, kind, path):
        try:
            self.local.artifacts.publish_file(
                context.task["company"],
                context.task["id"],
                kind,
                path,
                lease_token=context.lease["fencing_token"],
            )
        except Exception:
            LOG.warning("链路日志工件发布失败 task=%s kind=%s", context.task["id"], kind)

    def _command(
        self, context, image, argv, *, version=False, stdin=None, trace=None, timeout=None
    ):
        if timeout is None:
            timeout = self.execution_timeout
        if type(timeout) is not int or timeout < 1:
            raise ValueError("容器命令执行超时必须是明确的正整数")
        session = self._session_dir(context.task, "checks-home")
        transport = self._start(
            context,
            image,
            argv,
            session=session,
            environment={"HOME": "/rd-session", "PATH": "/usr/bin:/bin"},
            policy=replace(self.policy, network="none"),
        )
        trace_stream = None
        if trace is not None:
            name, kind = trace
            trace_path, trace_stream = self._trace(context, name)
            transport = _WireTap(
                transport,
                trace_stream,
                {
                    "task": context.task["id"],
                    "attempt": context.attempt["id"],
                    "node": context.attempt["node"],
                    "name": name,
                    "argv": list(argv),
                    "container": transport.handle.id,
                    "image": image.digest,
                },
            )
        try:
            lines = []
            if stdin is not None:
                transport.write(stdin)
            transport.close_input()
            deadline = time.monotonic() + timeout
            while True:
                self._current(context)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("容器命令执行超时")
                item = transport.readline(timeout=min(1.0, remaining))
                if item == b"":
                    break
                if version and item and len(lines) < 12:
                    lines.append(item.decode("utf-8", errors="replace").strip())
            code = transport.wait(timeout=10)
            self._remove(context.task, transport.handle)
        finally:
            if trace_stream is not None:
                trace_stream.close()
                self._publish_trace(context, kind, trace_path)
        if not version:
            return code
        versions = [
            line
            for line in lines
            if re.fullmatch(r"[A-Za-z][A-Za-z -]{1,25} [0-9][0-9A-Za-z.()+ _-]{1,110}", line)
        ]
        if code or not versions:
            raise RuntimeError("未能核对配置镜像中的 CLI 版本")
        return versions[-1]

    def _remove_transport(self, task, transport):
        if transport is None:
            raise RuntimeError("执行容器未建立")
        self._remove(task, transport.handle)

    @staticmethod
    def _tool_gateway(config):
        return ToolGateway(config.get("tools") or [], config.get("approved_operations") or [])

    @staticmethod
    def _record_cli_event(context, event):
        if event.kind == "tool_call_decision":
            context.progress("tool_call_decision", event.payload)
        elif event.progress:
            context.progress("cli_progress", {"event": event.kind})

    @staticmethod
    def _tool_approval_result(error):
        decision = error.decision
        evidence = {
            **decision.payload(),
            "message": f"研发 Agent 请求调用工具 {decision.tool}：{decision.reason}",
        }
        return NodeResult(pause_kind="tool_approval", evidence=evidence)

    def execute(self, context):
        config = context.attempt["config"]["effective"]
        provider, model = config["executor"], config["model"]
        credentials = None if self.offline_fixture else self._profile(provider)
        model_proxy = self.config.get("model_proxy")
        unavailable = self._execution_unavailable_reason(config, credentials, model_proxy)
        if unavailable is not None:
            return NodeResult(pause_kind="execution_unavailable", evidence={"message": unavailable})
        task = context.task
        order = self.requirements.order(task["id"])
        if order:
            self._prepare_order_workspace(context, task, order)
        image = self._image(context)
        receipt, _ = self._artifact(task, "cli_session")
        if receipt is not None and (receipt["provider"], receipt["model"], receipt["image"]) != (
            provider,
            model,
            image.digest,
        ):
            return NodeResult(
                pause_kind="execution_unavailable",
                evidence={"message": "执行器、模型或镜像变化，请先核对旧会话"},
            )
        try:
            version = (
                receipt["version"]
                if receipt
                else self._command(
                    context,
                    image,
                    (provider, "--version"),
                    version=True,
                    trace=("version", "cli_transcript"),
                )
            )
            session = self._session_dir(task, "cli-home")
            environment, login = self._cli_environment(provider, model_proxy, session, credentials)
            transport = None
            trace_path, trace_stream = self._trace(context, "cli")

            def launch(argv):
                nonlocal transport
                inner = self._start(
                    context,
                    image,
                    argv,
                    session=session,
                    environment=environment,
                    policy=self.policy,
                    mount_system_ca=not self.offline_fixture,
                    login=login,
                )
                transport = _WireTap(
                    inner,
                    trace_stream,
                    {
                        "task": task["id"],
                        "attempt": context.attempt["id"],
                        "node": "execute",
                        "name": "cli",
                        "argv": list(argv),
                        "container": inner.handle.id,
                        "image": image.digest,
                        "provider": provider,
                        "model": model,
                    },
                )
                return transport

            def save_session(session_id):
                self._publish(
                    context,
                    "cli_session",
                    {
                        "id": session_id,
                        "provider": provider,
                        "model": model,
                        "image": image.digest,
                        "version": version,
                    },
                )

            detail = self.store.task(task["company"], task["id"])
            review = self._accepted(detail, "execution_review")
            prompt = self._execute_prompt(task, order, config, review)
            try:
                context.progress("cli_prompt", {"prompt": _clip_text(prompt, 100_000)})
                CliRuntime().run(
                    provider,
                    model,
                    prompt,
                    launch,
                    timeout_seconds=self.execution_timeout,
                    session_id=receipt["id"] if receipt else None,
                    authorize=lambda: self._current(context),
                    on_session=save_session,
                    on_event=lambda event: self._record_cli_event(context, event),
                    tool_gateway=self._tool_gateway(config),
                )
            finally:
                trace_stream.close()
                if trace_path.stat().st_size > 0:
                    self._publish_trace(context, "cli_transcript", trace_path)
            self._remove_transport(task, transport)
        except CliToolApprovalRequired as error:
            return self._tool_approval_result(error)
        except (CliPermissionRequired, CliResumeUnsupported, CliRuntimeError) as error:
            return NodeResult(pause_kind="execution_unavailable", evidence={"message": str(error)})
        result = {
            "image_digest": image.digest,
            "cli_version": version,
            "resumed": receipt is not None,
            "offline_fixture": self.offline_fixture,
        }
        if self.config.get("review_first_turn") and receipt is None:
            return NodeResult(
                pause_kind="execution_review",
                evidence={
                    **result,
                    "message": "首轮执行已保存。填写继续执行的要求，将从同一 CLI 会话恢复。",
                },
            )
        workspace = self._workspace(task["id"])
        self._current(context)
        self.local.workspaces._verify_repo_shape(workspace)
        if order:
            conflict_result = self._check_spec_conflict(context, order, session)
            if conflict_result is not None:
                return conflict_result
        return self._commit_workspace_changes(context, task, order, workspace, result)

    def _execution_unavailable_reason(self, config, credentials, model_proxy):
        provider = config["executor"]
        if not self.offline_fixture and credentials is None:
            return f"UAT {provider} 测试凭据尚未配置"
        if not self.offline_fixture and (not model_proxy or self.policy.network == "none"):
            return "UAT 模型出口尚未配置"
        if not self.offline_fixture and not self.host.is_internal_network(self.policy.network):
            return "UAT 模型出口需要内部 Docker 网络"
        if config.get("skills"):
            return "当前运行配置未接入 Skills 注入"
        return None

    def _execute_prompt(self, task, order, config, review):
        prompt = (
            "仅修改当前工作区。不得访问外部项目、推送、操作数据库或执行迁移。需要 SQL 时只生成文件。\n"
            f"需求：{task['requirements']}\n验收条件：{task['acceptance']}"
        )
        items = []
        if str(config.get("memory") or "").strip():
            items.append(
                MemoryItem(
                    MemoryLayer.SEMANTIC,
                    str(config["memory"]),
                    "employee.memory/manual",
                )
            )
        if str(config.get("prompt") or "").strip():
            items.append(
                MemoryItem(
                    MemoryLayer.PROCEDURAL,
                    str(config["prompt"]),
                    "employee.prompt/manual",
                )
            )
        employee_id = str(task.get("employee_id") or "")
        if employee_id and hasattr(self.store, "accepted_memory_items"):
            for memory in self.store.accepted_memory_items(
                task["company"], employee_id, "semantic", limit=5
            ):
                items.append(
                    MemoryItem(
                        MemoryLayer.SEMANTIC,
                        memory["text"],
                        "memory_item/" + memory["id"] + "/accepted",
                    )
                )
            for memory in self.store.accepted_memory_items(
                task["company"], employee_id, "procedural", limit=5
            ):
                items.append(
                    MemoryItem(
                        MemoryLayer.PROCEDURAL,
                        memory["text"],
                        "memory_item/" + memory["id"] + "/accepted",
                    )
                )
        if review and str(review.get("feedback") or "").strip():
            items.append(
                MemoryItem(
                    MemoryLayer.EPISODIC,
                    "负责人反馈：" + str(review["feedback"]),
                    "human/execution_review",
                )
            )
        approval = self._accepted(self.store.task(task["company"], task["id"]), "tool_approval")
        if approval and str(approval.get("feedback") or "").strip():
            items.append(
                MemoryItem(
                    MemoryLayer.EPISODIC,
                    "工具审批反馈：" + str(approval["feedback"]),
                    "human/tool_approval",
                )
            )
        if task.get("rework_used"):
            items.append(
                MemoryItem(
                    MemoryLayer.EPISODIC,
                    "固定检查未通过。请检查之前的改动与验收条件并修复。",
                    "checks/rework",
                )
            )
        if order:
            items.append(
                MemoryItem(
                    MemoryLayer.EPISODIC,
                    f"工单 {order['id']}（{order['kind']}）。若规范冲突阻塞交付，在 /rd-session/spec_conflict.json 写入 wo_id、conflicting_spec_ids、reason、blocking_question。",
                    "work_order/current",
                )
            )
            if order["repro"]:
                items.append(
                    MemoryItem(
                        MemoryLayer.EPISODIC,
                        "独立 QA 复现摘要：" + order["repro"],
                        "qa/repro",
                    )
                )
        if items:
            prompt += "\n\n" + render_memory_context(items)
        return prompt

    def _check_spec_conflict(self, context, order, session):
        report = session / "spec_conflict.json"
        try:
            metadata = report.lstat()
        except FileNotFoundError:
            return None
        if metadata is None:
            return None
        try:
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 16384:
                raise ValueError("规范冲突文件无效")
            with report.open("rb") as stream:
                value = json.loads(stream.read(16385))
            ids = {case["spec_id"] for case in self.requirements.holdout(order)}
            conflict = conflict_report(value, ids, order["id"])
        except (ValueError, OSError):
            self.requirements.reject_development(
                order, context.lease["fencing_token"], "研发规范冲突报告格式无效"
            )
            return NodeResult(
                pause_kind="requirement_blocked",
                evidence={"message": "规范冲突报告格式无效"},
            )
        self.requirements.reject_development(
            order, context.lease["fencing_token"], "规范冲突", conflict
        )
        return NodeResult(
            pause_kind="requirement_revision",
            evidence={"message": "规范冲突已回到需求待办"},
        )

    def _cli_environment(self, provider, model_proxy, session, credentials):
        environment = {"HOME": "/rd-session", "PATH": "/usr/bin:/bin"}
        login = None
        if provider == "codex":
            environment["CODEX_HOME"] = "/rd-session"
        if not self.offline_fixture:
            environment["SSL_CERT_FILE"] = "/etc/ssl/certs/ca-certificates.crt"
            environment.update(HTTP_PROXY=model_proxy, HTTPS_PROXY=model_proxy)
            target = {"codex": "auth.json", "devin": ".local/share/devin/credentials.toml"}[
                provider
            ]
            (session / target).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            login = (credentials, "/rd-session/" + target)
        return environment, login

    def _prepare_order_workspace(self, context, task, order):
        workspace = self._workspace(task["id"])
        record = self.local.workspaces.reopen(task["id"])
        self.requirements.mark_running(
            order, context.lease["fencing_token"], record["baseline_sha"]
        )
        if (
            order["kind"] == "BOOTSTRAP"
            and not (workspace / "AGENTS.md").exists()
            and not (workspace / "AGENTS.md").is_symlink()
        ):
            template = (
                self.requirements.folder(order["req_id"])
                / order["manifest"]
                / "public"
                / "AGENTS.md"
            )
            with (workspace / "AGENTS.md").open("xb") as stream:
                stream.write(template.read_bytes())

    def _commit_workspace_changes(self, context, task, order, workspace, result):
        self._git(["add", "--all", "--", "."], workspace)
        if order:
            paths = self.requirement_git.stage_paths(
                workspace, order["base_sha"] or order["previous_sha"]
            )
            if changed_protected(
                paths, _loads(order["protected"], []), order["kind"] == "BOOTSTRAP"
            ):
                self.requirements.reject_development(
                    order, context.lease["fencing_token"], "暂存差异触及保护路径"
                )
                return NodeResult(
                    pause_kind="requirement_blocked",
                    evidence={"message": "暂存差异触及保护路径，已阻止提交"},
                )
        if not self._git(["status", "--porcelain=v1", "--untracked-files=all"], workspace):
            return NodeResult(
                pause_kind="execution_unavailable",
                evidence={
                    **result,
                    "message": "执行结束但工作区没有任何代码变更，执行器可能未能正常工作。"
                    "可在办公流程的「执行任务」步骤查看执行输出确认原因；「继续执行」将重新尝试。",
                },
            )
        subject, body = self._commit_message(task, workspace)
        self._git(
            [
                "-c",
                "user.name=DevPilot RD",
                "-c",
                "user.email=rd@localhost",
                "-c",
                "commit.gpgSign=false",
                "commit",
                "-m",
                subject,
                "-m",
                body,
            ],
            workspace,
        )
        return NodeResult(evidence=result)

    def _commit_message(self, task, workspace):
        """Subject and body describing the delivered change for reviewers."""
        title = _one_line(task.get("requirements"), 48) or task["id"][:12]
        stat = self._git(["diff", "--cached", "--stat=200"], workspace)
        summary = stat.splitlines()[-1].strip() if stat else ""
        body = (
            f"任务：{task['id']}\n\n需求：{_clip_text(task.get('requirements'), 400) or '未填写'}\n\n"
            f"验收：{_clip_text(task.get('acceptance'), 300) or '未填写'}\n\n变更：{summary or '见提交差异'}"
        )
        return f"研发交付：{title}", body

    @staticmethod
    def _accepted(detail, kind):
        return next(
            (
                row
                for row in reversed(detail["human_tasks"])
                if row["kind"] == kind and row["status"] == "accepted"
            ),
            None,
        )

    def _identity(self, context, image):
        info, _ = self._artifact(context.task, "cli_session")
        if info is None:
            raise ConflictError("缺少 CLI 执行凭据")
        workspace = self._workspace(context.task["id"])
        if self._git(["status", "--porcelain=v1", "--untracked-files=all"], workspace):
            raise ConflictError("工作区存在未交付改动")
        return ExecutionIdentity(
            self._git(["rev-parse", "HEAD"], workspace), image.digest, info["version"]
        )

    def checks(self, context):
        image = self._image(context)
        order = self.requirements.order(context.task["id"])
        if (info := self._artifact(context.task, "cli_session")[0]) is None or info[
            "image"
        ] != image.digest:
            return NodeResult(
                pause_kind="execution_unavailable",
                evidence={"message": "检查环境发生变化，需重新执行并核对会话"},
            )
        if order and order["kind"] == "BOOTSTRAP":
            return self._verify_requirement(
                context, order, image, self._identity(context, image).sha
            )
        sequence = itertools.count(1)
        result = run_fixed_checks(
            context.attempt["config"],
            identity=lambda: self._identity(context, image),
            execute=lambda command: self._command(
                context,
                image,
                ("/bin/busybox", "sh"),
                stdin=(command + "\n").encode(),
                trace=(f"check-{next(sequence)}", "check_transcript"),
            ),
            authorize=lambda: self._current(context),
        )
        report = self._publish(context, "test_report", asdict(result))
        if result.passed and order:
            outcome = self._verify_requirement(context, order, image, result.identity.sha)
            if outcome.status != "succeeded" or outcome.pause_kind:
                return outcome
        return NodeResult(
            status="succeeded" if result.passed else "failed",
            outcome=None if result.passed else "verdict_failed",
            evidence={
                "report_id": report["id"],
                "exit_codes": result.exit_codes,
                "image_digest": image.digest,
            },
        )

    def _verify_requirement(self, context, order, image, sha):
        self._current(context)
        self.requirement_git.pin(self._workspace(context.task["id"]), sha)
        try:
            qa_image = self.requirement_qa.image_for(order["project_id"], image)
        except (DockerHostError, ValueError):
            return NodeResult(
                pause_kind="execution_unavailable",
                evidence={"message": "项目 QA 镜像未配置或无法核对"},
            )
        action = self.requirement_qa.verify(context, order, qa_image, sha)
        if action == "rework":
            return NodeResult(
                status="failed",
                outcome="verdict_failed",
                evidence={"message": "独立验收未通过，已排队返工"},
            )
        if action != "passed":
            kind = "requirement_revision" if action == "revision" else "requirement_blocked"
            return NodeResult(pause_kind=kind, evidence={"message": "独立验收需要人工处理"})
        return NodeResult(evidence={"sha": sha, "image_digest": qa_image.digest})

    def _check_evidence(self, task):
        report, report_id = self._artifact(task, "test_report")
        if report is None:
            raise ConflictError("缺少固定检查产物")
        return CheckEvidence(
            ExecutionIdentity(**report["identity"]),
            report["commands_hash"],
            tuple(report["exit_codes"]),
        ), report_id

    def _delivery_url(self, context):
        project_id = context.attempt["config"]["effective"]["project_id"]
        if project_id == self.local.project_id:
            return self.delivery_remote["url"]
        source = self.local.sources_root / project_id
        url = ""
        if (source / ".git").exists():
            try:
                url = self._git(["remote", "get-url", "origin"], source, check=False)
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                raise NodePause(
                    "execution_unavailable",
                    {
                        "message": "任务所属项目没有可用的 SSH 远端，无法确定交付仓库。请在项目登记中补充 SSH 地址后选择「继续执行」"
                    },
                ) from error
        if not url or not _SSH_REMOTE.fullmatch(url):
            raise NodePause(
                "execution_unavailable",
                {
                    "message": "任务所属项目没有可用的 SSH 远端，无法确定交付仓库。请在项目登记中补充 SSH 地址后选择「继续执行」"
                },
            )
        return url

    def _create_delivery_pull_request(self, context, task, order, url, result):
        provider = getattr(self, "pull_request_provider", None)
        if provider is None or result.status not in {"pushed", "already_present"}:
            return None
        if result.remote_sha is None:
            raise ConflictError("已推送交付缺少远端提交证明，不能创建 PR")
        provider_name = getattr(provider, "name", None)
        if not isinstance(provider_name, str):
            raise ValueError("PR provider 必须声明稳定名称")
        base_branch = (
            order["branch"]
            if order
            else context.attempt["config"]["effective"].get("baseline_branch")
        )
        if not isinstance(base_branch, str) or not base_branch.strip():
            raise NodePause(
                "execution_unavailable",
                {"message": "PR 自动创建需要明确的远端目标分支"},
            )
        requirement_id = order["req_id"] if order else None
        head_branch = (
            "rd/requirement/" + requirement_id if requirement_id is not None else "rd/" + task["id"]
        )
        title = f"研发交付：{_one_line(task.get('requirements'), 48) or task['id'][:12]}"
        body = (
            f"任务：{task['id']}\n"
            + (f"需求工单：{requirement_id}\n" if requirement_id is not None else "")
            + f"交付提交：{result.remote_sha}\n\n"
            + f"需求：{_clip_text(task.get('requirements'), 1000)}\n\n"
            + f"验收：{_clip_text(task.get('acceptance'), 1000)}"
        )
        spec = PullRequestSpec(
            company=task["company"],
            task_id=task["id"],
            requirement_id=requirement_id,
            provider=provider_name,
            repository=url or "uat://git-fixture",
            base_branch=base_branch.strip(),
            head_branch=head_branch,
            head_sha=result.remote_sha,
            title=title,
            body=body,
        )
        service = PullRequestService(PullRequestStore(self.store), provider)
        try:
            return service.create_or_reuse(spec)
        except PullRequestProviderError as error:
            raise NodePause(
                "delivery_reconcile",
                {
                    "message": "任务分支已推送并核对，但 PR 创建/复用失败；重新核对交付时会幂等重试",
                    "pull_request_error": str(error),
                },
            ) from error

    def delivery(self, context):
        task = context.task
        order = self.requirements.order(task["id"])
        early, url = self._delivery_target(context, order)
        if early is not None:
            return early
        image = self._image(context)
        evidence, report_id = self._check_evidence(task)
        if order and (
            order["status"] != "VERIFIED"
            or order["delivered_sha"] != evidence.identity.sha
            or order["req_status"] not in {"AWAITING_DELIVERY_APPROVAL", "READY_FOR_MERGE"}
        ):
            raise ConflictError("交付提交缺少本修订的独立验收")
        if evidence.identity != self._identity(context, image):
            return NodeResult(
                pause_kind="execution_unavailable",
                evidence={"message": "交付前环境或提交已变化，需重新检查"},
            )
        record = self.local.workspaces.reopen(task["id"])
        workspace = self._workspace(task["id"])
        destination = "delivery_remote" if self.delivery_remote is not None else "uat_git_fixture"
        review = self._accepted(self.store.task(task["company"], task["id"]), "delivery_review")
        if review is None or review["context"].get("report_id") != report_id:
            return self._delivery_review_pause(
                task, record, workspace, url, evidence, report_id, image
            )

        if self.delivery_remote is not None:
            ssh_command = (
                f"ssh -i {shlex.quote(str(self.delivery_remote['key']))}"
                f" -o UserKnownHostsFile={shlex.quote(str(self.delivery_remote['known_hosts']))}"
                " -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes"
            )
            read_ref, create_ref = self._delivery_ref_ops(ssh_command, url, workspace)
        else:
            read_ref, create_ref = self._uat_ref_ops(workspace)

        result = deliver_task_branch(
            task["id"],
            baseline_sha=record["baseline_sha"],
            identity=lambda: self._identity(context, image),
            commands=tuple(context.attempt["config"]["effective"]["check_commands"]),
            evidence=evidence,
            accepted=True,
            push_enabled=True,
            authorize=lambda: self._authorize_delivery(context, order),
            read_ref=read_ref,
            create_ref=create_ref,
            requirement_id=order["req_id"] if order else None,
        )
        if result.status in {"unknown", "blocked"}:
            return NodeResult(pause_kind="delivery_reconcile", evidence={"message": result.reason})
        self._publish(context, "delivery_receipt", asdict(result))
        pull_request = self._create_delivery_pull_request(context, task, order, url, result)
        if order and result.remote_sha:
            self.requirements.mark_delivered(
                order, context.lease["fencing_token"], result.remote_sha
            )
        receipt = {"destination": destination, **asdict(result)}
        if url is not None:
            receipt["remote"] = url
        if pull_request is not None:
            receipt["pull_request"] = {
                key: pull_request[key]
                for key in ("provider", "number", "url", "state", "head_branch", "head_sha")
            }
        return NodeResult(
            status="skipped" if result.status == "skipped" else "succeeded",
            evidence=receipt,
        )

    def _delivery_target(self, context, order):
        if order and order["kind"] == "BOOTSTRAP":
            return (
                NodeResult(status="skipped", evidence={"message": "骨架验收通过，交付给后续工单"}),
                None,
            )
        if self.remote is None and self.delivery_remote is None:
            if order:
                return (
                    NodeResult(
                        pause_kind="execution_unavailable",
                        evidence={"message": "需求交付远端未配置"},
                    ),
                    None,
                )
            return NodeResult(status="skipped", evidence={"message": "任务交付远端未配置"}), None
        url = None
        if self.delivery_remote is not None:
            url = (
                order["remote"]
                if order and order["project_id"] != self.local.project_id
                else self._delivery_url(context)
            )
        if order and self.delivery_remote is not None:
            from devpilot.knowledge.git_identity import normalize_git_remote

            if normalize_git_remote(url) != normalize_git_remote(order["remote"]):
                return (
                    NodeResult(
                        pause_kind="delivery_reconcile",
                        evidence={"message": "配置的远端与需求仓库不同"},
                    ),
                    None,
                )
        return None, url

    def _delivery_review_pause(self, task, record, workspace, url, evidence, report_id, image):
        scope = f"{url} 的 rd 任务分支" if self.delivery_remote is not None else "UAT 隔离仓库"
        title = _one_line(task.get("requirements"), 60) or task["id"][:12]
        stat = self._git(["diff", "--stat=200", f"{record['baseline_sha']}..HEAD"], workspace)
        summary = stat.splitlines()[-1].strip() if stat else ""
        message = (
            f"确认将已通过检查的提交推送到{scope}。任务：{title}；"
            f"提交：{evidence.identity.sha[:12]}；变更：{summary or '无代码变更（与基线一致）'}"
        )
        return NodeResult(
            pause_kind="delivery_review",
            evidence={
                "message": message,
                "report_id": report_id,
                "sha": evidence.identity.sha,
                "image_digest": image.digest,
                **({"remote": url} if url is not None else {}),
            },
        )

    def _delivery_ref_ops(self, ssh_command, url, workspace):
        def read_ref(ref):
            try:
                result = self.local.workspaces._run(
                    [
                        "-c",
                        f"core.sshCommand={ssh_command}",
                        "ls-remote",
                        "--heads",
                        url,
                        ref,
                    ],
                    cwd=workspace,
                    check=False,
                    timeout=30,
                )
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                raise OSError("无法核对远端任务分支") from error
            if result.returncode != 0:
                raise OSError("无法核对远端任务分支")
            line = result.stdout.decode("ascii", errors="replace").strip()
            if not line:
                return None
            sha, _, name = line.partition("\t")
            if name != ref or not re.fullmatch(r"[0-9a-f]{40}", sha):
                raise OSError("无法核对远端任务分支")
            return sha

        def create_ref(ref, sha):
            try:
                self._git(
                    [
                        "-c",
                        f"core.sshCommand={ssh_command}",
                        "push",
                        f"--force-with-lease={ref}:",
                        url,
                        f"{sha}:{ref}",
                    ],
                    workspace,
                )
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                raise OSError("远端交付结果待核对") from error

        return read_ref, create_ref

    def _uat_ref_ops(self, workspace):
        def read_ref(ref):
            try:
                result = self.local.workspaces._run(
                    ["show-ref", "--hash", "--verify", ref],
                    cwd=self.remote,
                    check=False,
                    timeout=30,
                )
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                raise OSError("无法核对 UAT 远端分支") from error
            if result.returncode == 0:
                return result.stdout.decode("ascii").strip()
            if result.returncode == 1 or (
                result.returncode == 128 and b"not a valid ref" in result.stderr
            ):
                return None
            raise OSError("无法核对 UAT 远端分支")

        def create_ref(ref, sha):
            try:
                self._git(
                    [
                        "-c",
                        "protocol.file.allow=always",
                        "push",
                        f"--force-with-lease={ref}:",
                        self.remote.as_uri(),
                        f"{sha}:{ref}",
                    ],
                    workspace,
                )
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                raise OSError("UAT 远端交付结果待核对") from error

        return read_ref, create_ref

    def _authorize_delivery(self, context, order):
        self._current(context)
        if order:
            self.requirements.guard_delivery(order, context.lease["fencing_token"])

    def knowledge(self, context):
        task = context.task
        delivery, _ = self._artifact(task, "delivery_receipt")
        if not delivery or delivery["status"] == "skipped":
            return NodeResult(status="skipped", evidence={"message": "当前任务无已核对的交付提交"})
        detail = self.store.task(task["company"], task["id"])
        if self._accepted(detail, "knowledge_governance"):
            return NodeResult(
                status="skipped", evidence={"message": "已按当前治理流程保留知识草稿"}
            )
        checks, report_id = self._check_evidence(task)
        candidate = knowledge_candidate(
            task["id"],
            DeliveryResult(**delivery),
            checks,
            report_id,
            task.get("requirements", ""),
            task.get("acceptance", ""),
        )
        submission = None
        if self.local.knowledge_drafts is not None:
            project_id = context.attempt["config"]["effective"].get(
                "project_id", self.local.project_id
            )
            try:
                submission = self.local.knowledge_drafts.submit(task, candidate, project_id)
            except (KeyError, OSError, ValueError) as error:
                return NodeResult(
                    pause_kind="execution_unavailable",
                    evidence={"message": "知识草稿进入审核链失败：" + str(error)},
                )
        content = submission["content"] if submission else candidate["content"]
        draft = self.local.artifacts.publish_bytes(
            task["company"],
            task["id"],
            "knowledge_candidate",
            content.encode(),
            lease_token=context.lease["fencing_token"],
        )
        if submission is not None:
            return NodeResult(
                evidence={
                    "artifact_id": draft["id"],
                    "knowledge_path": submission["path"],
                    "review_id": submission["review_id"],
                    "message": "研发经验草稿已进入知识审核链，发布后才会进入知识库。",
                }
            )
        return NodeResult(
            pause_kind="knowledge_governance",
            evidence={
                "artifact_id": draft["id"],
                "message": "已生成私有知识草稿。继续处理会保留草稿并清理执行环境。",
            },
        )

    def reconcile(self, lease):
        """Confirm a quarantined attempt's container is stopped and the workspace persists."""
        task = {"id": lease["task_id"], "company": lease["company"]}
        workspace = self._workspace(task["id"])
        marker = workspace.parent / "active-container.json"
        try:
            order = self.requirements.order(task["id"]) if hasattr(self, "requirements") else None
            if order:
                for run in self.requirements.running_runs(task["id"]):
                    self.requirement_qa.cleanup(run["id"])
            if marker.is_file():
                entry = json.loads(marker.read_text(encoding="utf-8"))
                status = self._marker_container_status(task, workspace, marker, entry)
                if status is None:
                    if not order:
                        return False
                    self.local.workspaces.snapshot(
                        task["id"], workspace.parent / "recovery-snapshot.json"
                    )
                    handle = ContainerHandle(entry["id"], entry["image_digest"], workspace)
                    self.host.stop_and_confirm(handle, policy=self.policy)
                    self._remove(task, handle)
            if (workspace.parent / "workspace.json").is_file():
                return True
            if order and not marker.exists():
                return True
            return any(
                item["kind"] == "workspace_snapshot" and item["status"] == "available"
                for item in self.local.artifacts.list(task["company"], task["id"])
            )
        except Exception:
            LOG.warning("隔离租约重协调核对失败 task=%s", task["id"], exc_info=True)
            return False

    def _marker_container_status(self, task, workspace, marker, entry):
        """Reconcile a recorded container. Returns True-ish once nothing is running."""
        handle = ContainerHandle(entry["id"], entry["image_digest"], workspace)
        if not self.host.exists(handle):
            # The container is already gone; only the marker and any
            # temporary credential remain on disk.
            self._clear_marker(marker, entry)
            return "missing"
        status = self.host.inspect(handle).status
        if status in {"exited", "dead", "created"}:
            self._remove(task, handle)
            return status
        return None

    def suspend(self, task, lease):
        if hasattr(self, "requirements"):
            for run in self.requirements.running_runs(task["id"]):
                self.requirement_qa.cleanup(run["id"])
        saved = self.local.suspend(task, lease)
        if not saved.checkpointed:
            return saved
        workspace = self._workspace(task["id"])
        marker = workspace.parent / "active-container.json"
        if marker.is_file():
            active = json.loads(marker.read_text(encoding="utf-8"))
            handle = ContainerHandle(active["id"], active["image_digest"], workspace)
            if not self.host.exists(handle):
                self._clear_marker(marker, active)
            else:
                if self.host.inspect(handle).status not in {"exited", "dead", "created"}:
                    self.host.stop_and_confirm(handle, policy=self.policy)
                    saved = self.local.suspend(task, lease)
                    if not saved.checkpointed:
                        return saved
                self._remove(task, handle)
        return SavedExecution(True, True)

    def cleanup(self, context):
        self._current(context)
        if hasattr(self, "requirements"):
            for run in self.requirements.running_runs(context.task["id"]):
                self.requirement_qa.cleanup(run["id"])
                self.requirements.abandon_run(
                    context.task["id"], context.lease["fencing_token"], run["id"]
                )
        saved = self.suspend(context.task, context.lease)
        if not saved.checkpointed or not saved.stopped:
            raise ConflictError("现场保存或退出未确认")
        self.local.workspaces.cleanup(context.task["id"])
        return NodeResult()
