"""Read bounded original Markdown sections behind the shared retrieval entry."""

import hashlib

from devpilot.knowledge.chunking import _headings, frontmatter


def source_versions(kb, sources):
    """Recheck original revisions inside the authorized knowledge owner process."""
    changed = []
    for source in sources:
        try:
            changed.append(hashlib.sha256(kb.raw(source["path"])).hexdigest() != source["sha256"])
        except (OSError, ValueError):
            changed.append(True)
    return changed


def section_bounds(lines, start, end):
    """Expand a hit to its enclosing section; all offsets are original line numbers."""
    _, body = frontmatter("\n".join(lines))
    headings = _headings(lines, body)
    preceding = [(i, level) for i, (level, _) in headings.items() if i < start]
    if not preceding:
        return body + 1, next((i for i in headings if i >= end), len(lines))
    anchor, level = preceding[-1]
    stop = next(
        (i for i, (depth, _) in headings.items() if i > anchor and depth <= level), len(lines)
    )
    return anchor + 1, max(end, stop)


def _clip_lines(lines, first, last, used):
    clipped, consumed = [], 0
    for number in range(first, last + 1):
        part = f"{number}: {lines[number - 1][:1500]}"
        size = len(part) + bool(clipped)
        if consumed + size > 26000 or used + consumed + size > 120000:
            break
        clipped.append(part)
        consumed += size
    return clipped, consumed


def _section_window(lines, raw, start, end):
    first, last = (
        (1, len(lines))
        if len(raw.decode("utf-8-sig")) <= 26000
        else section_bounds(lines, start, end)
    )
    section_first = first
    # Keep the actual hit even when it is deep inside a very large section.
    if sum(len(x) + 12 for x in lines[first - 1 : last]) > 26000:
        first = max(first, start - 20)
        while (
            first < start
            and sum(min(len(x), 1500) + 12 for x in lines[first - 1 : start - 1]) > 6000
        ):
            first += 1
    return first, last, section_first


def retrieve_context(kb, query, config):
    result = kb.search(query, limit=config["qa_evidence_chunks"], config=config)
    sources, used, skipped = [], 0, []
    bounded = bool(result.get("incomplete"))
    for hit in result["matches"]:
        try:
            raw = kb.raw(hit["path"])
        except (OSError, ValueError):
            skipped.append(hit["path"])
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest != hit["sha256"]:
            skipped.append(hit["path"])
            continue
        lines = raw.decode("utf-8-sig").splitlines()
        if not lines:
            continue
        start, end = hit["start_line"], hit["end_line"]
        if not 1 <= start <= end <= len(lines):
            skipped.append(hit["path"])
            continue
        # Lexical excerpts include neighboring lines; their actual hit is `line`.
        # Do not use that display excerpt to pull unrelated adjacent sections in.
        if result["retrieval_mode"] in {"lexical", "fallback_lexical"}:
            start = end = hit.get("line", start)
        # Small parent documents carry context across headings (for example a
        # project's purpose, architecture and delivery rules). Keep them intact;
        # large documents still expand just the matching section.
        first, last, section_first = _section_window(lines, raw, start, end)
        clipped, consumed = _clip_lines(lines, first, last, used)
        actual_end = first + len(clipped) - 1
        if not clipped or actual_end < start:
            bounded = True
            continue
        used += consumed
        truncated = (
            first > section_first
            or actual_end < last
            or any(len(x) > 1500 for x in lines[first - 1 : actual_end])
        )
        bounded |= truncated
        sources.append(
            {
                "source_id": len(sources),
                "path": hit["path"],
                "sha256": digest,
                "start_line": first,
                "end_line": actual_end,
                "total_lines": len(lines),
                "included_lines": len(clipped),
                "truncated": truncated,
                "text": "\n".join(clipped),
            }
        )
    # 命中列表已按检索/精排分数排序；top-1 放在检索元数据里，不送给模型，避免干扰作答。
    matches = result.get("matches") or []
    top = matches[0] if matches else {}
    # 同时记下 top-1 分数的量纲：rerank=精排分，rrf=混合检索融合分，lexical=词法 BM25 分。
    # 置信度阈值只在标定时用的量纲上有效，下游据此决定要不要比阈值。
    if not top:
        kind = None
    elif top.get("score_kind"):
        kind = top["score_kind"]
    elif result["retrieval_mode"] in {"lexical", "fallback_lexical"}:
        kind = "lexical"
    else:
        kind = "unknown"
    retrieval = dict(result["retrieval"], top1_score=top.get("score"), top1_score_kind=kind)
    return {
        "sources": sources,
        "bounded": bounded or bool(skipped),
        "skipped_sources": skipped,
        "scanned_notes": result.get("scanned_notes", 0),
        "retrieval_mode": result["retrieval_mode"],
        "retrieval": retrieval,
    }
