"""离线检索评测：在知识库副本上直接调用检索函数，输出 Recall@k、MRR、nDCG@5、
拒答/误拒率、分题型统计、bootstrap 置信区间与 P50/P95 延迟。

用法（Linux，需要 fcntl）：
  python3 检索离线评测.py --src <仓库>/src --kb <知识库副本目录> --state <临时状态目录> \
      --set <仓库>/eval/测试集/检索基准-v3.json [--out 结果.json] [--compare 上次结果.json]
只读取知识库副本，不连接生产服务；state 目录存放临时检索索引，可随时删除重建。
"""

import argparse
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

BOOTSTRAP = 2000


def metrics(hits, negatives):
    def recall(k, rows):
        return sum(1 for r in rows if 0 < r["rank"] <= k) / max(1, len(rows))

    def ndcg5(r):
        return 1 / math.log2(r["rank"] + 1) if 0 < r["rank"] <= 5 else 0.0

    mrr = sum(1 / r["rank"] for r in hits if r["rank"] > 0) / max(1, len(hits))
    out = {
        "n_hits": len(hits),
        "recall@1": recall(1, hits),
        "recall@3": recall(3, hits),
        "recall@5": recall(5, hits),
        "mrr": mrr,
        "ndcg@5": sum(ndcg5(r) for r in hits) / max(1, len(hits)),
        "false_refusal": sum(1 for r in hits if r["returned"] == 0) / max(1, len(hits)),
    }
    if negatives:
        out["n_negatives"] = len(negatives)
        out["refusal_acc"] = sum(1 for r in negatives if r["returned"] == 0) / len(negatives)
    by_type = {}
    for group in sorted({r["qtype"] for r in hits}):
        rows = [r for r in hits if r["qtype"] == group]
        by_type[group] = {
            "n": len(rows),
            "recall@1": recall(1, rows),
            "recall@3": recall(3, rows),
            "recall@5": recall(5, rows),
            "ndcg@5": sum(ndcg5(r) for r in rows) / len(rows),
        }
    out["by_qtype"] = by_type
    return out


def bootstrap_ci(hits, negatives, seed=42):
    """对命中题重抽样，输出 R@1 / MRR / nDCG@5 的 95% CI。"""
    rng = random.Random(seed)
    keys = ("recall@1", "mrr", "ndcg@5")
    values = {k: [] for k in keys}
    for _ in range(BOOTSTRAP):
        sample = [rng.choice(hits) for _ in hits] if hits else []
        neg = [rng.choice(negatives) for _ in negatives] if negatives else []
        m = metrics(sample, neg)
        for k in keys:
            values[k].append(m[k])
    return {
        k: [round(sorted(v)[int(0.025 * len(v))], 3), round(sorted(v)[int(0.975 * len(v))], 3)]
        for k, v in values.items()
    }


def compare(prev_rows, rows):
    """按 id 配对两次结果，输出 rank 变化与成对 bootstrap 差值。"""
    prev = {r["id"]: r for r in prev_rows}
    pairs = [(prev[r["id"]], r) for r in rows if r["id"] in prev]
    if not pairs:
        return {"paired": 0}
    rng = random.Random(7)
    diffs = []
    for _ in range(BOOTSTRAP):
        sample = [pairs[rng.randrange(len(pairs))] for _ in pairs]
        new_hits = [r for _, r in sample if r["kind"] == "hit"]
        old_hits = [r for r, _ in sample if r["kind"] == "hit"]
        diffs.append(metrics(new_hits, [])["recall@1"] - metrics(old_hits, [])["recall@1"])
    diffs.sort()

    def improved(a, b):
        return b["rank"] > 0 and (a["rank"] == 0 or b["rank"] < a["rank"])

    def regressed(a, b):
        return a["rank"] > 0 and (b["rank"] == 0 or b["rank"] > a["rank"])

    hit_pairs = [(a, b) for a, b in pairs if b["kind"] == "hit"]
    return {
        "paired": len(pairs),
        "rank_improved": sum(1 for a, b in hit_pairs if improved(a, b)),
        "rank_regressed": sum(1 for a, b in hit_pairs if regressed(a, b)),
        "recall@1_diff_ci95": [
            round(diffs[int(0.025 * len(diffs))], 3),
            round(diffs[int(0.975 * len(diffs))], 3),
        ],
    }


def build_index(kb, kb_path, config):
    import os

    state = os.environ.get("KB_STATE", "")
    if not state or state.startswith("/var/lib/devpilot"):
        sys.exit("拒绝建索引：KB_STATE 未设置或指向线上目录，请设成临时目录")
    from devpilot.knowledge import vectors
    from devpilot.knowledge.retrieval import _merged

    stats = vectors.build_index(kb, Path(kb_path).name, _merged(config), rebuild=True)
    print("向量索引已建好：" + json.dumps(stats, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", required=True)
    parser.add_argument("--kb", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--set", required=True)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--out")
    parser.add_argument("--compare", help="上一次 --out 结果文件，输出配对对比")
    parser.add_argument(
        "--build-index",
        action="store_true",
        help="先在临时 KB_STATE 下给知识库副本建向量索引（混合检索首次运行需要）",
    )
    parser.add_argument(
        "--config",
        help='检索配置 JSON 文件，如 {"mode": "hybrid", "rrf_k": 10}；不传则用代码默认值（lexical）',
    )
    args = parser.parse_args()
    sys.path.insert(0, args.src)
    from devpilot.knowledge.core import Knowledge

    kb = Knowledge(args.kb, args.state)
    config = json.loads(Path(args.config).read_text(encoding="utf-8")) if args.config else None
    if args.build_index:
        build_index(kb, args.kb, config)
    rows = []
    for case in json.loads(Path(args.set).read_text(encoding="utf-8")):
        if case["kind"] not in ("hit", "no_result"):
            continue
        started = time.perf_counter()
        try:
            result = kb.search(
                case["query"], args.limit, case.get("project", ""), case.get("doc_type", ""), config
            )
            error = ""
        except ValueError as exc:
            result, error = None, str(exc)
        elapsed_ms = (time.perf_counter() - started) * 1000
        paths = [m["path"] for m in result["matches"]] if result else []
        expected = case.get("expected_path", "")
        rank = paths.index(expected) + 1 if expected and expected in paths else 0
        rows.append(
            {
                "id": case["id"],
                "kind": case["kind"],
                "qtype": case.get("qtype", ""),
                "query": case["query"],
                "expected_path": expected,
                "rank": rank,
                "returned": len(paths),
                "top3": paths[:3],
                "ms": round(elapsed_ms, 1),
                "mode": (result or {}).get("retrieval_mode", ""),
                **({"error": error} if error else {}),
            }
        )
    hits = [r for r in rows if r["kind"] == "hit"]
    negatives = [r for r in rows if r["kind"] == "no_result"]
    latencies = sorted(r["ms"] for r in rows)
    summary = metrics(hits, negatives)
    summary["latency_ms"] = {
        "p50": round(statistics.median(latencies), 1),
        "p95": round(latencies[int(0.95 * (len(latencies) - 1))], 1),
    }
    summary["bootstrap_ci95"] = bootstrap_ci(hits, negatives)
    if args.compare:
        prev = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        prev_rows = prev.get("rows", prev) if isinstance(prev, dict) else prev
        summary["compare"] = compare(prev_rows, rows)

    summary["config"] = config
    summary["modes"] = {
        k: sum(1 for r in rows if r.get("mode") == k)
        for k in sorted({r.get("mode", "") for r in rows})
    }
    m = summary
    print(
        "配置："
        + json.dumps(config, ensure_ascii=False)
        + "  实际检索方式："
        + json.dumps(m["modes"], ensure_ascii=False)
    )
    if m["modes"].get("fallback_lexical"):
        print(
            "警告：有题目混合检索失败、降级成了纯关键词检索，这组结果不能代表配置效果，先检查向量索引和百炼 Key。"
        )
    print(
        f"命中题 {m['n_hits']}：R@1={m['recall@1']:.3f} R@3={m['recall@3']:.3f} "
        f"R@5={m['recall@5']:.3f} MRR={m['mrr']:.3f} nDCG@5={m['ndcg@5']:.3f} "
        f"误拒率={m['false_refusal']:.3f}"
    )
    if negatives:
        print(
            f"无答案题 {m['n_negatives']}：拒答准确率={m['refusal_acc']:.3f} "
            f"各题返回条数 {[r['returned'] for r in negatives]}"
        )
    for group, g in m["by_qtype"].items():
        print(
            f"  {group:14s} n={g['n']:3d} R@1={g['recall@1']:.3f} R@3={g['recall@3']:.3f} "
            f"R@5={g['recall@5']:.3f} nDCG@5={g['ndcg@5']:.3f}"
        )
    print(f"延迟 ms：P50={m['latency_ms']['p50']} P95={m['latency_ms']['p95']}")
    print("95% CI：" + json.dumps(m["bootstrap_ci95"], ensure_ascii=False))
    if "compare" in m and m["compare"].get("paired"):
        c = m["compare"]
        print(
            f"配对对比 {c['paired']} 题：改进 {c['rank_improved']}，回退 {c['rank_regressed']}，"
            f"R@1 差值 CI95={c['recall@1_diff_ci95']}"
        )
    misses = [r for r in hits if r["rank"] == 0 or r["rank"] > 3]
    print(f"排名>3或未命中：{len(misses)}")
    for r in misses:
        print(
            f"  {r['id']} {r['qtype']} rank={r['rank']} | {r['query'][:50]} | top1={(r['top3'] or [''])[0]}"
        )
    if args.out:
        Path(args.out).write_text(
            json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
