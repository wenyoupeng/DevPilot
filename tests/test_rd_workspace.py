"""Pure-local Git workspace protocol tests for Stage C.

The fixtures are temporary local repositories.  No remote, Docker, CLI, or
production state is touched by these tests.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from devpilot.rd.workspace import (
    WorkspaceConflict,
    WorkspaceManager,
    WorkspaceSecurityError,
    WorkspaceStateError,
)


def git(cwd: Path, *args: str, input_bytes: bytes | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        check=True,
    )
    return result.stdout.decode("utf-8", "surrogateescape").strip()


def commit(cwd: Path, message: str) -> str:
    git(cwd, "add", "-A")
    git(
        cwd,
        "-c",
        "user.name=Fixture Author",
        "-c",
        "user.email=fixture@example.test",
        "commit",
        "-m",
        message,
    )
    return git(cwd, "rev-parse", "HEAD")


@pytest.fixture()
def origin(tmp_path: Path) -> Path:
    repo = tmp_path / "origin"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    (repo / "tracked.txt").write_text("baseline\n", encoding="utf-8")
    (repo / "delete-me.txt").write_text("remove\n", encoding="utf-8")
    commit(repo, "initial baseline")
    return repo


@pytest.fixture()
def manager(tmp_path: Path) -> WorkspaceManager:
    return WorkspaceManager(tmp_path / "rd-state")


def test_prepare_pins_explicit_baseline_and_creates_independent_clone(
    origin: Path, manager: WorkspaceManager
):
    baseline = git(origin, "rev-parse", "refs/heads/main")
    record = manager.prepare("task-one", origin, "main")
    workspace = Path(record["workspace"])

    assert record["baseline_sha"] == baseline
    assert record["head_sha"] == baseline
    assert record["task_branch"] == "rd/task-one"
    assert git(workspace, "symbolic-ref", "--short", "HEAD") == "rd/task-one"
    assert git(workspace, "rev-parse", "HEAD") == baseline
    assert (workspace / ".git").is_dir()
    assert git(workspace, "remote") == ""

    # A later origin commit must not enter this task clone.  A second task may
    # intentionally choose the newer baseline and therefore gets a new SHA.
    (origin / "origin-only.txt").write_text("new baseline\n", encoding="utf-8")
    newer = commit(origin, "later baseline")
    assert manager.reopen("task-one", record)["baseline_sha"] == baseline
    second = manager.prepare("task-two", origin, "main")
    assert second["baseline_sha"] == newer
    assert second["task_branch"] != record["task_branch"]
    assert Path(second["workspace"]) != workspace


def test_prepare_rejects_unsafe_refs_origins_and_duplicate_task(
    origin: Path, manager: WorkspaceManager
):
    for bad_branch in ("", "../main", "main;touch", "main..next", "-main", "main@{x}"):
        with pytest.raises(WorkspaceSecurityError):
            manager.prepare("bad-branch", origin, bad_branch)

    for bad_origin in (
        "https://example.invalid/repo.git",
        "ssh://example.invalid/repo.git",
        "git://example.invalid/repo.git",
    ):
        with pytest.raises(WorkspaceSecurityError):
            manager.prepare("bad-origin", bad_origin, "main")

    record = manager.prepare("duplicate", origin, "main")
    with pytest.raises(WorkspaceConflict):
        manager.prepare("duplicate", origin, "main")
    assert Path(record["workspace"]).exists()

    with pytest.raises(WorkspaceSecurityError):
        manager.prepare("../escape", origin, "main")


def test_git_environment_does_not_inherit_secret_or_global_config(
    origin: Path, manager: WorkspaceManager, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "C:/secret/global.gitconfig")
    monkeypatch.setenv("GIT_TOKEN", "do-not-copy")
    isolated = WorkspaceManager(manager.root / "isolated")
    assert isolated._git_env["GIT_CONFIG_GLOBAL"] != "C:/secret/global.gitconfig"
    assert "GIT_TOKEN" not in isolated._git_env
    record = isolated.prepare("env-check", origin, "main")
    assert Path(record["workspace"]).exists()


def test_snapshot_includes_modified_deleted_untracked_and_commit_identity(
    origin: Path, manager: WorkspaceManager
):
    record = manager.prepare("snapshot", origin, "main")
    workspace = Path(record["workspace"])
    (workspace / "tracked.txt").write_text("changed\n", encoding="utf-8")
    (workspace / "delete-me.txt").unlink()
    (workspace / "nested").mkdir()
    (workspace / "nested" / "untracked.bin").write_bytes(b"\x00untracked\xff")
    archive = manager.root / "archives" / "snapshot.json"

    snapshot = manager.snapshot("snapshot", archive)
    assert archive.exists()
    assert snapshot["digest"] == manager.snapshot("snapshot")["digest"]
    assert snapshot["commit_identity"]["sha"] == record["baseline_sha"]
    assert snapshot["commit_identity"]["author_name"] == "Fixture Author"
    paths = {entry["path"]: entry for entry in snapshot["files"]}
    assert paths["tracked.txt"]["state"] == "unstaged"
    assert paths["delete-me.txt"]["kind"] == "deleted"
    assert paths["nested/untracked.bin"]["kind"] == "file"
    assert all(not path.startswith(".git/") and path != ".git" for path in paths)
    assert json.loads(archive.read_text(encoding="utf-8"))["digest"] == snapshot["digest"]


def test_snapshot_preserves_staged_and_unstaged_content_and_digest(
    origin: Path, manager: WorkspaceManager
):
    record = manager.prepare("index", origin, "main")
    workspace = Path(record["workspace"])
    (workspace / "tracked.txt").write_text("staged version\n", encoding="utf-8")
    git(workspace, "add", "tracked.txt")
    (workspace / "tracked.txt").write_text("staged then unstaged\n", encoding="utf-8")
    snapshot = manager.snapshot("index")
    tracked = next(item for item in snapshot["files"] if item["path"] == "tracked.txt")
    assert tracked["state"] == "staged+unstaged"
    assert tracked["index_content_b64"]

    (workspace / "tracked.txt").write_text("discarded\n", encoding="utf-8")
    manager.restore("index", snapshot)
    assert (workspace / "tracked.txt").read_text(encoding="utf-8") == "staged then unstaged\n"
    assert "MM" in git(workspace, "status", "--short")


def test_restore_is_verified_staged_publication_and_removes_extra_files(
    origin: Path, manager: WorkspaceManager
):
    record = manager.prepare("restore", origin, "main")
    workspace = Path(record["workspace"])
    (workspace / "tracked.txt").write_text("saved change\n", encoding="utf-8")
    (workspace / "saved-untracked.txt").write_text("keep me\n", encoding="utf-8")
    snapshot = manager.snapshot("restore")

    (workspace / "tracked.txt").write_text("wrong change\n", encoding="utf-8")
    (workspace / "discarded.txt").write_text("discard me\n", encoding="utf-8")
    restored = manager.restore("restore", snapshot)
    assert restored["snapshot_digest"] == snapshot["digest"]
    assert (workspace / "tracked.txt").read_text(encoding="utf-8") == "saved change\n"
    assert (workspace / "saved-untracked.txt").read_text(encoding="utf-8") == "keep me\n"
    assert not (workspace / "discarded.txt").exists()
    assert git(workspace, "remote") == ""
    assert not list(workspace.parent.glob(".repo-backup-*"))

    tampered = dict(snapshot)
    tampered["files"] = [dict(item) for item in snapshot["files"]]
    tampered["files"][0]["path"] = "tampered.txt"
    with pytest.raises(WorkspaceStateError, match="digest"):
        manager.restore("restore", tampered)
    assert (workspace / "tracked.txt").read_text(encoding="utf-8") == "saved change\n"


def test_restore_failure_leaves_original_clone_and_cleans_staging(
    origin: Path, manager: WorkspaceManager, monkeypatch: pytest.MonkeyPatch
):
    record = manager.prepare("restore-failure", origin, "main")
    workspace = Path(record["workspace"])
    (workspace / "tracked.txt").write_text("original\n", encoding="utf-8")
    snapshot = manager.snapshot("restore-failure")
    before = (workspace / "tracked.txt").read_text(encoding="utf-8")

    original_snapshot = manager._snapshot_payload

    def fail_after_materialise(*args, **kwargs):
        raise RuntimeError("simulated staged verification failure")

    monkeypatch.setattr(manager, "_snapshot_payload", fail_after_materialise)
    with pytest.raises(RuntimeError, match="simulated"):
        manager.restore("restore-failure", snapshot)
    monkeypatch.setattr(manager, "_snapshot_payload", original_snapshot)
    assert (workspace / "tracked.txt").read_text(encoding="utf-8") == before
    assert workspace.exists()
    assert not list(workspace.parent.glob(".restore-*"))
    assert not list(workspace.parent.glob(".repo-backup-*"))


def test_reopen_allows_forward_task_commits_but_rejects_baseline_mix(
    origin: Path, manager: WorkspaceManager
):
    record = manager.prepare("reopen", origin, "main")
    workspace = Path(record["workspace"])
    (workspace / "tracked.txt").write_text("task commit\n", encoding="utf-8")
    task_head = commit(workspace, "task change")
    reopened = manager.reopen("reopen", record)
    assert reopened["head_sha"] == task_head
    assert reopened["baseline_sha"] == record["baseline_sha"]

    # Moving the local baseline ref is a tamper/mix signal even though the
    # task branch itself still points at a valid commit.
    git(workspace, "update-ref", "refs/heads/main", task_head)
    with pytest.raises(WorkspaceStateError, match="baseline"):
        manager.reopen("reopen", reopened)


def test_reopen_rejects_tampered_clone_identity(origin: Path, manager: WorkspaceManager):
    record = manager.prepare("identity", origin, "main")
    metadata = Path(record["workspace"]).parent / "workspace.json"
    payload = json.loads(metadata.read_text(encoding="utf-8"))
    payload["clone_id"] = "tampered"
    metadata.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(WorkspaceStateError, match="identity"):
        manager.reopen("identity")


def test_invalid_baseline_failure_does_not_leave_partial_task_directory(
    origin: Path, manager: WorkspaceManager
):
    with pytest.raises(Exception):
        manager.prepare("failed-clone", origin, "does-not-exist")
    assert not (manager.tasks_root / "failed-clone").exists()
    assert not list(manager.tasks_root.glob(".failed-clone.staging-*"))


def test_cleanup_is_scoped_to_one_task(origin: Path, manager: WorkspaceManager):
    first = manager.prepare("keep", origin, "main")
    second = manager.prepare("remove", origin, "main")
    manager.cleanup("remove")
    assert not Path(second["workspace"]).exists()
    assert Path(first["workspace"]).exists()
    manager.cleanup("remove")


def test_symlink_snapshot_does_not_traverse_outside_workspace(
    origin: Path, manager: WorkspaceManager, tmp_path: Path
):
    record = manager.prepare("symlink", origin, "main")
    workspace = Path(record["workspace"])
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    link = workspace / "outside-link"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable on this Windows runner")
    with pytest.raises(WorkspaceSecurityError, match="symlink"):
        manager.snapshot("symlink")
    assert outside.read_text(encoding="utf-8") == "secret\n"
