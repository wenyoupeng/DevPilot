"""第 3 阶段隔离 spike：Milvus Lite + Bailian text-embedding-v4 混合检索可行性验证。

不接触生产服务：Milvus Lite 用本地文件库，dense 走百炼 OpenAI 兼容端点，
lexical 复用 /opt/devpilot 的 retrieve()，RRF 在脚本内合并后统计 R@1/3/5。

用法：
  venv/bin/python spike_milvus_lite.py --kb /var/lib/devpilot/library/acme-travel \
      --set /var/lib/kb-eval/work/sets/检索基准-v3-dev.json --db /var/lib/kb-eval/milvus-spike/spike.db
环境变量：DASHSCOPE_API_KEY（从 work/.env 注入）
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, "/opt/devpilot")

EMB_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
EMB_MODEL = "text-embedding-v4"
DIM = 1024
CJK = re.compile(r"[一-鿿]")
META_LINE = re.compile(r"^(status|title|type|project|created|updated|standard type)\s*:", re.I)


def is_meta(q):
    q = q.strip()
    return (
        len(q) < 8
        or META_LINE.match(q)
        or q.startswith(("!", "#", "|", ">", "`", ":", "---"))
        or "![" in q
    )


def paragraphs(text):
    out, buf, start = [], [], 0
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip():
            if not buf:
                start = i
            buf.append(line)
        elif buf:
            out.append((start, "\n".join(buf)))
            buf = []
    if buf:
        out.append((start, "\n".join(buf)))
    good = []
    for s, seg in out:
        seg_lines = [line for line in seg.splitlines() if line.strip() and not is_meta(line)]
        body = "\n".join(seg_lines).strip()
        if 40 <= len(body) <= 600 and CJK.search(body):
            good.append((s, body, s + len(seg_lines) - 1))
    return good


def collect_chunks(root):
    chunks = []
    skip = {"00-知识库首页.md"}
    for f in sorted(Path(root).rglob("*.md")):
        if f.name in skip or f.is_symlink():
            continue
        try:
            text = f.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            continue
        rel = f.relative_to(root).as_posix()
        for s, body, e in paragraphs(text):
            chunks.append({"path": rel, "start": s, "end": e, "text": f"{f.stem}\n{body}"})
    return chunks


def embed(texts, key):
    req = Request(
        EMB_URL,
        method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        data=json.dumps(
            {"model": EMB_MODEL, "input": texts, "dimensions": DIM, "encoding_format": "float"}
        ).encode(),
    )
    with urlopen(req, timeout=120) as r:
        data = json.loads(r.read())
    return [d["embedding"] for d in sorted(data["data"], key=lambda x: x["index"])]


def embed_all(texts, key, batch=10):
    vecs = []
    for i in range(0, len(texts), batch):
        vecs.extend(embed(texts[i : i + batch], key))
        if i % (batch * 10) == 0:
            print(f"  embed {i + len(texts[i : i + batch])}/{len(texts)}", flush=True)
    return vecs


def doc_ranks(hits, n=10):
    """collapse chunk hits to doc paths, keep best rank"""
    seen, out = set(), []
    for h in hits:
        p = h["path"]
        if p not in seen:
            seen.add(p)
            out.append(p)
        if len(out) >= n:
            break
    return out


def rrf(lists, k=60):
    score = {}
    for lst in lists:
        for rank, p in enumerate(lst, 1):
            score[p] = score.get(p, 0.0) + 1.0 / (k + rank)
    return [p for p, _ in sorted(score.items(), key=lambda kv: -kv[1])]


def rank_of(lst, path):
    return lst.index(path) + 1 if path in lst else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True, type=Path)
    ap.add_argument("--set", required=True, type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--src", default="/opt/devpilot")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题（调试用）")
    args = ap.parse_args()

    key = os.environ.get("DASHSCOPE_API_KEY", "")
    assert key, "需要 DASHSCOPE_API_KEY"
    os.environ.setdefault("KB_STATE", "/tmp/kb-spike-state")

    from pymilvus import MilvusClient

    from devpilot.knowledge.core import Knowledge

    chunks = collect_chunks(args.kb)
    print(f"分块 {len(chunks)} 段 / {len({c['path'] for c in chunks})} 篇", flush=True)

    if args.db.exists():
        args.db.unlink()
    client = MilvusClient(str(args.db))
    client.create_collection(collection_name="chunks", dimension=DIM)
    vecs = embed_all([c["text"] for c in chunks], key)
    client.insert(
        "chunks",
        [
            {"id": i, "vector": vecs[i], "path": c["path"], "start": c["start"], "end": c["end"]}
            for i, c in enumerate(chunks)
        ],
    )
    print("Milvus Lite 建库完成", flush=True)

    kb = Knowledge(str(args.kb), os.environ["KB_STATE"])
    cases = json.loads(args.set.read_text(encoding="utf-8"))
    if args.limit:
        cases = cases[: args.limit]

    rows, lat = [], []
    for i, case in enumerate(cases):
        t0 = time.time()
        qv = embed([case["query"]], key)[0]
        dense = client.search("chunks", data=[qv], limit=10, output_fields=["path"])[0]
        d_docs = doc_ranks([{"path": h["entity"]["path"]} for h in dense])
        lex = kb.search(case["query"], limit=10)
        l_docs = [m["path"] for m in lex.get("matches", [])][:10]
        merged = rrf([d_docs, l_docs])[:10]
        lat.append((time.time() - t0) * 1000)
        exp = case.get("expected_path", "")
        rows.append(
            {
                "id": case["id"],
                "qtype": case.get("qtype", ""),
                "kind": case["kind"],
                "dense_rank": rank_of(d_docs, exp) if exp else 0,
                "lex_rank": rank_of(l_docs, exp) if exp else 0,
                "rrf_rank": rank_of(merged, exp) if exp else 0,
                "dense_ret": len(d_docs),
                "lex_ret": len(l_docs),
            }
        )
        if (i + 1) % 20 == 0:
            print(f"  eval {i + 1}/{len(cases)}", flush=True)

    def rep(rows, key, kind="hit"):
        sub = [r for r in rows if r["kind"] == kind]
        if kind == "hit":
            return {
                "n": len(sub),
                "r@1": round(sum(1 for r in sub if 0 < r[key] <= 1) / max(1, len(sub)), 3),
                "r@3": round(sum(1 for r in sub if 0 < r[key] <= 3) / max(1, len(sub)), 3),
                "r@5": round(sum(1 for r in sub if 0 < r[key] <= 5) / max(1, len(sub)), 3),
            }
        return {
            "n": len(sub),
            "empty": round(
                sum(1 for r in sub if r["dense_ret"] + r["lex_ret"] == 0) / max(1, len(sub)), 3
            ),
        }

    out = {
        "dense": rep(rows, "dense_rank"),
        "lex": rep(rows, "lex_rank"),
        "rrf": rep(rows, "rrf_rank"),
        "neg": {"dense+lex empty": rep(rows, "", "no_result")},
        "by_qtype": {},
        "latency_ms": {"p50": sorted(lat)[len(lat) // 2], "p95": sorted(lat)[int(len(lat) * 0.95)]},
    }
    for qt in sorted({r["qtype"] for r in rows if r["kind"] == "hit"}):
        sub = [r for r in rows if r["qtype"] == qt]
        out["by_qtype"][qt] = {
            "n": len(sub),
            "dense_r@1": rep(sub, "dense_rank")["r@1"],
            "rrf_r@1": rep(sub, "rrf_rank")["r@1"],
            "rrf_r@3": rep(sub, "rrf_rank")["r@3"],
        }
    out["rows"] = rows
    print(json.dumps(out, ensure_ascii=False, indent=1))
    Path(str(args.db) + ".result.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
