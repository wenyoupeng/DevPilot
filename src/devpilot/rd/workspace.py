"""Safe local Git workspaces for研发组 tasks.

The public boundary is intentionally small and JSON-friendly::

    manager = WorkspaceManager(state_root)
    record = manager.prepare(task_id, origin, baseline_branch)
    snapshot = manager.snapshot(task_id, archive_path)
    manager.restore(task_id, archive_path)
    manager.reopen(task_id, record)
    manager.cleanup(task_id)

Only local paths and ``file://`` URLs are accepted.  Git is invoked without a
shell and with a scrubbed environment.  No method fetches or pushes.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

SNAPSHOT_VERSION = 1
RECORD_VERSION = 1


class WorkspaceError(RuntimeError):
    """Base error for a workspace operation."""


class WorkspaceSecurityError(WorkspaceError):
    """Raised when an origin, ref, path, or file is unsafe to use."""


class WorkspaceConflict(WorkspaceError):
    """Raised when a task workspace would be mixed with another state."""


class WorkspaceStateError(WorkspaceError):
    """Raised when a previously recorded workspace no longer verifies."""


_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_BAD_REF_CHARS = set(" ~^:?*[\\\x00\x7f")
_REPARSE_POINT = 0x0400


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    try:
        return bool(getattr(os.lstat(path), "st_file_attributes", 0) & _REPARSE_POINT)
    except OSError:
        return False


def _token() -> str:
    return secrets.token_hex(12)


def _as_path(value: str | os.PathLike[str], field: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(f"{field} must be a path")
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must not be empty")
    return Path(raw)


def _safe_task_id(value: str) -> str:
    if not isinstance(value, str) or not _TASK_ID_RE.fullmatch(value):
        raise WorkspaceSecurityError("task_id contains an unsafe path character")
    return value


def _safe_ref(value: str, field: str = "branch") -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    if value.startswith("-") or value.startswith("/") or value.endswith("/"):
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    if ".." in value or "@{" in value or "//" in value:
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    if any(ch in _BAD_REF_CHARS or ord(ch) < 32 for ch in value):
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    parts = value.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    if any(part.endswith(".") or part.endswith(".lock") for part in parts):
        raise WorkspaceSecurityError(f"{field} is not a valid Git ref")
    return value


def _posix_path(value: str, field: str = "path") -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise WorkspaceSecurityError(f"{field} is not a safe relative path")
    value = value.replace("\\", "/")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise WorkspaceSecurityError(f"{field} is not a safe relative path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkspaceSecurityError(f"{field} is not a safe relative path")
    if any(ord(ch) < 32 for ch in value) or ".git" in parts:
        raise WorkspaceSecurityError(f"{field} is not a safe relative path")
    return "/".join(parts)


def _decode_git(data: bytes) -> str:
    return os.fsdecode(data)


def _split_nul(data: bytes) -> list[str]:
    return [_decode_git(part) for part in data.split(b"\x00") if part]


def _digest(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(raw).hexdigest()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(value: Any, field: str) -> bytes:
    if not isinstance(value, str):
        raise WorkspaceStateError(f"snapshot {field} is not base64")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except (ValueError, UnicodeError) as exc:
        raise WorkspaceStateError(f"snapshot {field} is not base64") from exc


def _validate_snapshot_entry(entry: Any) -> str:
    if not isinstance(entry, dict):
        raise WorkspaceStateError("snapshot file entry must be an object")
    raw_path = entry.get("path")
    if not isinstance(raw_path, str):
        raise WorkspaceStateError("snapshot path must be a string")
    path = _posix_path(raw_path, "snapshot path")
    if entry.get("kind") not in {"file", "symlink", "deleted"}:
        raise WorkspaceStateError("snapshot file kind is invalid")
    if entry.get("state") not in {"tracked", "unstaged", "staged", "staged+unstaged", "untracked"}:
        raise WorkspaceStateError("snapshot file state is invalid")
    if entry["kind"] == "file":
        _unb64(entry.get("content_b64"), "content_b64")
        if not isinstance(entry.get("mode", 0), int) or entry["mode"] < 0:
            raise WorkspaceStateError("snapshot file mode is invalid")
    elif entry["kind"] == "symlink":
        target = entry.get("target")
        if not isinstance(target, str) or not target or os.path.isabs(target):
            raise WorkspaceSecurityError("snapshot symlink target is unsafe")
    if entry["state"] in {"staged", "staged+unstaged"} and "index_content_b64" in entry:
        _unb64(entry["index_content_b64"], "index_content_b64")
        if not isinstance(entry.get("index_mode"), int):
            raise WorkspaceStateError("snapshot index mode is invalid")
    return path


class WorkspaceManager:
    """One independent local clone per task; no remote movement."""

    def __init__(self, root: str | os.PathLike[str]):
        root_path = _as_path(root, "root")
        if root_path.exists() and _is_reparse_or_symlink(root_path):
            raise WorkspaceSecurityError("workspace root cannot be a symlink")
        self.root = root_path.expanduser().resolve()
        self.tasks_root = self.root / "tasks"
        self._hooks_root = self.root / ".empty-hooks"
        self._config_file = self.root / ".empty-gitconfig"
        if _is_reparse_or_symlink(self.tasks_root) or _is_reparse_or_symlink(self._hooks_root):
            raise WorkspaceSecurityError("workspace state directories cannot be symlinks")
        self.root.mkdir(parents=True, exist_ok=True)
        self.tasks_root.mkdir(parents=True, exist_ok=True)
        self._hooks_root.mkdir(parents=True, exist_ok=True)
        if any(self._hooks_root.iterdir()):
            raise WorkspaceSecurityError("workspace hook directory must be empty")
        config_marker = "# managed empty Git configuration\n"
        if _is_reparse_or_symlink(self._config_file):
            raise WorkspaceSecurityError("workspace Git config cannot be a symlink")
        if self._config_file.exists():
            if self._config_file.read_text(encoding="utf-8") != config_marker:
                raise WorkspaceSecurityError("workspace Git config is not the managed empty config")
        else:
            self._config_file.write_text(config_marker, encoding="utf-8")
        git = shutil.which("git")
        if not git:
            raise WorkspaceError("git executable is not available")
        self._git_exe = str(Path(git).resolve())
        self._git_env = self._build_git_env()

    def _build_git_env(self) -> dict[str, str]:
        """Use only runtime paths; do not inherit credentials or Git config."""
        env: dict[str, str] = {}
        for key in ("SystemRoot", "WINDIR", "SystemDrive", "TEMP", "TMP"):
            value = os.environ.get(key)
            if value:
                env[key] = value
        env["PATH"] = str(Path(self._git_exe).parent)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = str(self._config_file)
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GCM_INTERACTIVE"] = "Never"
        env["GIT_TEMPLATE_DIR"] = str(self._hooks_root)
        env["LC_ALL"] = "C"
        env["LANG"] = "C"
        return env

    @staticmethod
    def _redact(text: str) -> str:
        text = re.sub(r"(?i)(https?|ssh|git)://[^\s/@]+:[^\s/@]+@", r"\1://<redacted>@", text)
        text = re.sub(
            r"(?i)(password|token|secret|authorization)\s*[=:]\s*[^\s]+", r"\1=<redacted>", text
        )
        return text

    def _run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        input_bytes: bytes | None = None,
        check: bool = True,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if not args:
            raise ValueError("Git arguments cannot be empty")
        try:
            kwargs: dict[str, Any] = {
                "cwd": str(cwd) if cwd is not None else None,
                "env": self._git_env,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "shell": False,
                "check": False,
                "timeout": timeout,
            }
            if input_bytes is None:
                kwargs["stdin"] = subprocess.DEVNULL
            else:
                kwargs["input"] = input_bytes
            platform_options = ["-c", "core.longpaths=true"] if os.name == "nt" else []
            completed = subprocess.run(
                [self._git_exe, *platform_options, *args],
                **kwargs,
            )
        except OSError as exc:
            raise WorkspaceError(f"Git could not be started: {exc}") from exc
        if check and completed.returncode != 0:
            message = self._redact(_decode_git(completed.stderr).strip())
            if len(message) > 1200:
                message = message[:1200] + "…"
            raise WorkspaceError(
                f"Git operation failed ({completed.returncode}): {message or 'unknown error'}"
            )
        return completed

    def _task_paths(self, task_id: str) -> tuple[Path, Path, Path]:
        task_id = _safe_task_id(task_id)
        task_dir = self.tasks_root / task_id
        return task_dir, task_dir / "repo", task_dir / "workspace.json"

    def _assert_inside_root(self, path: Path, *, allow_missing: bool = False) -> Path:
        resolved = path.resolve(strict=not allow_missing)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise WorkspaceSecurityError("path escapes workspace state root") from exc
        return resolved

    @staticmethod
    def _parse_origin_source(raw: str) -> Path:
        # urlparse treats ``E:/repo`` as a URL with scheme ``e``.  Recognise
        # native Windows paths before considering URI syntax.
        windows_path = bool(re.match(r"^[A-Za-z]:[\\/]", raw)) or raw.startswith(("\\\\", "//"))
        if raw.startswith(("\\\\", "//")):
            raise WorkspaceSecurityError("UNC repository origins are not allowed")
        parsed = urlparse(raw) if not windows_path else urlparse("")
        if parsed.scheme and parsed.scheme != "file":
            raise WorkspaceSecurityError("only local repository paths and file:// URLs are allowed")
        if parsed.scheme != "file":
            return Path(raw)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise WorkspaceSecurityError("file:// origin contains unsafe credentials or query data")
        if parsed.netloc not in {"", "localhost"}:
            raise WorkspaceSecurityError("remote file:// hosts are not allowed")
        raw_path = unquote(parsed.path)
        if os.name == "nt" and re.match(r"^/[A-Za-z]:", raw_path):
            raw_path = raw_path[1:]
        return Path(raw_path)

    @staticmethod
    def _assert_no_symlink_traversal(source: Path) -> None:
        current = source.absolute()
        while True:
            if _is_reparse_or_symlink(current):
                raise WorkspaceSecurityError(
                    "repository origin cannot traverse a symlink or junction"
                )
            if current == current.parent:
                break
            current = current.parent
        if _is_reparse_or_symlink(source):
            raise WorkspaceSecurityError("repository origin cannot be a symlink")

    def _validate_origin(self, origin: str | os.PathLike[str]) -> tuple[Path, str]:
        raw = os.fspath(origin)
        if not isinstance(raw, str) or not raw.strip():
            raise WorkspaceSecurityError("repository origin is required")
        source = self._parse_origin_source(raw)
        self._assert_no_symlink_traversal(source)
        try:
            source = source.expanduser().resolve(strict=True)
        except FileNotFoundError as exc:
            raise WorkspaceError("repository origin does not exist") from exc
        if not source.is_dir():
            raise WorkspaceError("repository origin must be a directory")
        probe = self._run(["rev-parse", "--is-inside-work-tree"], cwd=source, check=False)
        bare_probe = self._run(["rev-parse", "--is-bare-repository"], cwd=source, check=False)
        if probe.returncode != 0 and bare_probe.returncode != 0:
            raise WorkspaceError("repository origin is not a Git repository")
        is_worktree = _decode_git(probe.stdout).strip() == "true"
        is_bare = _decode_git(bare_probe.stdout).strip() == "true"
        if not is_worktree and not is_bare:
            raise WorkspaceError("repository origin is not a supported Git repository")
        return source, hashlib.sha256(f"local:{source}".encode()).hexdigest()

    @staticmethod
    def _replace_dir(source: Path, target: Path) -> None:
        """Rename a freshly written tree; Windows scanners briefly hold handles in it."""
        attempts = 30 if os.name == "nt" else 1
        for attempt in range(attempts):
            try:
                os.replace(source, target)
                return
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.1)

    def _write_json(self, path: Path, value: Mapping[str, Any]) -> None:
        if _is_reparse_or_symlink(path):
            raise WorkspaceSecurityError("metadata or snapshot path cannot be a symlink")
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f".{path.name}.{_token()}.tmp")
        try:
            with temp_path.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(value, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)

    def _rmtree(self, path: Path) -> None:
        """Remove a clone whose Git object files may be read-only on Windows."""
        checked = self._assert_inside_root(path)
        if checked == self.root:
            raise WorkspaceSecurityError("cannot remove the workspace root")
        target = str(checked)
        if os.name == "nt" and not target.startswith("\\\\?\\"):
            target = (
                "\\\\?\\UNC\\" + target[2:] if target.startswith("\\\\") else "\\\\?\\" + target
            )

        def retry_read_only(function, failed_path, error):
            if not isinstance(error, PermissionError):
                raise error
            os.chmod(failed_path, stat.S_IWRITE | stat.S_IREAD)
            function(failed_path)

        shutil.rmtree(target, onexc=retry_read_only)

    def _load_json(self, path: Path, label: str) -> dict[str, Any]:
        if not path.exists() or _is_reparse_or_symlink(path) or not path.is_file():
            raise WorkspaceStateError(f"{label} is missing")
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise WorkspaceStateError(f"{label} is unreadable") from exc
        if not isinstance(value, dict):
            raise WorkspaceStateError(f"{label} must be an object")
        return value

    def _sanitize_clone(self, workspace: Path) -> None:
        git_dir = workspace / ".git"
        if not git_dir.is_dir() or _is_reparse_or_symlink(git_dir):
            raise WorkspaceSecurityError("task clone must have a real .git directory")
        self._reset_local_config(git_dir)
        # A task clone has no usable remote.  This makes accidental fetch/push
        # impossible at this boundary, even if a later caller gets the path.
        self._run(["remote", "remove", "origin"], cwd=workspace, check=False)
        self._run(["config", "--local", "core.hooksPath", str(self._hooks_root)], cwd=workspace)
        self._run(["config", "--local", "submodule.recurse", "false"], cwd=workspace)
        top = _decode_git(self._run(["rev-parse", "--show-toplevel"], cwd=workspace).stdout).strip()
        if Path(top).resolve() != workspace.resolve():
            raise WorkspaceSecurityError("Git clone resolves outside its task directory")
        if (
            _decode_git(
                self._run(["rev-parse", "--is-inside-work-tree"], cwd=workspace).stdout
            ).strip()
            != "true"
        ):
            raise WorkspaceSecurityError("task clone is not a work tree")
        if (workspace / ".git").is_file():
            raise WorkspaceSecurityError("Git worktrees are not allowed; use an independent clone")

    @staticmethod
    def _reset_local_config(git_dir: Path) -> None:
        """Drop cloned remotes/includes while preserving the object format."""

        config = git_dir / "config"
        if _is_reparse_or_symlink(config) or not config.is_file():
            raise WorkspaceSecurityError("Git local config is missing or is a symlink")
        raw = config.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"(?im)^\s*objectFormat\s*=\s*(sha1|sha256)\s*$", raw)
        object_format = match.group(1) if match else "sha1"
        if object_format not in {"sha1", "sha256"}:
            raise WorkspaceSecurityError("unsupported Git object format")
        minimal = "[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = false\n\tlogallrefupdates = true\n"
        if object_format == "sha256":
            minimal += "[extensions]\n\tobjectFormat = sha256\n"
        config.write_text(minimal, encoding="utf-8", newline="\n")

    def prepare(
        self,
        task_id: str,
        origin: str | os.PathLike[str],
        baseline_branch: str,
    ) -> dict[str, Any]:
        """Clone ``origin`` and branch from the explicitly supplied baseline."""

        task_id = _safe_task_id(task_id)
        baseline_branch = _safe_ref(baseline_branch, "baseline_branch")
        source, repository_id = self._validate_origin(origin)
        task_dir, final_workspace, _metadata = self._task_paths(task_id)
        if task_dir.exists():
            raise WorkspaceConflict("task workspace already exists; reopen it instead of recloning")
        task_branch = f"rd/{task_id}"
        _safe_ref(task_branch, "task_branch")
        stage_dir = self.tasks_root / f".{task_id}.staging-{_token()}"
        stage_workspace = stage_dir / "repo"
        self._assert_inside_root(stage_dir, allow_missing=True)
        stage_dir.mkdir(parents=False, exist_ok=False)
        try:
            self._run(
                [
                    "clone",
                    "--no-local",
                    "--no-hardlinks",
                    "--no-recurse-submodules",
                    "--single-branch",
                    "--branch",
                    baseline_branch,
                    "--",
                    str(source),
                    str(stage_workspace),
                ]
            )
            self._sanitize_clone(stage_workspace)
            baseline_sha = _decode_git(
                self._run(
                    ["rev-parse", f"refs/heads/{baseline_branch}"], cwd=stage_workspace
                ).stdout
            ).strip()
            if not _HEX40_RE.fullmatch(baseline_sha):
                raise WorkspaceStateError("Git returned an invalid baseline SHA")
            self._run(["switch", "--no-track", "-c", task_branch], cwd=stage_workspace)
            head_sha = _decode_git(
                self._run(["rev-parse", "HEAD"], cwd=stage_workspace).stdout
            ).strip()
            if head_sha != baseline_sha:
                raise WorkspaceStateError("task branch did not start at the recorded baseline SHA")
            clone_id = _token()
            record = {
                "record_version": RECORD_VERSION,
                "task_id": task_id,
                "workspace": str(final_workspace),
                "repository_id": repository_id,
                "origin_kind": "local",
                "clone_id": clone_id,
                "baseline_branch": baseline_branch,
                "baseline_sha": baseline_sha,
                "task_branch": task_branch,
                "head_sha": head_sha,
            }
            self._write_json(stage_dir / "workspace.json", dict(record, workspace="repo"))
            (stage_dir / "clone.id").write_text(clone_id + "\n", encoding="ascii", newline="\n")
            self._assert_inside_root(task_dir, allow_missing=True)
            if task_dir.exists() or _is_reparse_or_symlink(task_dir):
                raise WorkspaceConflict("task workspace appeared while cloning")
            self._replace_dir(stage_dir, task_dir)
            return dict(record)
        except BaseException:
            if stage_dir.exists():
                self._rmtree(stage_dir)
            # Never remove a task directory that may have won a concurrent
            # publication race; only this private staging path is cleaned.
            raise

    def _load_record(self, task_id: str) -> tuple[dict[str, Any], Path, Path, Path]:
        task_id = _safe_task_id(task_id)
        task_dir, workspace, metadata = self._task_paths(task_id)
        if task_dir.exists() and (_is_reparse_or_symlink(task_dir) or not task_dir.is_dir()):
            raise WorkspaceSecurityError("task directory is not a real directory")
        self._assert_inside_root(task_dir, allow_missing=True)
        record = self._load_json(metadata, "workspace record")
        if record.get("record_version") != RECORD_VERSION or record.get("task_id") != task_id:
            raise WorkspaceStateError("workspace record version or task ID does not match")
        if record.get("workspace") not in {"repo", str(workspace)}:
            raise WorkspaceStateError("workspace record path does not match task ID")
        record["workspace"] = str(workspace)
        for key in (
            "repository_id",
            "clone_id",
            "baseline_branch",
            "baseline_sha",
            "task_branch",
            "head_sha",
        ):
            if not isinstance(record.get(key), str) or not record[key]:
                raise WorkspaceStateError(f"workspace record is missing {key}")
        _safe_ref(record["baseline_branch"], "baseline_branch")
        _safe_ref(record["task_branch"], "task_branch")
        if not _HEX40_RE.fullmatch(record["baseline_sha"]) or not _HEX40_RE.fullmatch(
            record["head_sha"]
        ):
            raise WorkspaceStateError("workspace record contains an invalid commit SHA")
        identity = task_dir / "clone.id"
        if _is_reparse_or_symlink(identity) or not identity.is_file():
            raise WorkspaceStateError("workspace clone identity is missing")
        if identity.read_text(encoding="ascii").strip() != record["clone_id"]:
            raise WorkspaceStateError("workspace clone identity does not match its record")
        return record, task_dir, workspace, metadata

    def _verify_repo_shape(self, workspace: Path) -> None:
        if _is_reparse_or_symlink(workspace) or not workspace.is_dir():
            raise WorkspaceStateError("task workspace is missing or is a symlink")
        self._sanitize_clone(workspace)

    def _current_branch(self, workspace: Path) -> str:
        branch = _decode_git(
            self._run(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=workspace).stdout
        ).strip()
        return _safe_ref(branch, "current_branch")

    def _current_head(self, workspace: Path) -> str:
        head = _decode_git(self._run(["rev-parse", "HEAD"], cwd=workspace).stdout).strip()
        if not _HEX40_RE.fullmatch(head):
            raise WorkspaceStateError("Git returned an invalid HEAD SHA")
        return head

    def _verify_record(
        self,
        record: Mapping[str, Any],
        workspace: Path,
        *,
        allow_forward_head: bool,
    ) -> str:
        self._verify_repo_shape(workspace)
        if self._current_branch(workspace) != record["task_branch"]:
            raise WorkspaceStateError("task workspace is on a different branch")
        baseline = _decode_git(
            self._run(
                ["rev-parse", f"refs/heads/{record['baseline_branch']}"], cwd=workspace
            ).stdout
        ).strip()
        if baseline != record["baseline_sha"]:
            raise WorkspaceStateError(
                "recorded baseline branch moved; refusing to mix a new baseline"
            )
        head = self._current_head(workspace)
        if head != record["head_sha"]:
            if not allow_forward_head:
                raise WorkspaceStateError(
                    "workspace HEAD differs from its recorded SHA; snapshot before reopening"
                )
            ancestor = self._run(
                ["merge-base", "--is-ancestor", record["head_sha"], head],
                cwd=workspace,
                check=False,
            )
            if ancestor.returncode != 0:
                raise WorkspaceStateError(
                    "workspace HEAD is not a forward continuation of the recorded SHA"
                )
        return head

    def reopen(self, task_id: str, record: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Reopen a clone without fetching; verify branch, clone identity and baseline."""
        stored, _task_dir, workspace, metadata = self._load_record(task_id)
        if record is not None and (not isinstance(record, Mapping) or dict(record) != stored):
            raise WorkspaceConflict("supplied workspace record does not match the persisted clone")
        current_head = self._verify_record(stored, workspace, allow_forward_head=True)
        if current_head != stored["head_sha"]:
            stored = dict(stored)
            stored["head_sha"] = current_head
            self._write_json(metadata, dict(stored, workspace="repo"))
        return dict(stored)

    def cleanup(self, task_id: str) -> None:
        """Remove only one task directory, preserving other task workspaces."""
        task_id = _safe_task_id(task_id)
        task_dir, _workspace, _metadata = self._task_paths(task_id)
        if not task_dir.exists():
            return
        if _is_reparse_or_symlink(task_dir) or not task_dir.is_dir():
            raise WorkspaceSecurityError("task directory is not a real directory")
        try:
            self._rmtree(task_dir)
        except OSError as exc:
            raise WorkspaceError("task workspace could not be cleaned safely") from exc

    # ---------- snapshot ----------

    def _git_paths(self, workspace: Path, args: list[str]) -> set[str]:
        result = self._run(args, cwd=workspace)
        return {_posix_path(path) for path in _split_nul(result.stdout)}

    def _walk_files(self, workspace: Path) -> dict[str, tuple[str, os.stat_result | str]]:
        files: dict[str, tuple[str, os.stat_result | str]] = {}

        def visit(directory: Path, prefix: str = "") -> None:
            try:
                entries = sorted(os.scandir(directory), key=lambda item: item.name)
            except OSError as exc:
                raise WorkspaceError(f"cannot read workspace directory {prefix or '.'}") from exc
            for entry in entries:
                if entry.name == ".git":
                    continue
                relative = _posix_path(f"{prefix}/{entry.name}" if prefix else entry.name)
                absolute = directory / entry.name
                info = os.lstat(absolute)
                if bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT):
                    raise WorkspaceSecurityError(
                        f"reparse point is not allowed in snapshot: {relative}"
                    )
                if stat.S_ISLNK(info.st_mode):
                    target = os.readlink(absolute)
                    if not isinstance(target, str):
                        target = os.fsdecode(target)
                    if os.path.isabs(target):
                        raise WorkspaceSecurityError(f"symlink escapes workspace: {relative}")
                    candidate = (absolute.parent / target).resolve(strict=False)
                    try:
                        candidate.relative_to(workspace.resolve())
                    except ValueError as exc:
                        raise WorkspaceSecurityError(
                            f"symlink escapes workspace: {relative}"
                        ) from exc
                    files[relative] = ("symlink", target)
                elif stat.S_ISDIR(info.st_mode):
                    visit(absolute, relative)
                elif stat.S_ISREG(info.st_mode):
                    files[relative] = ("file", info)
                else:
                    raise WorkspaceSecurityError(
                        f"special file is not allowed in snapshot: {relative}"
                    )

        visit(workspace)
        return files

    def _index_info(self, workspace: Path, path: str) -> tuple[int, bytes] | None:
        result = self._run(["ls-files", "-s", "-z", "--", path], cwd=workspace)
        if not result.stdout:
            return None
        item = result.stdout.split(b"\x00", 1)[0]
        try:
            header, _stored_path = item.split(b"\t", 1)
            mode_raw, sha_raw, _stage = header.split()
            mode = int(mode_raw, 8)
            blob = self._run(["cat-file", "blob", _decode_git(sha_raw)], cwd=workspace).stdout
            return mode, blob
        except (ValueError, UnicodeError) as exc:
            raise WorkspaceStateError(f"cannot inspect Git index entry for {path}") from exc

    def _commit_identity(self, workspace: Path) -> dict[str, str]:
        fmt = "%H%x00%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%cI"
        output = _decode_git(
            self._run(["show", "-s", f"--format={fmt}", "HEAD"], cwd=workspace).stdout
        )
        values = output.strip("\x00\r\n").split("\x00")
        if len(values) != 7 or not _HEX40_RE.fullmatch(values[0]):
            raise WorkspaceStateError("cannot read commit identity")
        return {
            "sha": values[0],
            "author_name": values[1],
            "author_email": values[2],
            "author_date": values[3],
            "committer_name": values[4],
            "committer_email": values[5],
            "committer_date": values[6],
        }

    @staticmethod
    def _file_state(path: str, tracked: set[str], staged: set[str], unstaged: set[str]) -> str:
        if path not in tracked:
            return "staged" if path in staged else "untracked"
        if path in staged and path in unstaged:
            return "staged+unstaged"
        if path in staged:
            return "staged"
        if path in unstaged:
            return "unstaged"
        return "tracked"

    def _snapshot_payload(self, record: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
        tracked = self._git_paths(workspace, ["ls-files", "-z"])
        staged = self._git_paths(workspace, ["diff", "--cached", "--name-only", "-z"])
        unstaged = self._git_paths(workspace, ["diff", "--name-only", "-z"])
        present = self._walk_files(workspace)
        files: list[dict[str, Any]] = []
        for path in sorted(set(tracked) | set(present)):
            state = self._file_state(path, tracked, staged, unstaged)
            if path not in present:
                entry: dict[str, Any] = {"path": path, "kind": "deleted", "state": state}
            else:
                kind, value = present[path]
                if kind == "symlink":
                    entry = {"path": path, "kind": "symlink", "target": str(value), "state": state}
                else:
                    if not isinstance(value, os.stat_result):
                        raise RuntimeError("snapshot entry kind mismatch")
                    content = Path(workspace, *path.split("/")).read_bytes()
                    entry = {
                        "path": path,
                        "kind": "file",
                        "content_b64": _b64(content),
                        "mode": stat.S_IMODE(value.st_mode),
                        "state": state,
                    }
            if path in staged:
                index = self._index_info(workspace, path)
                if index is not None:
                    mode, content = index
                    entry["index_mode"] = mode
                    entry["index_content_b64"] = _b64(content)
            files.append(entry)
        core = {
            "snapshot_version": SNAPSHOT_VERSION,
            "task_id": record["task_id"],
            "repository_id": record["repository_id"],
            "clone_id": record["clone_id"],
            "baseline_branch": record["baseline_branch"],
            "baseline_sha": record["baseline_sha"],
            "task_branch": record["task_branch"],
            "head_sha": self._current_head(workspace),
            "branch": self._current_branch(workspace),
            "commit_identity": self._commit_identity(workspace),
            "files": files,
        }
        return {**core, "digest": _digest(core)}

    def _validate_snapshot(
        self, snapshot: Mapping[str, Any], record: Mapping[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(snapshot, Mapping):
            raise WorkspaceStateError("snapshot must be an object")
        data = dict(snapshot)
        digest = data.pop("digest", None)
        if not isinstance(digest, str) or not _HEX64_RE.fullmatch(digest):
            raise WorkspaceStateError("snapshot digest is missing or invalid")
        if _digest(data) != digest:
            raise WorkspaceStateError("snapshot digest does not match its contents")
        if data.get("snapshot_version") != SNAPSHOT_VERSION:
            raise WorkspaceStateError("unsupported snapshot version")
        self._validate_snapshot_identity(data, record)
        if not _HEX40_RE.fullmatch(str(data.get("head_sha", ""))):
            raise WorkspaceStateError("snapshot contains an invalid HEAD SHA")
        if not isinstance(data.get("files"), list):
            raise WorkspaceStateError("snapshot files must be a list")
        seen: set[str] = set()
        for entry in data["files"]:
            path = _validate_snapshot_entry(entry)
            if path in seen:
                raise WorkspaceStateError("snapshot contains duplicate paths")
            seen.add(path)
        return data | {"digest": digest}

    @staticmethod
    def _validate_snapshot_identity(data: dict[str, Any], record: Mapping[str, Any]) -> None:
        for key in (
            "task_id",
            "repository_id",
            "clone_id",
            "baseline_branch",
            "baseline_sha",
            "task_branch",
            "branch",
        ):
            expected = record["task_branch"] if key == "branch" else record.get(key)
            if data.get(key) != expected:
                raise WorkspaceConflict(f"snapshot {key} does not match the task workspace")

    def snapshot(
        self, task_id: str, target_path: str | os.PathLike[str] | None = None
    ) -> dict[str, Any]:
        """Capture the complete working tree and optionally write a JSON archive."""
        record, _task_dir, workspace, metadata = self._load_record(task_id)
        current_head = self._verify_record(record, workspace, allow_forward_head=True)
        if current_head != record["head_sha"]:
            record = dict(record)
            record["head_sha"] = current_head
            self._write_json(metadata, dict(record, workspace="repo"))
        snapshot = self._snapshot_payload(record, workspace)
        self._validate_snapshot(snapshot, record)
        if target_path is not None:
            target = _as_path(target_path, "snapshot target").expanduser().resolve(strict=False)
            self._assert_inside_root(target, allow_missing=True)
            try:
                target.relative_to(workspace.resolve())
            except ValueError:
                pass
            else:
                raise WorkspaceSecurityError("snapshot target cannot be inside the task clone")
            self._write_json(target, snapshot)
        return snapshot

    # ---------- restore ----------

    def _load_snapshot_input(
        self, archive_path: str | os.PathLike[str] | Mapping[str, Any]
    ) -> dict[str, Any]:
        if isinstance(archive_path, Mapping):
            return dict(archive_path)
        path = _as_path(archive_path, "snapshot archive").expanduser()
        if _is_reparse_or_symlink(path) or not path.is_file():
            raise WorkspaceStateError("snapshot archive is missing")
        return self._load_json(path, "snapshot archive")

    def _safe_join(self, root: Path, relative: str, *, create_parent: bool = False) -> Path:
        relative = _posix_path(relative)
        result = root.joinpath(*relative.split("/"))
        if create_parent:
            current = root
            for part in relative.split("/")[:-1]:
                current = current / part
                if current.exists() and _is_reparse_or_symlink(current):
                    raise WorkspaceSecurityError("snapshot path traverses a symlink")
                if current.exists() and not current.is_dir():
                    raise WorkspaceStateError("snapshot path conflicts with a file")
                current.mkdir(exist_ok=True)
        resolved = result.resolve(strict=False)
        try:
            resolved.relative_to(root.resolve())
        except ValueError as exc:
            raise WorkspaceSecurityError("snapshot path escapes workspace") from exc
        return result

    def _remove_path(self, path: Path) -> None:
        if _is_reparse_or_symlink(path):
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
            else:
                raise WorkspaceSecurityError("snapshot path is a reparse point")
        elif path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            self._rmtree(path)

    def _materialise_snapshot(self, workspace: Path, snapshot: Mapping[str, Any]) -> None:
        for entry in snapshot["files"]:
            destination = self._safe_join(workspace, entry["path"], create_parent=True)
            kind = entry["kind"]
            if kind == "deleted":
                self._remove_path(destination)
                continue
            self._remove_path(destination)
            if kind == "symlink":
                target = entry["target"]
                candidate = (destination.parent / target).resolve(strict=False)
                try:
                    candidate.relative_to(workspace.resolve())
                except ValueError as exc:
                    raise WorkspaceSecurityError("snapshot symlink escapes workspace") from exc
                os.symlink(
                    target, destination, target_is_directory=(destination.parent / target).is_dir()
                )
            else:
                destination.write_bytes(_unb64(entry["content_b64"], "content_b64"))
                with contextlib.suppress(OSError):
                    os.chmod(destination, int(entry.get("mode", 0o644)))

    def _restore_index(self, workspace: Path, snapshot: Mapping[str, Any]) -> None:
        self._run(["reset", "--mixed", "HEAD"], cwd=workspace)
        for entry in snapshot["files"]:
            if entry["state"] not in {"staged", "staged+unstaged"}:
                continue
            path = entry["path"]
            index_content = entry.get("index_content_b64")
            if index_content is None:
                self._run(["add", "-A", "--", path], cwd=workspace)
                continue
            content = _unb64(index_content, "index_content_b64")
            blob = _decode_git(
                self._run(
                    ["hash-object", "-w", "--stdin"], cwd=workspace, input_bytes=content
                ).stdout
            ).strip()
            if not re.fullmatch(r"[0-9a-f]{40}", blob):
                raise WorkspaceStateError("Git returned an invalid index blob SHA")
            mode = int(entry.get("index_mode", 0))
            self._run(
                ["update-index", "--add", "--cacheinfo", f"{mode:o},{blob},{path}"], cwd=workspace
            )

    def restore(
        self,
        task_id: str,
        archive_path: str | os.PathLike[str] | Mapping[str, Any],
    ) -> dict[str, Any]:
        """Verify a snapshot and publish it through a temporary clone."""
        record, task_dir, workspace, metadata = self._load_record(task_id)
        self._verify_record(record, workspace, allow_forward_head=True)
        snapshot = self._validate_snapshot(self._load_snapshot_input(archive_path), record)
        # The recorded commit must already exist locally; this never fetches.
        self._run(["cat-file", "-e", f"{snapshot['head_sha']}^{{commit}}"], cwd=workspace)
        self._run(["cat-file", "-e", f"{snapshot['baseline_sha']}^{{commit}}"], cwd=workspace)

        stage_dir = task_dir / f".restore-{_token()}"
        stage_workspace = stage_dir / "repo"
        backup_workspace = task_dir / f".repo-backup-{_token()}"
        self._assert_inside_root(stage_dir, allow_missing=True)
        self._assert_inside_root(backup_workspace, allow_missing=True)
        stage_dir.mkdir(parents=False, exist_ok=False)
        published = False
        try:
            self._run(
                [
                    "clone",
                    "--no-local",
                    "--no-hardlinks",
                    "--no-recurse-submodules",
                    "--no-checkout",
                    "--",
                    str(workspace),
                    str(stage_workspace),
                ]
            )
            self._sanitize_clone(stage_workspace)
            self._run(
                ["checkout", "-B", snapshot["task_branch"], snapshot["head_sha"]],
                cwd=stage_workspace,
            )
            self._run(
                [
                    "update-ref",
                    f"refs/heads/{snapshot['baseline_branch']}",
                    snapshot["baseline_sha"],
                ],
                cwd=stage_workspace,
            )
            self._materialise_snapshot(stage_workspace, snapshot)
            self._restore_index(stage_workspace, snapshot)
            candidate_record = dict(record)
            candidate_record["head_sha"] = snapshot["head_sha"]
            verified = self._snapshot_payload(candidate_record, stage_workspace)
            if verified["digest"] != snapshot["digest"]:
                raise WorkspaceStateError("staged restore does not match snapshot digest")
            self._write_json(stage_dir / "workspace.json", dict(candidate_record, workspace="repo"))

            # Swap only after the staged clone and its digest are complete.
            self._replace_dir(workspace, backup_workspace)
            try:
                self._replace_dir(stage_workspace, workspace)
                published = True
                self._write_json(metadata, dict(candidate_record, workspace="repo"))
            except BaseException:
                if workspace.exists():
                    failed_workspace = task_dir / f".failed-restore-{_token()}"
                    self._replace_dir(workspace, failed_workspace)
                    if failed_workspace.exists():
                        self._rmtree(failed_workspace)
                if backup_workspace.exists():
                    self._replace_dir(backup_workspace, workspace)
                raise
            if backup_workspace.exists():
                self._rmtree(backup_workspace)
            return dict(candidate_record, snapshot_digest=snapshot["digest"])
        finally:
            if not published and backup_workspace.exists() and not workspace.exists():
                self._replace_dir(backup_workspace, workspace)
            if stage_dir.exists():
                self._rmtree(stage_dir)


GitWorkspace = WorkspaceManager
Workspace = WorkspaceManager


__all__ = [
    "GitWorkspace",
    "Workspace",
    "WorkspaceConflict",
    "WorkspaceError",
    "WorkspaceManager",
    "WorkspaceSecurityError",
    "WorkspaceStateError",
]
