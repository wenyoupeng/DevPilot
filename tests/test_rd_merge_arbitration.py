"""Merge arbitration enforces write scope before trusting Git merge."""

import subprocess
from pathlib import Path

import pytest

from devpilot.rd.merge_arbitration import MergeArbitrator, MergeContribution
from devpilot.rd.workspace import WorkspaceManager


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def commit_all(root: Path, message: str) -> str:
    git(root, "add", "--all")
    git(
        root,
        "-c",
        "user.name=QA",
        "-c",
        "user.email=qa@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        message,
    )
    return git(root, "rev-parse", "HEAD")


def fixture(tmp_path: Path):
    manager = WorkspaceManager(tmp_path / "workspaces")
    base_work = tmp_path / "base-work"
    base_work.mkdir()
    git(tmp_path, "init", "-q", "-b", "main", str(base_work))
    (base_work / "src").mkdir()
    (base_work / "docs").mkdir()
    (base_work / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    (base_work / "docs" / "guide.md").write_text("# guide\n", encoding="utf-8")
    base_sha = commit_all(base_work, "base")
    bare = tmp_path / "base.git"
    git(tmp_path, "clone", "-q", "--bare", str(base_work), str(bare))
    return manager, bare, base_sha


def clone_branch(bare: Path, tmp_path: Path, name: str) -> Path:
    workspace = tmp_path / name
    git(tmp_path, "clone", "-q", str(bare), str(workspace))
    return workspace


def contribution(workspace: Path, key: str, scope: str) -> MergeContribution:
    return MergeContribution(key, git(workspace, "rev-parse", "HEAD"), workspace, (scope,))


def test_disjoint_scopes_merge_into_one_audited_commit(tmp_path):
    manager, bare, base_sha = fixture(tmp_path)
    api = clone_branch(bare, tmp_path, "api")
    docs = clone_branch(bare, tmp_path, "docs")
    (api / "src" / "app.py").write_text("print('api')\n", encoding="utf-8")
    commit_all(api, "api change")
    (docs / "docs" / "guide.md").write_text("# docs\n", encoding="utf-8")
    commit_all(docs, "docs change")

    outcome = MergeArbitrator(manager).merge(
        bare,
        base_sha,
        [contribution(api, "api", "src"), contribution(docs, "docs", "docs")],
    )

    assert outcome.status == "merged"
    assert outcome.merge_sha != base_sha
    assert outcome.changed_paths == {
        "api": ["src/app.py"],
        "docs": ["docs/guide.md"],
    }
    merge_repo = Path(outcome.merge_repo)
    assert merge_repo.is_dir()
    assert git(merge_repo, "rev-parse", "refs/heads/integration") == outcome.merge_sha
    assert git(merge_repo, "show", outcome.merge_sha + ":src/app.py") == "print('api')"
    assert git(merge_repo, "show", outcome.merge_sha + ":docs/guide.md") == "# docs"


def test_scope_violation_is_rejected_before_merge(tmp_path):
    manager, bare, base_sha = fixture(tmp_path)
    api = clone_branch(bare, tmp_path, "api")
    (api / "docs" / "guide.md").write_text("# escape\n", encoding="utf-8")
    commit_all(api, "scope escape")

    outcome = MergeArbitrator(manager).merge(bare, base_sha, [contribution(api, "api", "src")])

    assert outcome.status == "scope_violation"
    assert outcome.violations == {"api": ["docs/guide.md"]}
    assert outcome.merge_sha == ""


def test_undeclared_write_scope_is_rejected_when_files_changed(tmp_path):
    manager, bare, base_sha = fixture(tmp_path)
    api = clone_branch(bare, tmp_path, "api")
    (api / "src" / "app.py").write_text("print('changed')\n", encoding="utf-8")
    commit_all(api, "unscoped change")
    raw = MergeContribution("api", git(api, "rev-parse", "HEAD"), api, ())

    outcome = MergeArbitrator(manager).merge(bare, base_sha, [raw])

    assert outcome.status == "scope_violation"
    assert outcome.violations == {"api": ["src/app.py"]}


def test_parallel_overlap_is_rejected_before_git_conflict_resolution(tmp_path):
    manager, bare, base_sha = fixture(tmp_path)
    api = clone_branch(bare, tmp_path, "api")
    other = clone_branch(bare, tmp_path, "other")
    for workspace in (api, other):
        (workspace / "src" / "app.py").write_text(
            "print('" + workspace.name + "')\n", encoding="utf-8"
        )
        commit_all(workspace, workspace.name + " change")

    outcome = MergeArbitrator(manager).merge(
        bare,
        base_sha,
        [contribution(api, "api", "src"), contribution(other, "other", "src")],
    )

    assert outcome.status == "write_overlap"
    assert outcome.overlap_paths == ["src/app.py"]
    assert outcome.merge_sha == ""


def test_branch_not_descended_from_base_is_rejected(tmp_path):
    manager, bare, base_sha = fixture(tmp_path)
    alien = tmp_path / "alien"
    alien.mkdir()
    git(tmp_path, "init", "-q", "-b", "main", str(alien))
    (alien / "src").mkdir()
    (alien / "src" / "app.py").write_text("print('alien')\n", encoding="utf-8")
    commit_all(alien, "alien")
    raw = MergeContribution("api", git(alien, "rev-parse", "HEAD"), alien, ("src",))

    with pytest.raises(ValueError, match="后代"):
        MergeArbitrator(manager).merge(bare, base_sha, [raw])


def test_integration_base_is_computed_common_ancestor_not_supplied_floor(tmp_path):
    """Diamond shape: branches off a shared parent must diff against that parent.

    Diffing against the requirement floor would blame the parent's work on every
    branch, producing false scope violations and false write overlaps.
    """
    manager, bare, base_sha = fixture(tmp_path)
    parent = clone_branch(bare, tmp_path, "parent-work")
    (parent / "src" / "shared.py").write_text("print('shared')\n", encoding="utf-8")
    parent_sha = commit_all(parent, "shared parent work")

    api = tmp_path / "api-branch"
    docs = tmp_path / "docs-branch"
    git(tmp_path, "clone", "-q", str(parent), str(api))
    git(tmp_path, "clone", "-q", str(parent), str(docs))
    (api / "src" / "api.py").write_text("print('api')\n", encoding="utf-8")
    commit_all(api, "api work")
    (docs / "docs" / "api.md").write_text("# api\n", encoding="utf-8")
    commit_all(docs, "docs work")

    outcome = MergeArbitrator(manager).merge(
        bare,
        base_sha,
        [contribution(api, "api", "src"), contribution(docs, "docs", "docs")],
    )

    assert outcome.status == "merged"
    assert outcome.integration_base == parent_sha
    # shared.py came from the parent and must not be attributed to either branch.
    assert outcome.changed_paths == {
        "api": ["src/api.py"],
        "docs": ["docs/api.md"],
    }
    merged_tree = git(Path(outcome.merge_repo), "show", outcome.merge_sha + ":src/shared.py")
    assert merged_tree == "print('shared')"
