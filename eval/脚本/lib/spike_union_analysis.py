"""第 3 阶段 spike 之三：dense×BM25 理想融合上限（oracle）分析。

复用已建好的 spike-feat.db（Milvus BM25 路，本地）与
spike.db.result.json（真实 embedding 的 dense 逐题 rank，已存盘），
不调用任何 API，估算「dense + Milvus BM25 混合」的上限：
对每道命中题取两路最好 rank，即信息完全保留时融合能达到的 R@k。
同时输出互补矩阵：仅 dense 命中 / 仅 BM25 命中 / 都命中 / 都未中。

用法：venv/bin/python spike_union_analysis.py \
  --db /var/lib/kb-eval/milvus-spike/spike-feat.db \
  --set /var/lib/kb-eval/work/sets/检索基准-v3-dev.json \
  --dense /var/lib/kb-eval/milvus-spike/spike.db.result.json
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spike_milvus_lite import doc_ranks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--dense", required=True, type=Path)
    args = ap.parse_args()

    from pymilvus import MilvusClient

    cases = {c["id"]: c for c in json.loads(args.set.read_text(encoding="utf-8"))}
    dense_rows = {r["id"]: r for r in json.loads(args.dense.read_text(encoding="utf-8"))["rows"]}
    client = MilvusClient(str(args.db))
    client.load_collection("chunks")  # 重开的库默认 released，必须先 load

    rows = []
    for cid, case in cases.items():
        if case["kind"] != "hit":
            continue
        h = client.search(
            "chunks",
            data=[case["query"]],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=10,
            output_fields=["path"],
        )
        docs = doc_ranks([{"path": x["entity"]["path"]} for x in (h[0] if h else [])])
        exp = case.get("expected_path", "")
        rows.append(
            {
                "id": cid,
                "qtype": case.get("qtype", ""),
                "bm25": docs.index(exp) + 1 if exp in docs else 0,
                "dense": dense_rows[cid]["dense_rank"] if cid in dense_rows else 0,
            }
        )

    def recall(key, k):
        return round(sum(1 for r in rows if 0 < r[key] <= k) / len(rows), 3)

    def union_recall(k):
        return round(
            sum(1 for r in rows if (0 < r["dense"] <= k) or (0 < r["bm25"] <= k)) / len(rows), 3
        )

    comp = {"both_hit": 0, "dense_only": 0, "bm25_only": 0, "neither": 0}
    for r in rows:
        d, b = 0 < r["dense"] <= 10, 0 < r["bm25"] <= 10
        comp["both_hit" if d and b else "dense_only" if d else "bm25_only" if b else "neither"] += 1

    by_qt = {}
    for qt in sorted({r["qtype"] for r in rows}):
        sub = [r for r in rows if r["qtype"] == qt]
        u1 = round(sum(1 for r in sub if r["dense"] == 1 or r["bm25"] == 1) / len(sub), 3)
        u3 = round(
            sum(1 for r in sub if (0 < r["dense"] <= 3) or (0 < r["bm25"] <= 3)) / len(sub), 3
        )
        by_qt[qt] = {"n": len(sub), "union_r@1": u1, "union_r@3": u3}

    out = {
        "n": len(rows),
        "bm25": {"r@1": recall("bm25", 1), "r@3": recall("bm25", 3), "r@5": recall("bm25", 5)},
        "dense": {"r@1": recall("dense", 1), "r@3": recall("dense", 3), "r@5": recall("dense", 5)},
        "union_oracle": {"r@1": union_recall(1), "r@3": union_recall(3), "r@5": union_recall(5)},
        "complement": comp,
        "by_qtype": by_qt,
        "neither_cases": [
            {
                "id": r["id"],
                "qtype": r["qtype"],
                "query": cases[r["id"]]["query"][:80],
                "expected": cases[r["id"]].get("expected_path", ""),
            }
            for r in rows
            if r["dense"] == 0 and r["bm25"] == 0
        ],
        "rows": rows,
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))
    Path(str(args.dense) + ".union.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
