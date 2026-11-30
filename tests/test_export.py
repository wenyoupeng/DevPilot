from devpilot.knowledge.export import run


def test_export_excludes_private_data_and_never_replaces_source(tmp_path):
    source, library, inbox, state, statusdir = [
        tmp_path / p for p in ["source", "library", "inbox", "state", "status"]
    ]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / "original.md").write_text("external writer content")
    (source / "账号管理").mkdir()
    (source / "账号管理/private.md").write_text("must not export")
    (source / ".obsidian").mkdir()
    (source / ".obsidian/private.md").write_text("must not export")
    (source / "private.txt").write_text("must not export")
    (source / "link.md").symlink_to(source / "original.md")
    (inbox / "original.md").write_text("conflicting MCP content")
    (inbox / "new.md").write_text("new MCP content")
    report = run(source, library, inbox, state, statusdir / "library.json")
    assert report["imported_notes"] == 2 and report["conflict_drafts"] == 1
    assert (source / "original.md").read_text() == "external writer content"
    assert (source / "new.md").read_text() == "new MCP content"
    drafts = list((source / "MCP收件箱/冲突稿").glob("*.md"))
    assert len(drafts) == 1 and "conflicting MCP content" in drafts[0].read_text()
    assert not list(inbox.rglob("*.md"))
    assert not (library / "账号管理").exists()
    assert not (library / ".obsidian").exists()
    assert not (library / "private.txt").exists()
    assert not (library / "link.md").exists()
    assert (library / "new.md").read_text() == "new MCP content"


def test_invalid_queue_items_are_quarantined_without_starving_valid_notes(tmp_path):
    source, library, inbox, state, statusdir = [
        tmp_path / p for p in ["source", "library", "inbox", "state", "status"]
    ]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    for i in range(135):
        (inbox / f"bad{i:03}.md").write_bytes(b"\xff")
    (inbox / ".hidden").mkdir()
    (inbox / ".hidden/private.md").write_text("do not import")
    (inbox / "link.md").symlink_to(tmp_path / "outside.md")
    (inbox / "valid.md").write_text("valid incoming note")
    report = run(source, library, inbox, state, statusdir / "library.json")
    assert report["quarantined_queue_entries"] == 137
    assert report["imported_notes"] == 1
    assert (source / "valid.md").read_text() == "valid incoming note"
    assert not (source / ".hidden").exists()
    assert len(list((state / "quarantine").iterdir())) == 128


def test_read_error_keeps_prior_mirror_and_marks_incomplete(tmp_path, monkeypatch):
    from devpilot.knowledge.core import Knowledge

    source, library, inbox, state, statusdir = [
        tmp_path / p for p in ["source", "library", "inbox", "state", "status"]
    ]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / "old.md").write_text("source")
    (library / "old.md").write_text("last good snapshot")
    original = Knowledge.raw

    def unavailable(self, path):
        if self.root == source:
            raise FileNotFoundError("concurrent checkout")
        return original(self, path)

    monkeypatch.setattr(Knowledge, "raw", unavailable)
    report = run(source, library, inbox, state, statusdir / "library.json")
    assert not report["complete"] and report["read_errors"] == 1
    assert (library / "old.md").read_text() == "last good snapshot"


def test_export_enqueues_index_tasks_for_visible_notes(tmp_path, monkeypatch):
    """登记口径：首页+共享知识+登记项目入队；未登记路径与收件箱不索引。"""
    import sqlite3

    task_db = tmp_path / "tasks.sqlite3"
    monkeypatch.setenv("KB_INDEX_TASK_DB", str(task_db))
    source, library, inbox, state, statusdir = [
        tmp_path / p for p in ["source", "library", "inbox", "state", "status"]
    ]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / "00-知识库首页.md").write_text("# home")
    (source / "共享知识").mkdir()
    (source / "共享知识/spec.md").write_text("# shared")
    (source / "项目").mkdir()
    (source / "项目/登记项目").mkdir()
    (source / "项目/登记项目/case.md").write_text("# case")
    (source / "项目/未登记").mkdir()
    (source / "项目/未登记/hidden.md").write_text("# hidden")
    info = {"name": "公司A", "projects": {"a": "登记项目"}}
    report = run(source, library, inbox, state, statusdir / "library.json", company_info=info)
    assert report["complete"] and report["index_tasks"]["upserts"] == 3
    db = sqlite3.connect(task_db)
    paths = {r[0] for r in db.execute("SELECT doc_path FROM index_tasks")}
    assert paths == {"00-知识库首页.md", "共享知识/spec.md", "项目/登记项目/case.md"}
    db.close()


def test_export_enqueue_failure_marks_status_and_raises(tmp_path, monkeypatch):
    """入队失败必须显式：状态文件留 error，run() 抛错让外层返回非 0。"""
    import pytest

    monkeypatch.delenv("KB_INDEX_TASK_DB", raising=False)
    source, library, inbox, state, statusdir = [
        tmp_path / p for p in ["source", "library", "inbox", "state", "status"]
    ]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / "00-知识库首页.md").write_text("# home")
    info = {"name": "公司A", "projects": {}}
    with pytest.raises(RuntimeError, match="入队失败"):
        run(source, library, inbox, state, statusdir / "library.json", company_info=info)
    import json

    status = json.loads((statusdir / "library.json").read_text())
    assert "KB_INDEX_TASK_DB" in status["index_enqueue_error"]
