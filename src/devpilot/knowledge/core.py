"""Bounded Markdown access. All path traversal uses directory FDs and O_NOFOLLOW."""

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

MAX_BYTES = 512 * 1024
DENIED = {".git", ".kb-sync", ".obsidian", "账号管理", "temp", "node_modules"}


def parts(path, directory=False):
    if not isinstance(path, str) or len(path) > 500 or "\\" in path or "\x00" in path:
        raise ValueError("Invalid relative path")
    if directory and path == "":
        return []
    out = path.split("/")
    if len(out) > 12:
        raise ValueError("At most 12 path components are supported")
    for item in out:
        if (
            not item
            or item in {".", ".."}
            or item.startswith(".")
            or len(item.encode("utf-8")) > 240
            or item.casefold() in DENIED
            or re.search(r'[<>:"|?*\x00-\x1f]', item)
            or item.endswith((" ", "."))
            or item.split(".")[0].upper()
            in {
                "CON",
                "PRN",
                "AUX",
                "NUL",
                *(f"COM{i}" for i in range(1, 10)),
                *(f"LPT{i}" for i in range(1, 10)),
            }
        ):
            raise ValueError("Path is outside the permitted knowledge namespace")
    if not directory and not out[-1].casefold().endswith(".md"):
        raise ValueError("Only Markdown notes are available")
    return out


class Knowledge:
    def __init__(self, root, state, enforce_quota=True, allowed_projects=None, shared_read=True):
        self.root = Path(root)
        self.state = Path(state)
        self.enforce_quota = enforce_quota
        self.allowed_projects = None if allowed_projects is None else frozenset(allowed_projects)
        self.shared_read = shared_read
        self.state.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("Knowledge directory is unavailable")

    @contextlib.contextmanager
    def directory(self, components, create=False):
        if not self.root.is_absolute() or ".." in self.root.parts:
            raise ValueError("A fixed absolute knowledge directory is required")
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            root_parts = list(self.root.parts[1:])
            for index, component in enumerate(root_parts + list(components)):
                if create and index >= len(root_parts):
                    self.check_name(fd, component)
                    try:
                        # Group/setgid inheritance comes from the provisioned parent.
                        # Requesting setgid here is blocked by RestrictSUIDSGID.
                        os.mkdir(component, 0o770, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def check_name(fd, name):
        """Reject case-only collisions that cannot be checked out on the Windows vault."""
        with os.scandir(fd) as entries:
            for count, entry in enumerate(entries, 1):
                if count > 10000:
                    raise ValueError("Directory is too large for a safe write")
                if entry.name != name and entry.name.casefold() == name.casefold():
                    raise ValueError("Conflict: case-insensitive Windows filename collision")

    @contextlib.contextmanager
    def locked(self):
        """Coordinate queue writers/importers without another shared writable file."""
        with self.directory([]) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield

    def _read_fd(self, fd, leaf):
        f = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(f, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
                raise ValueError("Note is too large or not an ordinary private file")
            data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Note is too large")
        data.decode("utf-8-sig")
        return data

    def raw(self, path):
        p = parts(path)
        if not self.visible(path):
            raise ValueError("无权访问此项目文档")
        with self.directory(p[:-1]) as fd:
            return self._read_fd(fd, p[-1])

    def read(self, path, start_line=1, line_count=120):
        if not 1 <= start_line <= 100000 or not 1 <= line_count <= 200:
            raise ValueError("Invalid line range")
        raw = self.raw(path)
        lines = raw.decode("utf-8-sig").splitlines()
        selected = lines[start_line - 1 : start_line - 1 + line_count]
        return {
            "path": path,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "total_lines": len(lines),
            "start_line": start_line,
            "content": "\n".join(s[:1500] for s in selected),
            "truncated": any(len(s) > 1500 for s in selected),
        }

    def listing(self, directory="", offset=0, limit=100):
        if not self.visible(directory, True):
            raise ValueError("无权访问此项目目录")
        if not 0 <= offset <= 10000 or not 1 <= limit <= 200:
            raise ValueError("Invalid pagination")
        result = []
        truncated = False
        with self.directory(parts(directory, directory=True)) as fd:
            names = []
            with os.scandir(fd) as entries:
                for entry in entries:
                    if len(names) >= 10000:
                        truncated = True
                        break
                    names.append(entry.name)
            for name in sorted(names):
                path = "/".join(filter(None, [directory, name]))
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    is_dir = stat.S_ISDIR(info.st_mode)
                    parts(path, directory=is_dir)
                    if self.visible(path, is_dir) and (
                        is_dir or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                    ):
                        result.append({"path": path, "kind": "directory" if is_dir else "note"})
                except (ValueError, OSError):
                    continue
        return {
            "entries": result[offset : offset + limit],
            "next_offset": offset + limit if len(result) > offset + limit else None,
            "truncated": truncated,
        }

    def visible(self, path, directory=False):
        p = parts(path, directory=directory)
        if not p:
            return True
        if p[0] == "共享知识":
            return self.shared_read
        if self.allowed_projects is None:
            return True
        if p == ["00-知识库首页.md"]:
            return True
        if p[0] != "项目":
            return False
        return bool(self.allowed_projects) if len(p) == 1 else p[1] in self.allowed_projects

    def _notes(self, directory="", depth=0, budget=None, scan_state=None):
        budget = budget if budget is not None else [2000]
        scan_state = scan_state if scan_state is not None else {}
        if depth > 12:
            scan_state["incomplete"] = True
            return
        offset = 0
        while budget[0] > 0:
            page = self.listing(directory, offset, 200)
            if page["truncated"]:
                scan_state["incomplete"] = True
            for entry in page["entries"]:
                budget[0] -= 1
                if budget[0] < 0:
                    scan_state["incomplete"] = True
                    return
                if entry["kind"] == "directory":
                    yield from self._notes(entry["path"], depth + 1, budget, scan_state)
                else:
                    yield entry["path"]
            if page["next_offset"] is None:
                return
            offset = page["next_offset"]
        scan_state["incomplete"] = True

    def search(self, query, limit=None, project="", doc_type="", config=None):
        from devpilot.knowledge.retrieval import retrieve

        return retrieve(self, query, limit, project, doc_type, config)

    def save(self, path, content, expected_sha256=""):
        """Create only. Existing documents are NEVER replaced, even with a matching hash."""
        p = parts(path)
        data = content.encode("utf-8")
        if len(path.encode("utf-16-le")) // 2 > 200:
            raise ValueError("Use a shorter path compatible with the Windows knowledge vault")
        if len(data) > MAX_BYTES:
            raise ValueError("Note exceeds 512 KiB")
        if expected_sha256 and not re.fullmatch("[0-9a-f]{64}", expected_sha256):
            raise ValueError("Invalid expected_sha256")
        if expected_sha256:
            raise ValueError("Existing-note updates must be saved as a separate proposal")
        with (self.state / "write.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            count, total = 0, 0
            for existing in self._notes() if self.enforce_quota else ():
                count += 1
                with self.directory(parts(existing)[:-1]) as d:
                    total += os.stat(parts(existing)[-1], dir_fd=d, follow_symlinks=False).st_size
            if count >= 500 or total + len(data) > 64 * 1024 * 1024:
                raise ValueError("Incoming-note storage limit reached; process the inbox first")
            with self.directory(p[:-1], create=True) as fd:
                self.check_name(fd, p[-1])
                try:
                    old = self._read_fd(fd, p[-1])
                except FileNotFoundError:
                    old = None
                if old is not None:
                    raise ValueError(
                        "Conflict: existing notes cannot be overwritten; use a proposal"
                    )
                temp = ".mcp-write-" + secrets.token_hex(12)
                try:
                    f = os.open(
                        temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o660, dir_fd=fd
                    )
                    with os.fdopen(f, "wb") as stream:
                        stream.write(data)
                        stream.flush()
                        os.fsync(stream.fileno())
                    # No-clobber publication, including a concurrent Git/editor writer.
                    os.link(temp, p[-1], src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                    os.unlink(temp, dir_fd=fd)
                    os.fsync(fd)
                    case_conflict = False
                    try:
                        self.check_name(fd, p[-1])
                    except ValueError:
                        # Retain both writers' content; existing Git sync will refuse an unsafe push.
                        case_conflict = True
                finally:
                    try:
                        os.unlink(temp, dir_fd=fd)
                    except FileNotFoundError:
                        pass
            result = {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "created": True}
            if case_conflict:
                result["case_conflict"] = True
                result["warning"] = (
                    "Concurrent Windows filename collision: manual rename required before Git sync"
                )
            try:
                log = self.state / "writes.jsonl"
                if log.exists() and log.stat().st_size > 1024 * 1024:
                    os.replace(log, self.state / "writes.previous.jsonl")
                with log.open("a", encoding="utf-8") as audit:
                    audit.write(
                        json.dumps(
                            {"at": time.time(), "path": path, "sha256": result["sha256"]},
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            except OSError:
                # Saving has committed. An audit failure must not misreport the save as failed.
                result["audit_warning"] = True
        return result

    def preview(self, path, content):
        parts(path)
        if len(content.encode("utf-8")) > MAX_BYTES:
            raise ValueError("Note exceeds 512 KiB")
        try:
            raw = self.raw(path)
        except FileNotFoundError:
            raw = None
        old = raw.decode("utf-8-sig") if raw is not None else ""
        delta = "".join(
            difflib.unified_diff(
                old.splitlines(True), content.splitlines(True), fromfile=path, tofile=path
            )
        )
        return {
            "path": path,
            "expected_sha256": hashlib.sha256(raw).hexdigest() if raw is not None else "",
            "diff": delta[:30000],
            "truncated": len(delta) > 30000,
        }
