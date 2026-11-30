"""Image identity and guarded build coordination for a configured execution host."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .storage import ConflictError, RdStore

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


@dataclass(frozen=True)
class ImageInputs:
    root: Path
    dockerfile: str
    dependencies: tuple[str, ...]

    def fingerprint(self) -> str:
        for ancestor in (self.root, *self.root.parents):
            info = ancestor.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x0400:
                raise ValueError("镜像构建根目录不能经过符号链接或联接目录")
        root = self.root.resolve(strict=True)
        digest = hashlib.sha256()
        for role, name in [
            ("dockerfile", self.dockerfile),
            *(("dependency", value) for value in sorted(set(self.dependencies))),
        ]:
            relative = PurePosixPath(name)
            if (
                not name
                or relative.is_absolute()
                or relative.as_posix() != name
                or "\\" in name
                or ":" in name
                or any(x.casefold() in {"..", ".", ".git"} for x in relative.parts)
            ):
                raise ValueError("镜像输入文件必须是仓库内的相对路径")
            file = root
            for part in relative.parts:
                file = file / part
                info = file.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x0400:
                    raise ValueError("镜像输入不能经过符号链接或联接目录")
            if file.is_dir():
                body = hashlib.sha256()
                entries: list[tuple[bytes, bytes, bytes]] = []
                self._walk(file, relative, entries)
                if not entries:
                    raise ValueError("镜像输入目录为空")
                for kind, entry_name, payload in entries:
                    key = kind + b"\0" + entry_name
                    body.update(len(key).to_bytes(8, "big"))
                    body.update(key)
                    body.update(len(payload).to_bytes(8, "big"))
                    body.update(payload)
                payload_digest = body.digest()
            elif file.is_file():
                with file.open("rb") as stream:
                    payload_digest = hashlib.file_digest(stream, "sha256").digest()
            else:
                raise ValueError("镜像输入必须是常规文件或目录")
            key = f"{role}\0{name}".encode()
            digest.update(len(key).to_bytes(8, "big"))
            digest.update(key)
            digest.update(payload_digest)
        return digest.hexdigest()

    @staticmethod
    def _walk(
        directory: Path, prefix: PurePosixPath, entries: list[tuple[bytes, bytes, bytes]]
    ) -> None:
        """Record a dependency tree deterministically; symlinks are hashed by target, never followed."""
        with os.scandir(directory) as children:
            ordered = sorted(children, key=lambda item: os.fsencode(item.name))
        for child in ordered:
            info = child.stat(follow_symlinks=False)
            relative = prefix / child.name
            encoded = os.fsencode(relative.as_posix())
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x0400:
                entries.append((b"l", encoded, os.fsencode(os.readlink(child.path))))
            elif stat.S_ISDIR(info.st_mode):
                entries.append((b"d", encoded, b""))
                ImageInputs._walk(Path(child.path), relative, entries)
            elif stat.S_ISREG(info.st_mode):
                with open(child.path, "rb") as stream:
                    entries.append((b"f", encoded, hashlib.file_digest(stream, "sha256").digest()))
            else:
                raise ValueError("镜像输入包含非常规文件")


@dataclass(frozen=True)
class BuiltImage:
    input_hash: str
    digest: str
    reused: bool


@dataclass(frozen=True)
class TaskContainer:
    """Typed launch options require the host to supply the chosen execution policy."""

    image: BuiltImage
    workspace: Path
    network: str
    user: str

    def arguments(self, command: tuple[str, ...]) -> list[str]:
        workspace = str(self.workspace)
        if (
            not self.workspace.is_absolute()
            or any(c in workspace for c in (",", "\x00", "\n"))
            or not _DIGEST.fullmatch(self.image.digest)
        ):
            raise ValueError("容器需要已核验镜像和任务专用挂载路径")
        if (
            not isinstance(self.network, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", self.network)
            or self.network in {"host", "default"}
        ):
            raise ValueError("需要显式批准的容器网络，宿主网络不可用")
        if not isinstance(self.user, str) or not re.fullmatch(
            r"[1-9][0-9]*:[1-9][0-9]*", self.user
        ):
            raise ValueError("需要专用非 root 容器用户和组")
        if not command or any(not isinstance(arg, str) or "\x00" in arg for arg in command):
            raise ValueError("容器执行参数无效")
        return [
            "run",
            "--network",
            self.network,
            "--user",
            self.user,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--mount",
            f"type=bind,src={workspace},target=/workspace",
            "--workdir",
            "/workspace",
            self.image.digest,
            *command,
        ]


class ImageCatalog:
    """Cache full input hashes and actual image digests. The host owns build policy."""

    def __init__(self, store: RdStore):
        self.store = store

    def ensure(
        self, company, project_id, inputs: ImageInputs, *, build, inspect, retry=False
    ) -> BuiltImage:
        fingerprint = inputs.fingerprint()
        key = company, project_id, fingerprint
        with self.store._tx() as db:
            found = db.execute(
                """SELECT status,digest FROM rd_image_builds
                                  WHERE company=? AND project_id=? AND input_hash=?""",
                key,
            ).fetchone()
            cached = found["digest"] if found and found["status"] == "ready" else None
            if found and found["status"] == "building":
                raise ConflictError("同一输入的镜像正在构建或等待核对")
            if found and found["status"] == "failed" and not retry:
                raise ConflictError("该输入的镜像构建失败，等待显式重试")
            if cached is None:
                db.execute(
                    """INSERT INTO rd_image_builds(company,project_id,input_hash,status,updated)
                              VALUES(?,?,?,'building',?)
                              ON CONFLICT(company,project_id,input_hash) DO UPDATE SET
                                  status='building',digest=NULL,error=NULL,updated=excluded.updated""",
                    (*key, time.time()),
                )
        if cached is not None:
            if inspect(cached) != cached:
                raise ConflictError("记录的镜像在执行宿主不可用，等待镜像核对")
            return BuiltImage(fingerprint, cached, True)
        try:
            actual = build(inputs)
            if (
                not isinstance(actual, str)
                or not _DIGEST.fullmatch(actual)
                or inspect(actual) != actual
            ):
                raise ValueError("构建结果缺少可核验的镜像 digest")
            if inputs.fingerprint() != fingerprint:
                raise ConflictError("构建期间输入变化，不能沿用该结果")
        except Exception:
            self._finish(key, "failed", None, "镜像构建失败或输入无法核对")
            raise
        self._finish(key, "ready", actual, None)
        return BuiltImage(fingerprint, actual, False)

    def _finish(self, key, status, digest, error):
        with self.store._tx() as db:
            db.execute(
                """UPDATE rd_image_builds SET status=?,digest=?,error=?,updated=?
                          WHERE company=? AND project_id=? AND input_hash=? AND status='building' """,
                (status, digest, error, time.time(), *key),
            )

    def reconcile_interrupted(self, company, project_id, input_hash, *, builder_stopped):
        """Make an orphaned build eligible for an explicit retry after host confirmation."""
        if builder_stopped is not True or not re.fullmatch(r"[0-9a-f]{64}", input_hash):
            raise ConflictError("需先确认旧构建进程退出并核对输入 hash")
        self._finish(
            (company, project_id, input_hash), "failed", None, "中断后已确认旧构建进程退出"
        )


def checkpoint_before_switch(
    previous: BuiltImage, replacement: BuiltImage, *, save_and_stop
) -> bool:
    """Return whether checks must rerun on the new environment after confirmed stop."""
    if previous.input_hash == replacement.input_hash and previous.digest == replacement.digest:
        return False
    receipt = save_and_stop()
    if not receipt.checkpointed or not receipt.stopped:
        raise ConflictError("旧环境尚未确认保存和停止")
    return True
