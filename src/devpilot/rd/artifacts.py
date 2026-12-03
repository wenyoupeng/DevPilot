"""任务级产物文件与 ``rd_artifacts`` 索引。

本模块只负责阶段 C 的本地文件和索引一致性，不提供 HTTP 路由，也不启动
执行器。文件存放在研发组 SQLite 目录下的受控子目录中；数据库中的 ``path``
始终是相对于该目录的安全相对路径，外部接口不返回绝对路径。

发布采用 ``临时文件 -> fsync -> 原子 rename -> SQLite 索引`` 顺序。索引提交
失败时保留一个可由 :meth:`ArtifactStore.reconcile` 清理的孤儿文件，避免产生
指向半成品的可见记录。下载、恢复和清理都通过 ``ref_count`` 在 SQLite 事务内
协调；清理先把记录标成 ``deleting``，因此新的引用不会与删除竞态。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import math
import os
import re
import secrets
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import Any, BinaryIO

from .storage import ConflictError as RdConflictError
from .storage import RdStore


class ArtifactError(RuntimeError):
    """产物操作的基类错误。"""


class ArtifactNotFound(ArtifactError):
    """产物或所属任务不存在。"""


class ArtifactConflict(ArtifactError):
    """产物状态不允许当前操作。"""


class ArtifactIntegrityError(ArtifactError):
    """文件校验和、大小或内容不一致。"""


class ArtifactPathError(ArtifactError):
    """检测到不安全的文件路径、符号链接或 junction。"""


class ArtifactForbidden(ArtifactError):
    """当前公开下载策略不允许该产物类型。"""


TERMINAL_TASK_STATUSES = frozenset({"succeeded", "failed", "cancelled"})

# 公开下载必须经过显式类型白名单。session/workspace 等内部内容不在其中。
PUBLIC_ARTIFACT_KINDS = frozenset(
    {
        "diff",
        "patch",
        "report",
        "test_report",
        "checks",
        "delivery_manifest",
        "delivery_bundle",
        "log",
        "cli_transcript",
        "check_transcript",
    }
)

_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}\Z")
_KIND_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
_ARTIFACT_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
_REPARSE_POINT = 0x0400  # FILE_ATTRIBUTE_REPARSE_POINT on Windows.
_CHUNK_SIZE = 1024 * 1024
_SECONDS_PER_DAY = 24 * 60 * 60


def _clock() -> float:
    return time.time()


def _safe_error(message: str) -> ArtifactError:
    """Return an error without interpolating host paths or filesystem details."""

    return ArtifactError(message)


def _validate_company_task(company: Any, task_id: Any) -> tuple[str, str]:
    if not isinstance(company, str) or not company.strip():
        raise ValueError("公司标识无效")
    if not isinstance(task_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", task_id
    ):
        raise ValueError("任务标识无效")
    return company, task_id


def _validate_kind(kind: Any) -> str:
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind):
        raise ValueError("产物类型无效")
    return kind


def _validate_sha256(value: Any, *, label: str = "sha256") -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise ValueError(f"{label}无效")
    return value.lower()


def _is_reparse_or_symlink(path: Path) -> bool:
    """Detect POSIX symlinks and Windows symlink/junction reparse points."""

    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ArtifactPathError("产物路径不可检查") from exc
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


def _assert_no_reparse(path: Path) -> None:
    """Check every existing component, including a Windows junction."""

    absolute = Path(path).absolute()
    components: list[Path] = []
    current = absolute
    while True:
        components.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for component in reversed(components):
        # ``is_symlink`` also catches a dangling symlink, where ``exists`` is false.
        if component.is_symlink() or _is_reparse_or_symlink(component):
            raise ArtifactPathError("产物路径不能经过符号链接或 junction")


def _assert_directory(path: Path) -> None:
    _assert_no_reparse(path)
    if not path.exists() or not path.is_dir():
        raise ArtifactPathError("产物目录不可用")


def _mkdir_safe(path: Path) -> None:
    """Create each directory component and re-check it after creation."""

    absolute = Path(path).absolute()
    if absolute == absolute.parent:
        _assert_directory(absolute)
        return
    if absolute.exists() or absolute.is_symlink():
        _assert_directory(absolute)
        return
    _mkdir_safe(absolute.parent)
    with contextlib.suppress(FileExistsError):
        absolute.mkdir()
    _assert_directory(absolute)


def _fsync_directory(path: Path) -> None:
    """Best-effort directory durability; Windows may not allow opening a dir."""

    try:
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _unlink_safe(path: Path) -> bool:
    """Remove one regular file without ever following a link."""

    _assert_no_reparse(path.parent)
    if path.is_symlink() or _is_reparse_or_symlink(path):
        raise ArtifactPathError("产物文件不能是符号链接或 junction")
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return True
    if not stat.S_ISREG(info.st_mode):
        raise ArtifactPathError("产物文件类型无效")
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    _fsync_directory(path.parent)
    return True


def _relative_parts(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, (str, os.PathLike)):
        raise ArtifactPathError(f"{label}路径无效")
    text = os.fspath(value)
    if isinstance(text, bytes):
        try:
            text = text.decode()
        except UnicodeDecodeError as exc:
            raise ArtifactPathError(f"{label}路径无效") from exc
    if not text or "\x00" in text or "\\" in text:
        raise ArtifactPathError(f"{label}路径无效")
    pure = PurePath(text)
    if pure.is_absolute() or pure.drive:
        raise ArtifactPathError(f"{label}路径必须是相对路径")
    parts = tuple(pure.parts)
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ArtifactPathError(f"{label}路径无效")
    return parts


def _copy_hashed(source: BinaryIO, destination: BinaryIO) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = source.read(_CHUNK_SIZE)
        if chunk in (b"", None):
            break
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise ArtifactError("产物输入必须是二进制流")
        data = bytes(chunk)
        destination.write(data)
        digest.update(data)
        size += len(data)
    destination.flush()
    os.fsync(destination.fileno())
    return size, digest.hexdigest()


def _open_regular(
    path: Path,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> BinaryIO:
    """Open one artifact file without following a final link.

    ``lstat``/``stat`` followed by ``Path.open`` leaves a small replacement
    window in which a symlink could be introduced.  ``O_NOFOLLOW`` closes that
    window on platforms that expose it; the descriptor is also checked with
    ``fstat`` before it is returned.  The same helper is used for checksum
    verification so the bytes that were checked are the bytes that are read.
    """

    _assert_no_reparse(path.parent)
    if path.is_symlink() or _is_reparse_or_symlink(path):
        raise ArtifactIntegrityError("产物文件不可用")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd: int | None = None
    stream: BinaryIO | None = None
    success = False
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or bool(
            getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
        ):
            raise ArtifactIntegrityError("产物文件不可用")
        if expected_size is not None and int(info.st_size) != int(expected_size):
            raise ArtifactIntegrityError("产物文件校验失败")
        stream = os.fdopen(fd, "rb")
        fd = None
        if expected_sha256:
            digest = hashlib.sha256()
            while True:
                chunk = stream.read(_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
            if digest.hexdigest() != expected_sha256:
                raise ArtifactIntegrityError("产物文件校验失败")
            stream.seek(0)
        success = True
        return stream
    except ArtifactError:
        raise
    except OSError as exc:
        raise ArtifactIntegrityError("产物文件不可用") from exc
    finally:
        if stream is not None and not success:
            with contextlib.suppress(OSError):
                stream.close()
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def _record(row: Any) -> dict[str, Any]:
    # Deliberately omit ``path``: callers should not receive host storage details.
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "kind": row["kind"],
        "sha256": row["sha256"],
        "size": row["size"],
        "status": row["status"],
        "ref_count": row["ref_count"],
        "expires_at": row["expires_at"],
        "created": row["created"],
        "updated": row["updated"],
    }


@dataclass
class ArtifactLease:
    """A ref-counted artifact lease used by downloads and restores."""

    _owner: ArtifactStore
    company: str
    task_id: str
    artifact_id: str
    record: dict[str, Any]
    path: Path
    _released: bool = False

    def open(self) -> BinaryIO:
        if self._released:
            raise ArtifactConflict("产物引用已经释放")
        return _open_regular(
            self.path,
            expected_size=int(self.record["size"]),
            expected_sha256=self.record["sha256"] or None,
        )

    def release(self) -> None:
        if self._released:
            return
        self._owner._release_reference(self.company, self.task_id, self.artifact_id)
        self._released = True

    close = release

    def __enter__(self) -> ArtifactLease:
        if self._released:
            raise ArtifactConflict("产物引用已经释放")
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


class _OpenedArtifact:
    """Context manager yielding a binary stream while retaining its lease."""

    def __init__(self, lease: ArtifactLease):
        self.lease = lease
        self.stream: BinaryIO | None = None

    @property
    def record(self) -> dict[str, Any]:
        return self.lease.record

    def __enter__(self) -> BinaryIO:
        try:
            self.stream = self.lease.open()
            return self.stream
        except BaseException:
            self.lease.release()
            raise

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.stream is not None:
            self.stream.close()
        self.lease.release()


class ArtifactStore:
    """Task-scoped artifact storage built on an existing :class:`RdStore`."""

    def __init__(self, store: RdStore, root: str | os.PathLike[str] | None = None):
        if not isinstance(store, RdStore):
            raise TypeError("ArtifactStore需要RdStore")
        self.store = store
        candidate = Path(root) if root is not None else store.root / "artifacts"
        candidate = candidate.absolute()
        if candidate.exists() and _is_reparse_or_symlink(candidate):
            raise ArtifactPathError("产物目录不能是符号链接或 junction")
        _mkdir_safe(candidate)
        _assert_directory(candidate)
        if candidate == candidate.parent:
            raise ArtifactPathError("产物目录不能是文件系统根目录")
        self.root = candidate

    @staticmethod
    def _scope_key(company: str, task_id: str) -> str:
        return hashlib.sha256((company + "\x00" + task_id).encode("utf-8")).hexdigest()

    @staticmethod
    def _new_id() -> str:
        return secrets.token_hex(16)

    def _task(self, company: str, task_id: str) -> Any:
        _validate_company_task(company, task_id)
        try:
            with self.store._db() as db:
                return self.store._task_row(db, company, task_id)
        except KeyError as exc:
            raise ArtifactNotFound("任务不存在") from exc

    def _guard_lease(self, db: Any, task_id: str, lease_token: int | None) -> Any:
        try:
            return self.store._lease_guard(db, task_id, lease_token)
        except RdConflictError as exc:
            raise ArtifactConflict("当前任务租约无效") from exc

    def _task_scope(self, company: str, task_id: str) -> Path:
        scope = self.root / self._scope_key(company, task_id)
        _mkdir_safe(scope)
        return scope

    def _artifact_row(self, company: str, task_id: str, artifact_id: str, *, db: Any) -> Any:
        _validate_company_task(company, task_id)
        if not isinstance(artifact_id, str) or not _ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise ArtifactNotFound("产物不存在")
        try:
            self.store._task_row(db, company, task_id)
        except KeyError as exc:
            raise ArtifactNotFound("任务不存在") from exc
        row = db.execute(
            "SELECT * FROM rd_artifacts WHERE id=? AND task_id=?",
            (artifact_id, task_id),
        ).fetchone()
        if not row:
            raise ArtifactNotFound("产物不存在")
        return row

    def _artifact_path(self, company: str, task_id: str, row: Any) -> Path:
        path = row["path"]
        parts = _relative_parts(path, label="产物")
        if len(parts) != 2 or parts[0] != self._scope_key(company, task_id):
            raise ArtifactPathError("产物索引路径无效")
        filename = Path(parts[1])
        if (
            not _ARTIFACT_ID_RE.fullmatch(filename.stem)
            or filename.stem != str(row["id"])
            or filename.suffix != ".blob"
        ):
            raise ArtifactPathError("产物索引路径无效")
        candidate = self.root.joinpath(*parts)
        _assert_no_reparse(self.root)
        _assert_no_reparse(candidate.parent)
        return candidate

    def _assert_artifact_file(self, path: Path, row: Any, *, verify_digest: bool = False) -> None:
        _assert_no_reparse(path.parent)
        if path.is_symlink() or _is_reparse_or_symlink(path):
            raise ArtifactIntegrityError("产物文件不可用")
        try:
            info = os.stat(path, follow_symlinks=False)
        except OSError as exc:
            raise ArtifactIntegrityError("产物文件不可用") from exc
        if not stat.S_ISREG(info.st_mode) or int(info.st_size) != int(row["size"]):
            raise ArtifactIntegrityError("产物文件校验失败")
        if verify_digest and row["sha256"]:
            _, digest = self._digest_file(path)
            if digest != row["sha256"]:
                raise ArtifactIntegrityError("产物文件校验失败")

    def _retention_expiry(self, db: Any, task: Any) -> float | None:
        if task["status"] not in TERMINAL_TASK_STATUSES:
            return None
        settings = db.execute(
            "SELECT retention_days FROM rd_platform_settings WHERE company=?",
            (task["company"],),
        ).fetchone()
        if not settings or settings["retention_days"] is None:
            return None
        days = int(settings["retention_days"])
        if days < 0:
            return None
        return float(task["updated"]) + days * _SECONDS_PER_DAY

    @staticmethod
    def _lease_blocks_cleanup(db: Any, task_id: str) -> bool:
        """Fail closed while a runner may still own or quarantine the task."""

        row = db.execute(
            "SELECT status,quarantine_reason,exit_confirmed FROM rd_leases WHERE task_id=?",
            (task_id,),
        ).fetchone()
        if row is None:
            return False
        status = str(row["status"] or "")
        if status in {"released", "completed", "closed"}:
            return False
        if status in {"active", "cancelling", "quarantined", "quarantine"}:
            return True
        # Unknown states and an unconfirmed exit are deliberately protected.
        return not bool(row["exit_confirmed"])

    @staticmethod
    def _publish_provenance(
        db: Any, task_id: str, lease_token: int | None
    ) -> tuple[str, str | None]:
        if lease_token is None:
            return "delivery", None
        attempt = db.execute(
            "SELECT id,node FROM rd_attempts WHERE task_id=? AND lease_token=? AND status='running' ORDER BY started DESC LIMIT 1",
            (task_id, lease_token),
        ).fetchone()
        if attempt is None:
            return "delivery", None
        return str(attempt["node"]), str(attempt["id"])

    def _mark_publish_failed(
        self,
        company: str,
        task_id: str,
        artifact_id: str,
        *,
        reason: str,
        lease_token: int | None,
    ) -> bool:
        """Best-effort transition for a failed publisher.

        A stale worker is not allowed to append a failure event or mutate the
        row after takeover. In that case the row remains ``publishing`` and
        the reconciler handles it after the grace period.
        """

        try:
            with self.store._tx() as db:
                self.store._task_row(db, company, task_id)
                self._guard_lease(db, task_id, lease_token)
                changed = db.execute(
                    "UPDATE rd_artifacts SET status='failed',updated=? WHERE id=? AND task_id=? AND status='publishing'",
                    (_clock(), artifact_id, task_id),
                ).rowcount
                if changed:
                    node, attempt_id = self._publish_provenance(db, task_id, lease_token)
                    self.store._event(
                        db,
                        task_id,
                        "artifact_publish_failed",
                        {"artifact_id": artifact_id, "reason": reason},
                        node=node,
                        attempt_id=attempt_id,
                        lease_token=lease_token,
                    )
                return bool(changed)
        except Exception:
            # This is cleanup after the primary failure. A stale fence or a
            # transient SQLite error is recovered by ``reconcile``.
            return False

    def _publish_stream(
        self,
        company: str,
        task_id: str,
        kind: str,
        source: BinaryIO,
        *,
        expected_sha256: str | None = None,
        lease_token: int | None = None,
    ) -> dict[str, Any]:
        company, task_id = _validate_company_task(company, task_id)
        kind = _validate_kind(kind)
        expected = (
            _validate_sha256(expected_sha256, label="expected_sha256")
            if expected_sha256 is not None
            else None
        )
        artifact_id = self._new_id()
        filename = artifact_id + ".blob"
        relative = f"{self._scope_key(company, task_id)}/{filename}"
        stage: Path | None = None
        final: Path | None = None
        published = False
        # Insert a non-readable index row before writing bytes. Its timestamp
        # gives the reconciler a durable ownership marker for an active .part.
        now = _clock()
        try:
            with self.store._tx() as db:
                try:
                    task = self.store._task_row(db, company, task_id)
                except KeyError as exc:
                    raise ArtifactNotFound("任务不存在") from exc
                self._guard_lease(db, task_id, lease_token)
                expires_at = self._retention_expiry(db, task)
                db.execute(
                    "INSERT INTO rd_artifacts(id,task_id,kind,path,sha256,size,status,ref_count,expires_at,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        artifact_id,
                        task_id,
                        kind,
                        relative,
                        expected or "",
                        0,
                        "publishing",
                        0,
                        expires_at,
                        now,
                        now,
                    ),
                )
                publish_node, publish_attempt_id = self._publish_provenance(
                    db, task_id, lease_token
                )
                self.store._event(
                    db,
                    task_id,
                    "artifact_publish_started",
                    {"artifact_id": artifact_id, "kind": kind},
                    node=publish_node,
                    attempt_id=publish_attempt_id,
                    lease_token=lease_token,
                )
            task_dir = self._task_scope(company, task_id)
            final = task_dir / filename
            fd, stage_name = tempfile.mkstemp(
                prefix=f".{artifact_id}.", suffix=".part", dir=task_dir
            )
            stage = Path(stage_name)
            _assert_no_reparse(stage)
            with os.fdopen(fd, "wb") as destination:
                size, digest = _copy_hashed(source, destination)
            if expected is not None and digest != expected:
                self._mark_publish_failed(
                    company,
                    task_id,
                    artifact_id,
                    reason="checksum_mismatch",
                    lease_token=lease_token,
                )
                raise ArtifactIntegrityError("产物sha256不匹配")
            _fsync_directory(task_dir)
            # Fence once immediately before the final filesystem mutation. The
            # index transaction below fences again before its event/reference.
            with self.store._tx() as db:
                self.store._task_row(db, company, task_id)
                self._guard_lease(db, task_id, lease_token)
            if final.exists() or final.is_symlink():
                raise ArtifactConflict("产物标识冲突")
            os.replace(stage, final)
            stage = None
            _fsync_directory(task_dir)
            with self.store._tx() as db:
                task = self.store._task_row(db, company, task_id)
                self._guard_lease(db, task_id, lease_token)
                changed = db.execute(
                    "UPDATE rd_artifacts SET sha256=?,size=?,status='available',updated=? WHERE id=? AND task_id=? AND status='publishing'",
                    (digest, size, _clock(), artifact_id, task_id),
                ).rowcount
                if changed != 1:
                    raise ArtifactConflict("产物发布状态已改变")
                self.store._event(
                    db,
                    task_id,
                    "artifact_published",
                    {"artifact_id": artifact_id, "kind": kind, "sha256": digest, "size": size},
                    node=publish_node,
                    attempt_id=publish_attempt_id,
                    lease_token=lease_token,
                )
            published = True
            return self.metadata(company, task_id, artifact_id)
        except ArtifactIntegrityError:
            raise
        except ArtifactError:
            raise
        except (OSError, ValueError, TypeError) as exc:
            self._mark_publish_failed(
                company,
                task_id,
                artifact_id,
                reason="filesystem_or_transaction",
                lease_token=lease_token,
            )
            raise _safe_error("产物发布失败") from exc
        finally:
            if stage is not None:
                with contextlib.suppress(ArtifactError):
                    _unlink_safe(stage)
            if not published and final is not None and final.exists():
                # The publishing row remains for age-based reconciliation.
                with contextlib.suppress(ArtifactError):
                    _unlink_safe(final)

    def publish_bytes(
        self,
        company: str,
        task_id: str,
        kind: str,
        data: bytes | bytearray | memoryview,
        *,
        expected_sha256: str | None = None,
        lease_token: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("publish_bytes需要二进制内容")
        return self._publish_stream(
            company,
            task_id,
            kind,
            io.BytesIO(bytes(data)),
            expected_sha256=expected_sha256,
            lease_token=lease_token,
        )

    def publish_file(
        self,
        company: str,
        task_id: str,
        kind: str,
        source: str | os.PathLike[str],
        *,
        expected_sha256: str | None = None,
        lease_token: int | None = None,
    ) -> dict[str, Any]:
        source_path = Path(source).absolute()
        _assert_no_reparse(source_path.parent)
        if source_path.is_symlink() or _is_reparse_or_symlink(source_path):
            raise ArtifactPathError("产物输入不能是符号链接或 junction")
        try:
            info = os.stat(source_path, follow_symlinks=False)
        except OSError as exc:
            raise ArtifactError("产物输入不可读") from exc
        if not stat.S_ISREG(info.st_mode):
            raise ArtifactError("产物输入不是普通文件")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(source_path, flags)
        except OSError as exc:
            raise ArtifactError("产物输入不可读") from exc
        try:
            with os.fdopen(fd, "rb") as source_stream:
                return self._publish_stream(
                    company,
                    task_id,
                    kind,
                    source_stream,
                    expected_sha256=expected_sha256,
                    lease_token=lease_token,
                )
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("产物输入不可读") from exc

    def metadata(self, company: str, task_id: str, artifact_id: str) -> dict[str, Any]:
        with self.store._db() as db:
            return _record(self._artifact_row(company, task_id, artifact_id, db=db))

    def list(self, company: str, task_id: str) -> list[dict[str, Any]]:
        company, task_id = _validate_company_task(company, task_id)
        with self.store._db() as db:
            try:
                self.store._task_row(db, company, task_id)
            except KeyError as exc:
                raise ArtifactNotFound("任务不存在") from exc
            rows = db.execute(
                "SELECT * FROM rd_artifacts WHERE task_id=? ORDER BY created,id",
                (task_id,),
            ).fetchall()
            return [_record(row) for row in rows]

    def _acquire(self, company: str, task_id: str, artifact_id: str) -> ArtifactLease:
        with self.store._tx() as db:
            row = self._artifact_row(company, task_id, artifact_id, db=db)
            if row["status"] != "available":
                raise ArtifactConflict("产物当前不可读取")
            changed = db.execute(
                "UPDATE rd_artifacts SET ref_count=ref_count+1,updated=? WHERE id=? AND task_id=? AND status='available'",
                (_clock(), artifact_id, task_id),
            ).rowcount
            if changed != 1:
                raise ArtifactConflict("产物当前不可读取")
            updated = db.execute(
                "SELECT * FROM rd_artifacts WHERE id=? AND task_id=?",
                (artifact_id, task_id),
            ).fetchone()
            path = self._artifact_path(company, task_id, updated)
            record = _record(updated)
        try:
            self._assert_artifact_file(path, updated)
        except ArtifactError:
            self._release_reference(company, task_id, artifact_id)
            raise
        return ArtifactLease(self, company, task_id, artifact_id, record, path)

    def acquire_download(self, company: str, task_id: str, artifact_id: str) -> ArtifactLease:
        return self._acquire(company, task_id, artifact_id)

    def open_download(self, company: str, task_id: str, artifact_id: str) -> ArtifactLease:
        """Compatibility alias for callers that need the lease and path."""

        return self.acquire_download(company, task_id, artifact_id)

    def open(
        self, company: str, task_id: str, artifact_id: str, *, public: bool = False
    ) -> _OpenedArtifact:
        lease = self._acquire(company, task_id, artifact_id)
        if public and lease.record["kind"] not in PUBLIC_ARTIFACT_KINDS:
            lease.release()
            raise ArtifactForbidden("该产物类型不允许公开下载")
        return _OpenedArtifact(lease)

    def pin(self, company: str, task_id: str, artifact_id: str) -> ArtifactLease:
        """Create a durable reference; release it when the checkpoint is gone."""

        return self._acquire(company, task_id, artifact_id)

    def unpin(self, pin: ArtifactLease) -> None:
        if not isinstance(pin, ArtifactLease) or pin._owner is not self:
            raise TypeError("pin不是当前ArtifactStore的引用")
        pin.release()

    def _release_reference(self, company: str, task_id: str, artifact_id: str) -> None:
        with self.store._tx() as db:
            changed = db.execute(
                "UPDATE rd_artifacts SET ref_count=ref_count-1,updated=? WHERE id=? AND task_id=? AND ref_count>0",
                (_clock(), artifact_id, task_id),
            ).rowcount
            if changed != 1:
                # A second release is idempotent; a row removed by an external
                # migration is also safe to ignore during response cleanup.
                return

    def restore(
        self,
        company: str,
        task_id: str,
        artifact_id: str,
        destination_root: str | os.PathLike[str],
        relative_path: str | os.PathLike[str],
        *,
        overwrite: bool = False,
    ) -> Path:
        """Restore an artifact into a caller-owned, link-free workspace path."""

        parts = _relative_parts(relative_path, label="恢复目标")
        destination = Path(destination_root).absolute()
        if destination == destination.parent:
            raise ArtifactPathError("恢复目录不能是文件系统根目录")
        _mkdir_safe(destination)
        lease = self._acquire(company, task_id, artifact_id)
        stage: Path | None = None
        target = destination.joinpath(*parts)
        try:
            _mkdir_safe(target.parent)
            _assert_no_reparse(target.parent)
            if target.exists() or target.is_symlink():
                if target.is_symlink() or _is_reparse_or_symlink(target):
                    raise ArtifactPathError("恢复目标不能是符号链接或 junction")
                if not overwrite:
                    raise ArtifactConflict("恢复目标已存在")
            fd, stage_name = tempfile.mkstemp(
                prefix=".rd-restore-", suffix=".part", dir=target.parent
            )
            stage = Path(stage_name)
            with os.fdopen(fd, "wb") as destination_stream, lease.open() as source_stream:
                size, digest = _copy_hashed(source_stream, destination_stream)
            if size != int(lease.record["size"]) or digest != lease.record["sha256"]:
                raise ArtifactIntegrityError("产物恢复校验失败")
            _fsync_directory(target.parent)
            os.replace(stage, target)
            stage = None
            _fsync_directory(target.parent)
            return target
        except ArtifactError:
            raise
        except OSError as exc:
            raise ArtifactError("产物恢复失败") from exc
        finally:
            if stage is not None:
                with contextlib.suppress(ArtifactError):
                    _unlink_safe(stage)
            lease.release()

    def _mark_delete_failed(
        self, company: str, task_id: str, artifact_id: str, error: str = ""
    ) -> None:
        with self.store._tx() as db:
            row = db.execute(
                "SELECT * FROM rd_artifacts WHERE id=? AND task_id=?",
                (artifact_id, task_id),
            ).fetchone()
            if not row:
                return
            now = _clock()
            db.execute(
                "UPDATE rd_artifacts SET status='delete_failed',updated=? WHERE id=? AND task_id=?",
                (now, artifact_id, task_id),
            )
            self.store._event(
                db,
                task_id,
                "artifact_delete_failed",
                {"artifact_id": artifact_id, "error": error[:256]},
                node="cleanup",
            )

    def _finalize_delete(
        self, company: str, task_id: str, artifact_id: str, path: Path
    ) -> bool | None:
        # Recheck runner ownership immediately before the filesystem mutation.
        # A terminal status can be committed just before a quarantine update;
        # in that race, leave ``deleting`` for a later reconciler pass.
        with self.store._tx() as db:
            task = self.store._task_row(db, company, task_id)
            # A reconciler may observe a pending deletion after a task was
            # reopened.  Deletion is valid only for a terminal task whose
            # explicit retention deadline has passed; fail closed otherwise.
            if task["status"] not in TERMINAL_TASK_STATUSES:
                return None
            if self._lease_blocks_cleanup(db, task_id):
                return None
            row = db.execute(
                "SELECT * FROM rd_artifacts WHERE id=? AND task_id=?",
                (artifact_id, task_id),
            ).fetchone()
            if not row:
                return True
            if row["status"] not in {"deleting", "delete_failed"} or int(row["ref_count"]) != 0:
                return None
            try:
                if row["expires_at"] is None or float(row["expires_at"]) > _clock():
                    return None
            except (TypeError, ValueError):
                return None
            try:
                _unlink_safe(path)
            except (ArtifactError, OSError):
                db.execute(
                    "UPDATE rd_artifacts SET status='delete_failed',updated=? WHERE id=? AND task_id=?",
                    (_clock(), artifact_id, task_id),
                )
                self.store._event(
                    db,
                    task_id,
                    "artifact_delete_failed",
                    {"artifact_id": artifact_id, "error": "filesystem_error"},
                    node="cleanup",
                )
                return False
            db.execute(
                "UPDATE rd_artifacts SET status='expired',updated=? WHERE id=? AND task_id=? AND status IN ('deleting','delete_failed') AND ref_count=0",
                (_clock(), artifact_id, task_id),
            )
            self.store._event(
                db,
                task_id,
                "artifact_expired",
                {"artifact_id": artifact_id},
                node="cleanup",
            )
            return True

    def _hash_file(self, path: Path) -> tuple[int, str]:
        _assert_no_reparse(path.parent)
        self._assert_artifact_file(path, {"size": path.stat().st_size})
        return self._digest_file(path)

    @staticmethod
    def _digest_file(path: Path) -> tuple[int, str]:
        digest = hashlib.sha256()
        size = 0
        try:
            with _open_regular(path) as source:
                while True:
                    chunk = source.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    digest.update(chunk)
                    size += len(chunk)
        except OSError as exc:
            raise ArtifactIntegrityError("产物文件暂不可读") from exc
        return size, digest.hexdigest()

    def _recover_publishing(
        self,
        company: str,
        task_id: str,
        artifact_id: str,
        row: Any,
    ) -> str:
        """Promote a fully renamed publishing file or close the stale row."""

        try:
            path = self._artifact_path(company, task_id, row)
            if path.exists() and not path.is_symlink():
                size, digest = self._hash_file(path)
                expected = row["sha256"] or None
                if expected and expected != digest:
                    raise ArtifactIntegrityError("产物恢复校验失败")
                with self.store._tx() as db:
                    current = db.execute(
                        "SELECT * FROM rd_artifacts WHERE id=? AND task_id=? AND status='publishing'",
                        (artifact_id, task_id),
                    ).fetchone()
                    if not current:
                        return "skipped"
                    self.store._task_row(db, company, task_id)
                    if self._lease_blocks_cleanup(db, task_id):
                        return "skipped"
                    db.execute(
                        "UPDATE rd_artifacts SET sha256=?,size=?,status='available',updated=? WHERE id=? AND task_id=? AND status='publishing'",
                        (digest, size, _clock(), artifact_id, task_id),
                    )
                    self.store._event(
                        db,
                        task_id,
                        "artifact_publish_recovered",
                        {"artifact_id": artifact_id, "sha256": digest, "size": size},
                        node="delivery",
                    )
                return "recovered"
        except ArtifactError:
            pass
        # A stale row without a valid final file is retained as a failed index;
        # its temporary/final files are removed by the caller's scan.
        with self.store._tx() as db:
            current = db.execute(
                "SELECT * FROM rd_artifacts WHERE id=? AND task_id=? AND status='publishing'",
                (artifact_id, task_id),
            ).fetchone()
            if not current or self._lease_blocks_cleanup(db, task_id):
                return "skipped"
            db.execute(
                "UPDATE rd_artifacts SET status='failed',updated=? WHERE id=? AND task_id=? AND status='publishing'",
                (_clock(), artifact_id, task_id),
            )
            self.store._event(
                db,
                task_id,
                "artifact_publish_failed",
                {"artifact_id": artifact_id, "reason": "stale_or_corrupt_publish"},
                node="delivery",
            )
        return "failed"

    def _remove_orphan_atomically(
        self, candidate: Path, relative: str, current: float, age: float
    ) -> str:
        """Recheck ownership while holding SQLite's write transaction."""

        with self.store._tx() as db:
            if candidate.suffix == ".blob":
                row = db.execute(
                    "SELECT status FROM rd_artifacts WHERE path=?",
                    (relative,),
                ).fetchone()
                if row and row["status"] in {
                    "available",
                    "publishing",
                    "deleting",
                    "delete_failed",
                }:
                    return "indexed"
            else:
                scope = relative.split("/", 1)[0]
                rows = db.execute(
                    "SELECT updated FROM rd_artifacts WHERE status='publishing' AND path LIKE ?",
                    (scope + "/%",),
                ).fetchall()
                if any(current - float(row["updated"]) < age for row in rows):
                    return "owned"
            try:
                _unlink_safe(candidate)
            except FileNotFoundError:
                return "missing"
            return "removed"

    def _schedule_expiry(self, db, row):
        retention = row["retention_days"]
        if retention is None or int(retention) < 0:
            return None
        expires = float(row["task_updated"]) + int(retention) * _SECONDS_PER_DAY
        db.execute(
            "UPDATE rd_artifacts SET expires_at=?,updated=? WHERE id=? AND task_id=? AND expires_at IS NULL",
            (expires, _clock(), row["id"], row["task_id"]),
        )
        self.store._event(
            db,
            row["task_id"],
            "artifact_expiry_scheduled",
            {"artifact_id": row["id"], "expires_at": expires},
            node="cleanup",
        )
        return expires

    def _evaluate_sweep_row(self, db, company, row, current, result, candidates) -> None:
        if self._lease_blocks_cleanup(db, row["task_id"]):
            result["skipped"] += 1
            return
        expires = row["expires_at"]
        if expires is None:
            expires = self._schedule_expiry(db, row)
            if expires is None:
                result["skipped"] += 1
                return
            result["scheduled"] += 1
        if float(expires) > current:
            result["skipped"] += 1
            return
        changed = db.execute(
            "UPDATE rd_artifacts SET status='deleting',updated=? WHERE id=? AND task_id=? AND ref_count=0 AND status IN ('available','deleting','delete_failed')",
            (_clock(), row["id"], row["task_id"]),
        ).rowcount
        if changed != 1:
            result["skipped"] += 1
            return
        self.store._event(
            db,
            row["task_id"],
            "artifact_delete_started",
            {"artifact_id": row["id"]},
            node="cleanup",
        )
        try:
            path = self._artifact_path(company, row["task_id"], row)
        except ArtifactError:
            path = self.root / "__invalid_artifact_path__"
        candidates.append((row["task_id"], row["id"], path))

    def sweep(self, company: str, *, now: float | None = None, limit: int = 100) -> dict[str, int]:
        """Schedule and remove expired artifacts for terminal tasks.

        Expiry is anchored to the task's terminal ``updated`` timestamp and the
        explicitly saved platform ``retention_days``. A null setting never
        triggers deletion. The index row remains with status ``expired``.
        """

        company, _ = _validate_company_task(company, "sweep-task")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10_000:
            raise ValueError("清理数量无效")
        current = _clock() if now is None else float(now)
        if not math.isfinite(current):
            raise ValueError("清理时间无效")
        candidates: list[tuple[str, str, Path]] = []
        result = {"scheduled": 0, "expired": 0, "failed": 0, "skipped": 0}
        with self.store._tx() as db:
            rows = db.execute(
                """
                SELECT a.*, t.company AS task_company, t.status AS task_status, t.updated AS task_updated,
                       s.retention_days AS retention_days
                FROM rd_artifacts a
                JOIN rd_tasks t ON t.id=a.task_id AND t.company=?
                LEFT JOIN rd_platform_settings s ON s.company=t.company
                WHERE t.status IN ('succeeded','failed','cancelled')
                  AND a.status IN ('available','deleting','delete_failed')
                ORDER BY a.created,a.id
                LIMIT ?
                """,
                (company, limit),
            ).fetchall()
            for row in rows:
                self._evaluate_sweep_row(db, company, row, current, result, candidates)
        for task_id, artifact_id, path in candidates:
            if path.name == "__invalid_artifact_path__":
                self._mark_delete_failed(company, task_id, artifact_id, "索引路径无效")
                result["failed"] += 1
            elif (
                delete_result := self._finalize_delete(company, task_id, artifact_id, path)
            ) is True:
                result["expired"] += 1
            elif delete_result is None:
                result["skipped"] += 1
            else:
                result["failed"] += 1
        return result

    def _collect_pending(self, db, company, current, age, result):
        indexed_active: set[str] = set()
        owned_scopes: set[str] | None = set() if company is not None else None
        active_staging_scopes: set[str] = set()
        pending_publish: list[tuple[str, str, str, Any, Path]] = []
        pending_delete: list[tuple[str, str, str, Path]] = []
        if company is None:
            rows = db.execute(
                "SELECT a.*,t.company AS task_company FROM rd_artifacts a JOIN rd_tasks t ON t.id=a.task_id"
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT a.*,t.company AS task_company FROM rd_artifacts a JOIN rd_tasks t ON t.id=a.task_id WHERE t.company=?",
                (company,),
            ).fetchall()
        for row in rows:
            status = str(row["status"])
            try:
                path = self._artifact_path(row["task_company"], row["task_id"], row)
            except ArtifactError:
                path = self.root / "__invalid_artifact_path__"
            if status in {"available", "publishing", "deleting", "delete_failed"}:
                indexed_active.add(str(row["path"]))
            if owned_scopes is not None:
                owned_scopes.add(str(row["path"]).split("/", 1)[0])
            if status == "publishing":
                if (
                    self._lease_blocks_cleanup(db, row["task_id"])
                    or current - float(row["updated"]) < age
                ):
                    active_staging_scopes.add(str(row["path"]).split("/", 1)[0])
                    result["skipped"] += 1
                    continue
                pending_publish.append((row["task_company"], row["task_id"], row["id"], row, path))
                continue
            if status not in {"deleting", "delete_failed"}:
                continue
            if self._lease_blocks_cleanup(db, row["task_id"]):
                result["skipped"] += 1
                continue
            pending_delete.append((row["task_company"], row["task_id"], row["id"], path))
        return indexed_active, owned_scopes, active_staging_scopes, pending_publish, pending_delete

    def _process_pending_publish(self, pending_publish, indexed_active, result) -> None:
        for item_company, task_id, artifact_id, row, path in pending_publish:
            if path.name == "__invalid_artifact_path__":
                self._mark_publish_failed(
                    item_company,
                    task_id,
                    artifact_id,
                    reason="invalid_index_path",
                    lease_token=None,
                )
                recovered = "failed"
            else:
                recovered = self._recover_publishing(item_company, task_id, artifact_id, row)
            relative = str(row["path"])
            if recovered == "recovered":
                result["recovered"] += 1
            elif recovered == "failed":
                result["failed"] += 1
                indexed_active.discard(relative)
            else:
                result["skipped"] += 1

    def _process_pending_delete(self, pending_delete, result) -> None:
        for item_company, task_id, artifact_id, path in pending_delete:
            if path.name == "__invalid_artifact_path__":
                self._mark_delete_failed(item_company, task_id, artifact_id, "索引路径无效")
                result["failed"] += 1
            elif (
                delete_result := self._finalize_delete(item_company, task_id, artifact_id, path)
            ) is True:
                result["expired"] += 1
            elif delete_result is None:
                result["skipped"] += 1
            else:
                result["failed"] += 1

    def _sweep_orphans(
        self, indexed_active, owned_scopes, active_staging_scopes, current, age, result
    ) -> None:
        _assert_directory(self.root)
        for directory, subdirectories, filenames in os.walk(
            self.root, topdown=True, followlinks=False
        ):
            directory_path = Path(directory)
            if _is_reparse_or_symlink(directory_path):
                subdirectories[:] = []
                continue
            safe_subdirectories: list[str] = []
            for name in subdirectories:
                candidate = directory_path / name
                if _is_reparse_or_symlink(candidate):
                    continue
                safe_subdirectories.append(name)
            subdirectories[:] = safe_subdirectories
            for name in filenames:
                candidate = directory_path / name
                self._process_orphan_candidate(
                    candidate,
                    indexed_active,
                    owned_scopes,
                    active_staging_scopes,
                    current,
                    age,
                    result,
                )

    def _process_orphan_candidate(
        self, candidate, indexed_active, owned_scopes, active_staging_scopes, current, age, result
    ) -> None:
        if candidate.suffix not in {".blob", ".part"} or _is_reparse_or_symlink(candidate):
            return
        try:
            age_seconds = current - candidate.stat().st_mtime
        except OSError:
            return
        relative = candidate.relative_to(self.root).as_posix()
        scope = relative.split("/", 1)[0]
        if owned_scopes is not None and scope not in owned_scopes:
            return
        if candidate.suffix == ".part" and scope in active_staging_scopes:
            result["skipped"] += 1
            return
        if age_seconds < age:
            result["skipped"] += 1
            return
        if candidate.suffix == ".blob" and relative in indexed_active:
            return
        try:
            state = self._remove_orphan_atomically(candidate, relative, current, age)
            if state == "removed":
                result["orphans"] += 1
            elif state in {"owned", "indexed"}:
                result["skipped"] += 1
        except ArtifactError:
            result["failed"] += 1

    def reconcile(
        self,
        company: str | None = None,
        *,
        now: float | None = None,
        orphan_age: float = 300.0,
    ) -> dict[str, int]:
        """Recover interrupted publishes/deletes and remove old orphan files.

        A recent ``publishing`` row is the ownership marker for an active
        ``.part`` file. The marker is read in the same SQLite transaction as
        the recovery decision; old staging files are only removed after that
        check, so a concurrent publisher is not mistaken for an orphan.
        """

        current = _clock() if now is None else float(now)
        age = float(orphan_age)
        if not math.isfinite(current) or not math.isfinite(age) or age < 0:
            raise ValueError("恢复时间参数无效")
        if company is not None and (not isinstance(company, str) or not company.strip()):
            raise ValueError("公司标识无效")

        result = {"recovered": 0, "expired": 0, "failed": 0, "orphans": 0, "skipped": 0}
        with self.store._tx() as db:
            (
                indexed_active,
                owned_scopes,
                active_staging_scopes,
                pending_publish,
                pending_delete,
            ) = self._collect_pending(db, company, current, age, result)

        self._process_pending_publish(pending_publish, indexed_active, result)
        self._process_pending_delete(pending_delete, result)
        self._sweep_orphans(
            indexed_active, owned_scopes, active_staging_scopes, current, age, result
        )
        return result


__all__ = [
    "PUBLIC_ARTIFACT_KINDS",
    "ArtifactConflict",
    "ArtifactError",
    "ArtifactForbidden",
    "ArtifactIntegrityError",
    "ArtifactLease",
    "ArtifactNotFound",
    "ArtifactPathError",
    "ArtifactStore",
]
