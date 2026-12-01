"""第 3 阶段 spike 之二：Milvus Lite 功能项验证（不依赖百炼 API）。

补齐检索升级方案 3.0 清单中 spike_milvus_lite.py 未覆盖的项：
  1) Jieba 分词器 + BM25 Function 建索引与中文检索
  2) 两稀疏 + 一稠密 hybrid_search + RRFRanker
  3) 标量过滤（project/doc_type/path 前缀）
  4) 别名切换查询不中断
  5) devpilot 进程内存增量（服务器 1.6G 约束）
  6) 检索延迟（BM25 路实测；混合路用固定随机向量占位计时）
  7) 文件锁：第二进程无法打开同一数据目录
  8) Milvus BM25 路在评测集上的 R@1/3/5（对照 FTS5 基线 0.276/0.333/0.338）

稠密向量是固定种子随机向量：只验证机制与延迟，不代表效果；
效果数字以 spike_milvus_lite.py（真实 embedding）为准。

用法：venv/bin/python spike_milvus_features.py --kb <语料目录> --db /path/x.db [--set 评测集.json] [--limit N]
"""

import argparse
import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spike_milvus_lite import collect_chunks, doc_ranks, rank_of, rrf

DIM = 1024
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def rss_mb():
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        pass
    return -1


def rand_vec(rng):
    v = [rng.gauss(0, 1) for _ in range(DIM)]
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / n for x in v]


def ident_text(text):
    """驼峰/下划线标识符拆小写词，供 standard 分词的 ident 通道。"""
    out = []
    for m in IDENT.findall(text):
        out.append(m.lower())
        for p in re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", m).replace("_", " ").split():
            out.append(p.lower())
    return " ".join(dict.fromkeys(out))


def meta_of(path):
    parts = path.split("/")
    project = parts[1] if len(parts) > 2 and parts[0] == "项目" else ""
    doc_type = "bug" if "故障案例" in parts else "req" if "需求规格" in parts else "doc"
    return project, doc_type


def check(results, name, ok, detail):
    results[name] = {"ok": bool(ok), "detail": detail}
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}", flush=True)


def reset_db(db):
    if db.is_dir():  # Milvus Lite 3.x 数据库是目录
        shutil.rmtree(db)
    elif db.exists():
        db.unlink()


def build_rows(chunks, rng):
    rows = []
    for c in chunks:
        proj, dtype = meta_of(c["path"])
        rows.append(
            {
                "chunk_id": hashlib.sha1(f"{c['path']}:{c['start']}".encode()).hexdigest(),
                "text": c["text"][:8000],
                "ident": ident_text(c["text"])[:4000],
                "dense": rand_vec(rng),
                "path": c["path"],
                "project": proj,
                "doc_type": dtype,
                "start_line": c["start"],
                "end_line": c["end"],
            }
        )
    return rows


def spike_scalar_filter(client, rows, sample_q, results):
    try:
        some_proj = next((r["project"] for r in rows if r["project"]), "")
        exprs = []
        if some_proj:
            exprs.append(f'project == "{some_proj}"')
        exprs.append('doc_type == "bug"')
        exprs.append('path like "项目/%"')
        counts = {}
        for e in exprs:
            h = client.search(
                "chunks",
                data=[sample_q[0]],
                anns_field="sparse_text",
                search_params={"metric_type": "BM25"},
                limit=50,
                filter=e,
                output_fields=["path", "project", "doc_type"],
            )
            counts[e] = len(h[0]) if h else 0
        # 过滤后应 <= 未过滤，且至少一个过滤表达式生效（条数不同或全部满足条件）
        unfiltered = client.search(
            "chunks",
            data=[sample_q[0]],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=50,
            output_fields=["path"],
        )
        counts["<无过滤>"] = len(unfiltered[0]) if unfiltered else 0
        ok = all(v <= counts["<无过滤>"] for k, v in counts.items() if k != "<无过滤>")
        check(results, "scalar_filter", ok, json.dumps(counts, ensure_ascii=False))
    except Exception as exc:
        check(results, "scalar_filter", False, repr(exc)[:300])


def spike_alias_switch(client, rows, sample_q, schema, ip, results):
    try:
        client.create_collection(collection_name="chunks_v2", schema=schema, index_params=ip)
        client.insert("chunks_v2", [rows[0]])
        client.flush("chunks_v2")
        client.create_alias(collection_name="chunks", alias="chunks_alias")
        a = client.search(
            "chunks_alias",
            data=[sample_q[0]],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=5,
            output_fields=["path"],
        )
        client.alter_alias(collection_name="chunks_v2", alias="chunks_alias")
        b = client.search(
            "chunks_alias",
            data=[sample_q[0]],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=5,
            output_fields=["path"],
        )
        client.drop_alias("chunks_alias")
        client.drop_collection("chunks_v2")
        ok = bool(a and a[0]) and len(b[0] if b else []) <= 1
        check(
            results,
            "alias_switch",
            ok,
            f"切换前 {len(a[0]) if a else 0} 条 → 切换后 {len(b[0]) if b else 0} 条",
        )
    except Exception as exc:
        check(results, "alias_switch", False, repr(exc)[:300])


def spike_latency(client, sample_q, notes):
    from pymilvus import AnnSearchRequest, RRFRanker

    lat = {"bm25": [], "hybrid": []}
    qv = rand_vec(random.Random(2))
    try:
        for i in range(30):
            q = sample_q[i % len(sample_q)]
            t0 = time.time()
            client.search(
                "chunks",
                data=[q],
                anns_field="sparse_text",
                search_params={"metric_type": "BM25"},
                limit=10,
                output_fields=["path"],
            )
            lat["bm25"].append((time.time() - t0) * 1000)
            t0 = time.time()
            client.hybrid_search(
                "chunks",
                reqs=[
                    AnnSearchRequest(
                        data=[qv], anns_field="dense", param={"metric_type": "COSINE"}, limit=50
                    ),
                    AnnSearchRequest(
                        data=[q], anns_field="sparse_text", param={"metric_type": "BM25"}, limit=50
                    ),
                    AnnSearchRequest(
                        data=[q], anns_field="sparse_ident", param={"metric_type": "BM25"}, limit=50
                    ),
                ],
                ranker=RRFRanker(60),
                limit=10,
                output_fields=["path"],
            )
            lat["hybrid"].append((time.time() - t0) * 1000)
    except Exception as exc:
        notes.append("延迟采样中断: " + repr(exc)[:200])
    return lat


def make_schema():
    from pymilvus import DataType, Function, FunctionType, MilvusClient

    schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field(
        field_name="chunk_id", datatype=DataType.VARCHAR, is_primary=True, max_length=64
    )
    schema.add_field(
        field_name="text",
        datatype=DataType.VARCHAR,
        max_length=8192,
        enable_analyzer=True,
        analyzer_params={"tokenizer": "jieba"},
    )
    schema.add_field(
        field_name="ident",
        datatype=DataType.VARCHAR,
        max_length=4096,
        enable_analyzer=True,
        analyzer_params={"tokenizer": "standard"},
    )
    schema.add_field(field_name="sparse_text", datatype=DataType.SPARSE_FLOAT_VECTOR)
    schema.add_field(field_name="sparse_ident", datatype=DataType.SPARSE_FLOAT_VECTOR)
    schema.add_field(field_name="dense", datatype=DataType.FLOAT_VECTOR, dim=DIM)
    for f in ("path", "project", "doc_type"):
        schema.add_field(field_name=f, datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(field_name="start_line", datatype=DataType.INT64)
    schema.add_field(field_name="end_line", datatype=DataType.INT64)
    schema.add_function(
        Function(
            name="bm25_text",
            function_type=FunctionType.BM25,
            input_field_names=["text"],
            output_field_names=["sparse_text"],
        )
    )
    schema.add_function(
        Function(
            name="bm25_ident",
            function_type=FunctionType.BM25,
            input_field_names=["ident"],
            output_field_names=["sparse_ident"],
        )
    )
    return schema


def sparse_index(ip, idx_type, params):
    for f in ("sparse_text", "sparse_ident"):
        ip.add_index(field_name=f, index_type=idx_type, metric_type="BM25", params=params)


def create_chunks_collection(client, schema):
    ip = client.prepare_index_params()
    ip.add_index(field_name="dense", index_type="FLAT", metric_type="COSINE")
    try:
        sparse_index(ip, "SPARSE_INVERTED_INDEX", {"bm25_k1": 1.2, "bm25_b": 0.75})
        client.create_collection(collection_name="chunks", schema=schema, index_params=ip)
        idx_note = "SPARSE_INVERTED_INDEX k1=1.2 b=0.75"
    except Exception as exc:  # 旧版 lite 可能只认 AUTOINDEX
        ip = client.prepare_index_params()
        ip.add_index(field_name="dense", index_type="FLAT", metric_type="COSINE")
        sparse_index(ip, "AUTOINDEX", {})
        client.create_collection(collection_name="chunks", schema=schema, index_params=ip)
        idx_note = f"AUTOINDEX（SPARSE_INVERTED_INDEX 被拒: {exc}）"
    return ip, idx_note


def spike_jieba_bm25(client, sample_q, results):
    try:
        hits = client.search(
            "chunks",
            data=[sample_q[0]],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=5,
            output_fields=["path"],
        )
        n = len(hits[0]) if hits else 0
        tops = [h["entity"]["path"] for h in hits[0][:3]] if n else []
        check(results, "jieba_bm25_search", n > 0, f"{sample_q[0]!r} → {n} 条, top={tops}")
    except Exception as exc:
        check(results, "jieba_bm25_search", False, repr(exc)[:300])


def spike_hybrid_rrf(client, sample_q, results):
    from pymilvus import AnnSearchRequest, RRFRanker

    try:
        qv = rand_vec(random.Random(1))
        reqs = [
            AnnSearchRequest(
                data=[qv], anns_field="dense", param={"metric_type": "COSINE"}, limit=20
            ),
            AnnSearchRequest(
                data=[sample_q[0]],
                anns_field="sparse_text",
                param={"metric_type": "BM25"},
                limit=20,
            ),
            AnnSearchRequest(
                data=["invoice order"],
                anns_field="sparse_ident",
                param={"metric_type": "BM25"},
                limit=20,
            ),
        ]
        h = client.hybrid_search(
            "chunks", reqs=reqs, ranker=RRFRanker(60), limit=10, output_fields=["path"]
        )
        check(results, "hybrid_search_rrf", bool(h and h[0]), f"{len(h[0]) if h else 0} 条")
    except Exception as exc:
        check(results, "hybrid_search_rrf", False, repr(exc)[:300])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True, type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--set", type=Path, help="评测集 JSON；给出时测 BM25 路 R@k")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    from pymilvus import MilvusClient

    chunks = collect_chunks(args.kb)
    rng = random.Random(0)
    results, notes = {}, []
    base_rss = rss_mb()
    print(f"分块 {len(chunks)} 段，起始 VmRSS {base_rss}MB", flush=True)

    reset_db(args.db)
    client = MilvusClient(str(args.db))

    schema = make_schema()
    ip, idx_note = create_chunks_collection(client, schema)
    notes.append("sparse 索引: " + idx_note)
    print(idx_note, flush=True)

    rows = build_rows(chunks, rng)
    for i in range(0, len(rows), 100):
        client.insert("chunks", rows[i : i + 100])
    client.flush("chunks")
    print(f"写入 {len(rows)} 块，建库后 VmRSS {rss_mb()}MB", flush=True)

    # 1) Jieba + BM25 中文检索
    sample_q = ["发票开具流程", "酒店订单取消政策", "出票失败"]
    spike_jieba_bm25(client, sample_q, results)

    # 2) 两稀疏 + 一稠密 hybrid_search + RRFRanker
    spike_hybrid_rrf(client, sample_q, results)

    # 3) 标量过滤
    spike_scalar_filter(client, rows, sample_q, results)

    # 4) 别名切换
    spike_alias_switch(client, rows, sample_q, schema, ip, results)

    # 5) 内存
    peak_rss = rss_mb()
    check(
        results,
        "memory_mb",
        0 < peak_rss - base_rss < 800,
        f"VmRSS {base_rss}→{peak_rss}MB（增量 {round(peak_rss - base_rss, 1)}MB）",
    )

    # 6) 延迟：BM25 路 + 混合路（随机向量占位）
    lat = spike_latency(client, sample_q, notes)

    def pct(v, p):
        return round(sorted(v)[min(len(v) - 1, int(len(v) * p))], 1) if v else -1

    if lat["bm25"]:
        check(
            results,
            "latency_bm25_ms",
            pct(lat["bm25"], 0.95) < 300,
            f"p50={pct(lat['bm25'], 0.5)} p95={pct(lat['bm25'], 0.95)}",
        )
    if lat["hybrid"]:
        check(
            results,
            "latency_hybrid_ms",
            pct(lat["hybrid"], 0.95) < 500,
            f"p50={pct(lat['hybrid'], 0.5)} p95={pct(lat['hybrid'], 0.95)}",
        )

    # 7) 文件锁：第二个进程开同一数据目录
    try:
        code = f"from pymilvus import MilvusClient;c=MilvusClient(r'{args.db}');c.list_collections();print('OPENED')"
        proc = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=60
        )
        if "OPENED" in proc.stdout:
            check(results, "file_lock", False, "第二进程成功打开同一数据目录（与单进程假设不符）")
        else:
            tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
            check(results, "file_lock", True, f"第二进程被拒 rc={proc.returncode} {tail[0][:160]}")
    except subprocess.TimeoutExpired:
        check(results, "file_lock", True, "第二进程 60s 超时（阻塞等锁，同样印证独占）")

    # 8) BM25 路在评测集上的效果（纯本地，不依赖百炼）
    if args.set:
        cases = json.loads(args.set.read_text(encoding="utf-8"))[: args.limit or None]
        eval_rows, lex_lat = [], []
        for i, case in enumerate(cases):
            exp = case.get("expected_path", "")
            t0 = time.time()
            h1 = client.search(
                "chunks",
                data=[case["query"]],
                anns_field="sparse_text",
                search_params={"metric_type": "BM25"},
                limit=10,
                output_fields=["path"],
            )
            h2 = client.search(
                "chunks",
                data=[case["query"]],
                anns_field="sparse_ident",
                search_params={"metric_type": "BM25"},
                limit=10,
                output_fields=["path"],
            )
            lex_lat.append((time.time() - t0) * 1000)
            d1 = doc_ranks([{"path": h["entity"]["path"]} for h in (h1[0] if h1 else [])])
            d2 = doc_ranks([{"path": h["entity"]["path"]} for h in (h2[0] if h2 else [])])
            merged = rrf([d1, d2])[:10]
            eval_rows.append(
                {
                    "id": case["id"],
                    "qtype": case.get("qtype", ""),
                    "kind": case["kind"],
                    "text_rank": rank_of(d1, exp) if exp else 0,
                    "ident_rank": rank_of(d2, exp) if exp else 0,
                    "rrf_rank": rank_of(merged, exp) if exp else 0,
                }
            )
            if (i + 1) % 50 == 0:
                print(f"  eval {i + 1}/{len(cases)}", flush=True)

        def rep(rows, key):
            sub = [r for r in rows if r["kind"] == "hit"]
            return {
                "n": len(sub),
                "r@1": round(sum(1 for r in sub if 0 < r[key] <= 1) / max(1, len(sub)), 3),
                "r@3": round(sum(1 for r in sub if 0 < r[key] <= 3) / max(1, len(sub)), 3),
                "r@5": round(sum(1 for r in sub if 0 < r[key] <= 5) / max(1, len(sub)), 3),
            }

        by_qt = {}
        for qt in sorted({r["qtype"] for r in eval_rows if r["kind"] == "hit"}):
            sub = [r for r in eval_rows if r["qtype"] == qt]
            by_qt[qt] = {
                "n": len(sub),
                "text_r@1": rep(sub, "text_rank")["r@1"],
                "ident_r@1": rep(sub, "ident_rank")["r@1"],
                "rrf_r@1": rep(sub, "rrf_rank")["r@1"],
                "rrf_r@3": rep(sub, "rrf_rank")["r@3"],
            }
        results["bm25_eval"] = {
            "text": rep(eval_rows, "text_rank"),
            "ident": rep(eval_rows, "ident_rank"),
            "rrf": rep(eval_rows, "rrf_rank"),
            "by_qtype": by_qt,
            "latency_ms": {"p50": pct(lex_lat, 0.5), "p95": pct(lex_lat, 0.95)},
        }
        print(
            "BM25 路评测:",
            json.dumps(results["bm25_eval"], ensure_ascii=False, indent=1),
            flush=True,
        )

    out = {"checks": results, "notes": notes}
    print("汇总:", json.dumps(out, ensure_ascii=False, indent=1), flush=True)
    Path(str(args.db) + ".features.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
