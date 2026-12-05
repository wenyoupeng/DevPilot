"""Gitee adapter for the durable pull-request provider port."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

from .pull_requests import PullRequestHandle, PullRequestProviderError, PullRequestSpec

_REPO_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_SSH_GITEE = re.compile(
    r"(?:git@gitee\.com:|ssh://git@gitee\.com/)(?P<owner>[A-Za-z0-9][A-Za-z0-9_.-]{0,99})/(?P<repo>[A-Za-z0-9][A-Za-z0-9_.-]{0,99}?)(?:\.git)?$"
)


def parse_gitee_repository(remote: str) -> tuple[str, str]:
    """Return owner/repo for supported first-party Gitee remote spellings."""
    match = _SSH_GITEE.fullmatch(remote.strip())
    if match:
        return match.group("owner"), match.group("repo")
    parsed = urlparse(remote)
    if parsed.scheme in {"http", "https"} and parsed.netloc.lower() == "gitee.com":
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) == 2:
            owner, repo = parts
            repo = repo.removesuffix(".git")
            if _REPO_PART.fullmatch(owner) and _REPO_PART.fullmatch(repo):
                return owner, repo
    raise ValueError("PR 仓库必须是明确的 Gitee 仓库地址")


class GiteePullRequestProvider:
    """Small Gitee OpenAPI v5 adapter with create-or-reuse reconciliation."""

    name = "gitee"

    def __init__(
        self,
        token: str | Callable[[], str],
        *,
        api_base: str = "https://gitee.com/api/v5",
        client: httpx.Client | None = None,
        timeout: float = 15.0,
    ):
        self._token = token
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.client = client or httpx.Client(timeout=timeout)

    def _access_token(self) -> str:
        token = self._token() if callable(self._token) else self._token
        if not isinstance(token, str) or not token.strip() or any(c.isspace() for c in token):
            raise ValueError("Gitee access token 配置无效")
        return token

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": "Bearer " + self._access_token(),
            "Accept": "application/json",
        }

    def _request(self, method: str, path: str, *, expected: set[int], **kwargs) -> Any:
        try:
            response = self.client.request(
                method,
                self.api_base + path,
                headers=self._headers(),
                timeout=self.timeout,
                **kwargs,
            )
        except httpx.HTTPError as error:
            raise PullRequestProviderError("Gitee API 网络连接失败") from error
        if response.status_code not in expected:
            if response.status_code in {401, 403}:
                message = "Gitee API 认证或权限不足"
            elif response.status_code == 404:
                message = "Gitee 仓库或 Pull Request 不存在"
            elif response.status_code == 429 or response.status_code >= 500:
                message = "Gitee API 暂时不可用"
            else:
                message = f"Gitee API 返回异常状态 {response.status_code}"
            raise PullRequestProviderError(message)
        try:
            return response.json()
        except ValueError as error:
            raise PullRequestProviderError("Gitee API 返回了无效 JSON") from error

    @staticmethod
    def _payload_handle(payload: Any) -> PullRequestHandle:
        if not isinstance(payload, dict):
            raise PullRequestProviderError("Gitee PR 响应格式无效")
        head = payload.get("head")
        if not isinstance(head, dict):
            raise PullRequestProviderError("Gitee PR 响应缺少来源分支")
        state = payload.get("state")
        number = payload.get("number")
        url = payload.get("html_url")
        sha = head.get("sha")
        if (
            type(number) is not int
            or number < 1
            or not isinstance(url, str)
            or not isinstance(sha, str)
        ):
            raise PullRequestProviderError("Gitee PR 响应缺少关键字段")
        if state not in {"open", "closed", "merged"}:
            raise PullRequestProviderError("Gitee PR 状态无法识别")
        return PullRequestHandle(str(number), url, str(state), sha)

    def _find(self, owner: str, repo: str, spec: PullRequestSpec) -> PullRequestHandle | None:
        payload = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            expected={200},
            params={
                "state": "all",
                "head": owner + ":" + spec.head_branch,
                "base": spec.base_branch,
                "per_page": 20,
            },
        )
        if not isinstance(payload, list):
            raise PullRequestProviderError("Gitee PR 列表响应格式无效")
        matches = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            head, base = item.get("head"), item.get("base")
            head_repo = head.get("repo") if isinstance(head, dict) else None
            if (
                isinstance(head, dict)
                and isinstance(base, dict)
                and head.get("ref") == spec.head_branch
                and base.get("ref") == spec.base_branch
                and isinstance(head_repo, dict)
                and str(head_repo.get("full_name", "")).lower() == f"{owner}/{repo}".lower()
            ):
                matches.append(item)
        if not matches:
            return None
        if len(matches) > 1:
            raise PullRequestProviderError("Gitee 同一来源分支存在多个 PR，需要人工核对")
        handle = self._payload_handle(matches[0])
        if handle.head_sha != spec.head_sha:
            raise PullRequestProviderError("Gitee 现有 PR 的来源提交与本次交付不一致")
        return handle

    def get(self, spec: PullRequestSpec, number: str) -> PullRequestHandle:
        owner, repo = parse_gitee_repository(spec.repository)
        if not number.isdigit() or int(number) < 1:
            raise ValueError("Gitee PR 编号无效")
        payload = self._request(
            "GET",
            f"/repos/{owner}/{repo}/pulls/{int(number)}",
            expected={200},
        )
        handle = self._payload_handle(payload)
        if handle.head_sha != spec.head_sha:
            raise PullRequestProviderError("Gitee PR 的来源提交与本次交付不一致")
        return handle

    def create_or_reuse(self, spec: PullRequestSpec) -> PullRequestHandle:
        owner, repo = parse_gitee_repository(spec.repository)
        existing = self._find(owner, repo, spec)
        if existing is not None:
            return existing
        try:
            payload = self._request(
                "POST",
                f"/repos/{owner}/{repo}/pulls",
                expected={201},
                data={
                    "title": spec.title,
                    "head": spec.head_branch,
                    "base": spec.base_branch,
                    "body": spec.body,
                },
            )
        except PullRequestProviderError:
            existing = self._find(owner, repo, spec)
            if existing is not None:
                return existing
            raise
        handle = self._payload_handle(payload)
        if handle.head_sha != spec.head_sha:
            raise PullRequestProviderError("Gitee 新建 PR 的来源提交与本次交付不一致")
        return handle


__all__ = ["GiteePullRequestProvider", "parse_gitee_repository"]
