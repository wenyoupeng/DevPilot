"""把 v3 基准集按文档分层拆分为校准集(dev)与留出测试集(test)。

按 expected_path 分组拆分：同一文档的所有题落在同一侧，衡量对未见文档的泛化；
negative 题随机分配。默认 dev:test = 6:4，可用 --ratio 调整、--seed 复现。

用法：python3 拆分检索基准v3.py --in 检索基准-v3.json --dev-out v3-dev.json --test-out v3-test.json
"""

import argparse
import json
import random
from collections import Counter
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--in", dest="src", required=True, type=Path)
    parser.add_argument("--dev-out", required=True, type=Path)
    parser.add_argument("--test-out", required=True, type=Path)
    parser.add_argument("--ratio", type=float, default=0.6, help="dev 侧文档比例")
    parser.add_argument("--seed", type=int, default=20261110)
    args = parser.parse_args()

    cases = json.loads(args.src.read_text(encoding="utf-8"))
    hits = [c for c in cases if c["kind"] == "hit"]
    negs = [c for c in cases if c["kind"] == "no_result"]

    by_doc = {}
    for c in hits:
        by_doc.setdefault(c["expected_path"], []).append(c)

    # 分层：按每篇文档的题数排序后蛇形分配，保证两侧题量和 qtype 分布接近
    random.seed(args.seed)
    docs = sorted(by_doc.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    dev_docs, test_docs, dev_n, test_n = [], [], 0, 0
    target = sum(len(v) for v in by_doc.values()) * args.ratio
    for i, (path, items) in enumerate(docs):
        if (i % 2 == 0) == (dev_n <= target):
            dev_docs.append(path)
            dev_n += len(items)
        else:
            test_docs.append(path)
            test_n += len(items)

    random.shuffle(negs)
    cut = round(len(negs) * args.ratio)
    dev = [c for d in dev_docs for c in by_doc[d]] + negs[:cut]
    test = [c for d in test_docs for c in by_doc[d]] + negs[cut:]

    for c in dev:
        c["split"] = "dev"
    for c in test:
        c["split"] = "test"

    args.dev_out.write_text(json.dumps(dev, ensure_ascii=False, indent=1), encoding="utf-8")
    args.test_out.write_text(json.dumps(test, ensure_ascii=False, indent=1), encoding="utf-8")

    def dist(rows):
        return dict(Counter(c["qtype"] for c in rows))

    print(
        json.dumps(
            {
                "dev": {"cases": len(dev), "docs": len(dev_docs), "qtype": dist(dev)},
                "test": {"cases": len(test), "docs": len(test_docs), "qtype": dist(test)},
                "shared_docs": sorted(set(dev_docs) & set(test_docs)),
            },
            ensure_ascii=False,
            indent=1,
        )
    )


if __name__ == "__main__":
    main()
