"""Host-owned Git snapshots and create-only initialization for requirements."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from .requirements import RequirementStore
from .sources import probe_remote, ssh_prefix
from .storage import ConflictError
from .workspace import WorkspaceError, WorkspaceManager

SHA = re.compile(r"[0-9a-f]{40}")
BASELINE = "baseline"
MANIFEST_NAMES = {
    "pyproject.toml",
    "package.json",
    "go.mod",
    "Cargo.toml",
    "pom.xml",
    "openapi.yaml",
    "openapi.json",
}


EXTENSIONS = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".vue",
    ".svelte",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".c",
    ".h",
    ".cpp",
    ".rb",
    ".php",
    ".swift",
    ".sh",
    ".sql",
    ".html",
    ".css",
}


class RequirementGit:
    def __init__(self, requirements: RequirementStore, manager: WorkspaceManager):
        self.requirements, self.manager = requirements, manager
        self.root = requirements.store.root / "requirement-bases"

    def path(self, sha: str) -> Path:
        if not SHA.fullmatch(sha):
            raise ValueError("Git 提交编号无效")
        return self.root / (sha + ".git")

    def checked(self, sha: str) -> Path:
        path = self.path(sha)
        if self.rev(path, f"refs/heads/{BASELINE}") != sha:
            raise ConflictError("需求冻结的 Git 基线不一致")
        return path

    def ensure(self, sha: str, remote: str, credentials: dict | None) -> Path:
        """Materialize the frozen base mirror from the remote when it is missing.

        Mirrors are created once at bind time for the head of that moment. Any
        requirement frozen after the remote head moved references a sha nobody
        pinned, so dispatch must re-materialize the mirror — otherwise every
        requirement after the first one fails in the repository node.
        """
        path = self.path(sha)
        if path.is_dir():
            return self.checked(sha)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "repo.git"
            self.manager._run(
                [
                    *ssh_prefix(credentials),
                    "-c",
                    "protocol.file.allow=always",
                    "clone",
                    "--bare",
                    "--no-tags",
                    "--",
                    remote,
                    str(source),
                ],
                timeout=300,
            )
            self.manager._run(
                ["rev-parse", "--verify", f"{sha}^{{commit}}"], cwd=source, timeout=30
            )
            return self.pin(source, sha)

    def rev(self, source: Path, ref: str) -> str:
        return (
            self.manager._run(["rev-parse", "--verify", ref], cwd=source, timeout=30)
            .stdout.decode("ascii")
            .strip()
        )

    def pin(self, source: Path, sha: str) -> Path:
        target = self.path(sha)
        if not target.exists():
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root) as temporary:
                stage = Path(temporary) / "bare.git"
                self.manager._run(["init", "--bare", "-b", BASELINE, str(stage)], timeout=30)
                self.manager._run(
                    [
                        "-c",
                        "protocol.file.allow=always",
                        "fetch",
                        "--no-tags",
                        "--",
                        str(source),
                        f"{sha}:refs/heads/{BASELINE}",
                    ],
                    cwd=stage,
                    timeout=120,
                )
                try:
                    os.replace(stage, target)
                except OSError:
                    if not target.is_dir():
                        raise
        return self.checked(sha)

    def inspect(
        self, remote: str, credentials: dict | None, branch: str | None, *, initialize: bool = False
    ) -> tuple[str, str, dict[str, Any], bool]:
        state = probe_remote(remote, credentials)
        if not state["ok"]:
            raise ConflictError("无法核对 Git 远端，请检查 SSH 授权")
        if branch is not None:
            self.manager._run(["check-ref-format", f"refs/heads/{branch}"], timeout=20)
        if state["empty"]:
            if not initialize or not branch:
                raise ConflictError("空仓需要确认默认分支并授权首次写入")
            sha = self._initialize(remote, credentials, branch)
            return branch, sha, self.summary(sha), True
        tracked = state["default_branch"]
        if tracked and branch and tracked != branch:
            raise ConflictError(f"远端默认分支为 {tracked}，请按该分支绑定")
        branch = tracked or branch
        if branch not in state["branches"]:
            raise ConflictError("远端未公布默认分支，请选择一个现有分支")
        if branch is None:
            raise RuntimeError("branch resolution invariant violated")
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "repo.git"
            self.manager._run(
                [
                    *ssh_prefix(credentials),
                    "-c",
                    "protocol.file.allow=always",
                    "clone",
                    "--bare",
                    "--no-local",
                    "--single-branch",
                    "--no-tags",
                    "--branch",
                    branch,
                    "--",
                    remote,
                    str(source),
                ],
                timeout=120,
            )
            sha = self.rev(source, f"refs/heads/{branch}")
            self.pin(source, sha)
        return branch, sha, self.summary(sha), False

    def _initialize(self, remote: str, credentials: dict | None, branch: str) -> str:
        ref = f"refs/heads/{branch}"
        if credentials is None and not Path(remote).is_absolute():
            raise ConflictError("未配置空仓的宿主交付凭据")
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)
            self.manager._run(["init", "-b", branch, str(source)], timeout=30)
            (source / ".gitignore").write_text(
                "__pycache__/\n.venv/\nnode_modules/\n", encoding="utf-8"
            )
            (source / "README.md").write_text("# 项目\n", encoding="utf-8")
            self.manager._run(["add", "--all"], cwd=source, timeout=30)
            self.manager._run(
                [
                    "-c",
                    "user.name=DevPilot RD",
                    "-c",
                    "user.email=rd@localhost",
                    "-c",
                    "commit.gpgSign=false",
                    "commit",
                    "-m",
                    "初始化空仓",
                    "-m",
                    "建立研发任务可克隆的默认分支。",
                ],
                cwd=source,
                timeout=30,
            )
            sha = self.rev(source, "HEAD")
            if not probe_remote(remote, credentials)["empty"]:
                raise ConflictError("远端已变化，请重新绑定并核对默认分支")
            with contextlib.suppress(WorkspaceError, subprocess.TimeoutExpired):
                self.manager._run(
                    [
                        *ssh_prefix(credentials),
                        "-c",
                        "protocol.file.allow=always",
                        "push",
                        f"--force-with-lease={ref}:",
                        "--",
                        remote,
                        f"{sha}:{ref}",
                    ],
                    cwd=source,
                    timeout=60,
                )
            readback = self.manager._run(
                [
                    *ssh_prefix(credentials),
                    "-c",
                    "protocol.file.allow=always",
                    "ls-remote",
                    "--heads",
                    "--",
                    remote,
                    ref,
                ],
                cwd=source,
                timeout=30,
            )
            if readback.stdout.strip() != f"{sha}\t{ref}".encode():
                raise ConflictError("初始化提交未获远端确认，请检查分支保护和仓库状态")
            self.pin(source, sha)
            return sha

    @staticmethod
    def _tree_paths(result: subprocess.CompletedProcess[bytes]) -> list[str]:
        paths = []
        for entry in result.stdout.split(b"\0"):
            mode, separator, raw_path = entry.partition(b"\t")
            if not separator or not mode.startswith(b"100"):
                continue
            name = raw_path.decode("utf-8", errors="replace")
            path = PurePosixPath(name)
            if any(
                part.startswith(".")
                or part in {"vendor", "node_modules", "build", "dist", "__pycache__"}
                for part in path.parts[:-1]
            ):
                continue
            paths.append(name)
        return paths

    def summary(self, sha: str) -> dict[str, Any]:
        source = self.checked(sha)
        result = self.manager._run(["ls-tree", "-r", "-z", sha], cwd=source, timeout=30)
        paths: list[str] = []
        source_count = 0
        manifests = []
        languages: set[str] = set()
        for name in self._tree_paths(result):
            path = PurePosixPath(name)
            if len(paths) < 300:
                paths.append(name)
            if path.name in MANIFEST_NAMES:
                manifests.append(name)
            if path.suffix.lower() in EXTENSIONS:
                source_count += 1
                languages.add(path.suffix.lower().lstrip("."))
        return dict(
            source_count=source_count,
            paths=paths if source_count else [],
            technologies=sorted(languages),
            manifests=manifests[:30] if source_count else [],
        )

    def project_digest(self, sha: str) -> dict[str, str]:
        source = self.checked(sha)
        result = self.manager._run(["ls-tree", "-r", "-z", sha], cwd=source, timeout=30)
        names = self._tree_paths(result)
        positioned = [PurePosixPath(name) for name in names]
        readmes = sorted(
            path
            for path in positioned
            if len(path.parts) == 1 and path.name.lower().startswith("readme")
        )
        manifests = sorted(
            (path for path in positioned if path.name in MANIFEST_NAMES),
            key=lambda path: (len(path.parts), str(path)),
        )[:6]
        docs = sorted(
            path
            for path in positioned
            if len(path.parts) > 1 and path.parts[0] == "docs" and path.suffix.lower() == ".md"
        )[:4]
        selected: list[PurePosixPath] = []
        for path in [*readmes[:1], *manifests, *docs]:
            if path not in selected:
                selected.append(path)
        digest: dict[str, str] = {}
        total = 0
        for path in selected:
            name = str(path)
            limit = 6000 if path in readmes[:1] else 2000
            content = (
                self.manager._run(["cat-file", "blob", f"{sha}:{name}"], cwd=source, timeout=30)
                .stdout[:limit]
                .decode("utf-8", errors="replace")
            )
            if total + len(content) > 20000:
                break
            digest[name] = content
            total += len(content)
        return digest

    def stage_paths(self, source: Path, base: str) -> set[str]:
        paths: set[str] = set()
        for reference in ("HEAD", base):
            result = self.manager._run(
                ["diff", "--cached", "--name-only", "--no-renames", "-z", reference, "--"],
                cwd=source,
                timeout=30,
            )
            paths.update(os.fsdecode(path) for path in result.stdout.split(b"\0") if path)
        return paths

    def business_docs(self, workspace_id: str) -> str:
        directory = self.requirements.store.root / "business-docs" / workspace_id
        if directory.is_symlink() or not directory.is_dir():
            return ""
        documents = {}
        for path in sorted(directory.glob("*.md"))[:8]:
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as stream:
                    documents[path.name] = stream.read(8000).decode("utf-8", errors="replace")
        return json.dumps(documents, ensure_ascii=False)


def verify_merge_ancestor(
    cache_root: Path,
    project_id: str,
    remote: str,
    branch: str,
    sha: str,
    timeout: int = 120,
    ssh_command: str | None = None,
) -> dict[str, Any]:
    """Best-effort check that sha is an ancestor of the remote branch head.

    Returns {"verified": bool, "head_sha": str}; any network or git failure
    yields verified=False and an empty head_sha, never raises.
    """
    result: dict[str, Any] = {"verified": False, "head_sha": ""}
    if not SHA.fullmatch(sha or "") or not branch or not remote:
        return result
    if ssh_command is not None and (
        not isinstance(ssh_command, str)
        or not ssh_command.strip()
        or any(marker in ssh_command for marker in ("\r", "\n", "\x00"))
    ):
        return result
    ssh_prefix = ["-c", f"core.sshCommand={ssh_command}"] if ssh_command is not None else []

    def run(*args: str, limit: int = 30) -> subprocess.CompletedProcess[bytes] | None:
        try:
            return subprocess.run(list(args), capture_output=True, timeout=limit, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None

    cache = cache_root / re.sub(r"[^0-9A-Za-z._-]", "_", project_id)
    if not (cache / "HEAD").exists():
        cache_root.mkdir(parents=True, exist_ok=True)
        clone = run("git", *ssh_prefix, "clone", "--bare", "--", remote, str(cache), limit=timeout)
        if clone is None or clone.returncode != 0:
            return result
    fetch = run(
        "git",
        *ssh_prefix,
        "-C",
        str(cache),
        "fetch",
        "--prune",
        "origin",
        f"+refs/heads/{branch}:refs/heads/{branch}",
        limit=timeout,
    )
    if fetch is None or fetch.returncode != 0:
        return result
    ref = f"refs/heads/{branch}"
    head = run("git", "-C", str(cache), "rev-parse", "--verify", ref)
    if head is not None and head.returncode == 0:
        result["head_sha"] = head.stdout.decode("ascii", errors="replace").strip()
    check = run("git", "-C", str(cache), "merge-base", "--is-ancestor", sha, ref)
    result["verified"] = check is not None and check.returncode == 0
    return result
