"""Deterministic CI smoke for the core retrieval and agent quality chain."""

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

from devpilot.ai.agent import ToolExecutor, run_agent
from devpilot.knowledge.core import Knowledge

DOC_PATH = "项目/demo/故障案例/连接池排障.md"
DOC_TEXT = """# 连接池排障
症状：连接池异常导致请求超时。
第一步检查活动连接数。
第二步检查连接是否及时释放。
修复后增加连接池监控。
"""


def build_fixture(root: Path) -> Knowledge:
    notes = root / "notes"
    target = notes / "项目" / "demo" / "故障案例" / "连接池排障.md"
    target.parent.mkdir(parents=True)
    target.write_text(DOC_TEXT, encoding="utf-8")
    return Knowledge(notes, root / "state")


def backends(kb):
    def search(**kw):
        return kb.search(
            kw.get("query", ""),
            limit=kw.get("limit"),
            project=kw.get("project", ""),
            doc_type=kw.get("doc_type", ""),
        )

    def read(**kw):
        return kb.read(
            kw.get("path", ""),
            start_line=kw.get("start_line", 1),
            line_count=kw.get("line_count", 120),
        )

    return search, read


def scripted_model():
    turns = 0

    def call(name, arguments, ident):
        return {"id": ident, "type": "function", "name": name, "arguments": arguments}

    def call_turn(messages, tools, response_format, stage):
        nonlocal turns
        turns += 1
        if stage == "agent" and turns == 1:
            return {
                "content": None,
                "tool_calls": [
                    call("kb_search", {"query": "连接池异常", "limit": 3}, "smoke-search")
                ],
                "finish_reason": "tool_calls",
            }
        if stage == "agent" and turns == 2:
            return {
                "content": None,
                "tool_calls": [
                    call(
                        "kb_read",
                        {"path": DOC_PATH, "start_line": 1, "line_count": 20},
                        "smoke-read",
                    )
                ],
                "finish_reason": "tool_calls",
            }
        return {
            "content": json.dumps(
                {
                    "markdown": "连接池异常应先检查活动连接数，再检查连接是否及时释放 [项目/demo/故障案例/连接池排障.md:2-4]",
                    "citations": [{"path": DOC_PATH, "start_line": 2, "end_line": 4}],
                    "missing_information": [],
                    "answerability": "能答",
                },
                ensure_ascii=False,
            ),
            "tool_calls": [],
            "finish_reason": "stop",
        }

    return call_turn


def run_suite():
    started = time.time()
    cases = []

    def record(case_id, name, passed, details):
        cases.append(
            {
                "id": case_id,
                "name": name,
                "passed": bool(passed),
                "details": details,
            }
        )

    with tempfile.TemporaryDirectory(prefix="devpilot-ci-smoke-") as folder:
        kb = build_fixture(Path(folder))
        search, read = backends(kb)
        executor = ToolExecutor(search=search, read=read, retries=0)

        hit = kb.search("连接池异常 排查", limit=3)
        paths = [m.get("path") for m in hit.get("matches", [])[:3]]
        record(
            "SMOKE-RETRIEVAL-HIT",
            "合成知识库检索命中目标文档",
            DOC_PATH in paths and not hit.get("incomplete"),
            {"top3": paths, "scanned_notes": hit.get("scanned_notes")},
        )

        empty = kb.search("zzqqxx9281vbnm", limit=3)
        record(
            "SMOKE-RETRIEVAL-EMPTY",
            "无意义查询返回空结果而不是错误",
            empty.get("matches") == [],
            {"matches": len(empty.get("matches", [])), "scanned_notes": empty.get("scanned_notes")},
        )

        invalid = executor.dispatch("kb_search", {"query": "连接池", "limit": 99}, limit=2000)
        record(
            "SMOKE-TOOL-INPUT-BOUNDARY",
            "非法工具参数被结构化拒绝",
            invalid.status == "error" and invalid.error_code == "invalid_arguments",
            {"status": invalid.status, "error_code": invalid.error_code},
        )

        rejected = executor.dispatch("kb_write", {"path": DOC_PATH}, limit=2000)
        record(
            "SMOKE-TOOL-WHITELIST",
            "非白名单工具不会执行",
            rejected.status == "rejected" and rejected.error_code == "unknown_tool",
            {"status": rejected.status, "error_code": rejected.error_code},
        )

        job = {
            "id": "s" + "0" * 31,
            "kind": "ask_agent",
            "question": "连接池异常怎么排查？",
            "context": "[]",
        }
        result = run_agent(job, scripted_model(), executor)
        agent = result.get("agent", {})
        record(
            "SMOKE-AGENT-GROUNDED",
            "Agent 通过有界工具循环生成带校验引用的回答",
            result.get("evidence_status") == "cited_sources"
            and bool(result.get("citations"))
            and agent.get("stop_reason") == "completed"
            and agent.get("tool_calls") == 2,
            {
                "evidence_status": result.get("evidence_status"),
                "citations": len(result.get("citations", [])),
                "stop_reason": agent.get("stop_reason"),
                "rounds": agent.get("rounds"),
                "tool_calls": agent.get("tool_calls"),
            },
        )

    return {
        "suite": "ci-deterministic-smoke",
        "passed": all(case["passed"] for case in cases),
        "duration_ms": round((time.time() - started) * 1000),
        "cases": cases,
    }


def summary_markdown(report):
    """渲染 GitHub Step Summary 用的 Markdown 表格。"""
    lines = [
        "## 评测 Smoke 结果",
        "",
        f"**{'✅ 全部通过' if report['passed'] else '❌ 存在失败用例'}** · 耗时 {report['duration_ms']}ms",
        "",
        "| 用例 | 名称 | 结果 |",
        "|---|---|---|",
    ]
    for case in report["cases"]:
        mark = "✅" if case["passed"] else "❌"
        lines.append(f"| `{case['id']}` | {case['name']} | {mark} |")
    failed = [c for c in report["cases"] if not c["passed"]]
    if failed:
        lines += ["", "### 失败详情", ""]
        for case in failed:
            lines.append(f"**{case['id']}**")
            lines.append("```json")
            lines.append(json.dumps(case["details"], ensure_ascii=False, indent=2))
            lines.append("```")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Run deterministic CI smoke checks.")
    parser.add_argument("--output", help="可选：把完整 JSON 报告写入指定文件")
    parser.add_argument(
        "--summary-md", help="可选：把 Markdown 摘要写入指定文件（CI Step Summary 用）"
    )
    args = parser.parse_args()
    report = run_suite()
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.summary_md:
        Path(args.summary_md).write_text(summary_markdown(report), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
