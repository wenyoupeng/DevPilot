"""第 3 阶段 spike 之四：真实 embedding × Milvus 内建 BM25 的 hybrid_search 评测。

与 spike_milvus_lite.py（应用层 RRF）的区别：dense 向量直接写入 Milvus，
由引擎内 hybrid_search + RRFRanker 融合——生产目标架构的直接测量。

对比变体：dense 单路 / BM25(Jieba) 单路 / 两路混合 / 三路混合(+ident)。
另记录逐题 top1 余弦分（命中题 vs 负例题），供 dense_min_similarity 校准。

用法（需 DASHSCOPE_API_KEY）：
  venv/bin/python spike_milvus_hybrid_eval.py --kb <语料> --set <评测集.json> --db <db> [--limit N]
"""

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from spike_milvus_features import DIM, ident_text, meta_of
from spike_milvus_lite import collect_chunks, doc_ranks, embed, embed_all, rank_of


def doc_paths(hits):
    out = []
    for h in hits:
        try:
            out.append(h["entity"]["path"])
        except (KeyError, TypeError):
            p = h.get("path") if isinstance(h, dict) else None
            if p:
                out.append(p)
    return out


def build_schema():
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


def build_index_params(client):
    ip = client.prepare_index_params()
    ip.add_index(field_name="dense", index_type="FLAT", metric_type="COSINE")
    for f in ("sparse_text", "sparse_ident"):
        ip.add_index(
            field_name=f,
            index_type="SPARSE_INVERTED_INDEX",
            metric_type="BM25",
            params={"bm25_k1": 1.2, "bm25_b": 0.75},
        )
    return ip


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True, type=Path)
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    key = os.environ.get("DASHSCOPE_API_KEY", "")
    assert key, "需要 DASHSCOPE_API_KEY"

    from pymilvus import AnnSearchRequest, MilvusClient, RRFRanker

    chunks = collect_chunks(args.kb)
    print(f"分块 {len(chunks)} 段", flush=True)

    if args.db.is_dir():
        shutil.rmtree(args.db)
    elif args.db.exists():
        args.db.unlink()
    client = MilvusClient(str(args.db))

    schema = build_schema()
    ip = build_index_params(client)
    client.create_collection(collection_name="chunks", schema=schema, index_params=ip)

    vecs = embed_all([c["text"] for c in chunks], key)
    rows = []
    for i, c in enumerate(chunks):
        proj, dtype = meta_of(c["path"])
        rows.append(
            {
                "chunk_id": hashlib.sha1(f"{c['path']}:{c['start']}".encode()).hexdigest(),
                "text": c["text"][:8000],
                "ident": ident_text(c["text"])[:4000],
                "dense": vecs[i],
                "path": c["path"],
                "project": proj,
                "doc_type": dtype,
                "start_line": c["start"],
                "end_line": c["end"],
            }
        )
    for i in range(0, len(rows), 100):
        client.insert("chunks", rows[i : i + 100])
    client.flush("chunks")
    print("建库完成（真实 dense）", flush=True)

    cases = json.loads(args.set.read_text(encoding="utf-8"))[: args.limit or None]
    out_rows, lat = [], {"embed": [], "dense": [], "bm25": [], "rrf2": [], "rrf3": []}
    for i, case in enumerate(cases):
        q = case["query"]
        t0 = time.time()
        qv = embed([q], key)[0]
        lat["embed"].append((time.time() - t0) * 1000)

        t0 = time.time()
        hd = client.search(
            "chunks",
            data=[qv],
            anns_field="dense",
            search_params={"metric_type": "COSINE"},
            limit=10,
            output_fields=["path"],
        )
        lat["dense"].append((time.time() - t0) * 1000)
        d_docs = doc_ranks([{"path": p} for p in doc_paths(hd[0] if hd else [])])
        d_top1 = hd[0][0]["distance"] if hd and hd[0] else None

        t0 = time.time()
        hb = client.search(
            "chunks",
            data=[q],
            anns_field="sparse_text",
            search_params={"metric_type": "BM25"},
            limit=10,
            output_fields=["path"],
        )
        lat["bm25"].append((time.time() - t0) * 1000)
        b_docs = doc_ranks([{"path": p} for p in doc_paths(hb[0] if hb else [])])

        d_req = AnnSearchRequest(
            data=[qv], anns_field="dense", param={"metric_type": "COSINE"}, limit=50
        )
        t_req = AnnSearchRequest(
            data=[q], anns_field="sparse_text", param={"metric_type": "BM25"}, limit=50
        )
        i_req = AnnSearchRequest(
            data=[q], anns_field="sparse_ident", param={"metric_type": "BM25"}, limit=50
        )

        t0 = time.time()
        h2 = client.hybrid_search(
            "chunks", reqs=[d_req, t_req], ranker=RRFRanker(60), limit=10, output_fields=["path"]
        )
        lat["rrf2"].append((time.time() - t0) * 1000)
        rrf2_docs = doc_ranks([{"path": p} for p in doc_paths(h2[0] if h2 else [])])

        t0 = time.time()
        h3 = client.hybrid_search(
            "chunks",
            reqs=[d_req, t_req, i_req],
            ranker=RRFRanker(60),
            limit=10,
            output_fields=["path"],
        )
        lat["rrf3"].append((time.time() - t0) * 1000)
        rrf3_docs = doc_ranks([{"path": p} for p in doc_paths(h3[0] if h3 else [])])

        exp = case.get("expected_path", "")
        out_rows.append(
            {
                "id": case["id"],
                "qtype": case.get("qtype", ""),
                "kind": case["kind"],
                "dense": rank_of(d_docs, exp) if exp else 0,
                "bm25": rank_of(b_docs, exp) if exp else 0,
                "rrf2": rank_of(rrf2_docs, exp) if exp else 0,
                "rrf3": rank_of(rrf3_docs, exp) if exp else 0,
                "dense_top1": round(d_top1, 4) if d_top1 is not None else None,
            }
        )
        if (i + 1) % 20 == 0:
            print(f"  eval {i + 1}/{len(cases)}", flush=True)

    def rep(key):
        sub = [r for r in out_rows if r["kind"] == "hit"]
        return {
            "n": len(sub),
            "r@1": round(sum(1 for r in sub if 0 < r[key] <= 1) / max(1, len(sub)), 3),
            "r@3": round(sum(1 for r in sub if 0 < r[key] <= 3) / max(1, len(sub)), 3),
            "r@5": round(sum(1 for r in sub if 0 < r[key] <= 5) / max(1, len(sub)), 3),
        }

    def pct(v, p):
        return round(sorted(v)[min(len(v) - 1, int(len(v) * p))], 1) if v else -1

    by_qt = {}
    for qt in sorted({r["qtype"] for r in out_rows if r["kind"] == "hit"}):
        sub = [r for r in out_rows if r["qtype"] == qt]
        by_qt[qt] = {"n": len(sub)}
        for k in ("dense", "bm25", "rrf2", "rrf3"):
            by_qt[qt][k + "_r@1"] = round(sum(1 for r in sub if 0 < r[k] <= 1) / len(sub), 3)
        by_qt[qt]["rrf2_r@3"] = round(sum(1 for r in sub if 0 < r["rrf2"] <= 3) / len(sub), 3)

    # top1 余弦分分布：命中题（分出 recall/miss）vs 负例题 → 阈值校准
    def dist(rs):
        v = sorted(r["dense_top1"] for r in rs if r["dense_top1"] is not None)
        return {
            "n": len(v),
            "min": v[0] if v else None,
            "p25": v[len(v) // 4] if v else None,
            "p50": v[len(v) // 2] if v else None,
            "max": v[-1] if v else None,
        }

    score_cal = {
        "hit_recalled": dist([r for r in out_rows if r["kind"] == "hit" and r["dense"] > 0]),
        "hit_missed": dist([r for r in out_rows if r["kind"] == "hit" and r["dense"] == 0]),
        "no_result": dist([r for r in out_rows if r["kind"] != "hit"]),
    }

    out = {
        "variants": {k: rep(k) for k in ("dense", "bm25", "rrf2", "rrf3")},
        "by_qtype": by_qt,
        "dense_top1_score": score_cal,
        "latency_ms": {k: {"p50": pct(v, 0.5), "p95": pct(v, 0.95)} for k, v in lat.items()},
        "rows": out_rows,
    }
    print(json.dumps(out, ensure_ascii=False, indent=1), flush=True)
    Path(str(args.db) + ".hybrid.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
