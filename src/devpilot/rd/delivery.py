"""Fixed-check evidence and a task-branch delivery guard."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from dataclasses import dataclass

from .storage import ConflictError


@dataclass(frozen=True)
class ExecutionIdentity:
    sha: str
    image_digest: str
    cli_version: str

    def __post_init__(self):
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", self.sha):
            raise ValueError("代码提交 SHA 无效")
        if (
            not re.fullmatch(r"sha256:[0-9a-f]{64}", self.image_digest)
            or not self.cli_version.strip()
        ):
            raise ValueError("需要实际镜像 digest 和执行器版本")


@dataclass(frozen=True)
class CheckEvidence:
    identity: ExecutionIdentity
    commands_hash: str
    exit_codes: tuple[int, ...]

    @property
    def passed(self) -> bool:
        return bool(self.exit_codes) and all(code == 0 for code in self.exit_codes)


def checks_hash(commands: tuple[str, ...]) -> str:
    if not commands or not all(
        isinstance(command, str) and command.strip() for command in commands
    ):
        raise ValueError("项目固定检查命令尚未配置")
    return hashlib.sha256(json.dumps(commands, ensure_ascii=False).encode("utf-8")).hexdigest()


def run_fixed_checks(configuration: dict, *, identity, execute, authorize) -> CheckEvidence:
    """Use the effective platform snapshot, with an execution host supplied by the caller."""
    commands = tuple(configuration["effective"].get("check_commands") or ())
    fingerprint = checks_hash(commands)
    authorize()
    before = identity()
    exit_codes = []
    for command in commands:
        authorize()
        if identity() != before:
            raise ConflictError("执行环境发生变化，固定检查需重新开始")
        code = execute(command)
        if type(code) is not int:
            raise ValueError("固定检查返回无效退出码")
        exit_codes.append(code)
    if identity() != before:
        raise ConflictError("检查期间代码或执行环境发生变化，结果无效")
    return CheckEvidence(before, fingerprint, tuple(exit_codes))


@dataclass(frozen=True)
class DeliveryResult:
    status: str
    reason: str
    remote_sha: str | None = None


def deliver_task_branch(
    task_id,
    *,
    baseline_sha,
    identity,
    commands,
    evidence,
    accepted,
    push_enabled,
    authorize,
    read_ref=None,
    create_ref=None,
    requirement_id=None,
) -> DeliveryResult:
    """Apply policy, then verify before and after an idempotent create-only remote operation.

    A host-side Git adapter must provide the actual create-only operation and
    re-check the authorized target. Omitting it keeps delivery unconfigured.
    """
    if not re.fullmatch(r"[0-9a-f]{32}", task_id):
        raise ValueError("任务编号无效")
    current = identity()
    if current.sha == baseline_sha:
        return DeliveryResult("skipped", "无代码变更")
    if (
        accepted is not True
        or evidence is None
        or not evidence.passed
        or evidence.identity != current
        or evidence.commands_hash != checks_hash(tuple(commands))
        or len(evidence.exit_codes) != len(commands)
    ):
        return DeliveryResult("blocked", "缺少当前提交、当前镜像与当前检查标准的验收证据")
    if push_enabled is not True or read_ref is None or create_ref is None:
        return DeliveryResult("not_pushed", "真实推送未授权或执行能力未配置")
    if requirement_id is not None and not re.fullmatch(r"[0-9a-f]{32}", requirement_id):
        raise ValueError("需求编号无效")
    ref = (
        "refs/heads/rd/" + task_id
        if requirement_id is None
        else "refs/heads/rd/requirement/" + requirement_id
    )
    authorize()
    try:
        remote = read_ref(ref)
    except (TimeoutError, OSError):
        return DeliveryResult("unknown", "交付前无法核对远端，暂停推送")
    if remote == current.sha:
        return DeliveryResult("already_present", "远端任务分支已包含同一提交", remote)
    if remote is not None:
        return DeliveryResult("blocked", "远端任务分支指向其他提交，等待人工核对", remote)
    authorize()
    if identity() != current:
        return DeliveryResult("blocked", "交付前代码或执行环境发生变化")
    # The remote could have accepted the push before the reply was lost.
    with contextlib.suppress(TimeoutError, OSError):
        create_ref(ref, current.sha)
    try:
        authorize()
        remote = read_ref(ref)
    except (TimeoutError, OSError):
        return DeliveryResult("unknown", "无法核对远端任务分支，暂停重复推送")
    if remote == current.sha:
        return DeliveryResult("pushed", "已核对远端任务分支", remote)
    return DeliveryResult("unknown", "远端未确认目标提交，等待核对", remote)


def knowledge_candidate(
    task_id,
    delivery: DeliveryResult,
    evidence: CheckEvidence,
    report_id: str,
    requirements: str = "",
    acceptance: str = "",
) -> dict:
    """Prepare a summary record while retaining the existing knowledge governance gate."""
    if (
        delivery.status not in {"pushed", "already_present"}
        or delivery.remote_sha != evidence.identity.sha
    ):
        raise ConflictError("代码交付结果尚未核对，知识沉淀等待交付")
    if (
        not evidence.passed
        or not re.fullmatch(r"[0-9a-f]{32}", task_id)
        or not isinstance(report_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", report_id)
    ):
        raise ConflictError("总结缺少已通过的固定检查证据")
    return {
        "task_id": task_id,
        "code_sha": evidence.identity.sha,
        "image_digest": evidence.identity.image_digest,
        "report_id": report_id,
        "status": "awaiting_governance",
        "content": (
            "# 研发任务交付经验\n\n"
            "## 任务\n"
            + (requirements.strip()[:2000] or "未记录原始需求")
            + "\n\n## 验收标准\n"
            + (acceptance.strip()[:2000] or "未记录验收标准")
            + "\n\n## 交付证据\n"
            f"- 任务：`{task_id}`\n"
            f"- 已核对远端提交：`{evidence.identity.sha}`\n"
            f"- 执行镜像：`{evidence.identity.image_digest}`\n"
            f"- 固定检查产物：`{report_id}`\n"
            "\n## 可复用经验\n"
            "本次交付以固定检查、独立验收记录和远端提交核对为依据；后续类似任务应保留同样的证据链，而不是只依赖 Agent 的口头总结。\n"
            "\n## 适用范围\n"
            "适用于本项目中由研发 Agent 完成、并已通过固定检查和交付核对的任务。\n"
            "\n## 来源\n"
            "DevPilot 研发任务流水自动生成；发布前仍需人工审核。\n"
        ),
    }
