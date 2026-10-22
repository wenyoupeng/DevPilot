"""评测结果服务器端校验归档。部署到 /var/lib/kb-eval/bin/eval_archive.py，仅标准库。

流程：inbox/<runId>/ 中校验必需文件、JSON schema、payload_sha256.json 哈希匹配、体积上限；
通过后 os.replace 到 runs/<runId>/ 并追加 runs/index.jsonl。runs/<runId> 已存在则拒绝（不覆盖、不重复导入）。

退出码：0 归档成功；3 重复（已存在，未覆盖）；4 校验失败；5 参数/环境问题。
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time

RUN_ID = re.compile(r'^[A-Za-z0-9_-]{6,64}$')
REQUIRED = {'manifest.json', 'summary.md', 'payload_sha256.json'}
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MANIFEST_FIELDS = {'run_id', 'suite', 'finished_at', 'test_set_sha256', 'metrics', 'sanitized'}


def fail(code, msg):
    print('校验失败: ' + msg, file=sys.stderr)
    sys.exit(code)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--run', required=True)
    ap.add_argument('--base', default='/var/lib/kb-eval')
    args = ap.parse_args()
    if not RUN_ID.fullmatch(args.run):
        fail(5, '非法 runId：' + args.run[:80])
    base = os.path.realpath(args.base)
    inbox = os.path.join(base, 'inbox', args.run)
    runs = os.path.join(base, 'runs')
    dest = os.path.join(runs, args.run)
    if os.path.realpath(inbox) != inbox or not inbox.startswith(base + os.sep):
        fail(5, 'inbox 路径越界')
    if os.path.realpath(dest) != dest or not dest.startswith(base + os.sep):
        fail(5, 'runs 路径越界')
    if not os.path.isdir(inbox) or os.path.islink(inbox):
        fail(4, 'inbox 中不存在该运行目录')
    if os.path.lexists(dest):
        print('重复：runs/' + args.run + ' 已存在，未覆盖、未重复导入', file=sys.stderr)
        sys.exit(3)

    entries = [n for n in os.listdir(inbox) if n]
    names = set(entries)
    missing = REQUIRED - names
    if missing:
        fail(4, '缺少必需文件：' + ','.join(sorted(missing)))
    total = 0
    digests = {}
    for name in entries:
        path = os.path.join(inbox, name)
        if os.path.islink(path) or not os.path.isfile(path):
            fail(4, '非法文件类型：' + name)
        size = os.path.getsize(path)
        if size > MAX_FILE:
            fail(4, '文件过大：' + name)
        total += size
        if total > MAX_TOTAL:
            fail(4, '总体积超限')
        # payload_sha256.json 是清单本身，不参与"内容文件"哈希比对
        if name == 'payload_sha256.json':
            continue
        with open(path, 'rb') as f:
            digests[name] = hashlib.sha256(f.read()).hexdigest()

    declared = json.loads(open(os.path.join(inbox, 'payload_sha256.json'), encoding='utf-8-sig').read())
    if declared.get('files') != digests:
        fail(4, 'payload_sha256 与实际文件不一致')

    manifest = json.loads(open(os.path.join(inbox, 'manifest.json'), encoding='utf-8').read())
    if not isinstance(manifest, dict) or not MANIFEST_FIELDS.issubset(manifest.keys()):
        fail(4, 'manifest 缺少必填字段')
    if manifest['run_id'] != args.run:
        fail(4, 'manifest run_id 与目录不一致')
    if manifest.get('sanitized') is not True:
        fail(4, '默认仅接受脱敏摘要归档（manifest.sanitized 必须为 true）')
    if not re.fullmatch(r'[a-f0-9]{64}', str(manifest.get('test_set_sha256', ''))):
        fail(4, 'manifest 测试集 sha256 格式无效')

    os.makedirs(runs, exist_ok=True)
    os.replace(inbox, dest)
    record = {'run_id': args.run, 'archived_at': time.time(),
              'suite': manifest.get('suite'), 'files': sorted(entries)}
    with open(os.path.join(runs, 'index.jsonl'), 'a', encoding='utf-8') as idx:
        idx.write(json.dumps(record, ensure_ascii=False) + '\n')
    print('归档完成：runs/' + args.run)
    sys.exit(0)


if __name__ == '__main__':
    main()
