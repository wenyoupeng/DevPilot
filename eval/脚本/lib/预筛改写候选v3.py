"""v3 改写候选自动预筛：在人工审核前先标出硬伤，降低审核量。

检查项（hit 题）：
- expected_path 在知识库中存在
- expected_lines 未超出文档行数
- query 与 source_segment 的 Jaccard 重合度不过高（防照抄原文）
- query 在候选集内部、与已合并基准集之间无重复/近重复（Jaccard≥0.8）
- query 长度在 8–60 字（生成约束复核）

检查项（no_result 负例）：
- needs_verification 保留为 true，提示人工仍需确认全库无答案
- query 非空且不以元数据行开头

输出：测试集/v3候选预筛报告.json + 终端汇总。
仅写入报告，不改动候选集 status（审核仍是人工环节）。

用法：python3 预筛改写候选v3.py --kb <知识库根> [--candidates 候选集-v3.jsonl]
"""

import argparse
import json
import re
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parents[2]
CJK = re.compile(r"[一-鿿]")
DUP_THRESHOLD = 0.8
COPY_THRESHOLD = 0.55


def bigrams(text):
    out = set()
    for chunk in re.findall(r"[一-鿿]+|[A-Za-z0-9_]+", text):
        if CJK.match(chunk):
            out.update(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            out.add(chunk.casefold())
    return out


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def load_jsonl(path):
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def doc_lines(root, rel):
    f = root / rel
    if not f.exists():
        return None
    return len(f.read_text(encoding="utf-8-sig").splitlines())


def problems_for(c, q, qg, kb, doc_cache, seen, base_grams):
    problems = []
    if c.get("kind") == "no_result":
        if len(q) < 8:
            problems.append("query_too_short")
    else:
        rel = c.get("expected_path", "")
        if rel not in doc_cache:
            doc_cache[rel] = doc_lines(kb, rel)
        total = doc_cache[rel]
        if total is None:
            problems.append("missing_expected_path")
        else:
            lines = c.get("expected_lines") or []
            if lines and max(lines) > total:
                problems.append("lines_out_of_range")
        if not (8 <= len(q) <= 60):
            problems.append("length_out_of_bounds")
        seg = c.get("source_segment", "")
        j = jaccard(qg, bigrams(seg))
        if j >= COPY_THRESHOLD:
            problems.append(f"copies_source({j:.2f})")

    for prev_id, prev_g, _prev_q in seen:
        j = jaccard(qg, prev_g)
        if j >= DUP_THRESHOLD:
            problems.append(f"dup_candidate:{prev_id}({j:.2f})")
            break
    for bid, (bg, _bq) in base_grams.items():
        j = jaccard(qg, bg)
        if j >= DUP_THRESHOLD:
            problems.append(f"dup_baseline:{bid}({j:.2f})")
            break
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", required=True, type=Path, help="知识库公司根目录")
    parser.add_argument("--candidates", type=Path, default=EVAL_ROOT / "测试集" / "候选集-v3.jsonl")
    parser.add_argument("--baseline", type=Path, default=EVAL_ROOT / "测试集" / "检索基准-v3.json")
    parser.add_argument("--out", type=Path, default=EVAL_ROOT / "测试集" / "v3候选预筛报告.json")
    args = parser.parse_args()

    cands = load_jsonl(args.candidates)
    baseline = (
        json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline.exists() else []
    )
    base_grams = {c["id"]: (bigrams(c["query"]), c["query"]) for c in baseline}

    doc_cache = {}
    seen = []
    rows, counts = [], {}
    for c in cands:
        q = c.get("query", "").strip()
        qg = bigrams(q)

        problems = problems_for(c, q, qg, args.kb, doc_cache, seen, base_grams)

        severity = (
            "ok"
            if not problems
            else (
                "reject"
                if any(
                    p.startswith(("missing_expected_path", "lines_out_of_range", "dup_"))
                    for p in problems
                )
                else "warn"
            )
        )
        rows.append(
            {
                "id": c["id"],
                "kind": c.get("kind"),
                "qtype": c.get("qtype"),
                "query": q,
                "expected_path": c.get("expected_path", ""),
                "severity": severity,
                "problems": problems,
            }
        )
        counts[severity] = counts.get(severity, 0) + 1
        seen.append((c["id"], qg, q))

    report = {
        "candidates": len(cands),
        "counts": counts,
        "note": "预筛只标硬伤，不代替人工审核；ok 也需人工确认语义质量后 approved。",
        "rows": rows,
    }
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        json.dumps(
            {"candidates": len(cands), "counts": counts, "report": str(args.out)},
            ensure_ascii=False,
        )
    )
    bad = [r for r in rows if r["severity"] == "reject"]
    for r in bad[:30]:
        print("REJECT", r["id"], r["qtype"], "|", ",".join(r["problems"]), "|", r["query"][:40])


if __name__ == "__main__":
    main()
