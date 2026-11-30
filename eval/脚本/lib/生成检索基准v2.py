"""从知识库副本规则化生成检索基准 v2：原文摘录症状题、高频标识符题、标题题与无答案题。

用法：python3 生成检索基准v2.py --kb <知识库副本目录> --out 检索基准-v2.json
固定随机种子 42，同一份知识库生成结果可复现。已知局限：症状题直接摘自原文，偏向关键词检索，
评测语义能力需另行补充改写题（见 docs/retrieval-upgrade-plan.md 第 2 阶段）。
"""

import argparse
import json
import random
import re
from collections import Counter
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    random.seed(42)
    root = Path(args.kb)
    docs = sorted(
        p for p in root.rglob("*.md") if "MCP收件箱" not in p.parts and p.name != "00-知识库首页.md"
    )
    identifier = re.compile(r"[A-Za-z][A-Za-z0-9_.]{4,}")
    chinese = re.compile(r"[一-鿿]")
    out = []
    for doc in docs:
        text = doc.read_text(encoding="utf-8-sig")
        path = doc.relative_to(root).as_posix()
        lines = [line.strip() for line in text.splitlines()]
        title = lines[0].lstrip("# ").strip() if lines else doc.stem
        body = [
            line
            for line in lines[1:]
            if 15 <= len(line) <= 60
            and chinese.search(line)
            and not line.startswith(("#", "|", "-", "*", ">", "`", ":"))
        ]
        for index, query in enumerate(random.sample(body, min(2, len(body)))):
            out.append(
                {
                    "id": f"V2-S-{path[:8]}-{index}",
                    "kind": "hit",
                    "qtype": "symptom",
                    "query": query,
                    "expected_path": path,
                    "src": title,
                }
            )
        common = [
            x
            for x, _ in Counter(identifier.findall(text)).most_common(6)
            if not x.startswith(("http", "www")) and len(x) >= 5
        ]
        if common:
            context = next(
                (line for line in lines if common[0] in line and 10 <= len(line) <= 80), ""
            )
            query = (common[0] + " " + context[:24]).strip() if context else common[0]
            out.append(
                {
                    "id": f"V2-I-{path[:8]}",
                    "kind": "hit",
                    "qtype": "identifier",
                    "query": query,
                    "expected_path": path,
                    "src": title,
                }
            )
    for doc in random.sample(docs, min(8, len(docs))):
        path = doc.relative_to(root).as_posix()
        out.append(
            {
                "id": f"V2-T-{path[:8]}",
                "kind": "hit",
                "qtype": "title",
                "query": doc.stem,
                "expected_path": path,
                "src": doc.stem,
            }
        )
    negatives = [
        "Kubernetes Pod 重启策略配置",
        "Redis 哨兵模式故障转移",
        "MongoDB 聚合管道性能优化",
        "发票税率变更的SAP配置",
        "Nginx upstream 健康检查参数",
    ]
    for index, query in enumerate(negatives):
        out.append(
            {
                "id": f"V2-N-{index}",
                "kind": "no_result",
                "qtype": "negative",
                "query": query,
                "expected_path": "",
                "src": "",
            }
        )
    random.shuffle(out)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(len(out), Counter(x["qtype"] for x in out))


if __name__ == "__main__":
    main()
