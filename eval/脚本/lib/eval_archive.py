"""评测结果服务器端校验归档。部署到受控评测归档目录的 bin/eval_archive.py，仅标准库。

流程：inbox/<runId>/ 中校验必需文件、JSON schema、payload_sha256.json 哈希匹配、体积上限；
通过后 renameat2(RENAME_NOREPLACE) 原子提交到 runs/<runId>/ 并追加 runs/index.jsonl。runs/<runId> 已存在则拒绝（不覆盖、不重复导入）。

退出码：0 归档成功；3 重复（已存在，未覆盖）；4 校验失败；5 参数/环境问题。
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

source_tree = Path(__file__).resolve().parents[3] / "src"
sys.path.insert(0, str(source_tree) if source_tree.is_dir() else "/opt/devpilot")
from devpilot.evaluation import (
    commit_folder,
    company_of,
    parse_json,
    validate_cases,
    validate_manifest,
    verified_bundle,
)

RUN_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
REQUIRED = {"manifest.json", "summary.md", "payload_sha256.json"}
MAX_FILE = 5 * 1024 * 1024
MAX_TOTAL = 16 * 1024 * 1024
MANIFEST_FIELDS = {"run_id", "suite", "finished_at", "test_set_sha256", "metrics", "sanitized"}


def fail(code, msg):
    print("校验失败: " + msg, file=sys.stderr)
    sys.exit(code)


def check_manifest_fields(manifest, run_id):
    if not isinstance(manifest, dict) or not MANIFEST_FIELDS.issubset(manifest.keys()):
        fail(4, "manifest 缺少必填字段")
    if manifest["run_id"] != run_id:
        fail(4, "manifest run_id 与目录不一致")
    if manifest.get("sanitized") is not True:
        fail(4, "默认仅接受脱敏摘要归档（manifest.sanitized 必须为 true）")
    if not re.fullmatch(r"[a-f0-9]{64}", str(manifest.get("test_set_sha256", ""))):
        fail(4, "manifest 测试集 sha256 格式无效")


def import_details(base, inbox, runs, dest, args, raw):
    original = verified_bundle(Path(base) / "runs" / args.run)
    old = validate_manifest(parse_json(original["manifest.json"]), args.run)
    data = validate_cases(parse_json(raw["cases.json"]), args.run, company_of(old))
    if (
        not company_of(old)
        or data.get("source_manifest_sha256")
        != hashlib.sha256(original["manifest.json"]).hexdigest()
    ):
        fail(4, "补充详情不匹配原归档")
    os.makedirs(runs, exist_ok=True)
    try:
        commit_folder(inbox, dest)
    except FileExistsError:
        fail(3, "逐题详情已存在，未覆盖")
    print("逐题详情已补充，原归档未修改：" + args.run)


def archive_paths(base, args):
    inbox = os.path.join(base, "details-inbox" if args.details else "inbox", args.run)
    runs = os.path.join(base, "details" if args.details else "runs")
    dest = os.path.join(runs, args.run)
    if os.path.realpath(inbox) != inbox or not inbox.startswith(base + os.sep):
        fail(5, "inbox 路径越界")
    if os.path.realpath(dest) != dest or not dest.startswith(base + os.sep):
        fail(5, "runs 路径越界")
    if os.path.lexists(dest):
        print("重复：runs/" + args.run + " 已存在，未覆盖、未重复导入", file=sys.stderr)
        sys.exit(3)
    if not os.path.isdir(inbox) or os.path.islink(inbox):
        fail(4, "inbox 中不存在该运行目录")
    return inbox, runs, dest


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True)
    legacy = "/var/lib/kb-eval"
    modern = "/var/lib/devpilot/eval"
    ap.add_argument(
        "--base", default=legacy if os.path.isdir(legacy) and not os.path.isdir(modern) else modern
    )
    ap.add_argument("--details", action="store_true", help="补充旧归档的逐题详情，保留原归档")
    args = ap.parse_args()
    if not RUN_ID.fullmatch(args.run):
        fail(5, "非法 runId：" + args.run[:80])
    base = os.path.realpath(args.base)
    # Serialize both full archives and supplemental imports. The lock is outside
    # immutable run directories and survives process failure without stale locks.
    lock_fd = os.open(
        os.path.join(base, ".archive.lock"),
        os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    if not __import__("stat").S_ISREG(os.fstat(lock_fd).st_mode):
        fail(5, "归档锁无效")
    if os.name == "posix":
        import fcntl

        fcntl.flock(lock_fd, fcntl.LOCK_EX)
    inbox, runs, dest = archive_paths(base, args)

    try:
        raw = verified_bundle(Path(inbox), args.details)
        if args.details:
            import_details(base, inbox, runs, dest, args, raw)
            return
        manifest_check = validate_manifest(parse_json(raw["manifest.json"]), args.run)
        if manifest_check.get("schema_version") == 2:
            if not company_of(manifest_check) or "cases.json" not in raw:
                fail(4, "新版归档缺少公司或逐题详情")
            validate_cases(parse_json(raw["cases.json"]), args.run, company_of(manifest_check))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        fail(4, str(exc))

    entries = sorted(raw)

    manifest = manifest_check
    check_manifest_fields(manifest, args.run)

    os.makedirs(runs, exist_ok=True)
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_APPEND
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    index_fd = os.open(os.path.join(runs, "index.jsonl"), flags, 0o640)
    if not __import__("stat").S_ISREG(os.fstat(index_fd).st_mode):
        fail(4, "归档索引不是普通文件")
    try:
        commit_folder(inbox, dest)
    except FileExistsError:
        fail(3, "运行已归档，未覆盖")
    record = {
        "run_id": args.run,
        "archived_at": time.time(),
        "suite": manifest.get("suite"),
        "files": sorted(entries),
    }
    os.write(index_fd, (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
    os.close(index_fd)
    print("归档完成：runs/" + args.run)
    sys.exit(0)


if __name__ == "__main__":
    main()
