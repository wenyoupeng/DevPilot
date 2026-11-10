"""离线检索评测：在知识库副本上直接调用检索函数，输出 Recall@k、MRR 与分题型统计。

用法（Linux，需要 fcntl）：
  python3 检索离线评测.py --src <仓库>/src --kb <知识库副本目录> --state <临时状态目录> \
      --set <仓库>/eval/测试集/检索基准-v2.json [--out 结果.json]
只读取知识库副本，不连接生产服务；state 目录存放临时检索索引，可随时删除重建。
"""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--src', required=True)
    parser.add_argument('--kb', required=True)
    parser.add_argument('--state', required=True)
    parser.add_argument('--set', required=True)
    parser.add_argument('--limit', type=int, default=10)
    parser.add_argument('--out')
    args = parser.parse_args()
    sys.path.insert(0, args.src)
    from wen_ai_workspace.knowledge.core import Knowledge
    kb = Knowledge(args.kb, args.state)
    rows = []
    for case in json.loads(Path(args.set).read_text(encoding='utf-8')):
        if case['kind'] not in ('hit', 'no_result'):
            continue
        try:
            result = kb.search(case['query'], args.limit, case.get('project', ''), case.get('doc_type', ''))
        except ValueError as error:
            rows.append({**case, 'rank': -1, 'returned': 0, 'top3': [], 'error': str(error)})
            continue
        paths = [m['path'] for m in result['matches']]
        expected = case.get('expected_path', '')
        rank = paths.index(expected) + 1 if expected and expected in paths else 0
        rows.append({'id': case['id'], 'kind': case['kind'], 'qtype': case.get('qtype', ''), 'query': case['query'],
                     'expected_path': expected, 'rank': rank, 'returned': len(paths), 'top3': paths[:3]})
    hits = [r for r in rows if r['kind'] == 'hit']

    def recall(k, group=None):
        chosen = [r for r in hits if group is None or r['qtype'] == group]
        return sum(1 for r in chosen if 0 < r['rank'] <= k) / max(1, len(chosen))

    mrr = sum(1 / r['rank'] for r in hits if r['rank'] > 0) / max(1, len(hits))
    print(f'命中题 {len(hits)}：R@1={recall(1):.3f} R@3={recall(3):.3f} R@5={recall(5):.3f} MRR={mrr:.3f}')
    for group in sorted({r['qtype'] for r in hits}):
        size = sum(1 for r in hits if r['qtype'] == group)
        print(f'  {group:10s} n={size:3d} R@1={recall(1, group):.3f} R@3={recall(3, group):.3f} R@5={recall(5, group):.3f}')
    negatives = [r for r in rows if r['kind'] == 'no_result']
    if negatives:
        empty = sum(1 for r in negatives if r['returned'] == 0)
        print(f'无答案题 {len(negatives)}：返回空 {empty}，各题返回条数 {[r["returned"] for r in negatives]}')
    misses = [r for r in hits if r['rank'] == 0 or r['rank'] > 3]
    print(f'排名>3或未命中：{len(misses)}')
    for r in misses:
        print(f"  {r['id']} {r['qtype']} rank={r['rank']} | {r['query'][:50]} | top1={(r['top3'] or [''])[0]}")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
