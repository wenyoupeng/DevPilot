"""第4课：置信度离线分析（不调用大模型）。
读取端到端评测结果 qa_e2e_base.json / qa_e2e_fullans.json，只重跑检索（kb.search，与 retrieve_context 同参数）拿分数，
抽取检索信号 + 生成信号，在同一批 30 题上挑阈值做 high/medium/low 规则，并和生产置信度（全部 medium）对比。
注意：阈值在同一份数据上调出来，存在过拟合，只能作为方向参考。"""

import itertools
import json
import logging
import os
import statistics
import sys

ROOT = "/tmp/rrf-exp"
os.environ["KB_STATE"] = f"{ROOT}/state"
os.environ["KB_AI_QUEUE"] = f"{ROOT}/queue"
if "KB_EVAL_BAILIAN_KEY" not in os.environ:  # 只读入环境变量，不打印
    os.environ["KB_EVAL_BAILIAN_KEY"] = (
        open("/var/lib/kb-eval/work/.env")
        .read()
        .split("DASHSCOPE_API_KEY=")[1]
        .split("\n")[0]
        .strip()
    )
sys.path.insert(0, f"{ROOT}/src_e2e/src")
logging.disable(logging.WARNING)

RUNS = {
    "base": f"{ROOT}/results/qa_e2e_base.json",
    "fullans": f"{ROOT}/results/qa_e2e_fullans.json",
}
CFG = {
    "mode": "hybrid_rerank",
    "rrf_k": 60,
    "rerank_min_score": 0.0,
    "embedding_timeout_s": 10,
    "qa_evidence_chunks": 8,
}
CACHE = f"{ROOT}/results/conf_retrieval_scores.json"
PHRASES = [
    "未说明",
    "未提及",
    "没有记载",
    "无法确定",
    "文档中没有",
    "文档没有",
    "未覆盖",
    "没有覆盖",
    "未给出",
    "未明确",
    "无法确认",
    "无法判断",
    "资料中没有",
    "资料未",
    "文档未",
    "不能确定",
    "无法据此",
    "没有提供",
    "未提供",
]
LV = ["high", "medium", "low"]

# ---------- 1. 检索信号（只跑检索，结果缓存） ----------
items = {
    it["id"]: it for it in json.load(open(f"{ROOT}/问答题集-v1.json", encoding="utf-8"))["items"]
}
if os.path.exists(CACHE):
    ret = json.load(open(CACHE, encoding="utf-8"))
else:
    from devpilot.knowledge.core import Knowledge

    kb = Knowledge(f"{ROOT}/kb/acme-travel", f"{ROOT}/state/kb")
    ret = {}
    for qid, it in items.items():
        r = kb.search(it["query"], limit=CFG["qa_evidence_chunks"], config=CFG)
        ret[qid] = {
            "mode": r["retrieval_mode"],
            "matches": [
                {k: m.get(k) for k in ("path", "score", "similarity", "coverage", "legs")}
                for m in r["matches"]
            ],
        }
    json.dump(ret, open(CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def rfeat(qid):
    ms = ret[qid]["matches"]
    s = [m["score"] or 0 for m in ms] + [0, 0]
    sims = [m["similarity"] for m in ms if m["similarity"] is not None]
    return {
        "top1": s[0],
        "gap12": s[0] - s[1],
        "top3_mean": sum(s[:3]) / 3,
        "n_src": len(ms),
        "sim_max": max(sims) if sims else 0.0,
        "cov_top1": ms[0]["coverage"] if ms else 0.0,
        "legs_top1": len(ms[0]["legs"] or {}) if ms else 0,
    }


# ---------- 2. 生成信号 ----------
def rows_of(run):
    out = []
    for r in json.load(open(RUNS[run], encoding="utf-8")):
        f = rfeat(r["id"])
        md = r.get("markdown") or ""
        same = [m["path"] for m in ret[r["id"]]["matches"]] == r.get("source_paths")
        f.update(
            id=r["id"],
            label=r["label"],
            run=run,
            prod=r.get("confidence"),
            refused=bool(r.get("refused")),
            coverage=r.get("coverage"),
            n_missing=len(r.get("missing_information") or []),
            phrase_hits=sum(md.count(p) for p in PHRASES),
            md_len=len(md),
            same_sources=same,
        )
        out.append(f)
    return out


rows = rows_of("base") + rows_of("fullans")
print(
    f"重跑检索与评测时来源列表完全一致：{sum(r['same_sources'] for r in rows) // 2}/30（不一致说明检索端有波动）"
)


def auc(pos, neg):  # 概率 P(pos > neg)，平局记 0.5
    if not pos or not neg:
        return None
    return sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg))


def med(xs):
    return round(statistics.median(xs), 3) if xs else None


print("\n== 检索分数按标签分布（30 题，与生成无关）")
base = [r for r in rows if r["run"] == "base"]
for k in ("top1", "gap12", "top3_mean", "sim_max", "cov_top1"):
    d = {
        line: sorted(round(r[k], 3) for r in base if r["label"] == line)
        for line in ("answerable", "partial", "unanswerable")
    }
    print(
        f"  {k:<9} 能答 中位{med(d['answerable'])} [{d['answerable'][0]}–{d['answerable'][-1]}]  部分 中位{med(d['partial'])} "
        f"[{d['partial'][0]}–{d['partial'][-1]}]  不能答 {d['unanswerable']}"
    )

print("\n== 各信号区分力（AUC，0.5=随机，越接近1/0越能分开）")
sig = ["top1", "gap12", "top3_mean", "sim_max", "cov_top1", "n_missing", "phrase_hits", "md_len"]
for run in RUNS:
    R = [r for r in rows if r["run"] == run]
    ans = [r for r in R if r["label"] != "unanswerable"]
    un = [r for r in R if r["label"] == "unanswerable"]
    full = [r for r in R if r["label"] == "answerable" and r["coverage"] == 1]
    notfull = [r for r in R if r["label"] == "answerable" and (r["coverage"] or 0) < 1]
    print(f"  [{run}] 信号: 能答+部分 vs 不能答 | 能答题全中 vs 未全中")
    for k in sig:
        a1, a2 = (
            auc([r[k] for r in ans], [r[k] for r in un]),
            auc([r[k] for r in full], [r[k] for r in notfull]),
        )
        print(f"    {k:<12} {a1:.2f} | {a2:.2f}" if a2 is not None else f"    {k:<12} {a1:.2f} | -")


# ---------- 3. 规则 + 网格搜索阈值 ----------
def rule(r, T, M, P):
    if r["top1"] < T or r["phrase_hits"] >= P:
        return "low"
    if r["n_missing"] <= M and r["phrase_hits"] == 0:
        return "high"
    return "medium"


def target(r):  # 期望：不能答=low，部分=medium，能答全中=high，能答没全中=medium
    if r["label"] == "unanswerable":
        return "low"
    if r["label"] == "partial":
        return "medium"
    return "high" if r["coverage"] == 1 else "medium"


Ts = [*sorted({round(r["top1"], 4) for r in rows}), 0.0]
best = None
for T, M, P in itertools.product(Ts, range(0, 4), range(1, 8)):
    pred = [rule(r, T, M, P) for r in rows]
    acc = sum(p == target(r) for p, r in zip(pred, rows, strict=False))
    un_low = sum(
        p == "low" for p, r in zip(pred, rows, strict=False) if r["label"] == "unanswerable"
    )
    ans_low = sum(
        p == "low" for p, r in zip(pred, rows, strict=False) if r["label"] != "unanswerable"
    )
    key = (un_low - ans_low, acc, -T)  # 先保证不能答落 low、能答不误落 low，再看总体吻合
    if best is None or key > best[0]:
        best = (key, T, M, P)
assert best is not None
_, T, M, P = best
print(
    f"\n== 选出的阈值（两轮合并 60 条上网格搜索）：top1 精排分 < {T} 或 未覆盖措辞命中 ≥ {P} 次 → low；"
    f"top1 ≥ {T} 且 missing_information ≤ {M} 条且无未覆盖措辞 → high；其余 medium"
)
print("   未覆盖措辞词表：" + "、".join(PHRASES))

for run in RUNS:
    R = [r for r in rows if r["run"] == run]
    for r in R:
        r["new"] = rule(r, T, M, P)
    print(
        f"\n== [{run}] 标签 × 新置信度（生产置信度：{dict((line, sum(r['prod'] == line for r in R)) for line in ('high', 'medium', 'low'))}）"
    )
    print("   标签          high medium low")
    for line in ("answerable", "partial", "unanswerable"):
        print(
            f"   {line:<13}"
            + "".join(f"{sum(r['new'] == v for r in R if r['label'] == line):>5}" for v in LV)
        )
    print(
        "   各级平均要点覆盖（能答+部分）："
        + "，".join(
            f"{v} {statistics.mean(c):.2f}(n={len(c)})"
            if (
                c := [
                    r["coverage"]
                    for r in R
                    if r["new"] == v and r["label"] != "unanswerable" and r["coverage"] is not None
                ]
            )
            else f"{v} -"
            for v in LV
        )
        + f"；生产 medium 全部 {statistics.mean([r['coverage'] for r in R if r['coverage'] is not None]):.2f}"
    )
    print(
        "   逐题："
        + " ".join(
            f"{r['id'][-3:]}:{r['label'][0]}/{r['new'][0]}/top1={r['top1']:.2f}/miss={r['n_missing']}/ph={r['phrase_hits']}/cov={'-' if r['coverage'] is None else round(r['coverage'], 2)}"
            for r in R
        )
    )

json.dump(
    rows,
    open(f"{ROOT}/results/conf_eval_rows.json", "w", encoding="utf-8"),
    ensure_ascii=False,
    indent=1,
)
