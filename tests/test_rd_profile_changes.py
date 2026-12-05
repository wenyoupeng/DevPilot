"""Profile change drafts: merge verification, generation, acceptance."""

import subprocess

import pytest

from devpilot.rd.profiles import ProfileStore
from devpilot.rd.requirement_git import verify_merge_ancestor
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.storage import ConflictError
from test_rd_profiles import ACTOR, COMPANY, FIELDS, PROJECT, SHA, bound, make_roles


def git(cwd, *args):
    return (
        subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)
        .stdout.decode()
        .strip()
    )


def make_remote(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(remote), str(work)], check=True, capture_output=True)
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "config", "user.name", "t")
    (work / "f.txt").write_text("x", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "init")
    branch = git(work, "rev-parse", "--abbrev-ref", "HEAD")
    git(work, "push", "origin", branch)
    return remote, work, git(work, "rev-parse", "HEAD"), branch


def test_verify_merge_ancestor_three_outcomes(tmp_path):
    remote, work, sha, branch = make_remote(tmp_path)
    cache = tmp_path / "cache"
    hit = verify_merge_ancestor(cache, PROJECT, str(remote), branch, sha)
    assert hit == {"verified": True, "head_sha": sha}
    scoped = verify_merge_ancestor(
        cache,
        PROJECT,
        str(remote),
        branch,
        sha,
        ssh_command="ssh -i /tmp/example-deploy-key -o BatchMode=yes",
    )
    assert scoped["verified"] is True

    git(work, "checkout", "--orphan", "side")
    git(work, "commit", "-m", "orphan")
    orphan = git(work, "rev-parse", "HEAD")
    miss = verify_merge_ancestor(cache, PROJECT, str(remote), branch, orphan)
    assert miss["verified"] is False and miss["head_sha"] == sha

    gone = verify_merge_ancestor(
        tmp_path / "c2", PROJECT, str(tmp_path / "missing.git"), branch, sha
    )
    assert gone == {"verified": False, "head_sha": ""}


def test_change_draft_lifecycle(tmp_path):
    _, requirements, _ = bound(tmp_path)
    store = ProfileStore(requirements)
    change = store.create_change(COMPANY, PROJECT, "requirement", "req-1", SHA, True)
    assert change["status"] == "pending" and change["merge_verified"] is True
    assert change["proposed"] == {}

    again = store.create_change(COMPANY, PROJECT, "requirement", "req-1", SHA, True)
    assert again["id"] == change["id"]
    assert store.pending_generation(COMPANY)[0]["id"] == change["id"]

    with pytest.raises(ConflictError, match="尚未生成"):
        store.decide(COMPANY, change["id"], ACTOR, True)

    store.fill_proposal(change["id"], FIELDS)
    assert store.pending_generation(COMPANY) == []

    store.save(COMPANY, PROJECT, ACTOR, {**FIELDS, "version": 0, "confirm": True})
    decided = store.decide(COMPANY, change["id"], ACTOR, True)
    assert decided["status"] == "accepted"
    profile = store.get(COMPANY, PROJECT)
    assert profile["version"] == 2 and profile["status"] == "confirmed"
    assert profile["stale"] is False

    with pytest.raises(ConflictError, match="已被处置"):
        store.decide(COMPANY, change["id"], ACTOR, False)

    rejected = store.create_change(COMPANY, PROJECT, "requirement", "req-2", SHA, False)
    store.fill_proposal(rejected["id"], FIELDS)
    assert store.decide(COMPANY, rejected["id"], ACTOR, False)["status"] == "rejected"
    with pytest.raises(KeyError):
        store.decide(COMPANY, "missing", ACTOR, True)
    with pytest.raises(ValueError, match="变更来源"):
        store.create_change(COMPANY, PROJECT, "other", "x", SHA, True)


def test_generation_fills_proposal_and_survives_failures(tmp_path, monkeypatch):
    _, requirements, _ = bound(tmp_path)
    store = ProfileStore(requirements)
    change = store.create_change(COMPANY, PROJECT, "manual_task", "task-1", SHA, True)
    roles = make_roles(requirements)

    def infer(self, company, prompt, schema, cancelled):
        return dict(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    roles.generate_changes(COMPANY)
    filled = store.get_change(COMPANY, change["id"])
    assert filled["proposed"]["positioning"] == FIELDS["positioning"]
    assert filled["attempts"] == 1

    failing = store.create_change(COMPANY, PROJECT, "requirement", "req-2", SHA, True)

    def broken(self, company, prompt, schema, cancelled):
        raise ValueError("bad output")

    monkeypatch.setattr(RequirementRoles, "infer", broken)
    roles.generate_changes(COMPANY)
    row = store.get_change(COMPANY, failing["id"])
    assert row["proposed"] == {} and row["attempts"] == 1
    roles.maintain(COMPANY)
    assert store.get_change(COMPANY, failing["id"])["attempts"] == 2


def test_generation_repairs_unknown_fields_once(tmp_path, monkeypatch):
    _, requirements, _ = bound(tmp_path)
    store = ProfileStore(requirements)
    change = store.create_change(COMPANY, PROJECT, "manual_task", "task-repair", SHA, True)
    roles = make_roles(requirements)
    calls = []

    def infer(self, company, prompt, schema, cancelled):
        calls.append(prompt)
        if len(calls) == 1:
            return {**FIELDS, "summary": "合同外摘要"}
        return dict(FIELDS)

    monkeypatch.setattr(RequirementRoles, "infer", infer)
    roles.generate_changes(COMPANY)
    filled = store.get_change(COMPANY, change["id"])
    assert filled["proposed"]["capabilities"] == FIELDS["capabilities"]
    assert len(calls) == 2 and "未知字段：summary" in calls[1]


def test_verify_merge_ancestor_refreshes_previously_cached_branch(tmp_path):
    remote, work, sha, branch = make_remote(tmp_path)
    cache = tmp_path / "cache"
    first = verify_merge_ancestor(cache, PROJECT, str(remote), branch, sha)
    assert first["verified"] is True

    git(work, "checkout", "-b", "feature")
    (work / "feature.txt").write_text("feature", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "feature")
    feature_sha = git(work, "rev-parse", "HEAD")
    git(work, "push", "origin", "feature")
    git(work, "checkout", branch)
    git(work, "merge", "--no-edit", "feature")
    git(work, "push", "origin", "HEAD:" + branch)

    assert (
        verify_merge_ancestor(cache, PROJECT, str(remote), branch, feature_sha)["verified"] is True
    )
