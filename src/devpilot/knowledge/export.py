"""Import/export bridge. Only version-bound administrator reviews may replace a source."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import time
from pathlib import Path

from devpilot.knowledge.core import Knowledge, parts


def index_manifest(company_info, exported):
    """检索可见口径（与登记 retrieval scope 一致）：
    00-知识库首页.md + 共享知识/** + 项目/<登记项目>/**；MCP收件箱等不索引。"""
    projects = set((company_info or {}).get("projects", {}).values())
    manifest = {}
    for path, sha in exported:
        p = path.split("/")
        if (
            path == "00-知识库首页.md"
            or p[0] == "共享知识"
            or (len(p) >= 2 and p[0] == "项目" and p[1] in projects)
        ):
            manifest[path] = sha
    return manifest


def quarantine(store, path, destination):
    """Move an untrusted queue entry without following links or opening its contents."""
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    p = path.split("/")
    with store.directory(p[:-1]) as fd:
        target = destination / (str(time.time_ns()) + "-" + secrets.token_hex(8))
        os.rename(p[-1], target, src_dir_fd=fd)
    # Rejected submissions are not business originals. Bound their private retention.
    entries = sorted(destination.iterdir(), key=lambda p: p.name)

    def size(item):
        info = item.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return info.st_size
        total, count = 0, 0
        for base, dirs, files in os.walk(item, followlinks=False):
            for name in dirs + files:
                count += 1
                total += (Path(base) / name).lstat().st_size
                if count > 4096 or total > 64 * 1024 * 1024:
                    return 64 * 1024 * 1024 + 1
        return total

    sizes = [size(item) for item in entries]
    while len(entries) > 128 or sum(sizes) > 64 * 1024 * 1024:
        item = entries.pop(0)
        sizes.pop(0)
        assert item.parent == destination
        if stat.S_ISDIR(item.lstat().st_mode):
            if not shutil.rmtree.avoids_symlink_attacks:
                raise RuntimeError("Safe quarantine cleanup is unavailable")
            shutil.rmtree(item)
        else:
            item.unlink()


def queue_notes(store, destination, report, directory="", budget=None):
    budget = budget if budget is not None else [2000]
    with store.directory(parts(directory, directory=True)) as fd:
        with os.scandir(fd) as entries:
            for entry in entries:
                budget[0] -= 1
                if budget[0] < 0:
                    report["queue_scan_incomplete"] = True
                    return
                path = "/".join(filter(None, [directory, entry.name]))
                info = entry.stat(follow_symlinks=False)
                is_dir = stat.S_ISDIR(info.st_mode)
                try:
                    parts(path, directory=is_dir)
                    if not is_dir and (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_nlink != 1
                        or info.st_size > 512 * 1024
                    ):
                        raise ValueError("Not an ordinary bounded Markdown note")
                except ValueError:
                    quarantine(store, path, destination)
                    report["quarantined"] += 1
                    continue
                if is_dir:
                    yield from queue_notes(store, destination, report, path, budget)
                else:
                    yield path


def run(repo_root, library_root, inbox_root, state_root, status_file, company_info=None):
    state = Path(state_root)
    state.mkdir(parents=True, exist_ok=True)
    incoming = Knowledge(inbox_root, state)
    with (state / "bridge.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source = Knowledge(repo_root, state, enforce_quota=False)
        library = Knowledge(library_root, state, enforce_quota=False)
        if shutil.disk_usage(repo_root).free < 1024 * 1024 * 1024:
            raise RuntimeError("Less than 1 GiB disk free; import paused")
        imported, conflicts, rejected, case_conflicts = 0, 0, 0, 0
        queue_report = {"quarantined": 0, "queue_scan_incomplete": False}
        with incoming.locked():
            for path in queue_notes(incoming, state / "quarantine", queue_report):
                if imported >= 100:
                    break
                try:
                    raw = incoming.raw(path)
                    text = raw.decode("utf-8-sig")
                except (ValueError, OSError, UnicodeError):
                    quarantine(incoming, path, state / "quarantine")
                    queue_report["quarantined"] += 1
                    rejected += 1
                    continue
                destination = path
                receipt = ""
                if company_info is not None:
                    try:
                        marker = "<!-- WEN_KB_SUBMISSION "
                        if not text.startswith(marker) or " -->\n" not in text:
                            raise ValueError("Missing submission envelope")
                        header, text = text[len(marker) :].split(" -->\n", 1)
                        meta = json.loads(header)
                        receipt = meta["preview_id"]
                        if (
                            not isinstance(receipt, str)
                            or not re.fullmatch("[a-f0-9]{48}", receipt)
                            or path != "MCP收件箱/提交/" + receipt + ".md"
                        ):
                            raise ValueError("Invalid submission identity")
                        if hashlib.sha256(text.encode()).hexdigest() != meta["content_sha256"]:
                            raise ValueError("Submission content changed")
                        from devpilot.knowledge.tenants import Tenants

                        if meta["operation"] != "review":
                            Tenants.validate(company_info, meta["requested_path"], text)
                        if meta["operation"] in ("create", "proposal"):
                            if meta["operation"] == "proposal" and not re.fullmatch(
                                "[a-f0-9]{64}", meta["original_sha256"]
                            ):
                                raise ValueError("Missing proposal version")
                            if meta["operation"] == "create" and meta.get("original_sha256", ""):
                                raise ValueError("Invalid create version")
                            submitter = meta.get("submitter", "")
                            if (
                                not isinstance(submitter, str)
                                or len(submitter) > 80
                                or any(ord(c) < 32 for c in submitter)
                            ):
                                raise ValueError("Invalid submitter")
                            destination = "MCP收件箱/待审稿/" + receipt + ".md"
                            author = (
                                "\nsubmitter: " + json.dumps(submitter, ensure_ascii=False)
                                if submitter
                                else ""
                            )
                            text = (
                                "---\noriginal_path: "
                                + json.dumps(meta["requested_path"], ensure_ascii=False)
                                + "\noriginal_sha256: "
                                + meta.get("original_sha256", "")
                                + author
                                + "\nstatus: pending_review\n---\n\n"
                                + text
                            )
                        elif meta["operation"] == "review":
                            from devpilot.knowledge.reviews import apply_decision

                            apply_decision(source, company_info, meta, text)
                            destination = None
                        else:
                            raise ValueError("Unknown submission operation")
                    except (ValueError, KeyError, TypeError, AttributeError):
                        quarantine(incoming, path, state / "quarantine")
                        queue_report["quarantined"] += 1
                        rejected += 1
                        continue
                try:
                    existing = None
                    if destination is not None:
                        try:
                            existing = source.raw(destination)
                        except FileNotFoundError:
                            pass
                    saved = (
                        {"case_conflict": False}
                        if destination is None or existing == text.encode()
                        else source.save(destination, text)
                    )
                    case_conflicts += int(saved.get("case_conflict", False))
                except (ValueError, FileExistsError, IsADirectoryError, NotADirectoryError):
                    # Never replace the existing source. Preserve a conflicting submission as a draft.
                    draft = (
                        "MCP收件箱/冲突稿/"
                        + (receipt if receipt else str(time.time_ns()) + "-" + secrets.token_hex(6))
                        + ".md"
                    )
                    body = (
                        "---\nrequested_path: "
                        + json.dumps(destination, ensure_ascii=False)
                        + "\nstatus: name_conflict_original_unchanged\n---\n\n"
                        + text
                    )
                    if len(body.encode()) > 512 * 1024:
                        quarantine(incoming, path, state / "quarantine")
                        queue_report["quarantined"] += 1
                        rejected += 1
                        continue
                    try:
                        prior = source.raw(draft)
                    except FileNotFoundError:
                        prior = None
                    if prior != body.encode():
                        source.save(draft, body)
                    conflicts += 1
                # This is the private queue, not the real note. Remove only a successfully imported item.
                if incoming.raw(path) == raw:
                    p = parts(path)
                    with incoming.directory(p[:-1]) as fd:
                        os.unlink(p[-1], dir_fd=fd)
                    for depth in range(len(p) - 1, 0, -1):
                        try:
                            with incoming.directory(p[: depth - 1]) as fd:
                                os.rmdir(p[depth - 1], dir_fd=fd)
                        except OSError:
                            break
                imported += 1
        # The public service reads only this filtered mirror; it cannot reach the source repository.
        seen, copied, read_errors = set(), 0, 0
        exported = []
        scan_state = {}
        for path in source._notes(scan_state=scan_state):
            try:
                raw = source.raw(path)
            except (OSError, ValueError, UnicodeError):
                read_errors += 1
                continue
            p = parts(path)
            with library.directory(p[:-1], create=True) as fd:
                temp = ".export-" + secrets.token_hex(12)
                try:
                    f = os.open(
                        temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640, dir_fd=fd
                    )
                    with os.fdopen(f, "wb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temp, p[-1], src_dir_fd=fd, dst_dir_fd=fd)
                finally:
                    try:
                        os.unlink(temp, dir_fd=fd)
                    except FileNotFoundError:
                        pass
            seen.add(path)
            copied += 1
            exported.append((path, hashlib.sha256(raw).hexdigest()))
        complete = not scan_state.get("incomplete", False) and read_errors == 0
        if complete:
            cleanup_scan = {}
            old_notes = list(library._notes(budget=[20000], scan_state=cleanup_scan))
            if cleanup_scan.get("incomplete"):
                complete = False
            for old in old_notes if complete else []:
                if old not in seen:
                    p = parts(old)
                    with library.directory(p[:-1]) as fd:
                        os.unlink(p[-1], dir_fd=fd)
            if complete:
                prune_empty(library)
        # 期望状态与任务入队必须显式成功；失败/不完整都要让外层返回非 0。
        task_stats, enqueue_error = None, None
        if company_info is not None:
            task_db = os.environ.get("KB_INDEX_TASK_DB", "")
            if not task_db:
                enqueue_error = "未配置 KB_INDEX_TASK_DB，无法写入索引任务"
            else:
                try:
                    from devpilot.knowledge import index_tasks

                    manifest = index_manifest(company_info, exported)
                    tdb = index_tasks.connect(task_db)
                    try:
                        task_stats = index_tasks.apply_manifest(
                            tdb, company_info["name"], manifest, allow_deletes=complete
                        )
                    finally:
                        tdb.close()
                except Exception as exc:
                    enqueue_error = str(exc)[:200]
        status = {
            "observed_at": time.time(),
            "exported_notes": copied,
            "imported_notes": imported,
            "conflict_drafts": conflicts,
            "rejected_queue_entries": rejected,
            "windows_case_conflicts": case_conflicts,
            "bounded_export": True,
            "complete": complete,
            "read_errors": read_errors,
            "quarantined_queue_entries": queue_report["quarantined"],
            "queue_scan_incomplete": queue_report["queue_scan_incomplete"],
            "index_tasks": task_stats,
            "note": "Only Markdown mirror is exposed; originals are never overwritten by MCP.",
        }
        if enqueue_error:
            status["index_enqueue_error"] = enqueue_error
        target = Path(status_file)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(status))
        temp.chmod(0o640)
        os.replace(temp, target)
        if enqueue_error:
            raise RuntimeError("索引任务入队失败: " + enqueue_error)
        return status


def prune_empty(library, directory="", budget=None):
    """Remove only empty mirror directories through no-follow FDs; never delete unknown files."""
    budget = budget if budget is not None else [10000]
    with library.directory(parts(directory, directory=True)) as fd:
        names = os.listdir(fd)
        for name in names:
            budget[0] -= 1
            if budget[0] < 0:
                return
            try:
                relative = "/".join(filter(None, [directory, name]))
                parts(relative, directory=True)
                if not stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    continue
                prune_empty(library, relative, budget)
                os.rmdir(name, dir_fd=fd)
            except (OSError, ValueError):
                continue


def main():
    import hashlib

    from devpilot.knowledge.storage import repositories
    from devpilot.knowledge.tenants import DEFAULT, segment

    registered = repositories()
    mirror = Path("/var/lib/devpilot/library")
    inbox = Path("/var/lib/devpilot/inbox")
    roster_path = inbox / ".companies.json"
    if roster_path.is_symlink() or roster_path.stat().st_size > 65536:
        raise ValueError("Invalid company manifest")
    roster = json.loads(roster_path.read_text())
    if not isinstance(roster, list) or len(roster) > 20:
        raise ValueError("Invalid company roster")
    failures = []
    for row in roster:
        name = segment(row["name"])
        if name not in registered:
            continue
        repo = Path(registered[name]["repo"])
        for parent in [repo, mirror, inbox]:
            store = Knowledge(parent, "/var/lib/devpilot/export", enforce_quota=False)
            with store.directory([name], create=True):
                pass
        suffix = "" if name == DEFAULT else "-" + hashlib.sha256(name.encode()).hexdigest()[:16]
        if not isinstance(row.get("projects"), dict) or len(row["projects"]) > 100:
            raise ValueError("Invalid company project map")
        for alias, project in row["projects"].items():
            segment(alias)
            segment(project)
        # Share the Git synchronizer's repository lock before applying reviewed changes.
        sync_state = (
            Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local/state")))
            / "DevPilotKnowledgeSync"
        )
        if sync_state.is_symlink():
            raise ValueError("Invalid sync state directory")
        sync_state.mkdir(parents=True, exist_ok=True, mode=0o700)
        repo_id = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
        with (sync_state / (repo_id + ".lock")).open("a+b") as sync_lock:
            try:
                fcntl.flock(sync_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            try:
                status = run(
                    repo / name,
                    mirror / name,
                    inbox / name,
                    "/var/lib/devpilot/export" + suffix,
                    "/var/lib/devpilot-status/library" + suffix + ".json",
                    row,
                )
                if not status.get("complete", True):
                    failures.append(name + ": 导出扫描不完整")
            except Exception as exc:
                failures.append(name + ": " + str(exc)[:200])
    if failures:
        sys.exit("导出失败: " + "；".join(failures))


if __name__ == "__main__":
    main()
