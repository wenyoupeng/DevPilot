"""把 v3 检索基准 JSON 转成 promptfoo 测试 YAML（沿用 mcp_tool.js provider 与现有断言约定）。

hit 题断言：tool_ok + hit_at_3 + hit_at_1；no_result 题断言：tool_ok + empty_results。
gold 行号范围写进 metadata.expected_lines，供后续按段落精度统计。

用法：python3 转换检索基准v3.py --in 检索基准-v3-dev.json --out 基准集-v3-dev.yaml
"""

import argparse
import json
from pathlib import Path

import yaml

HIT_ASSERTS = [
    {
        "type": "javascript",
        "metric": "tool_ok",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;o.isError===false",
    },
    {
        "type": "javascript",
        "metric": "hit_at_3",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;const m=(o.structured&&o.structured.matches)||[];const top3=m.slice(0,3).map(x=>x.path);const ok=top3.includes(context.vars.expected_path);({pass:ok,score:ok?1:0,reason:'期望:'+context.vars.expected_path+' 实际前三:'+JSON.stringify(top3)})",
    },
    {
        "type": "javascript",
        "metric": "hit_at_1",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;const m=(o.structured&&o.structured.matches)||[];const ok=m.length>0&&m[0].path===context.vars.expected_path;({pass:ok,score:ok?1:0,reason:'期望首命中:'+context.vars.expected_path+' 实际:'+(m[0]&&m[0].path)})",
    },
]
NEG_ASSERTS = [
    {
        "type": "javascript",
        "metric": "tool_ok",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;o.isError===false",
    },
    {
        "type": "javascript",
        "metric": "empty_results",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;const m=(o.structured&&o.structured.matches)||[];const ok=m.length===0;({pass:ok,score:ok?1:0,reason:'期望无结果 实际:'+m.length+' 条 top1:'+(m[0]&&m[0].path)})",
    },
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in", dest="src", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    cases = json.loads(args.src.read_text(encoding="utf-8"))
    tests = []
    for case in cases:
        neg = case["kind"] == "no_result"
        tests.append(
            {
                "id": case["id"],
                "description": ("无答案题：" if neg else "检索命中：") + case["query"][:60],
                "vars": {
                    "query": case["query"],
                    "tool": "kb_search",
                    "arguments": {"query": case["query"], "limit": 10},
                    "expected_path": case.get("expected_path", ""),
                    "kind": case["kind"],
                    "qtype": case.get("qtype", ""),
                },
                "metadata": {
                    "expected_lines": case.get("expected_lines"),
                    "split": case.get("split", ""),
                    "source_path": case.get("source_path", ""),
                },
                "assert": [dict(a) for a in (NEG_ASSERTS if neg else HIT_ASSERTS)],
            }
        )
    header = (
        "# Wen知识库检索基准 v3（由 检索基准-v3 JSON 转换；改写题经人工审核后生成）\n"
        "# hit 断言 hit_at_1/hit_at_3；no_result 断言 empty_results\n"
    )
    args.out.write_text(
        header + yaml.safe_dump(tests, allow_unicode=True, sort_keys=False, width=200),
        encoding="utf-8",
    )
    print(f"转换 {len(tests)} 题 → {args.out}")


if __name__ == "__main__":
    main()
