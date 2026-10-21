from pathlib import Path

from wen_ai_workspace.knowledge.export import run


def test_export_excludes_private_data_and_never_replaces_source(tmp_path):
    source, library, inbox, state, statusdir = [tmp_path / p for p in ['source', 'library', 'inbox', 'state', 'status']]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / 'original.md').write_text('external writer content')
    (source / '账号管理').mkdir()
    (source / '账号管理/private.md').write_text('must not export')
    (source / '.obsidian').mkdir()
    (source / '.obsidian/private.md').write_text('must not export')
    (source / 'private.txt').write_text('must not export')
    (source / 'link.md').symlink_to(source / 'original.md')
    (inbox / 'original.md').write_text('conflicting MCP content')
    (inbox / 'new.md').write_text('new MCP content')
    report = run(source, library, inbox, state, statusdir / 'library.json')
    assert report['imported_notes'] == 2 and report['conflict_drafts'] == 1
    assert (source / 'original.md').read_text() == 'external writer content'
    assert (source / 'new.md').read_text() == 'new MCP content'
    drafts = list((source / 'MCP收件箱/冲突稿').glob('*.md'))
    assert len(drafts) == 1 and 'conflicting MCP content' in drafts[0].read_text()
    assert not list(inbox.rglob('*.md'))
    assert not (library / '账号管理').exists()
    assert not (library / '.obsidian').exists()
    assert not (library / 'private.txt').exists()
    assert not (library / 'link.md').exists()
    assert (library / 'new.md').read_text() == 'new MCP content'


def test_invalid_queue_items_are_quarantined_without_starving_valid_notes(tmp_path):
    source, library, inbox, state, statusdir = [tmp_path / p for p in ['source', 'library', 'inbox', 'state', 'status']]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    for i in range(135):
        (inbox / f'bad{i:03}.md').write_bytes(b'\xff')
    (inbox / '.hidden').mkdir()
    (inbox / '.hidden/private.md').write_text('do not import')
    (inbox / 'link.md').symlink_to(tmp_path / 'outside.md')
    (inbox / 'valid.md').write_text('valid incoming note')
    report = run(source, library, inbox, state, statusdir / 'library.json')
    assert report['quarantined_queue_entries'] == 137
    assert report['imported_notes'] == 1
    assert (source / 'valid.md').read_text() == 'valid incoming note'
    assert not (source / '.hidden').exists()
    assert len(list((state / 'quarantine').iterdir())) == 128


def test_read_error_keeps_prior_mirror_and_marks_incomplete(tmp_path, monkeypatch):
    from wen_ai_workspace.knowledge.core import Knowledge
    source, library, inbox, state, statusdir = [tmp_path / p for p in ['source', 'library', 'inbox', 'state', 'status']]
    for p in [source, library, inbox, state, statusdir]:
        p.mkdir()
    (source / 'old.md').write_text('source')
    (library / 'old.md').write_text('last good snapshot')
    original = Knowledge.raw
    def unavailable(self, path):
        if self.root == source:
            raise FileNotFoundError('concurrent checkout')
        return original(self, path)
    monkeypatch.setattr(Knowledge, 'raw', unavailable)
    report = run(source, library, inbox, state, statusdir / 'library.json')
    assert not report['complete'] and report['read_errors'] == 1
    assert (library / 'old.md').read_text() == 'last good snapshot'
