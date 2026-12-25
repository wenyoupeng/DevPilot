"""Per-company bounded SQLite FTS5 retrieval with Chinese tokens and source excerpts."""

import hashlib
import json
import re
import sqlite3


def tokens(text):
    out = []
    for chunk in re.findall(r"[\u3400-\u9fff]+|[A-Za-z0-9_./-]+", text):
        if re.match(r"[\u3400-\u9fff]", chunk):
            out.extend(chunk)
            out.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            out.append(chunk.casefold())
            out.extend(
                x.casefold() for x in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z][a-z]|\b)|\d+", chunk)
            )
    return list(dict.fromkeys(out))


DEPRECATED_STATUSES = {"已废止", "已废弃", "deprecated", "superseded"}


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


def _score_candidate(name, rank, db, seen, project, doc_type, terms, content_terms, query, cfg):
    # Never return stale/deleted data from an incomplete index refresh.
    if name not in seen:
        return None
    shared = name.startswith("共享知识/")
    if project and not (name.startswith("项目/" + project + "/") or shared):
        return None
    if doc_type == "case" and "/故障案例/" not in name:
        return None
    if doc_type == "requirement" and "/需求规格/" not in name:
        return None
    if doc_type == "project" and not name.endswith("/项目说明.md"):
        return None
    if doc_type == "shared" and not shared:
        return None
    sha, text = db.execute("SELECT sha,content FROM docs WHERE path=?", (name,)).fetchone()
    lines = text.splitlines()
    strength = []
    for i, line in enumerate(lines):
        strength.append(
            (
                sum(1 for t in terms if t in line.casefold())
                + (10 if query.casefold() in line.casefold() else 0),
                i,
            )
        )
    _, index = max(strength, default=(0, 0))
    start = max(0, index - 1)
    end = min(len(lines), index + 3)
    meta = _metadata_region(text)
    status = re.search(r"^status:\s*(.+)$", meta, re.M)
    verified = bool(status and status[1].strip() in {"已解决", "resolved", "verified"})
    deprecated = _is_deprecated(status[1] if status else "")
    if deprecated and not cfg.get("include_deprecated"):
        # cfg 是 search() 每次调用新建的合并字典，可安全用作调用级计数通道。
        cfg["deprecated_dropped"] = cfg.get("deprecated_dropped", 0) + 1
        return None
    superseded_match = re.search(r"^superseded_by:\s*(.+)$", meta, re.M)
    applies_match = re.search(r"^applies_to:\s*(.+)$", meta, re.M)
    valid_match = re.search(r"^valid_until:\s*(.+)$", meta, re.M)
    title_hit = query.casefold() in name.casefold()
    haystack = (name + " " + text).casefold()
    coverage = (
        sum(1 for t in content_terms if t in haystack) / len(content_terms)
        if content_terms
        else 1.0
    )
    ident_hits = sum(
        1
        for t in content_terms
        if not re.match("[㐀-鿿]", t) and len(t) >= 3 and t in name.casefold()
    )
    score = (
        -rank
        + (cfg["title_bonus"] if title_hit else 0)
        + (cfg["resolved_bonus"] if verified else 0)
        + cfg["coverage_weight"] * coverage
        + cfg["identifier_bonus"] * min(ident_hits, 3)
    )
    # 词法路径与混合路径共用结构感知摘录和目录：降级不该意味着退回腰斩表格的旧行为。
    from devpilot.knowledge.retrieval import doc_outline, structural_excerpt

    excerpt, ex_start, ex_end, ex_truncated, ex_kinds = structural_excerpt(
        lines, start + 1, end, hit_line=index + 1
    )
    return {
        "coverage": round(coverage, 3),
        "path": name,
        "line": index + 1,  # 命中行语义独立于摘录覆盖范围
        "start_line": ex_start,
        "end_line": ex_end,
        "excerpt": excerpt,
        "truncated_excerpt": ex_truncated,
        "unit_types": ex_kinds,
        "outline": doc_outline(lines),
        "sha256": sha,
        "score": round(score, 6),
        "status": status[1] if status else "未标记",
        "deprecated": deprecated,
        "superseded_by": superseded_match[1].strip() if superseded_match else "",
        "applies_to": applies_match[1].strip() if applies_match else "",
        "valid_until": valid_match[1].strip() if valid_match else "",
        "matched_terms": [t for t in terms if t in (name + " " + text).casefold()][:12],
        "reason": "标题匹配" if title_hit else "全文相关性匹配",
        "verified": verified,
    }


def _doc_filters(project, doc_type, filters, params):
    if project:
        prefix = "项目/" + project + "/"
        filters.append("(substr(path,1,?)=? OR substr(path,1,5)=?)")
        params.extend([len(prefix), prefix, "共享知识/"])
    if doc_type == "case":
        filters.append("instr(path,?)>0")
        params.append("/故障案例/")
    elif doc_type == "requirement":
        filters.append("instr(path,?)>0")
        params.append("/需求规格/")
    elif doc_type == "project":
        filters.append("substr(path,-8)=?")
        params.append("/项目说明.md")
    elif doc_type == "shared":
        filters.append("substr(path,1,5)=?")
        params.append("共享知识/")


def _sync_index(db, kb):
    scan = {}
    seen = set()
    total = 0
    incomplete = False
    with db:
        for name in kb._notes(scan_state=scan):
            try:
                raw = kb.raw(name)
            except (OSError, ValueError):
                incomplete = True
                continue
            total += len(raw)
            if total > 20 * 1024 * 1024:
                incomplete = True
                break
            seen.add(name)
            digest = hashlib.sha256(raw).hexdigest()
            old = db.execute("SELECT sha FROM docs WHERE path=?", (name,)).fetchone()
            if old and old[0] == digest:
                continue
            text = raw.decode("utf-8-sig")
            title = name + " " + "\n".join(re.findall(r"^#{1,3} .+", text, re.M))
            db.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?)", (name, digest, text))
            db.execute("DELETE FROM terms WHERE path=?", (name,))
            db.execute(
                "INSERT INTO terms VALUES(?,?,?)",
                (name, " ".join(tokens(title)), " ".join(tokens(text))),
            )
        incomplete = incomplete or bool(scan.get("incomplete"))
        if not incomplete:
            for (old,) in db.execute("SELECT path FROM docs").fetchall():
                if old not in seen:
                    db.execute("DELETE FROM docs WHERE path=?", (old,))
                    db.execute("DELETE FROM terms WHERE path=?", (old,))
    return seen, incomplete


def search(kb, query, limit=None, project="", doc_type="", cfg=None):
    from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS

    cfg = dict(RETRIEVAL_DEFAULTS, **(cfg or {}))
    limit = limit if limit else cfg["top_k"]
    if not isinstance(query, str) or not query.strip() or len(query) > 500 or not 1 <= limit <= 30:
        raise ValueError("搜索限1–500字，返回1–30项")
    if project:
        from devpilot.knowledge.tenants import segment

        segment(project)
    if doc_type not in {"", "case", "project", "requirement", "shared"}:
        raise ValueError("无效文档类型")
    scope = None if kb.allowed_projects is None else [sorted(kb.allowed_projects), kb.shared_read]
    path = kb.state / (
        "search-"
        + hashlib.sha256(json.dumps([str(kb.root), scope]).encode()).hexdigest()[:16]
        + ".sqlite3"
    )
    db = sqlite3.connect(path, timeout=5)
    try:
        db.executescript(
            "CREATE TABLE IF NOT EXISTS docs(path TEXT PRIMARY KEY,sha TEXT,content TEXT);CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(path UNINDEXED,title,body);"
        )
        seen, incomplete = _sync_index(db, kb)
        terms = tokens(query)[:40]
        if not terms:
            return {
                "matches": [],
                "scanned_notes": len(seen),
                "bounded_search": True,
                "incomplete": incomplete,
            }
        # Single characters match almost everything; rank on meaningful terms and
        # drop candidates sharing too few of them (see coverage floor below).
        content_terms = [t for t in terms if len(t) >= 2]
        match_terms = content_terms or terms
        expression = " OR ".join('"' + t.replace('"', '""') + '"' for t in match_terms)
        filters = ["terms MATCH ?"]
        params = [expression]
        _doc_filters(project, doc_type, filters, params)
        # bm25() column weights must be numeric literals, not bound parameters.
        tw, bw = float(cfg["bm25_title_weight"]), float(cfg["bm25_body_weight"])
        candidates = db.execute(
            f"SELECT path,bm25(terms,0,{tw},{bw}) FROM terms WHERE "
            + " AND ".join(filters)
            + f" ORDER BY bm25(terms,0,{tw},{bw}) LIMIT ?",
            [*params, cfg["lexical_candidates"]],
        ).fetchall()
        matches = []
        matches = []
        for name, rank in candidates:
            scored = _score_candidate(
                name, rank, db, seen, project, doc_type, terms, content_terms, query, cfg
            )
            if scored is not None:
                matches.append(scored)
        # Unrelated queries must not return noise: keep only candidates covering
        # enough of the meaningful query terms.
        if content_terms:
            matches = [m for m in matches if m["coverage"] >= cfg["coverage_floor"]]
        matches.sort(key=lambda row: (-row["score"], row["path"]))
        # 词法降级没有账本：用文件 mtime 作为发布时间近似值，语义在 notice 中说明。
        for m in matches[:limit]:
            try:
                target = kb.root.joinpath(*m["path"].split("/"))
                if target.is_file() and not target.is_symlink():
                    m["published_at"] = target.stat().st_mtime
            except (OSError, ValueError):
                pass
        return {
            "matches": matches[:limit],
            "deprecated_dropped": cfg.get("deprecated_dropped", 0),
            "scanned_notes": len(seen),
            "bounded_search": True,
            "incomplete": incomplete,
            "notice": "分数表示检索相关性，不是答案置信度；请读取原文核实，并留意 published_at 时间戳判断新旧。",
        }
    finally:
        db.close()
