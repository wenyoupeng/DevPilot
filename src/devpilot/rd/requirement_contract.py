"""Validated contracts shared by product, development and verification."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import PurePosixPath
from typing import Any, cast
from urllib.parse import urlsplit

from .storage import _text

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
REPRO_FIELDS = {"method_or_entry", "input_summary", "expected_behavior", "actual_error"}


def _json_data(value: Any) -> Any:
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False)) > 16000:
        raise ValueError("验收输入超过长度限制")
    return value


def _literal(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise ValueError(f"{label}不是有效的文本")
    return value


def scenarios(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 1 <= len(value) <= 20:
        raise ValueError("请提供 1–20 条结构化 API 或 CLI 断言")
    result = []
    for number, item in enumerate(value, 1):
        if not isinstance(item, dict) or item.get("type") not in ("API", "CLI"):
            raise ValueError("验收场景必须是 API 或 CLI")
        public = _text(item.get("public_expectation"), "公开验收条件", limit=500)
        case = {"spec_id": f"SPEC-{number:02}", "type": item["type"], "public_expectation": public}
        if item["type"] == "API":
            if set(item) - {
                "type",
                "public_expectation",
                "method",
                "path",
                "body",
                "status",
                "json_equals",
            }:
                raise ValueError("API 断言包含未知字段")
            method, status = item.get("method"), item.get("status")
            path = _text(item.get("path"), "请求路径", limit=1000)
            parsed = urlsplit(path)
            if (
                not isinstance(method, str)
                or method not in METHODS
                or type(status) is not int
                or not 100 <= status <= 599
                or not path.startswith("/")
                or path.startswith("//")
                or parsed.netloc
                or parsed.fragment
                or any(ord(char) < 33 or char == "\\" for char in path)
            ):
                raise ValueError("API 断言需要本地请求路径、有效方法和 HTTP 状态码")
            case.update(method=method, path=path, status=status)
            for key in ("body", "json_equals"):
                if key in item:
                    case[key] = _json_data(item[key])
        else:
            if set(item) - {
                "type",
                "public_expectation",
                "args",
                "stdin",
                "exit_code",
                "stdout_contains",
            }:
                raise ValueError("CLI 断言包含未知字段")
            code = item.get("exit_code")
            args = item.get("args", [])
            if (
                type(code) is not int
                or not 0 <= code <= 255
                or not isinstance(args, list)
                or len(args) > 32
            ):
                raise ValueError("CLI 断言需要有效退出码和参数列表")
            case.update(exit_code=code, args=[_literal(arg, "CLI 参数", 1000) for arg in args])
            for key in ("stdin", "stdout_contains"):
                if key in item:
                    case[key] = _literal(item[key], key, 8000)
                    if key == "stdout_contains" and not case[key]:
                        raise ValueError("预期输出不能为空")
        result.append(case)
    return result


def protected_paths(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > 200:
        raise ValueError("保护路径必须是列表")
    result = set()
    for item in value:
        path = _text(item, "保护路径", limit=240).rstrip("/")
        if (
            not path
            or PurePosixPath(path).is_absolute()
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or any(char in path for char in "\\:*?[]")
            or any(ord(char) < 32 for char in path)
        ):
            raise ValueError("保护路径必须是仓库相对路径")
        result.add(path)
    return sorted(result)


def clarification(value: Any, mode: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 0 <= len(value) <= 5:
        raise ValueError("澄清问题最多 5 道")
    questions = []
    for number, item in enumerate(value, 1):
        if not isinstance(item, dict) or item.get("category") not in (
            "TECH_STACK",
            "AUTH",
            "DELIVERY",
            "BUSINESS_RULE",
            "SCOPE",
        ):
            raise ValueError("澄清问题类别无效")
        options = item.get("options", [])
        if not isinstance(options, list) or len(options) > 5:
            raise ValueError("澄清题选项最多 5 个")
        choices = [
            dict(id=str(i), label=_text(option, "澄清选项", limit=500))
            for i, option in enumerate(options, 1)
        ]
        recommended = item.get("recommended")
        if recommended is not None and (
            not isinstance(recommended, str)
            or recommended not in {choice["id"] for choice in choices}
        ):
            raise ValueError("推荐答案不在选项内")
        questions.append(
            dict(
                id=f"Q{number}",
                category=item["category"],
                question=_text(item.get("question"), "澄清问题", limit=500),
                options=choices,
                recommended=recommended,
            )
        )
    categories = {question["category"] for question in questions}
    if mode == "GREENFIELD" and (
        "TECH_STACK" not in categories or not categories & {"AUTH", "DELIVERY"}
    ):
        raise ValueError("空仓必须确认技术栈及鉴权或交付形态")
    return questions


def answers(value: Any, questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(value, list) or len(value) != len(questions):
        raise ValueError("请回答所有澄清问题")
    known = {row["id"]: row for row in questions}
    result = []
    for answer in value:
        if not isinstance(answer, dict) or not isinstance(answer.get("question_id"), str):
            raise ValueError("澄清答案格式无效")
        question = known.pop(answer["question_id"], None)
        if question is None:
            raise ValueError("澄清答案包含未知或重复问题")
        selected = answer.get("selected_option_id")
        options = {item["id"]: item["label"] for item in question["options"]}
        if selected is not None and (not isinstance(selected, str) or selected not in options):
            raise ValueError("澄清答案选项无效")
        free_text = _text(answer.get("free_text", ""), "补充答案", required=False, limit=2000)
        if selected is None and not free_text:
            raise ValueError("请选择选项或填写答案")
        result.append(
            dict(
                question_id=question["id"],
                question=question["question"],
                selected_option_id=selected,
                selected_label=options.get(selected) if selected else None,
                free_text=free_text,
                ignored_recommended=bool(
                    question["recommended"] and selected != question["recommended"]
                ),
            )
        )
    return result


def changed_protected(paths: set[str], protected: list[str], bootstrap: bool) -> bool:
    prefixes = [
        *protected,
        ".github/workflows",
        ".gitlab-ci.yml",
        ".gitea/workflows",
        ".circleci",
        "azure-pipelines.yml",
        "Jenkinsfile",
    ]
    if not bootstrap:
        prefixes.append("AGENTS.md")
    folded = [path.casefold() for path in prefixes]
    return any(
        any(path == prefix or path.startswith(prefix + "/") for prefix in folded)
        for path in (name.casefold() for name in paths)
    )


def conflict_report(value: Any, ids: set[str], work_order_id: str) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or set(value) != {"wo_id", "conflicting_spec_ids", "reason", "blocking_question"}
        or value["wo_id"] != work_order_id
    ):
        raise ValueError("规范冲突报告格式无效")
    listed = value["conflicting_spec_ids"]
    if (
        not isinstance(listed, list)
        or not listed
        or any(not isinstance(ref, str) or ref not in ids for ref in listed)
    ):
        raise ValueError("规范冲突报告引用了未知的 SPEC-ID")
    return dict(
        wo_id=work_order_id,
        conflicting_spec_ids=listed,
        reason=_text(value["reason"], "冲突原因", limit=1600),
        blocking_question=_text(value["blocking_question"], "待确认问题", limit=1600),
    )


def _match_text(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())


def sanitized_repro(value: Any, public: str, private: list[dict[str, Any]]) -> dict[str, str]:
    if not isinstance(value, dict) or set(value) != REPRO_FIELDS:
        raise ValueError("复现报告结构无效")
    public_text = _match_text(public)
    sensitive = {"holdout", "qa-tests", "test_holdout_"}
    windows: set[str] = set()
    for scenario in private:
        for key in scenario.keys() - {"public_expectation", "spec_id", "type"}:
            raw = json.dumps(scenario[key], ensure_ascii=False)
            raw = raw.strip('"')
            text = _match_text(raw)
            windows.update(
                text[i : i + 24]
                for i in range(len(text) - 23)
                if text[i : i + 24] not in public_text
            )
    for field in value.values():
        if (
            not isinstance(field, str)
            or not 0 < len(field.strip()) <= 300
            or "```" in field
            or any(ord(c) < 32 for c in field)
        ):
            raise ValueError("复现报告字段内容无效")
        text = _match_text(field)
        if any(marker in text for marker in sensitive) or any(
            text[i : i + 24] in windows for i in range(len(text) - 23)
        ):
            raise ValueError("复现报告可能包含私有验收内容")
    return cast(dict[str, str], value)
