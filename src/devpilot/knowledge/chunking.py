"""Markdown chunking strategies for the hybrid index (retrieval plan section 6).

Frontmatter is parsed as metadata and never embedded. The primary split is H2;
sections over 800 characters are split again on H3, then packed by paragraphs.
Code fences and tables stay atomic unless they exceed hard limits, where they
are split line-wise with the fence marker or table header repeated. Embed text
carries the heading chain "文档标题 > H2 > H3"; image lines and link-only lines
are excluded from the embedded text, while line ranges always refer to the
original file. Documents yielding no valid chunk return an empty list — they
are reported by the indexer, never silently dropped (content governance owns
the fix, per owner decision 2026-11-10).
"""

import re
from pathlib import Path

FENCE = re.compile(r"^(```|~~~)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
IMAGE_LINE = re.compile(r"^\s*!\[[^\]]*\]\([^)]*\)\s*$")
LINK_ONLY = re.compile(r"^\s*(?:\[[^\]]*\]\([^)]*\)|<?https?://\S+>?)\s*$")
RULE_LINE = re.compile(r"^\s*(?:---|\*\*\*|___)\s*$")

MAX_CHUNK = 800
MIN_CHUNK = 80
MAX_ATOMIC = 1600
OVERLAP = 120


def frontmatter(text):
    """Return (meta, first body line index). Meta never enters chunk text."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, 0
    meta = {}
    for i in range(1, min(len(lines), 60)):
        if lines[i].strip() == "---":
            return meta, i + 1
        if ":" in lines[i] and not lines[i].startswith(("#", " ", "\t")):
            k, v = lines[i].split(":", 1)
            meta[k.strip()] = v.strip().strip("\"'")
    return {}, 0


def _clean(lines):
    return [
        line
        for line in lines
        if line.strip()
        and not IMAGE_LINE.match(line)
        and not LINK_ONLY.match(line)
        and not RULE_LINE.match(line)
    ]


def _headings(lines, start):
    """Heading events outside code fences: line_index -> (level, title)."""
    events, fence = {}, False
    for i in range(start, len(lines)):
        s = lines[i].strip()
        if FENCE.match(s):
            fence = not fence
            continue
        if fence:
            continue
        m = HEADING.match(s)
        if m:
            events[i] = (len(m.group(1)), m.group(2).strip())
    return events


def _units(seg):
    """Atomic units over a section [(line_idx, text)] -> (line_idx, [lines]).
    Paragraphs stay whole; fences and tables are never split here."""
    units, buf, i, n = [], [], 0, len(seg)

    def flush():
        if buf:
            units.append((seg[buf[0]][0], [seg[k][1] for k in buf]))
            buf.clear()

    while i < n:
        idx, line = seg[i]
        s = line.strip()
        if not s:
            flush()
            i += 1
            continue
        if FENCE.match(s):
            flush()
            j = i + 1
            while j < n and not FENCE.match(seg[j][1].strip()):
                j += 1
            j = min(n, j + 1)
            units.append((idx, [seg[k][1] for k in range(i, j)]))
            i = j
            continue
        if s.startswith("|"):
            flush()
            j = i + 1
            while j < n and seg[j][1].strip().startswith("|"):
                j += 1
            units.append((idx, [seg[k][1] for k in range(i, j)]))
            i = j
            continue
        buf.append(i)
        i += 1
    flush()
    return units


def _split_atomic(start, ulines):
    """Split an over-limit fence/table into parts, repeating the fence
    marker or table header on every part."""
    if FENCE.match(ulines[0].strip()):
        prefix, suffix = [ulines[0]], ulines[0].strip()[:3]
        # The closing marker is supplied by 'suffix', not treated as content.
        body = ulines[1:-1] if len(ulines) > 1 and FENCE.match(ulines[-1].strip()) else ulines[1:]
    elif ulines[0].strip().startswith("|") and len(ulines) > 2:
        prefix, suffix, body = ulines[:2], "", ulines[2:]
    else:
        return [(start, ulines)]
    budget = MAX_ATOMIC - sum(len(p) + 1 for p in prefix) - len(suffix) - 1
    parts, cur, size = [], [], 0
    for line in body:
        if cur and size + len(line) + 1 > budget:
            parts.append(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        parts.append(cur)
    if len(parts) <= 1:
        return [(start, ulines)]
    out, offset = [], 0
    for part in parts:
        seg = list(prefix) + part
        if suffix:
            seg = seg + [suffix]
        out.append((start + offset, seg))
        offset += len(part)
    return out


def _pack(seg):
    """Pack a section into <=MAX_CHUNK unit groups; last paragraph of the
    previous group (<=OVERLAP chars, never a fence/table) seeds the next.
    Units are (start_idx, raw_lines, clean_lines): raw drives line ranges,
    clean drives size limits and the embedded text."""
    groups, cur, size = [], [], 0
    for start, raw in _units(seg):
        clean = _clean(raw)
        if not clean:
            continue
        text_len = sum(len(line) + 1 for line in clean)
        if len("\n".join(raw)) > MAX_ATOMIC:
            if cur:
                groups.append(cur)
                cur, size = [], 0
            for s2, part in _split_atomic(start, raw):
                groups.append([(s2, part, _clean(part))])
            continue
        if cur and size + text_len > MAX_CHUNK:
            groups.append(cur)
            _, last_raw, last_clean = cur[-1]
            last_len = sum(len(line) + 1 for line in last_clean)
            if (
                last_len <= OVERLAP
                and not FENCE.match(last_raw[0].strip())
                and not last_raw[0].strip().startswith("|")
            ):
                cur, size = [cur[-1]], last_len
            else:
                cur, size = [], 0
        cur.append((start, raw, clean))
        size += text_len
    if cur:
        groups.append(cur)
    return groups


def _emit(chain, seg, events, out):
    """One H1/H2 section -> chunk dicts (secondary H3 split, then packing)."""
    pieces = [(chain, seg)]
    if sum(len(line) for _, line in seg) > MAX_CHUNK:
        h3 = [k for k, (i, _) in enumerate(seg) if events.get(i, (0,))[0] == 3]
        if h3:
            pieces, prev, sub_title = [], 0, None
            for k in h3 + [len(seg)]:
                piece = seg[prev:k]
                if piece:
                    pieces.append((chain + ([sub_title] if sub_title else []), piece))
                prev = k
                if k < len(seg):
                    sub_title = events[seg[k][0]][1]
    prev_last = None
    for ch, piece in pieces:
        for group in _pack(piece):
            lines = [line for _, _, clean in group for line in clean]
            body = "\n".join(lines).strip()
            if not body:
                continue
            start = group[0][0] + 1
            if prev_last is not None and group[0] is prev_last and len(group) > 1:
                start = group[1][0] + 1  # overlap paragraph is not the cited start
            end = group[-1][0] + len(group[-1][1])
            prev_last = group[-1]
            out.append({"chain": ch, "start": start, "end": end, "lines": lines})


def chunk_markdown(path, text):
    """Split one document into {'start','end','heading','text'} chunks."""
    lines = text.splitlines()
    meta, body_start = frontmatter(text)
    stem = Path(path).stem
    events = _headings(lines, body_start)
    title = meta.get("title") or next((t for lv, t in events.values() if lv == 1), stem)

    sections, cur_chain, cur = [], [title], []
    top = title
    for i in range(body_start, len(lines)):
        event = events.get(i)
        if event and event[0] <= 2:
            if cur:
                sections.append((cur_chain, cur))
                cur = []
            lvl, ttl = event
            if lvl == 1:
                top = ttl
                cur_chain = [top]
            else:
                cur_chain = [top, ttl]
            continue
        cur.append((i, lines[i]))
    if cur:
        sections.append((cur_chain, cur))

    out = []
    for chain, seg in sections:
        _emit(chain, seg, events, out)
    for c in out:
        c["heading"] = " > ".join(x for x in c["chain"] if x)
        c["text"] = (c["heading"] + "\n" if c["heading"] else "") + "\n".join(c.pop("lines"))
        c.pop("chain")

    merged = []
    for c in out:
        body_len = len(c["text"]) - len(c["heading"])
        if merged and body_len < MIN_CHUNK:
            prev = merged[-1]
            prev["end"] = max(prev["end"], c["end"])
            prev["text"] += "\n" + c["text"].split("\n", 1)[-1]
        else:
            merged.append(c)
    return merged


STRATEGIES = {"markdown": chunk_markdown}


def chunks(path, text):
    """Dispatch on frontmatter source_type; default markdown strategy."""
    meta, _ = frontmatter(text)
    return STRATEGIES.get(meta.get("source_type", "markdown"), chunk_markdown)(path, text)
