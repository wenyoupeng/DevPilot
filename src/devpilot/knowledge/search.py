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
        # bm25() column weights must be numeric literals, not bound parameters.
        tw, bw = float(cfg["bm25_title_weight"]), float(cfg["bm25_body_weight"])
        candidates = db.execute(
            f"SELECT path,bm25(terms,0,{tw},{bw}) FROM terms WHERE "
            + " AND ".join(filters)
            + f" ORDER BY bm25(terms,0,{tw},{bw}) LIMIT ?",
            params + [cfg["lexical_candidates"]],
        ).fetchall()
        matches = []
        for name, rank in candidates:
            # Never return stale/deleted data from an incomplete index refresh.
            if name not in seen:
                continue
            shared = name.startswith("共享知识/")
            if project and not (name.startswith("项目/" + project + "/") or shared):
                continue
            if doc_type == "case" and "/故障案例/" not in name:
                continue
            if doc_type == "requirement" and "/需求规格/" not in name:
                continue
            if doc_type == "project" and not name.endswith("/项目说明.md"):
                continue
            if doc_type == "shared" and not shared:
                continue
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
            status = re.search(r"^status:\s*(.+)$", text, re.M)
            verified = bool(status and status[1].strip() in {"已解决", "resolved", "verified"})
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
                if not re.match("[\u3400-\u9fff]", t) and len(t) >= 3 and t in name.casefold()
            )
            score = (
                -rank
                + (cfg["title_bonus"] if title_hit else 0)
                + (cfg["resolved_bonus"] if verified else 0)
                + cfg["coverage_weight"] * coverage
                + cfg["identifier_bonus"] * min(ident_hits, 3)
            )
            matches.append(
                {
                    "coverage": round(coverage, 3),
                    "path": name,
                    "line": index + 1,
                    "start_line": start + 1,
                    "end_line": end,
                    "excerpt": "\n".join(lines[start:end])[:900],
                    "sha256": sha,
                    "score": round(score, 6),
                    "status": status[1] if status else "未标记",
                    "matched_terms": [t for t in terms if t in (name + " " + text).casefold()][:12],
                    "reason": "标题匹配" if title_hit else "全文相关性匹配",
                    "verified": verified,
                }
            )
        # Unrelated queries must not return noise: keep only candidates covering
        # enough of the meaningful query terms.
        if content_terms:
            matches = [m for m in matches if m["coverage"] >= cfg["coverage_floor"]]
        matches.sort(key=lambda row: (-row["score"], row["path"]))
        return {
            "matches": matches[:limit],
            "scanned_notes": len(seen),
            "bounded_search": True,
            "incomplete": incomplete,
            "notice": "分数表示检索相关性，不是答案置信度；请读取原文核实。",
        }
    finally:
        db.close()
