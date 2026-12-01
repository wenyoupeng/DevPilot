"""Single-writer, fast-forward-only publication to a dedicated bare Git repository.

Git's index/blob plumbing avoids checking out or executing package content.
Only approved snapshots and sanitized receipts are shared with the web service.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from devpilot.config import data_path

from . import packages
from .store import REMOTE, Outbox, identifier, snapshot


class SyncError(Exception):
    pass


class Publisher:
    def __init__(self, directory, remote=REMOTE, branch="main", allow_local=False):
        self.root = Path(directory).resolve()
        self.repo = self.root / "repository.git"
        self.remote, self.branch, self.allow_local = remote, branch, allow_local
        if remote != REMOTE and not (allow_local and Path(remote).is_absolute()):
            raise SyncError("技能同步只允许配置的专用仓库")
        if (
            not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._/-]{0,100}", branch)
            or ".." in branch
            or branch.endswith("/")
        ):
            raise SyncError("无效的发布分支")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.repo.is_symlink():
            raise SyncError("技能仓库路径不安全")
        self.env = dict(
            os.environ,
            GIT_TERMINAL_PROMPT="0",
            GCM_INTERACTIVE="Never",
            GIT_AUTHOR_NAME="DevPilot技能工厂",
            GIT_AUTHOR_EMAIL="skills@example.invalid",
            GIT_COMMITTER_NAME="DevPilot技能工厂",
            GIT_COMMITTER_EMAIL="skills@example.invalid",
        )
        # Never inherit a caller's repository/index selection.
        for key in (
            "GIT_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        ):
            self.env.pop(key, None)
        if not self.repo.exists():
            result = subprocess.run(
                ["git", "init", "--bare", "--initial-branch=" + branch, str(self.repo)],
                env=self.env,
                capture_output=True,
                timeout=30,
            )
            if result.returncode:
                raise SyncError("无法初始化技能 Git 仓库")
            self.git("remote", "add", "origin", remote)
        if self.git("rev-parse", "--is-bare-repository").stdout.strip() != b"true":
            raise SyncError("同步目录必须是独立的裸仓库")
        if self.git("remote", "get-url", "origin").stdout.decode().strip() != remote:
            raise SyncError("技能 Git remote 与固定配置不一致")

    def git(self, *args, data=None, check=True, index=None):
        env = dict(self.env)
        if index is not None:
            env["GIT_INDEX_FILE"] = str(index)
        command = [
            "git",
            "-c",
            "credential.interactive=never",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "fetch.unpackLimit=1",
            "-c",
            "protocol.ext.allow=never",
            "-c",
            "protocol.file.allow=" + ("always" if self.allow_local else "never"),
            "--git-dir=" + str(self.repo),
            *args,
        ]
        try:
            if data is None:
                maximum = packages.MAX_TOTAL if args[:2] == ("cat-file", "blob") else 128000
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
                expired = threading.Event()

                def stop():
                    expired.set()
                    if proc.poll() is None:
                        proc.kill()

                timer = threading.Timer(180, stop)
                timer.daemon = True
                timer.start()
                try:
                    output = proc.stdout.read(maximum + 1)
                    if len(output) > maximum:
                        proc.kill()
                        raise SyncError("Git 返回的清单或文件超过允许大小")
                    returncode = proc.wait(timeout=180)
                    if expired.is_set():
                        raise SyncError("Git 操作超时，请检查网络")
                    result = subprocess.CompletedProcess(
                        command, returncode, stdout=output, stderr=b""
                    )
                finally:
                    timer.cancel()
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                    proc.stdout.close()
            else:
                # Commands accepting stdin are local hash/index/commit plumbing;
                # their stdout is a bounded object id, never remote content.
                with tempfile.TemporaryFile() as output:
                    proc = subprocess.run(
                        command,
                        input=data,
                        stdout=output,
                        stderr=subprocess.DEVNULL,
                        env=env,
                        timeout=180,
                    )
                    if output.tell() > 128000:
                        raise SyncError("Git 返回的清单或文件超过允许大小")
                    output.seek(0)
                    result = subprocess.CompletedProcess(
                        command, proc.returncode, stdout=output.read(128001), stderr=b""
                    )
        except (subprocess.TimeoutExpired, OSError):
            raise SyncError("Git 连接超时或运行环境不可用，请检查同步服务") from None
        if check and result.returncode:
            # Raw Git stderr can contain a credential or a private remote URL.
            raise SyncError("Git 操作失败：" + args[0] + "；请检查网络、仓库权限或远端分支")
        return result

    def fetch(self):
        used = sum(
            p.stat().st_size for p in self.repo.rglob("*") if p.is_file() and not p.is_symlink()
        )
        if used > 1024 * 1024 * 1024 or shutil.disk_usage(self.root).free < 2 * 1024 * 1024 * 1024:
            raise SyncError("技能仓库达到容量保护阈值，请管理员备份并扩容")
        ref = "refs/heads/" + self.branch
        tracking = "refs/remotes/origin/" + self.branch
        previous = self.git("rev-parse", "--verify", tracking, check=False)
        known = previous.stdout.decode().strip() if previous.returncode == 0 else None
        remote = self.git("ls-remote", "--exit-code", "origin", ref, check=False)
        if remote.returncode == 2:
            if known:
                raise SyncError("远端发布分支被删除，已停止同步")
            return None
        if remote.returncode:
            raise SyncError("无法读取 Gitee 分支；请检查凭据与网络")
        incoming = "refs/devpilot-skills/incoming"
        self.git("fetch", "--no-tags", "origin", "+" + ref + ":" + incoming)
        head = self.git("rev-parse", incoming).stdout.decode().strip()
        if known and self.git("merge-base", "--is-ancestor", known, head, check=False).returncode:
            raise SyncError("远端历史发生回退或重写，已停止同步；请管理员恢复历史")
        self.git("update-ref", tracking, head)
        return head

    def blob(self, commit, path, maximum=2 * 1024 * 1024):
        obj = self.git("rev-parse", "--verify", commit + ":" + path, check=False)
        if obj.returncode:
            return None
        object_id = obj.stdout.decode().strip()
        if self.git("cat-file", "-t", object_id).stdout.strip() != b"blob":
            raise SyncError("远端预期文件变为非文件对象")
        if int(self.git("cat-file", "-s", object_id).stdout) > maximum:
            raise SyncError("远端文件超过允许大小，停止同步")
        return self.git("cat-file", "blob", object_id).stdout

    def files(self, commit, prefix):
        if not commit:
            return []
        result, objects, total = [], [], 0
        raw = self.git("ls-tree", "-r", "-z", commit, "--", prefix + "/").stdout
        for line in raw.split(b"\0"):
            if not line:
                continue
            header, name = line.split(b"\t", 1)
            mode, kind, object_id = header.split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                raise SyncError("远端技能目录含链接或特殊对象，请管理员处理")
            path = name.decode("utf-8")[len(prefix) + 1 :]
            packages.file_path(path)
            size = int(self.git("cat-file", "-s", object_id.decode()).stdout)
            total += size
            if (
                len(objects) >= packages.MAX_FILES
                or size > packages.MAX_TOTAL
                or total > packages.MAX_TOTAL
            ):
                raise SyncError("远端技能文件数或总大小超过允许范围")
            objects.append((path, object_id))
        for path, object_id in objects:
            content = self.git("cat-file", "blob", object_id.decode()).stdout
            result.append(
                {"path": path, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            )
        return sorted(result, key=lambda f: f["path"])

    @staticmethod
    def check_payload(payload):
        identifier(payload.get("publish_id"))
        identifier(payload.get("entry_id"))
        company = payload.get("company")
        if not isinstance(company, str) or not 1 <= len(company) <= 100:
            raise SyncError("发布公司无效")
        if payload.get("company_id") != hashlib.sha256(company.encode()).hexdigest()[:16]:
            raise SyncError("发布公司编号不匹配")
        if type(payload.get("version")) is not int or not 1 <= payload["version"] <= 1000000:
            raise SyncError("发布版本无效")
        value = snapshot(payload.get("snapshot"))
        if value != payload["snapshot"] or not packages.validate(value)["valid"]:
            raise SyncError("审核快照未通过独立校验")
        base = payload.get("base_files")
        if not isinstance(base, list) or len(base) > packages.MAX_FILES:
            raise SyncError("基线文件清单无效")
        for f in base:
            packages.file_path(f.get("path"))
            if (
                not re.fullmatch("[a-f0-9]{64}", str(f.get("sha256")))
                or type(f.get("size")) is not int
                or not 0 <= f["size"] <= packages.MAX_TOTAL
            ):
                raise SyncError("基线文件清单无效")
        return value

    def _verify_prior_publish(self, head, marker_path, marker, prefix, expected_files):
        prior = self.blob(head, marker_path) if head else None
        if json.loads(prior) != marker:
            raise SyncError("远端发布编号内容不一致，已停止同步")
        commit = (
            self.git("log", "-1", "--format=%H", head, "--", marker_path).stdout.decode().strip()
        )
        if (
            not commit
            or self.files(commit, prefix) != expected_files
            or self.files(head, prefix) != expected_files
        ):
            raise SyncError("远端发布文件与审核快照不一致")
        return commit

    def publish(self, payload):
        value = self.check_payload(payload)
        company_root = "companies/" + payload["company_id"]
        prefix = (
            company_root
            + ("/skills/" if value["kind"] == "skill" else "/workflows/")
            + value["slug"]
        )
        catalog_path = company_root + "/catalog.json"
        marker_path = company_root + "/releases/" + payload["publish_id"] + ".json"
        marker = {
            "publish_id": payload["publish_id"],
            "entry_id": payload["entry_id"],
            "version": payload["version"],
            "payload_sha256": packages.digest(payload),
            "content_sha256": packages.digest(value),
        }
        expected_files = packages.manifest(value)["files"]
        for _attempt in range(3):
            head = self.fetch()
            prior = self.blob(head, marker_path) if head else None
            if prior is not None:
                return self._verify_prior_publish(head, marker_path, marker, prefix, expected_files)
            if self.files(head, prefix) != sorted(payload["base_files"], key=lambda f: f["path"]):
                raise SyncError("远端技能文件已变化；保留原内容，请重新核对冲突")
            catalog_raw = self.blob(head, catalog_path) if head else None
            if catalog_raw and len(catalog_raw) > 2 * 1024 * 1024:
                raise SyncError("公司技能索引超过限制")
            catalog = (
                json.loads(catalog_raw)
                if catalog_raw
                else {"company_id": payload["company_id"], "items": {}}
            )
            if (
                not isinstance(catalog, dict)
                or catalog.get("company_id") != payload["company_id"]
                or not isinstance(catalog.get("items"), dict)
            ):
                raise SyncError("远端公司技能索引无效")
            key = value["kind"] + "/" + value["slug"]
            existing = catalog["items"].get(key)
            if existing and existing.get("id") != payload["entry_id"]:
                raise SyncError("远端同名技能属于其他条目，已停止同步")
            catalog["items"][key] = dict(
                packages.manifest(value),
                id=payload["entry_id"],
                version=payload["version"],
                publish_id=payload["publish_id"],
            )
            with tempfile.TemporaryDirectory(prefix="index-", dir=self.root) as folder:
                index = Path(folder) / "index"
                self.git("read-tree", head if head else "--empty", index=index)
                updates = []
                zeros = "0" * (64 if head and len(head) == 64 else 40)
                for f in payload["base_files"]:
                    updates.append(
                        ("0 " + zeros + "\t" + prefix + "/" + f["path"]).encode() + b"\0"
                    )
                files = {
                    prefix + "/" + path: raw
                    for path, raw in packages.raw_files(value["files"]).items()
                }
                files[catalog_path] = (
                    json.dumps(catalog, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
                ).encode()
                files[marker_path] = (json.dumps(marker, sort_keys=True, indent=2) + "\n").encode()
                for path, raw in files.items():
                    object_id = (
                        self.git("hash-object", "-w", "--stdin", data=raw).stdout.decode().strip()
                    )
                    mode = "100755" if path.startswith(prefix + "/scripts/") else "100644"
                    updates.append((mode + " " + object_id + "\t" + path).encode() + b"\0")
                self.git("update-index", "-z", "--index-info", index=index, data=b"".join(updates))
                tree = self.git("write-tree", index=index).stdout.decode().strip()
                message = (
                    f"发布技能：{value['title']} v{payload['version']}\n\n公司：{payload['company']}\n"
                    f"技能编号：{payload['entry_id']}\n发布编号：{payload['publish_id']}\n"
                )
                commit = (
                    self.git(
                        "commit-tree", tree, *(["-p", head] if head else []), data=message.encode()
                    )
                    .stdout.decode()
                    .strip()
                )
                pushed = self.git(
                    "push", "origin", commit + ":refs/heads/" + self.branch, check=False
                )
                # A failed response may follow a successful push. Always fetch and
                # inspect the immutable publication marker before making a new commit.
                new_head = self.fetch()
                if (
                    new_head
                    and self.git(
                        "merge-base", "--is-ancestor", commit, new_head, check=False
                    ).returncode
                    == 0
                ):
                    if (
                        self.blob(new_head, marker_path) != files[marker_path]
                        or self.files(commit, prefix) != expected_files
                    ):
                        raise SyncError("远端校验失败，暂不发布该版本")
                    return commit
                if pushed.returncode and new_head == head:
                    raise SyncError("Git 推送失败；请检查写入权限或分支保护设置")
        raise SyncError("远端分支持续变化，请稍后重试")


@contextmanager
def worker_lock(directory):
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    with (root / "worker.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def process_one(outbox, publisher):
    row = outbox.claim()
    if not row:
        return False
    try:
        payload = json.loads(row["payload"])
        if (
            packages.digest(payload) != row["payload_sha"]
            or payload.get("publish_id") != row["id"]
            or payload.get("company") != row["company"]
        ):
            raise SyncError("发布快照校验失败")
        commit = publisher.publish(payload)
        outbox.finish(row["id"], row["payload_sha"], commit=commit)
    except (SyncError, ValueError, OSError, KeyError, TypeError) as exc:
        message = str(exc) if isinstance(exc, SyncError) else "发布快照或同步存储异常，请管理员核对"
        outbox.finish(row["id"], row["payload_sha"], error=message)
    return True


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    root = Path(
        data_path("SKILLS_SYNC_ROOT", "/var/lib/devpilot/skills-sync", "/var/lib/kb-skills-sync")
    )
    with worker_lock(root):
        publisher = Publisher(root, branch=os.environ.get("KB_SKILLS_BRANCH", "main"))
        outbox = Outbox()
        while True:
            worked = process_one(outbox, publisher)
            if args.once:
                break
            if not worked:
                time.sleep(3)


if __name__ == "__main__":
    main()
