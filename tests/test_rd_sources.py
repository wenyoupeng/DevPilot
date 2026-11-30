"""Controlled source-cache synchronization tests using only local Git repositories."""

import subprocess
from pathlib import Path

from devpilot.rd.sources import clone_branch_info, ensure_clone, fetch_clone, probe_remote


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        text=True,
    )
    return result.stdout.strip()


def commit(cwd: Path, message: str) -> str:
    git(cwd, "add", "-A")
    git(
        cwd,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        message,
    )
    return git(cwd, "rev-parse", "HEAD")


def seeded_bare(tmp_path: Path) -> tuple[Path, Path]:
    work = tmp_path / "work"
    git(tmp_path, "init", "-q", "-b", "main", str(work))
    (work / "README.md").write_text("fixture\n", encoding="utf-8")
    commit(work, "initial")
    git(work, "checkout", "-q", "-b", "feature")
    (work / "feature.txt").write_text("feature\n", encoding="utf-8")
    feature_sha = commit(work, "feature")
    git(work, "checkout", "-q", "main")
    bare = tmp_path / "remote.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    assert git(bare, "rev-parse", "refs/heads/feature") == feature_sha
    return bare, work


def test_fetch_materializes_all_remote_branches_and_nondefault_clone_works(tmp_path):
    bare, _ = seeded_bare(tmp_path)
    cache = tmp_path / "cache"
    git(tmp_path, "clone", "-q", str(bare), str(cache))
    assert not (cache / ".git" / "refs" / "heads" / "feature").exists()

    info = fetch_clone(cache, None)

    assert info["status"] == "available"
    assert info["branches"] == ["feature", "main"]
    assert info["default_branch"] == "main"
    assert git(cache, "rev-parse", "refs/heads/feature") == git(
        bare, "rev-parse", "refs/heads/feature"
    )
    workspace = tmp_path / "workspace"
    git(
        tmp_path,
        "clone",
        "-q",
        "--no-local",
        "--single-branch",
        "--branch",
        "feature",
        str(cache),
        str(workspace),
    )
    assert (workspace / "feature.txt").is_file()


def test_fetch_repairs_empty_clone_after_first_remote_commit(tmp_path):
    bare = tmp_path / "empty.git"
    git(tmp_path, "init", "-q", "--bare", "--initial-branch=master", str(bare))
    cache = tmp_path / "empty-cache"
    git(tmp_path, "clone", "-q", str(bare), str(cache))
    assert clone_branch_info(cache)["status"] == "empty"
    assert probe_remote(str(bare), None)["empty"] is True

    seed = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(bare), str(seed))
    (seed / "README.md").write_text("ready\n", encoding="utf-8")
    commit(seed, "initialize")
    git(seed, "push", "-q", "origin", "master")

    probe = probe_remote(str(bare), None)
    assert probe["ok"] is True and probe["empty"] is False
    assert probe["branches"] == ["master"] and probe["default_branch"] == "master"
    info = fetch_clone(cache, None)
    assert info["status"] == "available"
    assert info["branches"] == ["master"] and info["default_branch"] == "master"
    assert git(cache, "symbolic-ref", "--short", "HEAD") == "master"
    assert (cache / "README.md").read_text(encoding="utf-8") == "ready\n"


def test_fetch_prunes_deleted_branches_and_updates_forced_branch(tmp_path):
    bare, work = seeded_bare(tmp_path)
    cache = tmp_path / "cache"
    git(tmp_path, "clone", "-q", str(bare), str(cache))
    fetch_clone(cache, None)

    git(work, "checkout", "-q", "feature")
    (work / "feature.txt").write_text("forced\n", encoding="utf-8")
    git(work, "add", "feature.txt")
    git(
        work,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--amend",
        "-q",
        "-m",
        "forced feature",
    )
    forced = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", "--force", str(bare), "feature:feature")
    git(bare, "update-ref", "-d", "refs/heads/feature")
    # Recreate the branch at the forced commit, then delete it only after checking update behavior.
    git(bare, "update-ref", "refs/heads/feature", forced)
    assert fetch_clone(cache, None)["status"] == "available"
    assert git(cache, "rev-parse", "refs/heads/feature") == forced

    git(bare, "update-ref", "-d", "refs/heads/feature")
    info = fetch_clone(cache, None)
    assert info["branches"] == ["main"]
    result = subprocess.run(
        ["git", "-C", str(cache), "rev-parse", "--verify", "refs/heads/feature"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert result.returncode != 0


def test_ensure_clone_materializes_branches_atomically(tmp_path):
    bare, _ = seeded_bare(tmp_path)
    root = tmp_path / "sources"
    assert ensure_clone(root, "project-a", str(bare), None) is True
    assert ensure_clone(root, "project-a", str(bare), None) is False
    info = clone_branch_info(root / "project-a")
    assert info["branches"] == ["feature", "main"]
    assert info["default_branch"] == "main"
    assert not (root / "project-a.tmp-clone").exists()
