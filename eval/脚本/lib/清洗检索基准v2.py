"""清洗检索基准 v2 噪声题 → v3 基础集，并把 gold 回标到“路径＋行号范围”。

噪声定义（基于 v2 实测样本）：
- frontmatter / 元数据行：`status:`、`title:`、`type:`、`merged_from:`、`project:`、`source:` 等 `key: value` 形式
- 图片 / 纯链接 / Markdown 结构行
- 过短题（< 6 字符，如 `sabre` 单标识符无上下文）
- 跨文档重复 query（同一 query 命中多篇 gold，保留首个）

用法：python3 清洗检索基准v2.py --kb <知识库目录> --in 检索基准-v2.json --out 检索基准-v3.json [--report 报告.json]
纯文本处理，Windows/Linux 均可运行，不导入知识库包。
"""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

META_LINE = re.compile(r"^[A-Za-z][A-Za-z0-9_ .\-]{0,30}:\s*\S")
CN_META_LINE = re.compile(r"^(关联|相关|参见|另见|参考|来源|前置|后续|依赖)[：:]\s*")
STRUCT_LINE = ("!", "#", "|", ">", "`", ":", "---", "* ", "[![")
URL_LINE = re.compile(r"^https?://")
TASK_LINE = re.compile(r"^-\s*\[[ xX]\]\s")
WIKILINK_RATIO = re.compile(r"\[\[[^\]]+\]\]")


def is_noise(case):
    q = case["query"].strip()
    if len(q) < 6:
        return "过短"
    if META_LINE.match(q) or CN_META_LINE.match(q):
        return "元数据行"
    if q.startswith(STRUCT_LINE) or URL_LINE.match(q) or TASK_LINE.match(q):
        return "结构/链接行"
    if "![" in q or q.lower().endswith((".png", ".jpg", ".jpeg", ".gif")):
        return "图片行"
    links = WIKILINK_RATIO.findall(q)
    if links and sum(len(x) for x in links) / len(q) > 0.6:
        return "wiki链接行"
    return ""


def locate_lines(text, needle):
    """在原文中定位包含 needle 的行，返回 [start,end] 1-based；找不到返回 None。"""
    if not needle:
        return None
    lines = text.splitlines()
    fold = needle.casefold()
    hits = [i for i, line in enumerate(lines) if fold in line.casefold()]
    if not hits:
        return None
    start, end = hits[0] + 1, hits[-1] + 1
    return [max(1, start - 1), min(len(lines), end + 1)]


def renumber(kept):
    seq = Counter()
    for case in kept:
        seq[case["qtype"]] += 1
        case["id"] = f"V3-{case['qtype'][:1].upper()}-{seq[case['qtype']]:03d}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True, type=Path)
    parser.add_argument("--in", dest="src", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    cases = json.loads(args.src.read_text(encoding="utf-8"))
    kept, dropped = [], []
    seen_queries = set()
    for case in cases:
        if case["kind"] == "no_result":
            kept.append(case)
            continue
        why = is_noise(case)
        if why:
            dropped.append({**case, "drop_reason": why})
            continue
        key = re.sub(r"\s+", " ", case["query"].strip().casefold())
        if key in seen_queries:
            dropped.append({**case, "drop_reason": "重复query"})
            continue
        seen_queries.add(key)
        kept.append(case)

    unlocated = []
    for case in kept:
        if case["kind"] != "hit":
            continue
        doc = args.kb / case["expected_path"]
        if not doc.is_file():
            unlocated.append({"id": case["id"], "reason": "文档不存在"})
            continue
        text = doc.read_text(encoding="utf-8-sig")
        if case["qtype"] == "symptom":
            lines = locate_lines(text, case["query"].strip())
        elif case["qtype"] == "identifier":
            ident = case["query"].split()[0]
            lines = locate_lines(text, ident)
        else:  # title：gold 为整篇首段
            lines = [1, min(30, len(text.splitlines()))]
        if lines:
            case["expected_lines"] = lines
        else:
            unlocated.append({"id": case["id"], "reason": "行号定位失败"})

    renumber(kept)

    args.out.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    stats = {
        "total_in": len(cases),
        "kept": len(kept),
        "dropped": len(dropped),
        "kept_by_qtype": dict(Counter(c["qtype"] for c in kept)),
        "drop_reasons": dict(Counter(d["drop_reason"] for d in dropped)),
        "unlocated": unlocated,
    }
    report = {"stats": stats, "dropped": dropped}
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False))


if __name__ == "__main__":
    main()
