"""Durable integration of verified parallel branch results."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .execution_plans import _relative_scope
from .merge_arbitration import MergeArbitrator, MergeContribution
from .requirement_git import RequirementGit
from .requirements import RequirementStore
from .storage import ConflictError
from .workspace import WorkspaceManager

_SCHEMA = {"key", "sha", "write_scope"}
_KEY = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SHA = re.compile(r"[0-9a-f]{40}")


def canonical_merge_inputs(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not 2 <= len(value) <= 6:
        raise ValueError("合并输入必须是 2–6 个上游子任务")
    result: list[dict[str, Any]] = []
    keys: set[str] = set()
    for raw in value:
        if not isinstance(raw, dict) or set(raw) != _SCHEMA:
            raise ValueError("合并输入格式无效")
        key = raw["key"]
        sha = raw["sha"]
        scopes = raw["write_scope"]
        if not isinstance(key, str) or not _KEY.fullmatch(key) or key in keys:
            raise ValueError("合并输入子任务标识无效")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ValueError("合并输入提交编号无效")
        if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
            raise ValueError("合并输入写入范围无效")
        for scope in scopes:
            _relative_scope(scope)
        keys.add(key)
        result.append({"key": key, "sha": sha, "write_scope": sorted(scopes)})
    return sorted(result, key=lambda item: item["key"])


def merge_fingerprint(inputs: list[dict[str, Any]]) -> str:
    canonical = canonical_merge_inputs(inputs)
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PlanIntegrator:
    """Create durable merge-arbitration records for multi-parent plan items."""

    def __init__(
        self,
        requirements: RequirementStore,
        git: RequirementGit,
        manager: WorkspaceManager,
    ):
        self.requirements = requirements
        self.git = git
        self.manager = manager

    def arbitrate_dependencies(
        self,
        company: str,
        req_id: str,
        revision: int,
        item_key: str,
        base_sha: str,
    ) -> dict[str, Any]:
        inputs = self.requirements.dependency_merge_inputs(company, req_id, revision, item_key)
        if len(inputs) < 2:
            raise ValueError("只有多上游子任务需要合并仲裁")
        return self.arbitrate_inputs(company, req_id, revision, base_sha, inputs)

    def arbitrate_inputs(
        self,
        company: str,
        req_id: str,
        revision: int,
        base_sha: str,
        inputs: list[dict[str, Any]],
    ) -> dict[str, Any]:
        canonical = canonical_merge_inputs(inputs)
        fingerprint = merge_fingerprint(canonical)
        existing = self.requirements.merge_arbitration(company, req_id, revision, fingerprint)
        if existing is not None:
            return existing
        contributions = [
            MergeContribution(
                item["key"],
                item["sha"],
                self.git.checked(item["sha"]),
                tuple(item["write_scope"]),
            )
            for item in canonical
        ]
        outcome = MergeArbitrator(self.manager).merge(
            self.git.checked(base_sha), base_sha, contributions
        )
        if outcome.status == "error":
            raise ConflictError("合并仲裁暂时失败：" + (outcome.error or "Git 集成失败"))
        if outcome.status == "merged":
            # Downstream work orders resolve their base through RequirementGit, so the
            # integration commit must be pinned there too, not only in merge-results.
            self.git.pin(Path(outcome.merge_repo), outcome.merge_sha)
        return self.requirements.record_merge_arbitration(
            company,
            req_id,
            revision,
            fingerprint,
            canonical,
            outcome.status,
            outcome.merge_sha,
            outcome.payload(),
        )
