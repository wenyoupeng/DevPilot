"""端到端验证：生产链路 retrieve() 的 hybrid / hybrid_rerank 效果与降级行为。

在隔离 KB_STATE 下对镜像库建真实索引，跑 dev 基准题，输出 R@1/3/5、
rerank 分分布（命中 vs 负例）、延迟与降级证据。Key 经环境变量注入，
不写入任何生产状态。用法：
  KB_STATE=/tmp/kb-vec DASHSCOPE_API_KEY=... python verify_e2e.py \
      --kb '/var/lib/devpilot/library/acme-travel' \
      --set /var/lib/kb-eval/work/sets/检索基准-v3-dev.json --out result.json
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

_here = Path(__file__).resolve()
for _up in _here.parents:
    if (_up / "src" / "devpilot").is_dir():
        sys.path.insert(0, str(_up / "src"))
        break


def percentile(values, p):
    values = sorted(values)
    if not values:
        return 0.0
    k = (len(values) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def expected_hit(question, path):
    want = question.get("expected_path", "")
    return want == path or (want and path.endswith(want)) or (path and want.endswith(path))


def recall(matches, question, n):
    paths = [m["path"] for m in matches[:n]]
    return any(expected_hit(question, p) for p in paths)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--set", required=True)
    ap.add_argument("--out", default="verify-e2e-result.json")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from devpilot.knowledge import vectors
    from devpilot.knowledge.core import Knowledge
    from devpilot.knowledge.retrieval import company_config, retrieve

    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if not key:
        raise SystemExit("需要 DASHSCOPE_API_KEY 环境变量")
    vectors.bailian_key = lambda company: key  # 离线验证绕过加密密钥通道

    company = Path(args.kb).name
    kb = Knowledge(args.kb, os.environ["KB_STATE"], enforce_quota=False)
    kb.company = company

    t0 = time.time()
    stats = vectors.index_pass(kb, company, lambda texts: vectors.embed_texts(key, texts, 30.0))
    print("索引构建:", stats, f"{time.time() - t0:.1f}s", flush=True)

    questions = json.loads(Path(args.set).read_text(encoding="utf-8"))
    questions = questions["questions"] if isinstance(questions, dict) else questions
    if args.limit:
        questions = questions[: args.limit]

    report = {}
    for mode in ("hybrid", "hybrid_rerank"):
        cfg = company_config(company)
        cfg["mode"] = mode
        if mode == "hybrid_rerank":
            cfg["rerank_min_score"] = 0.0  # 分布校准阶段先不过滤
        lat, ranks, rerank_hit, rerank_neg = [], {}, [], []
        hits = 0
        total = 0
        for q in questions:
            negative = q.get("kind") != "hit"
            t = time.time()
            try:
                result = retrieve(kb, q["query"], limit=10, config=cfg)
            except Exception as exc:
                print("查询失败:", q.get("id"), exc, flush=True)
                continue
            lat.append((time.time() - t) * 1000)
            if result.get("retrieval_mode") != mode:
                print("  非预期降级:", q.get("id"), result.get("retrieval_mode"), flush=True)
            matches = result["matches"]
            top_score = matches[0]["score"] if matches else None
            if negative:
                if mode == "hybrid_rerank":
                    rerank_neg.append(top_score)
                continue
            total += 1
            hit = next((i + 1 for i, m in enumerate(matches) if expected_hit(q, m["path"])), 0)
            if hit:
                hits += 1
                ranks[q.get("id", str(total))] = hit
                if mode == "hybrid_rerank" and top_score is not None:
                    rerank_hit.append(top_score)
            for n in (1, 3, 5):
                if hit and hit <= n:
                    report.setdefault(mode, {}).setdefault(f"R@{n}", []).append(1)
                else:
                    report.setdefault(mode, {}).setdefault(f"R@{n}", []).append(0)
        agg = {k: round(sum(v) / len(v), 3) for k, v in report.get(mode, {}).items()}
        agg.update(
            {
                "total": total,
                "hits": hits,
                "p50_ms": round(percentile(lat, 0.5), 1),
                "p95_ms": round(percentile(lat, 0.95), 1),
            }
        )
        if mode == "hybrid_rerank":

            def dist(v):
                return (
                    {
                        "n": len(v),
                        "p10": round(percentile(v, 0.1), 3),
                        "p50": round(percentile(v, 0.5), 3),
                        "p90": round(percentile(v, 0.9), 3),
                    }
                    if v
                    else {}
                )

            agg["rerank_hit_top1"] = dist(rerank_hit)
            agg["rerank_neg_top1"] = dist(rerank_neg)
        report[mode] = agg
        print(mode, agg, flush=True)

    # 降级证据：embed_query 不可用时应落 fallback_lexical
    orig = vectors.embed_query
    vectors.embed_query = lambda *a, **k: (_ for _ in ()).throw(
        vectors.BailianUnavailable("注入故障")
    )
    cfg = company_config(company)
    cfg["mode"] = "hybrid"
    fallback = retrieve(kb, questions[0]["query"], limit=5, config=cfg)
    vectors.embed_query = orig
    report["fallback"] = {
        "mode": fallback.get("retrieval_mode"),
        "matches": len(fallback["matches"]),
    }
    print("降级验证:", report["fallback"], flush=True)

    report["index"] = stats
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print("已写入", args.out)


if __name__ == "__main__":
    main()
