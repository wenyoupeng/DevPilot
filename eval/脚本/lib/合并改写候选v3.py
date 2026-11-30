"""把人工 approved 的 v3 改写候选合并进 检索基准-v3.json。

流程：候选集-v3.jsonl 中 status=approved 的条目按基准集 schema 追加
（hit: {id,kind,qtype,query,expected_path,src,expected_lines}；
no_result: {id,kind,qtype:'negative',query,expected_path:'',src:''}），
源条目改写为 status=merged 并记录 merged_as，防止重复合并。
评测失败永远不改基准；合并只发生在显式执行本脚本时。

用法：python3 合并改写候选v3.py [--candidates 候选集-v3.jsonl] [--baseline 检索基准-v3.json]
"""

import argparse
import json
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parents[2]


def load_jsonl(path):
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, default=EVAL_ROOT / "测试集" / "候选集-v3.jsonl")
    parser.add_argument("--baseline", type=Path, default=EVAL_ROOT / "测试集" / "检索基准-v3.json")
    args = parser.parse_args()

    cands = load_jsonl(args.candidates)
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    existing_ids = {c["id"] for c in baseline}
    existing_queries = {c["query"] for c in baseline}

    merged = skipped = 0
    for c in cands:
        if c.get("status") != "approved":
            continue
        if c["id"] in existing_ids or c["query"] in existing_queries:
            c["status"] = "skipped"
            skipped += 1
            continue
        if c.get("kind") == "no_result":
            entry = {
                "id": c["id"],
                "kind": "no_result",
                "qtype": "negative",
                "query": c["query"],
                "expected_path": "",
                "src": "",
            }
        else:
            entry = {
                "id": c["id"],
                "kind": "hit",
                "qtype": c.get("qtype", ""),
                "query": c["query"],
                "expected_path": c["expected_path"],
                "src": Path(c.get("source_path", c["expected_path"])).stem,
            }
            if c.get("expected_lines"):
                entry["expected_lines"] = c["expected_lines"]
            if c.get("source_path"):
                entry["source_path"] = c["source_path"]
        baseline.append(entry)
        existing_ids.add(c["id"])
        existing_queries.add(c["query"])
        c["status"] = "merged"
        c["merged_as"] = c["id"]
        merged += 1

    args.baseline.write_text(json.dumps(baseline, ensure_ascii=False, indent=1), encoding="utf-8")
    args.candidates.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in cands) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {"merged": merged, "skipped_dup": skipped, "baseline_total": len(baseline)},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
