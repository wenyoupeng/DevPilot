"""Read-model projection of the authoritative sources behind agent memory."""

from __future__ import annotations

from typing import Any


def _preview(value: Any, limit: int = 120) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _counted_source(
    kind: str,
    label: str,
    count: int,
    *,
    authority: str,
    usage: str,
    detail: str = "",
) -> dict[str, Any]:
    return {
        "kind": kind,
        "label": label,
        "count": count,
        "authority": authority,
        "usage": usage,
        "detail": detail,
    }


def employee_memory_projection(
    employee: dict[str, Any],
    stats: dict[str, Any],
    workflows: list[dict[str, Any]],
    accepted_memory: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project existing stores into the three memory layers without duplicating them."""
    memory_text = str(employee.get("memory") or "").strip()
    prompt_text = str(employee.get("prompt") or "").strip()
    check_commands = employee.get("check_commands") or []
    knowledge_counts = stats.get("knowledge_counts") or {}
    knowledge_submitted = int(knowledge_counts.get("succeeded") or 0)
    pull_request_counts = stats.get("pull_request_counts") or {}
    recent_tasks = stats.get("recent_tasks") or []
    accepted_memory = accepted_memory or []
    accepted_semantic = [item for item in accepted_memory if item.get("layer") == "semantic"]
    accepted_procedural = [item for item in accepted_memory if item.get("layer") == "procedural"]

    episodic_sources = [
        _counted_source(
            "rd_events",
            "任务事件",
            int(stats.get("event_count") or 0),
            authority="authoritative",
            usage="本次运行证据；不会自动改写长期记忆",
        ),
        _counted_source(
            "rd_artifacts",
            "执行产物",
            int(stats.get("artifact_count") or 0),
            authority="authoritative",
            usage="快照、报告、diff 和交付证据",
        ),
        _counted_source(
            "rd_human_tasks",
            "人工反馈与审批",
            int(stats.get("human_count") or 0),
            authority="operator",
            usage="当前任务反馈；审批不等于长期授权",
        ),
    ]
    if pull_request_counts:
        episodic_sources.append(
            _counted_source(
                "rd_pull_requests",
                "PR 状态记录",
                sum(int(value) for value in pull_request_counts.values()),
                authority="external_reconciled",
                usage="交付与合并事实证据",
                detail="；".join(
                    f"{key}:{value}" for key, value in sorted(pull_request_counts.items())
                ),
            )
        )

    semantic_sources = [
        {
            "kind": "employee.memory",
            "label": "员工长期事实记忆",
            "configured": bool(memory_text),
            "preview": _preview(memory_text),
            "authority": "manual",
            "usage": "执行时作为 semantic memory 注入；仍需人工维护",
        },
        _counted_source(
            "accepted_semantic_memory",
            "已审核 semantic 记忆",
            len(accepted_semantic),
            authority="human_reviewed",
            usage="人工接受后注入研发执行；仍不是授权",
        ),
        _counted_source(
            "knowledge_drafts",
            "研发经验知识草稿",
            knowledge_submitted,
            authority="review_gated",
            usage="已进入知识审核链的经验草稿；审核通过前不是稳定事实",
            detail="；".join(f"{key}:{value}" for key, value in sorted(knowledge_counts.items())),
        ),
    ]

    workflow_items = [
        {
            "id": item.get("id"),
            "title": item.get("title"),
            "slug": item.get("slug"),
            "version": item.get("version"),
        }
        for item in workflows[:5]
    ]
    procedural_sources = [
        {
            "kind": "employee.prompt",
            "label": "员工工作方法要求",
            "configured": bool(prompt_text),
            "preview": _preview(prompt_text),
            "authority": "manual",
            "usage": "执行时作为 procedural memory 注入；不能授权工具或绕过门禁",
        },
        _counted_source(
            "accepted_procedural_memory",
            "已审核 procedural 记忆",
            len(accepted_procedural),
            authority="human_reviewed",
            usage="人工接受后作为方法约束注入；不能覆盖门禁",
        ),
        _counted_source(
            "check_commands",
            "固定检查命令",
            len(check_commands),
            authority="control_plane",
            usage="由平台强制执行；不是模型自行声明的记忆",
        ),
        _counted_source(
            "published_workflows",
            "已发布流程/技能",
            len(workflows),
            authority="reviewed_release",
            usage="已入库但尚未注入研发执行环境",
        ),
    ]

    return {
        "episodic": {
            "title": "episodic · 本次任务证据",
            "purpose": "记住这次任务发生了什么，用于连续性、审计和后续提炼；不自动成为长期规则。",
            "sources": episodic_sources,
            "recent_tasks": recent_tasks,
        },
        "semantic": {
            "title": "semantic · 稳定事实",
            "purpose": "保存项目、环境和边界中相对稳定的事实；不能作为权限授予。",
            "sources": semantic_sources,
        },
        "procedural": {
            "title": "procedural · 做事方法",
            "purpose": "保存应该怎样完成类似工作的流程约束；不能覆盖平台安全边界。",
            "sources": procedural_sources,
            "workflows": workflow_items,
        },
        "boundaries": [
            "episodic 证据只描述本次运行，不会自动改写长期记忆。",
            "长期记忆只是上下文，不是授权；工具和交付仍由平台门禁判断。",
            "记忆候选必须人工接受后才会注入执行；知识草稿与已发布流程仍只完成来源投影。",
        ],
    }
