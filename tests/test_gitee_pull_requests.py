"""Gitee PR provider contract tests using hermetic HTTP fixtures."""

import json
import os
from urllib.parse import parse_qs

import httpx
import pytest

from devpilot.rd.docker_worker import DockerExecution
from devpilot.rd.gitee_pull_requests import GiteePullRequestProvider, parse_gitee_repository
from devpilot.rd.pull_requests import PullRequestProviderError, PullRequestSpec

TOKEN = "fixture-gitee-token"
SHA = "c" * 40
BRANCH = "rd/requirement/" + "b" * 32


def spec(remote="git@gitee.com:owner/example-repo.git") -> PullRequestSpec:
    return PullRequestSpec(
        company="personal",
        task_id="d" * 32,
        requirement_id="b" * 32,
        provider="gitee",
        repository=remote,
        base_branch="main",
        head_branch=BRANCH,
        head_sha=SHA,
        title="研发交付：测试",
        body="测试正文",
    )


def payload(**overrides):
    value = {
        "number": 7,
        "html_url": "https://gitee.com/owner/example-repo/pulls/7",
        "state": "open",
        "head": {
            "ref": BRANCH,
            "sha": SHA,
            "repo": {"full_name": "owner/example-repo"},
        },
        "base": {"ref": "main", "sha": "e" * 40},
    }
    value.update(overrides)
    return value


def provider_for(handler) -> GiteePullRequestProvider:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return GiteePullRequestProvider(TOKEN, client=client)


def test_parse_supported_gitee_remote_spellings():
    assert parse_gitee_repository("git@gitee.com:owner/example-repo.git") == (
        "owner",
        "example-repo",
    )
    assert parse_gitee_repository("ssh://git@gitee.com/owner/example-repo.git") == (
        "owner",
        "example-repo",
    )
    assert parse_gitee_repository("https://gitee.com/owner/example-repo") == (
        "owner",
        "example-repo",
    )
    with pytest.raises(ValueError, match="Gitee 仓库地址"):
        parse_gitee_repository("git@github.com:wenyoupeng/DevPilot.git")


def test_create_pull_request_after_empty_reconciliation():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert TOKEN not in str(request.url)
        if request.method == "GET":
            assert request.url.params["head"] == "owner:" + BRANCH
            assert request.url.params["base"] == "main"
            return httpx.Response(200, json=[])
        assert request.method == "POST"
        form = parse_qs(request.content.decode())
        assert form["title"] == ["研发交付：测试"]
        assert form["head"] == [BRANCH]
        assert form["base"] == ["main"]
        return httpx.Response(201, json=payload())

    handle = provider_for(handler).create_or_reuse(spec())

    assert handle.number == "7"
    assert handle.state == "open"
    assert handle.head_sha == SHA
    assert [request.method for request in calls] == ["GET", "POST"]


def test_existing_matching_pull_request_is_reused_without_create():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=[payload()])

    handle = provider_for(handler).create_or_reuse(spec())

    assert handle.number == "7"
    assert [request.method for request in calls] == ["GET"]


def test_create_error_is_reconciled_before_retry_failure_is_reported():
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(422, json={"message": "already exists"})
        if len([item for item in calls if item.method == "GET"]) == 1:
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[payload()])

    handle = provider_for(handler).create_or_reuse(spec())

    assert handle.number == "7"
    assert [request.method for request in calls] == ["GET", "POST", "GET"]


def test_api_failure_is_provider_error_without_secret_or_body():
    def handler(request):
        return httpx.Response(500, json={"message": "internal"})

    with pytest.raises(PullRequestProviderError) as raised:
        provider_for(handler).create_or_reuse(spec())
    assert str(raised.value) == "Gitee API 暂时不可用"
    assert TOKEN not in str(raised.value)
    assert "internal" not in str(raised.value)


def test_existing_pr_with_different_head_sha_is_not_reused():
    wrong = payload()
    wrong["head"] = {**wrong["head"], "sha": "f" * 40}

    def handler(request):
        return httpx.Response(200, json=[wrong])

    with pytest.raises(PullRequestProviderError, match="来源提交与本次交付不一致"):
        provider_for(handler).create_or_reuse(spec())


def test_merged_payload_does_not_require_unavailable_merge_sha_field():
    merged = payload(state="merged")
    assert json.dumps(merged)

    def handler(request):
        return httpx.Response(200, json=[merged])

    handle = provider_for(handler).create_or_reuse(spec())
    assert handle.state == "merged"
    assert handle.merged_sha is None


def test_worker_config_loads_gitee_provider_from_private_token_file(tmp_path):
    token_file = tmp_path / "gitee-token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    os.chmod(token_file, 0o600)
    runtime = object.__new__(DockerExecution)

    provider = runtime._validate_pull_request_provider(
        {"type": "gitee", "token_file": str(token_file)}
    )

    assert isinstance(provider, GiteePullRequestProvider)
    assert provider.name == "gitee"


def test_worker_config_rejects_world_readable_token_file(tmp_path):
    token_file = tmp_path / "gitee-token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    os.chmod(token_file, 0o644)
    runtime = object.__new__(DockerExecution)

    with pytest.raises(ValueError, match="权限为 0600"):
        runtime._validate_pull_request_provider({"type": "gitee", "token_file": str(token_file)})


def test_worker_config_rejects_unaudited_api_base(tmp_path):
    token_file = tmp_path / "gitee-token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    os.chmod(token_file, 0o600)
    runtime = object.__new__(DockerExecution)

    with pytest.raises(ValueError, match="官方 Gitee API"):
        runtime._validate_pull_request_provider(
            {
                "type": "gitee",
                "token_file": str(token_file),
                "api_base": "https://example.invalid/api",
            }
        )


def test_worker_config_accepts_private_gitee_token_file(tmp_path):
    token_file = tmp_path / "gitee-token"
    token_file.write_text(TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    runtime = object.__new__(DockerExecution)

    provider = runtime._validate_pull_request_provider(
        {"type": "gitee", "token_file": str(token_file)}
    )

    assert isinstance(provider, GiteePullRequestProvider)
    assert provider.api_base == "https://gitee.com/api/v5"


def test_worker_config_rejects_group_readable_token_file(tmp_path):
    token_file = tmp_path / "gitee-token"
    token_file.write_text(TOKEN, encoding="utf-8")
    token_file.chmod(0o640)
    runtime = object.__new__(DockerExecution)

    with pytest.raises(ValueError, match="权限为 0600"):
        runtime._validate_pull_request_provider({"type": "gitee", "token_file": str(token_file)})


def test_worker_config_rejects_non_gitee_type(tmp_path):
    runtime = object.__new__(DockerExecution)
    with pytest.raises(ValueError, match="明确为 gitee"):
        runtime._validate_pull_request_provider({"type": "github"})


def test_get_reads_pr_by_number_without_token_in_url():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert request.url.path == "/api/v5/repos/owner/example-repo/pulls/7"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        assert TOKEN not in str(request.url)
        return httpx.Response(200, json=payload(state="closed"))

    handle = provider_for(handler).get(spec(), "7")

    assert handle.state == "closed"
    assert handle.number == "7"
    assert len(calls) == 1


def test_get_rejects_pr_with_different_head_sha():
    wrong = payload()
    wrong["head"] = {**wrong["head"], "sha": "f" * 40}

    def handler(request):
        return httpx.Response(200, json=wrong)

    with pytest.raises(PullRequestProviderError, match="来源提交与本次交付不一致"):
        provider_for(handler).get(spec(), "7")


def test_get_rejects_non_numeric_pr_number():
    provider = provider_for(lambda request: httpx.Response(200, json=payload()))

    with pytest.raises(ValueError, match="PR 编号无效"):
        provider.get(spec(), "../1")
