import base64
import hashlib
import io
import json
import secrets
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from devpilot.skills import packages
from devpilot.skills.factory import context, process
from devpilot.skills.store import Outbox, Skills
from devpilot.skills.sync import Publisher, SyncError, process_one


def content(slug="sample-skill", description="读取输入并整理为清单"):
    return {
        "kind": "skill",
        "slug": slug,
        "title": "示例技能",
        "description": description,
        "tags": ["研发"],
        "dependencies": "Python 3.12",
        "files": [
            {
                "path": "SKILL.md",
                "text": f"---\nname: {slug}\ndescription: {description}\n---\n\n# 示例技能\n\n## 输入\n用户文字\n\n## 步骤\n读取并归纳\n\n## 输出\n清单\n\n## 验收\n逐项核对输入\n",
            },
            {"path": "references/示例.md", "text": "仅用于自动化测试的合成资料。"},
            {"path": "assets/test.bin", "data": base64.b64encode(b"\x00\xffdata").decode()},
        ],
    }


@pytest.fixture
def skills(tmp_path):
    return Skills(tmp_path / "private", Outbox(tmp_path / "approved"))


def approve(store, draft, company="甲公司", owner="alice"):
    review_id = store.submit(company, owner, draft["id"], draft["revision"])["review_id"]
    review = store.review(company, review_id, True)
    return store.decide(company, "admin", review_id, "approve", review["sha256"], admin=True)


def publisher(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    return Publisher(tmp_path / "worker", str(remote), allow_local=True)


def test_drafts_are_private_and_published_metadata_does_not_leak_edits(skills, tmp_path):
    draft = skills.create("甲公司", "alice", content())
    assert skills.listing("甲公司", "bob")["items"] == []
    for company, owner in [("乙公司", "alice"), ("甲公司", "bob")]:
        with pytest.raises(ValueError):
            skills.draft(company, owner, draft["id"])
    approve(skills, draft)
    p = publisher(tmp_path)
    assert skills.listing("甲公司", "bob")["items"] == []
    assert process_one(skills.outbox, p)
    pub = skills.published("甲公司", draft["id"])
    assert pub["version"] == 1 and len(pub["git_commit"]) == 40
    edited = dict(draft, title="秘密草稿标题")
    skills.save("甲公司", "alice", draft["id"], 1, edited)
    assert skills.listing("甲公司", "bob")["items"][0]["title"] == "示例技能"
    assert skills.published("甲公司", draft["id"])["snapshot"]["title"] == "示例技能"
    with pytest.raises(ValueError):
        skills.published("乙公司", draft["id"])


def test_review_freezes_revision_rejects_stale_and_non_admin_decisions(skills):
    draft = skills.create("甲公司", "alice", content())
    review_id = skills.submit("甲公司", "alice", draft["id"], 1)["review_id"]
    review = skills.review("甲公司", review_id, True)
    with pytest.raises(ValueError):
        skills.review("甲公司", review_id, False)
    with pytest.raises(ValueError):
        skills.decide("甲公司", "bob", review_id, "approve", review["sha256"])
    with pytest.raises(ValueError):
        skills.decide("乙公司", "admin", review_id, "approve", review["sha256"], admin=True)
    skills.save("甲公司", "alice", draft["id"], 1, dict(draft, description="新需求"))
    with pytest.raises(ValueError):
        skills.decide("甲公司", "admin", review_id, "approve", review["sha256"], admin=True)
    assert skills.review("甲公司", review_id, True)["snapshot"]["description"] != "新需求"
    with pytest.raises(ValueError):
        skills.save("甲公司", "alice", draft["id"], 1, draft)


def test_rejected_review_can_be_resubmitted_and_approval_is_not_repeated(skills):
    draft = skills.create("甲公司", "alice", content())
    rid = skills.submit("甲公司", "alice", draft["id"], 1)["review_id"]
    review = skills.review("甲公司", rid, True)
    skills.decide("甲公司", "admin", rid, "reject", review["sha256"], "补齐示例", True)
    rid2 = skills.submit("甲公司", "alice", draft["id"], 1)["review_id"]
    assert rid != rid2
    review = skills.review("甲公司", rid2, True)
    skills.decide("甲公司", "admin", rid2, "approve", review["sha256"], admin=True)
    with pytest.raises(ValueError):
        skills.decide("甲公司", "admin", rid2, "approve", review["sha256"], admin=True)


@pytest.mark.parametrize(
    "path",
    [
        "../outside",
        "/absolute",
        "a/../../x",
        "C:/x",
        "a\\b",
        ".git/config",
        "a/.GIT/config",
        "a//b",
        "con.txt",
        "a./b",
        "a/../b",
        "x\x00y",
    ],
)
def test_unsafe_package_paths_are_rejected(path):
    with pytest.raises(ValueError):
        packages.normalize_files([{"path": path, "text": "data"}])


def make_zip(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries:
            archive.writestr(name, value)
    return stream.getvalue()


def test_zip_import_preserves_binary_and_rejects_links_duplicates_bombs():
    files = packages.import_zip(
        make_zip([("example/SKILL.md", b"hello"), ("example/assets/data.bin", b"\x00\xff")])
    )
    assert packages.raw_files(files) == {"SKILL.md": b"hello", "assets/data.bin": b"\x00\xff"}
    for entries in [
        [("../x", b"x")],
        [("A.md", b"x"), ("a.md", b"y")],
        [("a", b"x"), ("a/b", b"y")],
    ]:
        with pytest.raises(ValueError):
            packages.import_zip(make_zip(entries))
    info = zipfile.ZipInfo("link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError):
        packages.import_zip(make_zip([(info, b"../../secret")]))
    with pytest.raises(ValueError):
        packages.import_zip(make_zip([("large", b"x" * (packages.MAX_TOTAL + 1))]))
    with pytest.raises(ValueError):
        packages.import_zip(make_zip([(str(i), b"") for i in range(301)]))


def test_format_validation_yaml_and_workflow():
    from devpilot.skills.store import snapshot

    s = snapshot(content())
    assert packages.validate(s)["valid"]
    assert packages.download(s) == packages.download(s)
    with zipfile.ZipFile(io.BytesIO(packages.download(s))) as archive:
        for f in packages.manifest(s)["files"]:
            assert (
                hashlib.sha256(archive.read(s["slug"] + "/" + f["path"])).hexdigest() == f["sha256"]
            )
    for text in [
        "---\nname: sample-skill\nname: other\ndescription: x\n---\nx",
        "---\nname: &x sample-skill\ndescription: *x\n---\nx",
        "---\nname: !!python/object:x {}\ndescription: x\n---\nx",
    ]:
        s["files"] = packages.normalize_files([{"path": "SKILL.md", "text": text}])
        assert not packages.validate(s)["valid"]
    s = snapshot(
        dict(
            content(),
            kind="workflow",
            files=[{"path": "WORKFLOW.md", "text": "# 输入\nx\n# 步骤\nx\n# 输出\nx\n# 验收\nx"}],
        )
    )
    assert packages.validate(s)["valid"]
    s["files"] = packages.normalize_files([{"path": "WORKFLOW.md", "text": "# only heading"}])
    assert not packages.validate(s)["valid"]


def test_factory_proposals_require_explicit_apply_and_preserve_concurrent_draft(skills):
    draft = skills.create("甲公司", "alice", content())
    job_id = secrets.token_hex(16)
    skills.bind_factory("甲公司", "alice", draft["id"], 1, job_id)
    result = {
        "markdown": "补充资料，尚未执行。",
        "changes": [{"path": "references/new.md", "action": "write", "text": "新资料"}],
    }
    called = []
    output = process(
        {
            "kind": "skill_factory",
            "source": "skill_factory",
            "question": "补齐资料",
            "work_notes": context(draft),
        },
        lambda prompt, schema: called.append(prompt) or result,
    )
    assert called and output["base_revision"] == 1
    assert skills.draft("甲公司", "alice", draft["id"])["revision"] == 1
    with pytest.raises(ValueError):
        skills.apply_factory("甲公司", "bob", job_id, output)
    with pytest.raises(ValueError, match="快照不匹配"):
        skills.apply_factory(
            "甲公司", "alice", job_id, dict(output, draft_id=secrets.token_hex(16))
        )
    applied = skills.apply_factory("甲公司", "alice", job_id, output)
    assert applied["revision"] == 2
    assert skills.apply_factory("甲公司", "alice", job_id, output)["already_applied"]
    job2 = secrets.token_hex(16)
    skills.bind_factory("甲公司", "alice", draft["id"], 2, job2)
    current = skills.draft("甲公司", "alice", draft["id"])
    skills.save("甲公司", "alice", draft["id"], 2, dict(current, description="手动修改"))
    with pytest.raises(ValueError, match="已变化"):
        skills.apply_factory("甲公司", "alice", job2, dict(output, base_revision=2))
    assert skills.draft("甲公司", "alice", draft["id"])["description"] == "手动修改"
    with pytest.raises(ValueError):
        process({"kind": "ask", "source": "chat"}, lambda *_: result)


def test_release_two_versions_and_remote_changes_do_not_overwrite(skills, tmp_path):
    p = publisher(tmp_path)
    draft = skills.create("甲公司", "alice", content())
    approve(skills, draft)
    assert process_one(skills.outbox, p)
    pub1 = skills.published("甲公司", draft["id"], 1)
    current = skills.draft("甲公司", "alice", draft["id"])
    current["files"].append({"path": "scripts/task.py", "text": 'print("synthetic")\n'})
    draft2 = skills.save("甲公司", "alice", draft["id"], 1, current)
    second = approve(skills, draft2)
    assert process_one(skills.outbox, p)
    pub2 = skills.published("甲公司", draft["id"], 2)
    assert pub1["git_commit"] != pub2["git_commit"]
    assert packages.download(
        skills.published("甲公司", draft["id"], 1)["snapshot"]
    ) == packages.download(pub1["snapshot"])
    with skills.db() as db:
        payload = json.loads(
            db.execute(
                "SELECT payload FROM releases WHERE id=?", (second["publish_id"],)
            ).fetchone()[0]
        )
    assert p.publish(payload) == pub2["git_commit"]
    stale = dict(payload, publish_id=secrets.token_hex(16), version=3, base_files=[])
    with pytest.raises(SyncError, match="已变化"):
        p.publish(stale)
    assert p.fetch() == pub2["git_commit"]


def test_lost_push_receipt_recovers_without_new_commit(skills, tmp_path):
    p = publisher(tmp_path)
    draft = skills.create("甲公司", "alice", content())
    approve(skills, draft)
    row = skills.outbox.claim()
    commit = p.publish(json.loads(row["payload"]))
    # Simulate process termination after remote push but before SQLite acknowledgement.
    assert skills.listing("甲公司", "alice")["items"] == []
    assert process_one(skills.outbox, p)
    assert skills.published("甲公司", draft["id"])["git_commit"] == commit
    assert p.git("rev-list", "--count", commit).stdout.strip() == b"1"


def test_failures_retries_and_enqueue_recovery(skills, tmp_path, monkeypatch):
    p = publisher(tmp_path)
    draft = skills.create("甲公司", "alice", content())
    original = skills.outbox.enqueue
    monkeypatch.setattr(
        skills.outbox, "enqueue", lambda _: (_ for _ in ()).throw(OSError("interrupted"))
    )
    with pytest.raises(OSError):
        approve(skills, draft)
    monkeypatch.setattr(skills.outbox, "enqueue", original)
    skills.recover_outbox()
    original_publish = p.publish
    monkeypatch.setattr(p, "publish", lambda _: (_ for _ in ()).throw(SyncError("模拟认证失败")))
    assert process_one(skills.outbox, p)
    release = skills.releases("甲公司", draft["id"])[0]
    assert release["status"] == "failed" and not skills.listing("甲公司", "alice")["items"]
    with pytest.raises(ValueError):
        skills.retry("甲公司", "bob", release["publish_id"])
    skills.retry("甲公司", "alice", release["publish_id"])
    monkeypatch.setattr(p, "publish", original_publish)
    assert process_one(skills.outbox, p)
    assert skills.published("甲公司", draft["id"])["version"] == 1


def test_different_companies_share_repo_but_have_distinct_trees(skills, tmp_path):
    p = publisher(tmp_path)
    for company in ["甲公司", "乙公司"]:
        draft = skills.create(company, "alice", content())
        approve(skills, draft, company)
        assert process_one(skills.outbox, p)
    tree = p.git("ls-tree", "--name-only", p.fetch(), "companies/").stdout.decode()
    assert hashlib.sha256("甲公司".encode()).hexdigest()[:16] in tree
    assert hashlib.sha256("乙公司".encode()).hexdigest()[:16] in tree
    assert len(skills.listing("甲公司", "bob")["items"]) == 1


def test_git_denies_non_fast_forward_or_auth_without_publication(skills, tmp_path):
    p = publisher(tmp_path)
    hook = Path(p.remote) / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    draft = skills.create("甲公司", "alice", content())
    approve(skills, draft)
    assert process_one(skills.outbox, p)
    assert skills.releases("甲公司", draft["id"])[0]["status"] == "failed"
    assert skills.listing("甲公司", "alice")["items"] == []


def test_large_resources_have_bounded_previews_and_are_preserved_on_save(skills):
    value = content()
    value["files"].append(
        {"path": "references/large.md", "data": base64.b64encode(b"large\n" * 100000).decode()}
    )
    draft = skills.create("甲公司", "alice", value)
    resource = next(f for f in draft["files"] if f["path"] == "references/large.md")
    assert resource["preserve"] and "data" not in resource and "text" not in resource
    updated = skills.save("甲公司", "alice", draft["id"], 1, dict(draft, title="新名称"))
    assert skills.file("甲公司", "alice", draft["id"], resource["path"]) == b"large\n" * 100000
    rid = skills.submit("甲公司", "alice", draft["id"], updated["revision"])["review_id"]
    review = skills.review("甲公司", rid, True)
    assert len(json.dumps(review, ensure_ascii=False)) < 250000
    assert "大型文件" in review["diff"]
    resource["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="资源的版本"):
        skills.save("甲公司", "alice", draft["id"], 2, dict(updated, files=[resource]))


def test_draft_count_and_storage_budget_can_be_reclaimed(skills, monkeypatch):
    from devpilot.skills import store

    monkeypatch.setattr(store, "MAX_OWNER_DRAFTS", 1)
    draft = skills.create("甲公司", "alice", content())
    with pytest.raises(ValueError, match="上限"):
        skills.create("甲公司", "alice", content("second"))
    with pytest.raises(ValueError):
        skills.delete_draft("甲公司", "bob", draft["id"])
    skills.delete_draft("甲公司", "alice", draft["id"])
    skills.create("甲公司", "alice", content("second"))
    monkeypatch.setattr(store, "MAX_OWNER_BYTES", 100)
    with pytest.raises(ValueError, match="额度"):
        skills.create("甲公司", "bob", content("third"))


def test_client_rejects_zip_symlink_before_saving(tmp_path, monkeypatch):
    from argparse import Namespace

    from devpilot.clients import install

    info = zipfile.ZipInfo("sample/link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    raw = make_zip([(info, b"target")])
    manifest = {
        "slug": "sample",
        "version": 1,
        "git_commit": "a" * 40,
        "files": [{"path": "link", "size": 6, "sha256": hashlib.sha256(b"target").hexdigest()}],
    }
    monkeypatch.setattr(
        install,
        "skills_request",
        lambda path, *_: raw if path.endswith("/download") else json.dumps(manifest).encode(),
    )
    target = tmp_path / "download.zip"
    with pytest.raises(ValueError, match="链接或特殊"):
        install.skills(
            Namespace(
                skill_action="download",
                url=None,
                id="a" * 32,
                version=1,
                company="甲公司",
                output=str(target),
            )
        )
    assert not target.exists()


def test_large_preview_uses_cached_hash_without_decoding_payload(monkeypatch):
    files = packages.normalize_files(
        [{"path": "assets/large.bin", "data": base64.b64encode(b"x" * 400000).decode()}]
    )
    monkeypatch.setattr(
        packages.base64,
        "b64decode",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Large preview decoded payload")
        ),
    )
    preview = packages.previews(files, lambda path: "/file/" + path)
    assert preview[0]["preserve"] and preview[0]["size"] == 400000


def test_review_history_counts_against_its_author_and_can_be_archived(
    skills, tmp_path, monkeypatch
):
    import time

    from devpilot.skills import maintenance, store

    draft = skills.create("甲公司", "alice", content())
    rid = skills.submit("甲公司", "alice", draft["id"], 1)["review_id"]
    review = skills.review("甲公司", rid, True)
    skills.decide("甲公司", "admin", rid, "reject", review["sha256"], admin=True)
    with skills.db() as db:
        size = db.execute(
            "SELECT length(CAST(snapshot AS BLOB)) FROM entries WHERE id=?", (draft["id"],)
        ).fetchone()[0]
    monkeypatch.setattr(store, "MAX_OWNER_BYTES", size * 2 + 100)
    with pytest.raises(ValueError, match="额度"):
        skills.submit("甲公司", "alice", draft["id"], 1)
    with skills.db() as db:
        db.execute("UPDATE reviews SET updated=? WHERE id=?", (time.time() - 100 * 86400, rid))
    assert maintenance.archive(skills.path)["eligible_reviews"] == 1
    result = maintenance.archive(skills.path, backup=tmp_path / "review-backup.sqlite3")
    assert result["applied"]
    with pytest.raises(ValueError, match="已归档"):
        skills.review("甲公司", rid, True)
    assert skills.submit("甲公司", "alice", draft["id"], 1)["review_id"] != rid


@pytest.mark.parametrize("field", ["title", "description", "dependencies", "tags"])
def test_metadata_credentials_cannot_enter_drafts_or_publication(skills, field):
    value = content()
    marker = "api_key=" + "x" * 16
    value[field] = [marker] if field == "tags" else marker
    with pytest.raises(ValueError, match="凭据"):
        skills.create("甲公司", "alice", value)
    assert skills.listing("甲公司", "alice", "mine")["items"] == []


def test_shared_remote_force_rewind_is_detected(skills, tmp_path):
    p = publisher(tmp_path)
    first = skills.create("甲公司", "alice", content())
    approve(skills, first)
    process_one(skills.outbox, p)
    first_commit = skills.published("甲公司", first["id"])["git_commit"]
    second = skills.create("乙公司", "alice", content())
    approve(skills, second, "乙公司")
    process_one(skills.outbox, p)
    # An independent administrator changes the remote; using this publisher's
    # git push would also update its own tracking ref and invalidate the test.
    subprocess.run(
        ["git", "--git-dir=" + p.remote, "update-ref", "refs/heads/main", first_commit], check=True
    )
    with pytest.raises(SyncError, match="回退或重写"):
        p.fetch()


def test_draft_name_can_be_saved_repaired_without_losing_body(skills):
    value = content()
    value["files"][0]["text"] = value["files"][0]["text"].replace(
        "name: sample-skill", "name: My Invalid Skill"
    )
    original_body = packages.frontmatter(value["files"][0]["text"])[1]
    draft = skills.create("甲公司", "alice", value)
    assert not draft["validation"]["valid"]
    assert "SKILL.md" in draft["validation"]["errors"][0]
    saved = skills.save("甲公司", "alice", draft["id"], 1, dict(draft, description="继续编辑"))
    assert saved["revision"] == 2 and not saved["validation"]["valid"]
    with pytest.raises(ValueError):
        skills.repair_name("甲公司", "bob", draft["id"], 2)
    fixed = skills.repair_name("甲公司", "alice", draft["id"], 2)
    assert fixed["revision"] == 3 and fixed["validation"]["valid"]
    raw = skills.file("甲公司", "alice", draft["id"], "SKILL.md").decode()
    meta, body = packages.frontmatter(raw)
    assert meta["name"] == "sample-skill" and body == original_body
    assert skills.file("甲公司", "alice", draft["id"], "assets/test.bin") == b"\x00\xffdata"
    with pytest.raises(ValueError):
        skills.repair_name("甲公司", "alice", draft["id"], 2)


def test_pending_draft_delete_withdraws_review_but_published_history_is_protected(skills):
    draft = skills.create("甲公司", "alice", content())
    rid = skills.submit("甲公司", "alice", draft["id"], 1)["review_id"]
    review = skills.review("甲公司", rid, True)
    skills.delete_draft("甲公司", "alice", draft["id"])
    with pytest.raises(ValueError):
        skills.decide("甲公司", "admin", rid, "approve", review["sha256"], admin=True)
    draft = skills.create("甲公司", "alice", content())
    approve(skills, draft)
    with pytest.raises(ValueError):
        skills.deletion_jobs("甲公司", "alice", draft["id"])
    with pytest.raises(ValueError):
        skills.delete_draft("甲公司", "alice", draft["id"])
