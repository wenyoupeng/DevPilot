"""Unified retrieval entry: one algorithm behind MCP, web and review search.

Phase 1 exposes the lexical FTS5/BM25 engine with tunable weights; later
phases plug Milvus hybrid recall and rerank in behind retrieve() without
changing caller contracts. Per-company settings live in the DevPilot state
store (KB_STATE), editable only by platform administrators.
"""

import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path

from devpilot.config import data_path

RETRIEVAL_DEFAULTS = {
    "mode": "lexical",
    "lexical_candidates": 300,
    "top_k": 10,
    "coverage_floor": 0.5,
    "title_bonus": 5.0,
    "identifier_bonus": 2.0,
    "resolved_bonus": 0.2,
    "bm25_title_weight": 5.0,
    "bm25_body_weight": 1.0,
    "coverage_weight": 3.0,
    "dense_candidates": 50,
    "bm25_candidates": 50,
    "fusion": "rrf",
    "rrf_k": 60,
    "dense_min_similarity": 0.4,
    "rerank_enabled": False,
    "rerank_candidates": 30,
    "rerank_min_score": 0.5,
    "embedding_timeout_s": 3.0,
    "rerank_timeout_s": 3.0,
    "qa_evidence_chunks": 8,
    "bm25_k1": 1.2,
    "bm25_b": 0.75,
    "include_deprecated": False,
}
_MODES = {"lexical", "hybrid", "hybrid_rerank"}
_BOUNDS = {
    "lexical_candidates": (50, 1000, int),
    "top_k": (1, 30, int),
    "coverage_floor": (0.0, 1.0, float),
    "title_bonus": (0.0, 20.0, float),
    "identifier_bonus": (0.0, 10.0, float),
    "resolved_bonus": (0.0, 5.0, float),
    "bm25_title_weight": (0.0, 20.0, float),
    "bm25_body_weight": (0.0, 10.0, float),
    "coverage_weight": (0.0, 10.0, float),
    "dense_candidates": (10, 200, int),
    "bm25_candidates": (10, 300, int),
    "rrf_k": (1, 200, int),
    "dense_min_similarity": (0.0, 1.0, float),
    "rerank_candidates": (5, 100, int),
    "rerank_min_score": (0.0, 1.0, float),
    "embedding_timeout_s": (1.0, 10.0, float),
    "rerank_timeout_s": (1.0, 10.0, float),
    "qa_evidence_chunks": (1, 20, int),
    "bm25_k1": (0.5, 3.0, float),
    "bm25_b": (0.0, 1.0, float),
}
_FUSIONS = {"rrf", "weighted"}


def retrieval_settings(value):
    """Validate a full retrieval config; unknown keys are rejected."""
    if not isinstance(value, dict) or set(value) - set(RETRIEVAL_DEFAULTS):
        raise ValueError("无效检索设置")
    result = dict(RETRIEVAL_DEFAULTS, **value)
    if result["mode"] not in _MODES or result["fusion"] not in _FUSIONS:
        raise ValueError("无效检索模式")
    if not isinstance(result["rerank_enabled"], bool) or not isinstance(
        result["include_deprecated"], bool
    ):
        raise ValueError("检索参数超出允许范围")
    for key, (low, high, kind) in _BOUNDS.items():
        item = result[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not low <= item <= high:
            raise ValueError("检索参数超出允许范围")
        if kind is int and not float(item).is_integer():
            raise ValueError("检索参数超出允许范围")
        result[key] = kind(item)
    return result


def retrieval_revision(company, config):
    return hashlib.sha256(
        json.dumps([company, config], sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _merged(value):
    """Defaults plus any known stored keys; forward-compatible on read."""
    return retrieval_settings({k: v for k, v in (value or {}).items() if k in RETRIEVAL_DEFAULTS})


def _store_path():
    return Path(os.environ.get("KB_STATE", "/var/lib/devpilot")) / "settings.sqlite3"


def _connect():
    db = sqlite3.connect(_store_path(), timeout=5)
    db.execute(
        "CREATE TABLE IF NOT EXISTS company_retrieval("
        "company TEXT PRIMARY KEY, value TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0)"
    )
    return db


def _migrate_legacy(db, company):
    """One-shot import from the jobs-queue store; returns (value, revision) or None."""
    jobs_db = (
        Path(data_path("AI_QUEUE", "/var/lib/devpilot/ai-queue", "/var/lib/kb-ai-queue"))
        / "jobs.sqlite3"
    )
    try:
        old = sqlite3.connect(f"file:{jobs_db}?mode=ro", uri=True, timeout=3)
        try:
            row = old.execute(
                "SELECT value FROM company_retrieval WHERE company=?", (company,)
            ).fetchone()
        finally:
            old.close()
    except (OSError, sqlite3.Error):
        return None
    if not row:
        return None
    merged = _merged(json.loads(row[0]))
    value = json.dumps(merged, ensure_ascii=False)
    db.execute("INSERT INTO company_retrieval VALUES(?,?,1)", (company, value))
    return value, 1


def load_config(company):
    """Per-company retrieval config; lookup failures fall back to defaults, never raise."""
    try:
        db = _connect()
        try:
            row = db.execute(
                "SELECT value,revision FROM company_retrieval WHERE company=?", (company,)
            ).fetchone()
            if not row:
                row = _migrate_legacy(db, company)
        finally:
            db.close()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning(
            "检索配置读取失败，回退默认配置 company=%s err=%s", company, exc
        )
        return {"retrieval": dict(RETRIEVAL_DEFAULTS), "revision": ""}
    stored = json.loads(row[0]) if row else {}
    merged = _merged(stored)
    return {"retrieval": merged, "revision": retrieval_revision(company, merged) if row else ""}


def save_config(company, value, expected_revision):
    """Atomic optimistic update: BEGIN IMMEDIATE serializes writers; stale revisions rejected."""
    merged = retrieval_settings(value)
    db = _connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT value,revision FROM company_retrieval WHERE company=?", (company,)
        ).fetchone()
        if not row:
            row = _migrate_legacy(db, company)
        stored = _merged(json.loads(row[0])) if row else dict(RETRIEVAL_DEFAULTS)
        if row and expected_revision != retrieval_revision(company, stored):
            raise ValueError("检索配置已被修改，请刷新页面后重试")
        next_rev = (row[1] if row else 0) + 1
        db.execute(
            "INSERT INTO company_retrieval VALUES(?,?,?) "
            "ON CONFLICT(company) DO UPDATE SET value=excluded.value,revision=excluded.revision",
            (company, json.dumps(merged, ensure_ascii=False), next_rev),
        )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    return {"retrieval": merged, "revision": retrieval_revision(company, merged)}


def company_config(company):
    """Best-effort per-company config; retrieval must never fail on lookup."""
    return load_config(company)["retrieval"]


def _rrf_merge(leg_hits, k):
    """Fuse chunk-level leg results by rank position; identical math to the
    engine's RRFRanker but keeps per-leg rank attribution for post-processing
    and the debug panel."""
    score, first, legs = {}, {}, {}
    for leg, hits in leg_hits.items():
        for rank, h in enumerate(hits, 1):
            cid = h["chunk_id"]
            score[cid] = score.get(cid, 0.0) + 1.0 / (k + rank)
            first.setdefault(cid, h)
            legs.setdefault(cid, {})[leg] = rank
    order = [c for c, _ in sorted(score.items(), key=lambda kv: -kv[1])]
    return [(first[c], score[c], legs[c]) for c in order]


def _score_fused(fused, content_terms, qcf, dense_only_floor, cfg):
    import re

    scored = []
    for h, rrf, marks in fused[:200]:
        haystack = (h["path"] + " " + h.get("text", "") + " " + h.get("heading", "")).casefold()
        coverage = (
            sum(1 for t in content_terms if t in haystack) / len(content_terms)
            if content_terms
            else 1.0
        )
        ident_hits = sum(
            1
            for t in content_terms
            if not re.match("[一-鿿]", t) and len(t) >= 3 and t in h["path"].casefold()
        )
        only_dense = set(marks) == {"dense"}
        if only_dense and h["distance"] < dense_only_floor:
            continue
        # Bonuses are normalized into "rank units" (one rank-1 RRF contribution).
        # Dividing each weight by its lexical-era default keeps the knobs
        # comparable: a weight of 3.0 means ~3 fused-rank nudges.
        rank_unit = 1.0 / (cfg["rrf_k"] + 1)
        score = rrf + rank_unit * (
            coverage * cfg["coverage_weight"] / 3.0
            + min(ident_hits, 3) * cfg["identifier_bonus"] / 2.0
            + (
                cfg["title_bonus"] / 5.0
                if qcf in h["path"].casefold() or qcf in h.get("heading", "").casefold()
                else 0
            )
            + (
                cfg["resolved_bonus"] / 0.2
                if h.get("status") in {"已解决", "resolved", "verified"}
                else 0
            )
        )
        scored.append(
            {
                "hit": h,
                "score": score,
                "coverage": round(coverage, 3),
                "legs": marks,
                "sim": round(h["distance"], 4) if "dense" in marks else None,
            }
        )
    scored.sort(key=lambda r: (-r["score"], r["hit"]["path"]))
    return scored


DEPRECATED_STATUSES = {"已废止", "已废弃", "deprecated", "superseded"}

EXCERPT_CAP = 900
EXCERPT_UNIT_CAP = 1600
OUTLINE_LIMIT = 40


def _unit_spans(lines):
    """扫描原子结构单元(代码围栏/表格)的行范围，返回 0-based 半开区间列表。

    与 chunking._units 同一套判定规则：围栏以 ``` 或 ~~~ 成对界定，
    表格是连续的 | 开头行。检索侧重新扫描而不是依赖入库账本，因为摘录
    永远以磁盘原文为准，原文才是结构的事实源。
    """
    from devpilot.knowledge.chunking import FENCE

    spans = []
    i, n = 0, len(lines)
    while i < n:
        s = lines[i].strip()
        if FENCE.match(s):
            j = i + 1
            while j < n and not FENCE.match(lines[j].strip()):
                j += 1
            j = min(n, j + 1)
            spans.append((i, j, "fence"))
            i = j
            continue
        if s.startswith("|"):
            j = i + 1
            while j < n and lines[j].strip().startswith("|"):
                j += 1
            spans.append((i, j, "table"))
            i = j
            continue
        i += 1
    return spans


def _align_window(spans, lo, hi, hit0):
    """把摘录窗口与原子单元对齐：命中在单元内则扩展覆盖整单元，
    命中在单元外则修剪掉窗口两端被部分覆盖的单元。迭代到不动点。
    hit0 为 None（chunk 命中）时一律按重叠扩展。返回 (lo, hi, kinds)。"""
    kinds = set()
    for _pass in range(4):  # 扩展可能牵连出新单元，4 次足够收敛
        changed = False
        for us, ue, kind in spans:
            if us >= hi or ue <= lo:
                continue
            inside = hit0 is None or us <= hit0 < ue
            fully_covered = us >= lo and ue <= hi
            if fully_covered:
                # 完整落在窗口内的单元无论命中与否都计类型——否则混合内容会
                # 走段落 900 字路径，把这张完整的表静默腰斩还标未截断。
                kinds.add(kind)
                continue
            if inside:
                if us < lo:
                    lo, changed = us, True
                if ue > hi:
                    hi, changed = ue, True
                kinds.add(kind)
            else:
                if us < lo < ue:
                    lo, changed = ue, True
                if us < hi < ue:
                    hi, changed = us, True
        if not changed:
            break
    return lo, hi, kinds


def structural_excerpt(lines, start, end, hit_line=None):
    """按结构单元边界组装摘录，start/end 为 1-based（end 语义同切片上界）。

    命中行落在围栏或表格内时扩展到完整单元：半截表格的误导性大于没有，
    单元不可分割。扩展只认"命中在单元内"——窗口边缘 merely 蹭到单元的
    闭合标记不会吞进整个长块；命中不在单元内时，窗口两端被部分覆盖的
    单元直接修剪掉，宁可少给也不多给半截。单元超过 EXCERPT_UNIT_CAP 时
    返回头部样例并标注精读行号，绝不静默截断。普通段落没有强边界，
    维持按行截取加 900 字封顶。hit_line 缺省时（chunk 命中）按窗口重叠
    判定。返回 (excerpt, out_start, out_end, truncated, kinds)，out_start
    是 excerpt 第一行在原文中的真实行号，调用方必须用它对齐引用。
    """
    lo, hi = start - 1, end
    hit0 = hit_line - 1 if hit_line else None
    lo, hi, kinds = _align_window(_unit_spans(lines), lo, hi, hit0)
    if hi <= lo:  # 极端修剪后为空，退回原始窗口按段落处理
        lo, hi, kinds = start - 1, end, set()
    if not kinds:
        return "\n".join(lines[lo:hi])[:EXCERPT_CAP], lo + 1, hi, False, []
    text = "\n".join(lines[lo:hi])
    truncated = False
    if len(text) > EXCERPT_UNIT_CAP:
        truncated = True
        total = len(text)
        text = text[:EXCERPT_UNIT_CAP] + (
            f"\n…[结构单元共{total}字未完整返回，完整内容见 kb_read 行{lo + 1}-{hi}]"
        )
    return text, lo + 1, hi, truncated, sorted(kinds)


def doc_outline(lines, limit=OUTLINE_LIMIT):
    """提取文档章节目录（行号+标题），跳过围栏内的伪标题。

    目录是跨章节断裂的低成本补偿：命中块返回时附上全文档结构，
    消费方 Agent 自己判断是否需要按行号补读其他章节。
    """
    from devpilot.knowledge.chunking import FENCE, HEADING

    out, fence = [], False
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if FENCE.match(s):
            fence = not fence
            continue
        if fence:
            continue
        m = HEADING.match(s)
        if m:
            out.append({"line": i, "level": len(m.group(1)), "title": m.group(2).strip()[:60]})
        if len(out) >= limit:
            break
    return out


def _metadata_region(text):
    """frontmatter 存在时只在其中提取元数据，避免正文代码示例里的同名字段被误读。

    判定遵循静态站点生成器惯例：首行必须恰为 ---（四连字符 ---- 是
    Markdown 分隔线不是 frontmatter），结束符必须是独占一行的 ---。
    无 frontmatter 的文档维持历史行为（全文首匹配），不破坏存量。
    """
    lines = text.splitlines(keepends=True)

    def is_delimiter(line, allow_end_marker=True):
        # YAML 分隔符必须顶格：strip 会把块标量里合法的缩进 --- 行误判为边界；
        # 起始符只能是 ---（... 是结束符），否则以 ... 开头的正文会被误吞。
        markers = {"---", "..."} if allow_end_marker else {"---"}
        return line == line.lstrip() and line.rstrip() in markers

    if not lines or not is_delimiter(lines[0], allow_end_marker=False):
        return text
    for i in range(1, len(lines)):
        if is_delimiter(lines[i]):
            return "".join(lines[:i])
    return text


def _is_deprecated(status):
    return (status or "").strip().casefold() in {s.casefold() for s in DEPRECATED_STATUSES}


def _filter_fresh_legs(vectors, company, legs):
    fresh = vectors.fresh_doc_shas(company)
    published = vectors.published_chunks(
        company, {h["path"] for hits in legs.values() for h in hits}
    )
    filtered = {
        k: [
            h
            for h in hits
            if fresh.get(h["path"]) == h["doc_sha"]
            and h.get("chunk_id") in published.get(h["path"], ())
        ]
        for k, hits in legs.items()
    }
    return filtered, fresh


def _hybrid(kb, company, query, limit, project, doc_type, cfg):
    """Chunk-level three-leg recall -> RRF -> post-processing -> doc collapse.

    coverage_floor is deliberately NOT applied here: paraphrased queries share
    few literal terms and depend on the dense leg; a literal floor would remove
    exactly the wins hybrid adds. Coverage stays a score boost only."""
    import re
    import time

    from devpilot.knowledge import vectors
    from devpilot.knowledge.search import tokens

    store = vectors.VectorStore.get(company)
    if not store.available():
        raise ValueError("向量索引不可用")
    expr = vectors.filter_expr(kb, project, doc_type)
    timings = {}
    t0 = time.time()
    qv = vectors.embed_query(company, query, cfg["embedding_timeout_s"])
    timings["embed_ms"] = round((time.time() - t0) * 1000, 1)

    t0 = time.time()
    legs = {
        "dense": store.search_leg("dense", [qv], expr, cfg["dense_candidates"]),
        "bm25": store.search_leg("sparse_text", [query], expr, cfg["bm25_candidates"]),
        "ident": store.search_leg("sparse_ident", [query], expr, cfg["bm25_candidates"]),
    }
    timings["legs_ms"] = round((time.time() - t0) * 1000, 1)

    # 严格新鲜度：命中必须属于账本已发布的 chunk_id 集合（账本提交点即发布点）。
    # 仅核对 doc_sha 不够：指纹换代后同 sha 旧块在清理完成前仍留在 Milvus；
    # 账本读取异常向上抛出走降级。
    legs, fresh = _filter_fresh_legs(vectors, company, legs)
    fused = _rrf_merge(legs, cfg["rrf_k"])

    content_terms = [t for t in tokens(query)[:40] if len(t) >= 2]
    qcf = query.casefold()
    dense_only_floor = cfg["dense_min_similarity"]
    scored = _score_fused(fused, content_terms, qcf, dense_only_floor, cfg)

    rerank_state = "off"
    rerank_on = cfg["mode"] == "hybrid_rerank" or cfg["rerank_enabled"]
    if rerank_on and scored:
        cand = scored[: cfg["rerank_candidates"]]
        try:
            key = vectors.rerank_key(company)
            t0 = time.time()
            scores = vectors.rerank_texts(
                key, query, [c["hit"].get("text", "")[:2000] for c in cand], cfg["rerank_timeout_s"]
            )
            timings["rerank_ms"] = round((time.time() - t0) * 1000, 1)
            reranked = [dict(c, rerank=s) for c, s in zip(cand, scores, strict=False)]
            kept = [c for c in reranked if c["rerank"] >= cfg["rerank_min_score"]]
            kept.sort(key=lambda r: (-r["rerank"], r["hit"]["path"]))
            scored = kept + scored[len(cand) :]
            rerank_state = "ok"
        except Exception as exc:
            logging.getLogger(__name__).warning("rerank 异常，按 RRF 顺序返回 err=%s", exc)
            rerank_state = "skipped"

    seen, rows = set(), []
    for c in scored:
        path = c["hit"]["path"]
        if path in seen:
            continue
        seen.add(path)
        rows.append(c)
        if len(rows) >= limit:
            break

    # 并发更新期正常事件：腿查询到读原文之间文档已重发，旧命中丢弃即可。
    matches, stale_dropped, deprecated_dropped = [], 0, 0
    indexed_times = vectors.doc_indexed_times(company)
    include_deprecated = bool(cfg.get("include_deprecated"))
    for c in rows:
        h = c["hit"]
        try:
            raw = kb.raw(h["path"])
        except (OSError, ValueError):
            continue
        doc_sha = hashlib.sha256(raw).hexdigest()
        if doc_sha != h["doc_sha"]:
            stale_dropped += 1
            continue
        text = raw.decode("utf-8-sig")
        lines = text.splitlines()
        start = max(1, min(h["start"], len(lines)))
        end = min(len(lines), max(h["end"], start) + 2)
        meta = _metadata_region(text)
        status = re.search(r"^status:\s*(.+)$", meta, re.M)
        status_value = status[1].strip() if status else "未标记"
        deprecated = _is_deprecated(status_value)
        if deprecated and not include_deprecated:
            deprecated_dropped += 1
            continue
        published = indexed_times.get(h["path"])
        superseded_match = re.search(r"^superseded_by:\s*(.+)$", meta, re.M)
        applies_match = re.search(r"^applies_to:\s*(.+)$", meta, re.M)
        valid_match = re.search(r"^valid_until:\s*(.+)$", meta, re.M)
        excerpt, ex_start, ex_end, ex_truncated, ex_kinds = structural_excerpt(lines, start, end)
        matches.append(
            {
                "coverage": c["coverage"],
                "path": h["path"],
                "line": ex_start,
                "start_line": ex_start,
                "end_line": ex_end,
                "excerpt": excerpt,
                "truncated_excerpt": ex_truncated,
                "unit_types": ex_kinds,
                "outline": doc_outline(lines),
                "sha256": doc_sha,
                "score": round(c.get("rerank", c["score"]), 6),
                # 分数量纲：精排分（0~1 相关性）和 RRF 融合分（约 0.03）不能互相比较。
                "score_kind": "rerank" if c.get("rerank") is not None else "rrf",
                "status": status_value,
                "deprecated": deprecated,
                "superseded_by": superseded_match[1].strip() if superseded_match else "",
                "applies_to": applies_match[1].strip() if applies_match else "",
                "valid_until": valid_match[1].strip() if valid_match else "",
                "published_at": published,
                "matched_terms": [
                    t
                    for t in content_terms
                    if t in (h["path"] + " " + h.get("text", "")).casefold()
                ][:12],
                "reason": "精排命中" if c.get("rerank") is not None else "混合检索命中",
                "verified": bool(
                    status and status[1].strip() in {"已解决", "resolved", "verified"}
                ),
                "legs": c["legs"],
                "similarity": c["sim"],
            }
        )
    return {
        "matches": matches,
        "scanned_notes": len(fresh),
        "bounded_search": True,
        "stale_dropped": stale_dropped,
        "deprecated_dropped": deprecated_dropped,
        "incomplete": False,
        "timings": timings,
        "rerank": rerank_state,
        "notice": "分数表示检索相关性，不是答案置信度；请读取原文核实，并留意 published_at 时间戳判断新旧。",
    }


def retrieve(kb, query, limit=None, project="", doc_type="", config=None):
    cfg = _merged(config)
    limit = limit if limit else cfg["top_k"]
    if not isinstance(query, str) or not query.strip() or len(query) > 500 or not 1 <= limit <= 30:
        raise ValueError("搜索限1–500字，返回1–30项")
    company = getattr(kb, "company", "") or Path(kb.root).name
    result = None
    if cfg["mode"] in ("hybrid", "hybrid_rerank"):
        try:
            result = _hybrid(kb, company, query, limit, project, doc_type, cfg)
            mode = cfg["mode"]
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "混合检索异常，降级词法检索 company=%s err=%s", company, exc
            )
            result = None
            mode = "fallback_lexical"
    if result is None:
        from devpilot.knowledge.search import search

        result = search(kb, query, limit, project, doc_type, cfg)
        mode = "lexical" if cfg["mode"] == "lexical" else "fallback_lexical"
    result["retrieval"] = {
        "mode": cfg["mode"],
        "candidates": cfg["lexical_candidates"],
        "coverage_floor": cfg["coverage_floor"],
        "matched": len(result["matches"]),
        "config_revision": retrieval_revision(company, cfg)[:16],
    }
    result["retrieval_mode"] = mode
    return result
