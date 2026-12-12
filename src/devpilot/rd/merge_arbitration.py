"""Scope-checked Git merge arbitration for parallel execution branches."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .execution_plans import _relative_scope
from .workspace import WorkspaceManager, _posix_path

_KEY = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SHA = re.compile(r"[0-9a-f]{40}")


def _inside_scope(path: str, scope: str) -> bool:
    return path == scope or path.startswith(scope + "/")


@dataclass(frozen=True)
class MergeContribution:
    key: str
    sha: str
    workspace: Path
    write_scope: tuple[str, ...]

    def validate(self) -> None:
        if not _KEY.fullmatch(self.key):
            raise ValueError("合并子任务标识无效")
        if not _SHA.fullmatch(self.sha):
            raise ValueError("合并提交编号无效")
        if not self.workspace.is_dir():
            raise ValueError("合并工作区不存在")
        for scope in self.write_scope:
            _relative_scope(scope)


@dataclass(frozen=True)
class MergeOutcome:
    status: str
    merge_sha: str = ""
    merge_repo: str = ""
    integration_base: str = ""
    changed_paths: dict[str, list[str]] = field(default_factory=dict)
    violations: dict[str, list[str]] = field(default_factory=dict)
    overlap_paths: list[str] = field(default_factory=list)
    conflict_paths: list[str] = field(default_factory=list)
    error: str = ""

    def payload(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "merge_sha": self.merge_sha,
            "merge_repo": self.merge_repo,
            "integration_base": self.integration_base,
            "changed_paths": self.changed_paths,
            "violations": self.violations,
            "overlap_paths": self.overlap_paths,
            "conflict_paths": self.conflict_paths,
            "error": self.error,
        }


class MergeArbitrator:
    """Merge independent task commits only after their write contracts verify."""

    def __init__(self, manager: WorkspaceManager):
        self.manager = manager

    def _changed_paths(self, contribution: MergeContribution, base_sha: str) -> list[str]:
        ancestry = self.manager._run(
            ["merge-base", "--is-ancestor", base_sha, contribution.sha],
            cwd=contribution.workspace,
            check=False,
            timeout=30,
        )
        if ancestry.returncode != 0:
            raise ValueError("合并提交不是基线提交的后代")
        result = self.manager._run(
            ["diff", "--name-status", "-z", base_sha, contribution.sha],
            cwd=contribution.workspace,
            timeout=30,
        )
        parts = result.stdout.split(b"\0")
        if parts and parts[-1] == b"":
            parts.pop()
        paths: list[str] = []
        index = 0
        while index < len(parts):
            status = parts[index].decode("ascii", errors="replace")
            index += 1
            if status.startswith(("R", "C")):
                if index + 1 >= len(parts):
                    raise ValueError("Git 差异路径格式无效")
                raw_paths = parts[index : index + 2]
                index += 2
            else:
                if index >= len(parts):
                    raise ValueError("Git 差异路径格式无效")
                raw_paths = parts[index : index + 1]
                index += 1
            for raw in raw_paths:
                paths.append(_posix_path(raw.decode("utf-8"), "合并变更路径"))
        return sorted(set(paths))

    def _inspect(
        self, base_sha: str, contributions: list[MergeContribution]
    ) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
        changed: dict[str, list[str]] = {}
        violations: dict[str, list[str]] = {}
        owners: dict[str, str] = {}
        overlaps: set[str] = set()
        for contribution in contributions:
            contribution.validate()
            paths = self._changed_paths(contribution, base_sha)
            changed[contribution.key] = paths
            if paths and not contribution.write_scope:
                violations[contribution.key] = paths
            else:
                outside = [
                    path
                    for path in paths
                    if not any(_inside_scope(path, scope) for scope in contribution.write_scope)
                ]
                if outside:
                    violations[contribution.key] = outside
            for path in paths:
                owner = owners.get(path)
                if owner and owner != contribution.key:
                    overlaps.add(path)
                owners.setdefault(path, contribution.key)
        return changed, violations, sorted(overlaps)

    def _pin_merge(self, source: Path, merge_sha: str) -> Path:
        root = self.manager.root / "merge-results"
        target = root / (merge_sha + ".git")
        if target.exists():
            check = (
                self.manager._run(
                    ["rev-parse", "--verify", "refs/heads/integration"], cwd=target, timeout=30
                )
                .stdout.decode("ascii")
                .strip()
            )
            if check != merge_sha:
                raise ValueError("合并结果仓库内容与提交编号不一致")
            return target
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temporary:
            stage = Path(temporary) / "merge.git"
            self.manager._run(["init", "--bare", "-q", "-b", "integration", str(stage)], timeout=30)
            self.manager._run(
                [
                    "-c",
                    "protocol.file.allow=always",
                    "fetch",
                    "--no-tags",
                    "--",
                    str(source),
                    merge_sha + ":refs/heads/integration",
                ],
                cwd=stage,
                timeout=60,
            )
            try:
                os.replace(stage, target)
            except OSError:
                if not target.is_dir():
                    raise
        return target

    def _fetch_inputs(
        self, repo: Path, contributions: list[MergeContribution]
    ) -> dict[str, str] | MergeOutcome:
        refs: dict[str, str] = {}
        for contribution in contributions:
            contribution.validate()
            ref = "refs/inputs/" + contribution.key
            refs[contribution.key] = ref
            self.manager._run(
                [
                    "fetch",
                    "--no-tags",
                    "--",
                    str(contribution.workspace),
                    "HEAD:" + ref,
                ],
                cwd=repo,
                timeout=60,
            )
            fetched = (
                self.manager._run(["rev-parse", "--verify", ref], cwd=repo, timeout=30)
                .stdout.decode("ascii")
                .strip()
            )
            if fetched != contribution.sha:
                return MergeOutcome(
                    "error",
                    error="子任务工作区 HEAD 与登记交付提交不一致",
                )
        return refs

    def _integration_base(
        self, repo: Path, base_sha: str, contributions: list[MergeContribution]
    ) -> str | MergeOutcome:
        if len(contributions) == 1:
            # merge-base of a single commit degenerates to the commit itself;
            # one branch's changes are diffed against the requirement floor instead.
            return base_sha
        merge_base = self.manager._run(
            ["merge-base", *[item.sha for item in contributions]],
            cwd=repo,
            check=False,
            timeout=30,
        )
        integration_base = merge_base.stdout.decode("ascii").strip()
        if merge_base.returncode != 0 or not _SHA.fullmatch(integration_base):
            return MergeOutcome("error", error="合并输入没有共同祖先，无法确定集成基线")
        floor = self.manager._run(
            ["merge-base", "--is-ancestor", base_sha, integration_base],
            cwd=repo,
            check=False,
            timeout=30,
        )
        if floor.returncode != 0 and integration_base != base_sha:
            return MergeOutcome("error", error="集成基线不起源于需求冻结基线，拒绝合并")
        return integration_base

    def merge(
        self, base_repo: Path, base_sha: str, contributions: list[MergeContribution]
    ) -> MergeOutcome:
        if not _SHA.fullmatch(base_sha):
            raise ValueError("合并基线提交编号无效")
        if not base_repo.is_dir():
            raise ValueError("合并基线仓库不存在")
        if not 1 <= len(contributions) <= 6:
            raise ValueError("合并分支数量必须是 1–6")
        keys = [item.key for item in contributions]
        if len(keys) != len(set(keys)):
            raise ValueError("合并子任务标识不能重复")
        # The integration base is computed, not configured: scope attribution must diff
        # each branch against the real common ancestor of the inputs, otherwise shared
        # upstream work (e.g. a bootstrap parent) is wrongly blamed on every branch.
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary) / "integration"
            self.manager._run(
                ["clone", "--no-local", "--quiet", "--", str(base_repo), str(repo)], timeout=60
            )
            refs = self._fetch_inputs(repo, contributions)
            if isinstance(refs, MergeOutcome):
                return refs
            resolved = self._integration_base(repo, base_sha, contributions)
            if isinstance(resolved, MergeOutcome):
                return resolved
            integration_base = resolved
            changed, violations, overlaps = self._inspect(integration_base, contributions)
            if violations:
                return MergeOutcome(
                    "scope_violation",
                    changed_paths=changed,
                    violations=violations,
                    integration_base=integration_base,
                )
            if overlaps:
                return MergeOutcome(
                    "write_overlap",
                    changed_paths=changed,
                    overlap_paths=overlaps,
                    integration_base=integration_base,
                )
            self.manager._run(
                ["checkout", "-q", "-b", "integration", integration_base], cwd=repo, timeout=30
            )
            for contribution in contributions:
                ref = refs[contribution.key]
                merged = self.manager._run(
                    [
                        "-c",
                        "user.name=DevPilot RD",
                        "-c",
                        "user.email=rd@localhost",
                        "-c",
                        "commit.gpgSign=false",
                        "merge",
                        "--no-ff",
                        "--no-edit",
                        ref,
                    ],
                    cwd=repo,
                    check=False,
                    timeout=60,
                )
                if merged.returncode != 0:
                    conflicts = self.manager._run(
                        ["diff", "--name-only", "--diff-filter=U", "-z"],
                        cwd=repo,
                        check=False,
                        timeout=30,
                    ).stdout
                    conflict_paths = sorted(
                        _posix_path(part.decode("utf-8"), "合并冲突路径")
                        for part in conflicts.split(b"\0")
                        if part
                    )
                    self.manager._run(["merge", "--abort"], cwd=repo, check=False, timeout=30)
                    return MergeOutcome(
                        "conflict" if conflict_paths else "error",
                        changed_paths=changed,
                        conflict_paths=conflict_paths,
                        integration_base=integration_base,
                        error=merged.stderr.decode("utf-8", errors="replace")[:1000],
                    )
            merge_sha = (
                self.manager._run(["rev-parse", "--verify", "HEAD"], cwd=repo, timeout=30)
                .stdout.decode("ascii")
                .strip()
            )
            merge_repo = self._pin_merge(repo, merge_sha)
        return MergeOutcome(
            "merged",
            merge_sha=merge_sha,
            merge_repo=str(merge_repo),
            changed_paths=changed,
            integration_base=integration_base,
        )
