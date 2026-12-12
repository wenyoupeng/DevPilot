"""Validated execution-plan contracts for multi-agent requirement decomposition."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Any

from .storage import _text

PLAN_SCHEMA_VERSION = 1
EXECUTION_PLAN_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "summary", "items"],
    "additionalProperties": False,
    "properties": {
        "schema_version": {"type": "integer"},
        "summary": {"type": "string"},
        "items": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "required": [
                    "key",
                    "title",
                    "objective",
                    "executor",
                    "depends_on",
                    "write_scope",
                    "acceptance",
                ],
                "additionalProperties": False,
                "properties": {
                    "key": {"type": "string"},
                    "title": {"type": "string"},
                    "objective": {"type": "string"},
                    "executor": {"type": "string"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "write_scope": {"type": "array", "items": {"type": "string"}},
                    "acceptance": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}

PLAN_EXECUTORS = {"implementation", "verification", "documentation", "research"}
WRITE_EXECUTORS = {"implementation", "documentation"}
_ITEM_FIELDS = {"key", "title", "objective", "executor", "depends_on", "write_scope", "acceptance"}
_KEY_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SPEC_RE = re.compile(r"SPEC-[0-9]{2}")


def _relative_scope(value: Any) -> str:
    path = _text(value, "写入范围", limit=240).strip().rstrip("/")
    if (
        not path
        or PurePosixPath(path).is_absolute()
        or any(part in {"", ".", ".."} for part in path.split("/"))
        or any(char in path for char in "\\:*?[]")
        or any(ord(char) < 32 for char in path)
    ):
        raise ValueError("写入范围必须是仓库相对路径")
    return path


def _overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def _validate_dependencies(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 8:
        raise ValueError("子任务依赖必须是少于 8 项的列表")
    dependencies = []
    for dependency in value:
        if not isinstance(dependency, str) or not _KEY_RE.fullmatch(dependency):
            raise ValueError("子任务依赖标识无效")
        if dependency in dependencies:
            raise ValueError("子任务依赖不能重复")
        dependencies.append(dependency)
    return dependencies


def _validate_write_scope(value: Any, protected: list[str]) -> list[str]:
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError("写入范围必须是最多 20 项的列表")
    scopes = []
    for item in value:
        scope = _relative_scope(item)
        if scope in scopes:
            raise ValueError("写入范围不能重复")
        if any(_overlap(scope, protected_path) for protected_path in protected):
            raise ValueError("写入范围不能覆盖保护路径")
        scopes.append(scope)
    return scopes


def _validate_acceptance(value: Any, valid_spec_ids: set[str]) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ValueError("子任务验收必须引用 1–10 个 SPEC-ID")
    acceptance = []
    for item in value:
        if not isinstance(item, str) or not _SPEC_RE.fullmatch(item):
            raise ValueError("子任务验收引用必须是 SPEC-ID")
        if valid_spec_ids and item not in valid_spec_ids:
            raise ValueError("子任务验收引用了未知 SPEC-ID")
        if item in acceptance:
            raise ValueError("子任务验收引用不能重复")
        acceptance.append(item)
    return acceptance


def _validate_item(value: Any, valid_spec_ids: set[str], protected: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("执行计划子任务必须是对象")
    unknown = sorted(set(value) - _ITEM_FIELDS)
    missing = sorted(_ITEM_FIELDS - set(value))
    if unknown or missing:
        detail = []
        if missing:
            detail.append("缺少字段：" + "、".join(missing))
        if unknown:
            detail.append("未知字段：" + "、".join(unknown))
        raise ValueError("执行计划子任务" + "，".join(detail))
    key = value.get("key")
    if not isinstance(key, str) or not _KEY_RE.fullmatch(key):
        raise ValueError("子任务标识必须是小写字母开头的短横线标识")
    executor = value.get("executor")
    if executor not in PLAN_EXECUTORS:
        raise ValueError("子任务执行角色无效")
    dependencies = _validate_dependencies(value.get("depends_on"))
    scopes = _validate_write_scope(value.get("write_scope"), protected)
    acceptance = _validate_acceptance(value.get("acceptance"), valid_spec_ids)
    return {
        "key": key,
        "title": _text(value.get("title"), "子任务标题", limit=120),
        "objective": _text(value.get("objective"), "子任务目标", limit=1000),
        "executor": executor,
        "depends_on": dependencies,
        "write_scope": scopes,
        "acceptance": acceptance,
    }


def _dependency_closure(items: dict[str, dict[str, Any]]) -> dict[str, set[str]]:
    closure: dict[str, set[str]] = {}

    def visit(key: str, path: tuple[str, ...]) -> set[str]:
        if key in closure:
            return closure[key]
        if key in path:
            raise ValueError("执行计划依赖存在环")
        parents = set(items[key]["depends_on"])
        inherited = set(parents)
        for parent in parents:
            inherited.update(visit(parent, (*path, key)))
        closure[key] = inherited
        return inherited

    for key in items:
        visit(key, ())
    return closure


def _assert_parallel_write_boundaries(
    items: dict[str, dict[str, Any]], closure: dict[str, set[str]]
) -> None:
    keys = list(items)
    for index, left_key in enumerate(keys):
        for right_key in keys[index + 1 :]:
            if right_key in closure[left_key] or left_key in closure[right_key]:
                continue
            left, right = items[left_key], items[right_key]
            if left["executor"] not in WRITE_EXECUTORS or right["executor"] not in WRITE_EXECUTORS:
                continue
            if not left["write_scope"] or not right["write_scope"]:
                raise ValueError("可并行写入子任务必须声明写入范围")
            if any(
                _overlap(left_scope, right_scope)
                for left_scope in left["write_scope"]
                for right_scope in right["write_scope"]
            ):
                raise ValueError("可并行写入子任务的写入范围不能重叠")


def _assert_acceptance_coverage(
    items: list[dict[str, Any]], valid_spec_ids: set[str] | None, spec_ids: set[str]
) -> None:
    if valid_spec_ids is None:
        return
    covered = {spec_id for item in items for spec_id in item["acceptance"]}
    missing = sorted(spec_ids - covered)
    if missing:
        raise ValueError("执行计划未覆盖验收条件：" + "、".join(missing[:5]))


def validate_execution_plan(
    value: Any, *, valid_spec_ids: set[str] | None = None, protected: list[str] | None = None
) -> dict[str, Any]:
    """Validate a planner-produced DAG without trusting its textual instructions."""
    if not isinstance(value, dict):
        raise ValueError("执行计划必须是对象")
    unknown = sorted(set(value) - {"schema_version", "summary", "items"})
    if unknown:
        raise ValueError("执行计划包含未知字段：" + "、".join(unknown[:5]))
    if value.get("schema_version") != PLAN_SCHEMA_VERSION:
        raise ValueError("执行计划版本无效")
    items_value = value.get("items")
    if not isinstance(items_value, list) or not 1 <= len(items_value) <= 6:
        raise ValueError("执行计划必须包含 1–6 个子任务")
    spec_ids = set() if valid_spec_ids is None else valid_spec_ids
    protected_paths = [] if protected is None else protected
    canonical_items = [_validate_item(item, spec_ids, protected_paths) for item in items_value]
    keys = [item["key"] for item in canonical_items]
    if len(keys) != len(set(keys)):
        raise ValueError("执行计划子任务标识不能重复")
    items = {item["key"]: item for item in canonical_items}
    for item in canonical_items:
        for dependency in item["depends_on"]:
            if dependency not in items:
                raise ValueError("执行计划依赖未知子任务")
            if dependency == item["key"]:
                raise ValueError("执行计划子任务不能依赖自身")
    closure = _dependency_closure(items)
    _assert_parallel_write_boundaries(items, closure)
    write_items = [item for item in canonical_items if item["executor"] in WRITE_EXECUTORS]
    if not write_items:
        raise ValueError("执行计划至少需要一个可交付子任务")
    _assert_acceptance_coverage(canonical_items, valid_spec_ids, spec_ids)
    summary = _text(value.get("summary", ""), "执行计划摘要", required=False, limit=1000)
    return {"schema_version": PLAN_SCHEMA_VERSION, "summary": summary, "items": canonical_items}


def validate_executable_plan(
    value: Any,
    *,
    valid_spec_ids: set[str] | None = None,
    protected: list[str] | None = None,
    require_bootstrap: bool = False,
) -> dict[str, Any]:
    """Validate a plan that the current serial development executor can actually run."""
    plan = validate_execution_plan(value, valid_spec_ids=valid_spec_ids, protected=protected)
    unsupported = sorted({item["executor"] for item in plan["items"]} - WRITE_EXECUTORS)
    if unsupported:
        raise ValueError("当前执行器尚不支持子任务角色：" + "、".join(unsupported))
    if require_bootstrap and topological_order(plan)[0] != "bootstrap":
        raise ValueError("GREENFIELD 执行计划必须先建立 bootstrap 骨架")
    leaves = plan_leaves(plan)
    if len(leaves) != 1:
        raise ValueError(
            "执行计划必须收敛为唯一收尾子任务：并行分支必须由依赖全部上游的最终子任务汇总，"
            "否则交付无法确定唯一集成来源（当前收尾子任务：" + "、".join(leaves) + "）"
        )
    return plan


def canonical_plan_json(plan: dict[str, Any]) -> str:
    return json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def execution_plan_hash(plan: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_plan_json(plan).encode("utf-8")).hexdigest()


def topological_order(plan: dict[str, Any]) -> list[str]:
    items = {item["key"]: item for item in plan["items"]}
    closure = _dependency_closure(items)
    return sorted(items, key=lambda key: (len(closure[key]), plan["items"].index(items[key])))


def parallelism_width(plan: dict[str, Any]) -> int:
    ordered = topological_order(plan)
    items = {item["key"]: item for item in plan["items"]}
    depth: dict[str, int] = {}
    for key in ordered:
        parents = items[key]["depends_on"]
        depth[key] = 1 + max((depth[parent] for parent in parents), default=0)
    widths: dict[int, int] = {}
    for level in depth.values():
        widths[level] = widths.get(level, 0) + 1
    return max(widths.values(), default=0)


def plan_leaves(plan: dict[str, Any]) -> list[str]:
    """Plan items nothing depends on; a convergent DAG has exactly one."""
    items = {item["key"]: item for item in plan["items"]}
    depended = {dependency for item in items.values() for dependency in item["depends_on"]}
    return sorted(key for key in items if key not in depended)


def legacy_execution_plan(mode: str, spec_ids: list[str]) -> dict[str, Any]:
    """Represent the pre-planner BOOTSTRAP/FEATURE chain in the same contract."""
    if mode not in {"GREENFIELD", "EXISTING"}:
        raise ValueError("需求模式无效")
    if mode == "EXISTING":
        items = [
            {
                "key": "feature",
                "title": "实现需求功能",
                "objective": "按已批准规格完成本需求并交付给独立 QA 验收。",
                "executor": "implementation",
                "depends_on": [],
                "write_scope": [],
                "acceptance": spec_ids,
            }
        ]
    else:
        items = [
            {
                "key": "bootstrap",
                "title": "建立项目骨架",
                "objective": "建立可运行、可检查的项目骨架，为功能实现提供基础。",
                "executor": "implementation",
                "depends_on": [],
                "write_scope": [],
                "acceptance": spec_ids,
            },
            {
                "key": "feature",
                "title": "实现需求功能",
                "objective": "在项目骨架基础上实现已批准规格并交付给独立 QA 验收。",
                "executor": "implementation",
                "depends_on": ["bootstrap"],
                "write_scope": [],
                "acceptance": spec_ids,
            },
        ]
    return validate_execution_plan(
        {
            "schema_version": PLAN_SCHEMA_VERSION,
            "summary": "兼容既有固定工单链路的执行计划。",
            "items": items,
        },
        valid_spec_ids=set(spec_ids),
    )
