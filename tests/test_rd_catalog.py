"""Discovery only returns facts from the caller's authorized projects."""

import json
import os
import runpy
import subprocess
from pathlib import Path

from devpilot.knowledge.git_identity import normalize_git_remote
from devpilot.rd.catalog import discover_catalog


def test_discovery_reads_local_repository_and_filters_skills(tmp_path):
    project = tmp_path / "repository"
    project.mkdir()
    subprocess.run(
        ["git", "init", "-b", "feature-one", str(project)], check=True, capture_output=True
    )
    # A branch appears in for-each-ref only after the first commit.
    subprocess.run(
        [
            "git",
            "-C",
            str(project),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "--allow-empty",
            "-m",
            "initial",
        ],
        check=True,
        capture_output=True,
    )
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n')
    result = discover_catalog(
        [{"id": "project-a", "name": "Fixture"}, {"id": "project-b", "name": "Other"}],
        project_paths={"project-a": project},
        skills=[
            {"kind": "skill", "slug": "site-skill", "title": "Published skill"},
            {"kind": "workflow", "slug": "site-flow", "title": "Not a skill"},
        ],
    )
    first, second = result["projects"]
    assert first["branches"] == [{"id": "feature-one", "label": "feature-one"}]
    assert first["default_branch"] == "feature-one"
    assert any(check["commands"] == ["python -m pytest"] for check in first["checks"])
    assert second["branches"] == [] and second["repository_status"] == "unmapped"
    assert result["skills"] == [{"id": "site-skill", "label": "Published skill"}]
    assert all("path" not in item for item in result["projects"])


def test_host_catalog_matches_authorized_remote_without_exposing_it(tmp_path, monkeypatch):
    source = tmp_path / "catalog.json"
    source.write_text(
        json.dumps(
            {
                "executors": [
                    {
                        "id": "codex",
                        "version": "codex-cli 0.163.0",
                        "models": [
                            {"id": "fixture-model", "label": "Fixture"},
                            {"id": "bad value", "label": "Invalid"},
                        ],
                    }
                ],
                "projects": [
                    {
                        "remote": "ssh://git@gitee.com/team/fixture.git",
                        "branches": ["main", "develop"],
                        "default_branch": "main",
                        "checks": [{"id": "python -m pytest"}, {"id": "unsafe-command"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    source.chmod(0o600)
    monkeypatch.setattr("devpilot.rd.catalog._executor_options", lambda: [])
    monkeypatch.setattr("devpilot.rd.catalog._tool_options", lambda: [])
    # Unix production metadata is root-owned. For a test running as a normal
    # user, emulate the trusted file reader without changing ownership.
    if os.name != "nt" and os.getuid() != 0:
        monkeypatch.setattr(
            "devpilot.rd.catalog._host_catalog",
            lambda path: json.loads(Path(path).read_text(encoding="utf-8")),
        )
    result = discover_catalog(
        [
            {
                "id": "allowed",
                "name": "Fixture",
                "remotes": ["https://gitee.com/team/fixture.git", "git@gitee.com:team/fixture.git"],
            },
            {"id": "other", "name": "Other", "remotes": ["https://gitee.com/team/different.git"]},
        ],
        host_catalog=source,
    )
    assert result["executors"][0]["models"] == [
        {"id": "default", "label": "执行器默认模型"},
        {"id": "fixture-model", "label": "Fixture"},
    ]
    assert result["projects"][0]["default_branch"] == "main"
    assert result["projects"][1]["branches"] == []
    assert [item["id"] for item in result["projects"][0]["checks"]] == [
        "git show --format= --check HEAD",
        "python -m pytest",
    ]
    assert "gitee.com" not in json.dumps(result)


def test_host_collector_resolves_git_ssh_host_alias(monkeypatch):
    collector = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "scripts/refresh_rd_catalog.py")
    )

    def run(args, **kwargs):
        assert args == ["ssh", "-G", "server-ssh-alias"]
        return subprocess.CompletedProcess(args, 0, "hostname gitee.com\nport 22\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    remote = collector["repository_remote"]("git@server-ssh-alias:team/fixture.git")
    assert normalize_git_remote(remote) == normalize_git_remote(
        "https://gitee.com/team/fixture.git"
    )
