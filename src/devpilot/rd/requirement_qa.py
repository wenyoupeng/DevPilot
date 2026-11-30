"""Run immutable, structured acceptance cases without executing agent-written tests."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from .docker_host import AttachedContainer, DockerHost, DockerHostError, DockerPolicy
from .images import BuiltImage
from .requirement_contract import sanitized_repro
from .requirement_git import BASELINE, RequirementGit
from .requirements import RequirementStore
from .storage import ConflictError
from .worker import ExecutionContext
from .workspace import WorkspaceError

_HTTP_PROBE = """
import http.client
import json
import socket
import sys
import time

payload = json.load(sys.stdin)
case = payload['case']
body = json.dumps(case['body']).encode() if 'body' in case else None
deadline = time.monotonic() + 7
while True:
    client = http.client.HTTPConnection('127.0.0.1', payload['port'], timeout=3)
    try:
        client.request(case['method'], case['path'], body=body, headers={'Content-Type': 'application/json'})
        response = client.getresponse()
        status = response.status
        matched = True
        if 'json_equals' in case:
            try:
                observed = json.loads(response.read(262145))
                matched = json.dumps(observed, sort_keys=True) == json.dumps(case['json_equals'], sort_keys=True)
            except (UnicodeError, ValueError):
                matched = False
        print(json.dumps({'status': status, 'matched': matched}))
        break
    except (ConnectionRefusedError, socket.gaierror):
        if time.monotonic() >= deadline:
            print(json.dumps({'status': 0, 'matched': False}))
            break
        time.sleep(0.25)
    except (TimeoutError, OSError, http.client.HTTPException):
        print(json.dumps({'status': 0, 'matched': False}))
        break
    finally:
        client.close()
"""
_CLI_WRAPPER = "__import__('os').execvp(*__import__('json').loads(__import__('base64').b64decode(__import__('sys').argv[1])))"
_PROBE = (
    f"exec(__import__('base64').b64decode('{base64.b64encode(_HTTP_PROBE.encode()).decode()}'))"
)


def _command(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > 30
        or any(
            not isinstance(part, str) or not part or len(part) > 500 or "\x00" in part
            for part in value
        )
    ):
        raise ValueError("QA 入口必须配置为参数数组")
    return tuple(value)


def acceptance_items(
    cases: list[dict[str, Any]], observations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    ids = [case["spec_id"] for case in cases]
    actual = [row.get("spec_id") for row in observations]
    if (
        not ids
        or len(set(ids)) != len(ids)
        or len(set(actual)) != len(actual)
        or set(ids) != set(actual)
    ):
        raise ValueError("验收证据缺项或重复")
    reports = []
    by_id = {row["spec_id"]: row for row in observations}
    for case in cases:
        row = by_id[case["spec_id"]]
        code = row.get("code")
        expected = case.get("status", case.get("exit_code"))
        passed = type(code) is int and code == expected and row.get("matched") is True
        reports.append(
            dict(
                spec_id=case["spec_id"],
                passed=passed,
                observed_code=code,
                executed=type(code) is int,
            )
        )
    return reports


class RequirementQA:
    def __init__(
        self,
        requirements: RequirementStore,
        git: RequirementGit,
        host: DockerHost,
        policy: DockerPolicy,
        profiles: dict[str, Any],
        triage: Callable[..., dict[str, Any]] | None = None,
    ):
        self.requirements, self.git, self.host = requirements, git, host
        self.policy, self.profiles, self.triage = policy, profiles, triage

    def image_for(self, project_id: str, fallback: BuiltImage) -> BuiltImage:
        configured = self.profiles.get(project_id, {}).get("image")
        if configured is None:
            return fallback
        digest = self.host.inspect_image(configured)
        if digest != configured:
            raise ValueError("QA 镜像必须按本机已登记的 sha256 摘要配置")
        return BuiltImage(digest, digest, True)

    def _root(self, run_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("验收轮次编号无效")
        return self.git.manager.tasks_root / (".qa-" + run_id)

    def cleanup(self, run_id: str) -> None:
        self.host.remove_qa_resources(run_id, self.policy)
        root = self._root(run_id)
        if root.exists():
            self.git.manager._rmtree(root)

    def _scratch(self, run_id: str, sha: str) -> tuple[Path, Path]:
        root = self._root(run_id)
        root.mkdir(exist_ok=True, mode=0o700)
        scratch = root / "qa-scratch"
        session = root / "session"
        if session.exists():
            self.git.manager._rmtree(session)
        session.mkdir(mode=0o700)
        if scratch.exists():
            self.git.manager._rmtree(scratch)
        source = self.git.checked(sha)
        self.git.manager._run(
            [
                "clone",
                "--no-local",
                "--no-hardlinks",
                "--no-recurse-submodules",
                "--single-branch",
                "--branch",
                BASELINE,
                "--",
                str(source),
                str(scratch),
            ],
            timeout=90,
        )
        self.git.manager._sanitize_clone(scratch)
        if self.git.rev(scratch, "HEAD") != sha:
            raise ConflictError("验收工作区提交与交付记录不同")
        return scratch, session

    def _start(
        self,
        context: ExecutionContext,
        order: dict[str, Any],
        run_id: str,
        image: BuiltImage,
        scratch: Path,
        session: Path,
        command: tuple[str, ...],
        *,
        discard_output: bool = False,
    ) -> AttachedContainer:
        token = context.lease["fencing_token"]

        def register(handle):
            context.authorize()
            self.requirements.set_container(order, token, run_id, handle.id)

        return self.host.start_attached(
            image,
            scratch,
            command,
            policy=replace(self.policy, network="none"),
            session_dir=session,
            environment={"HOME": "/rd-session", "PATH": "/usr/local/bin:/usr/bin:/bin"},
            before_start=register,
            before_stop=lambda: None,
            qa_name=f"devpilot-qa-{run_id}-app",
            qa_discard_output=discard_output,
        )

    def _cli(
        self,
        context: ExecutionContext,
        order: dict[str, Any],
        run_id: str,
        image: BuiltImage,
        scratch: Path,
        session: Path,
        entry: tuple[str, ...],
        stdin: str,
    ) -> tuple[int, str, bool]:
        argv = base64.b64encode(json.dumps([entry[0], entry]).encode()).decode()
        container = self._start(
            context,
            order,
            run_id,
            image,
            scratch,
            session,
            ("python3", "-I", "-c", _CLI_WRAPPER, argv),
        )
        try:
            if stdin:
                container.write(stdin.encode())
            container.close_input()
            deadline = time.monotonic() + 45
            output = bytearray()
            exceeded = False
            while True:
                context.authorize()
                if context.stop_requested() or time.monotonic() >= deadline:
                    raise TimeoutError("验收命令超时")
                data = container.readline(timeout=0.5)
                if data == b"":
                    break
                if data:
                    if len(output) + len(data) <= 262144:
                        output.extend(data)
                    else:
                        exceeded = True
            return container.wait(timeout=5), output.decode("utf-8", errors="replace"), exceeded
        finally:
            self.host.remove_qa_resources(run_id, self.policy)
            self.requirements.set_container(order, context.lease["fencing_token"], run_id, None)

    def _evaluate(
        self,
        context: ExecutionContext,
        order: dict[str, Any],
        run_id: str,
        image: BuiltImage,
        sha: str,
        cases: list[dict[str, Any]],
        profile: dict[str, Any],
    ) -> list[dict[str, Any]]:
        if order["kind"] == "BOOTSTRAP":
            scratch, session = self._scratch(run_id, sha)
            return [
                dict(
                    spec_id=f"BOOTSTRAP-{name.upper()}",
                    passed=code == 0 and not exceeded,
                    observed_code=code,
                    executed=True,
                )
                for name in ("install", "check", "smoke")
                for code, _, exceeded in [
                    self._cli(
                        context,
                        order,
                        run_id,
                        image,
                        scratch,
                        session,
                        _command(profile.get("bootstrap", {}).get(name)),
                        "",
                    )
                ]
            ]
        observations = []
        for case in (item for item in cases if item["type"] == "CLI"):
            scratch, session = self._scratch(run_id, sha)
            entry = (*_command(profile.get("cli")), *case["args"])
            code, stdout, exceeded = self._cli(
                context, order, run_id, image, scratch, session, entry, case.get("stdin", "")
            )
            observations.append(
                dict(
                    spec_id=case["spec_id"],
                    code=code,
                    matched=not exceeded and case.get("stdout_contains", "") in stdout,
                )
            )
            context.progress("qa_progress", {"run_id": run_id, "checked": len(observations)})
        api = [item for item in cases if item["type"] == "API"]
        if api:
            command = _command(profile.get("service"))
            port = profile.get("port")
            if type(port) is not int or not 1024 <= port <= 65535:
                raise ValueError("QA 服务端口未配置")
            scratch, session = self._scratch(run_id, sha)
            container = self._start(
                context, order, run_id, image, scratch, session, command, discard_output=True
            )
            container.close_input()
            for case in api:
                context.authorize()
                result = json.loads(
                    self.host.qa_probe(
                        run_id,
                        image,
                        self.policy,
                        _PROBE,
                        json.dumps({"port": port, "case": case}, ensure_ascii=True),
                    )
                )
                if type(result.get("status")) is not int or type(result.get("matched")) is not bool:
                    raise ValueError("HTTP 验收证据格式无效")
                observations.append(
                    dict(spec_id=case["spec_id"], code=result["status"], matched=result["matched"])
                )
                context.progress("qa_progress", {"run_id": run_id, "checked": len(observations)})
        return acceptance_items(cases, observations)

    def _classify(
        self,
        order: dict[str, Any],
        items: list[dict[str, Any]],
        cases: list[dict[str, Any]],
        cancelled: Callable[[], bool],
    ) -> tuple[str, dict[str, str] | None]:
        public = self.requirements.public(order)
        failed = [item["spec_id"] for item in items if not item["passed"]]
        for revision in range(2):
            try:
                result = (
                    self.triage(order, public, items, cancelled, revision) if self.triage else {}
                )
                category = result.get("category", "CODE_DEFECT")
                if category in {"SPEC_GAP", "TEST_FLAKY"}:
                    return category, None
                if category != "CODE_DEFECT":
                    raise ValueError("归因类别无效")
                repro = result.get("repro") or dict(
                    method_or_entry=", ".join(failed)[:300],
                    input_summary="按公开规范检查相关入口",
                    expected_behavior="满足公开验收条件",
                    actual_error="该验收条件未通过，请检查入口行为和边界处理",
                )
                return category, sanitized_repro(repro, public, cases)
            except (OSError, ValueError):
                continue
        return "CODE_DEFECT", None

    def verify(
        self, context: ExecutionContext, order: dict[str, Any], image: BuiltImage, sha: str
    ) -> str:
        token = context.lease["fencing_token"]
        cases = self.requirements.holdout(order)
        for run in self.requirements.running_runs(context.task["id"]):
            self.cleanup(run["id"])
            self.requirements.set_container(order, token, run["id"], None)
            self.requirements.finish_run(order, token, run["id"], "INFRA_ERROR", [])
        previous = self.requirements.previous_runs(order, sha, image.digest)
        if previous and previous[-1]["report"]:
            action = self.requirements.run_action(order, previous[-1])
            if action != "retry":
                return action
        profile = self.profiles.get(order["project_id"], {})
        while True:
            context.authorize()
            if context.stop_requested():
                raise TimeoutError("验收任务已停止")
            run_id = self.requirements.begin_run(
                order, token, context.attempt["id"], sha, image.digest
            )
            items: list[dict[str, Any]] = []
            repro = None
            category = None
            try:
                items = self._evaluate(context, order, run_id, image, sha, cases, profile)
                if not items or not all(item["passed"] for item in items):
                    category, repro = self._classify(order, items, cases, context.stop_requested)
            except (
                DockerHostError,
                WorkspaceError,
                TimeoutError,
                OSError,
                subprocess.TimeoutExpired,
                ValueError,
            ):
                category = "INFRA_ERROR"
            finally:
                self.cleanup(run_id)
            self.requirements.set_container(order, token, run_id, None)
            action = self.requirements.finish_run(order, token, run_id, category, items, repro)
            if action != "retry":
                return action
