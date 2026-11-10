import hashlib
import os

import pytest

from wen_ai_workspace.knowledge.core import Knowledge, MAX_BYTES


@pytest.fixture
def store(tmp_path):
    root = tmp_path / 'notes'
    root.mkdir()
    (root / '经验.md').write_text('# 排障\n数据库连接超时的处理记录。\n')
    return Knowledge(root, tmp_path / 'state')


@pytest.mark.parametrize('path', ['../x.md', '/etc/passwd', 'x/../y.md', 'x\\y.md',
                                      '.git/config.md', '账号管理/密码.md', 'a/.ssh/a.md',
                                      'a.env', 'NUL.md', 'a:stream.md', 'a./b.md'])
def test_path_rejection(store, path):
    with pytest.raises((ValueError, OSError)):
        store.read(path)
    with pytest.raises((ValueError, OSError)):
        store.save(path, 'no')


def test_symlinks_and_hardlinks(store, tmp_path):
    other = tmp_path / 'outside.md'
    other.write_text('private')
    (store.root / 'link.md').symlink_to(other)
    (store.root / 'linked-dir').symlink_to(tmp_path, target_is_directory=True)
    os.link(other, store.root / 'hardlink.md')
    for name in ['link.md', 'linked-dir/outside.md', 'hardlink.md']:
        with pytest.raises((ValueError, OSError)):
            store.raw(name)
        with pytest.raises((ValueError, OSError)):
            store.save(name, 'changed')
    assert other.read_text() == 'private'
    assert all(e['path'] not in {'link.md', 'linked-dir', 'hardlink.md'}
               for e in store.listing()['entries'])


def test_fifo_does_not_block(store):
    os.mkfifo(store.root / 'pipe.md')
    with pytest.raises(ValueError):
        store.raw('pipe.md')


def test_search_rejects_unrelated_queries(tmp_path):
    root = tmp_path / 'docs'
    root.mkdir()
    (root / 'PII.md').write_text('# PII加解密接入指南\nSensitiveEncrypt 用于乘机人姓名与证件号的加解密。\n')
    (root / '排障.md').write_text('# 生成账单排查手册\n账单生成超过30分钟时核对队列与下游超时。\n')
    store = Knowledge(root, tmp_path / 'state')
    assert store.search('加解密 SensitiveEncrypt')['matches'][0]['path'] == 'PII.md'
    assert store.search('Kubernetes Pod 重启策略')['matches'] == []


def test_search_prefers_identifier_in_path(tmp_path):
    root = tmp_path / 'docs'
    root.mkdir()
    (root / 'PickInfo修复.md').write_text('# PickInfo 修复\n返回字段被解析为非法 JSON 数组。\n')
    (root / '通用.md').write_text('# 通用规范\n接口字段返回需要按约定处理，错误需要记录。\n')
    store = Knowledge(root, tmp_path / 'state')
    assert store.search('PickInfo 非法JSON数组返回500')['matches'][0]['path'] == 'PickInfo修复.md'


def test_search_single_character_query_and_coverage_field(store):
    matches = store.search('库')['matches']
    assert matches and 'coverage' in matches[0]


def test_retrieval_config_roundtrip_and_revision(tmp_path):
    from wen_ai_workspace.ai.jobs import Jobs
    jobs = Jobs(tmp_path / 'queue')
    current = jobs.retrieval('测试公司')
    assert current['retrieval']['mode'] == 'lexical' and current['retrieval']['coverage_floor'] == 0.5
    saved = jobs.save_retrieval('测试公司', {'coverage_floor': 0.7, 'top_k': 5}, current['revision'])
    assert saved['retrieval']['coverage_floor'] == 0.7 and saved['retrieval']['top_k'] == 5
    assert saved['revision'] != current['revision']
    with pytest.raises(ValueError):
        jobs.save_retrieval('测试公司', {'mode': 'hybrid'}, saved['revision'])
    with pytest.raises(ValueError):
        jobs.save_retrieval('测试公司', {'coverage_floor': 2}, saved['revision'])
    with pytest.raises(ValueError):
        jobs.save_retrieval('测试公司', {'top_k': 8}, current['revision'])


def test_read_search_and_pagination(store):
    read = store.read('经验.md', 2, 1)
    assert '数据库' in read['content']
    assert read['sha256'] == hashlib.sha256(store.raw('经验.md')).hexdigest()
    assert store.search('数据库')['matches'][0]['line'] == 2
    assert store.search('经验')['matches'][0]['path'] == '经验.md'
    assert store.listing(limit=1)['next_offset'] is None


def test_existing_notes_are_never_overwritten(store):
    old = store.raw('经验.md')
    with pytest.raises(ValueError, match='Conflict'):
        store.save('经验.md', 'new')
    preview = store.preview('经验.md', 'new\n')
    assert preview['diff']
    with pytest.raises(ValueError, match='proposal'):
        store.save('经验.md', 'new\n', preview['expected_sha256'])
    assert store.raw('经验.md') == old


def test_new_note_and_size_limit(store):
    result = store.save('日报/测试.md', '# 测试\n')
    assert result['created']
    assert store.read('日报/测试.md')['content'] == '# 测试'
    with pytest.raises(ValueError):
        store.save('太大.md', 'x' * (MAX_BYTES + 1))
    (store.root / '太大.md').write_bytes(b'x' * (MAX_BYTES + 1))
    with pytest.raises(ValueError):
        store.raw('太大.md')


def test_new_note_race_is_no_clobber(store, monkeypatch):
    real_link = os.link
    def concurrent_link(source, target, **kwargs):
        (store.root / 'new.md').write_text('other writer')
        return real_link(source, target, **kwargs)
    monkeypatch.setattr(os, 'link', concurrent_link)
    with pytest.raises(FileExistsError):
        store.save('new.md', 'our writer')
    assert store.raw('new.md') == b'other writer'


def test_ancestor_symlink_rejected(store, tmp_path):
    alias = tmp_path / 'alias'
    alias.symlink_to(tmp_path, target_is_directory=True)
    indirect = Knowledge(alias / 'notes', tmp_path / 'other-state')
    with pytest.raises(OSError):
        indirect.raw('经验.md')


def test_audit_failure_does_not_report_save_failure(store, monkeypatch):
    (store.state / 'writes.jsonl').mkdir()
    saved = store.save('new.md', 'saved')
    assert saved['created'] and saved['audit_warning']
    assert store.raw('new.md') == b'saved'


def test_windows_case_collision_rejected(store):
    (store.root / 'Report.md').write_text('keep')
    (store.root / 'Reports').mkdir()
    with pytest.raises(ValueError, match='case-insensitive'):
        store.save('report.md', 'other')
    with pytest.raises(ValueError, match='case-insensitive'):
        store.save('reports/a.md', 'other')
    assert (store.root / 'Report.md').read_text() == 'keep'


def test_concurrent_case_collision_is_reported_without_deleting_either_writer(store, monkeypatch):
    real_link = os.link
    def concurrent(source, target, **kwargs):
        result = real_link(source, target, **kwargs)
        (store.root / 'NEW.md').write_text('other writer')
        return result
    monkeypatch.setattr(os, 'link', concurrent)
    result = store.save('new.md', 'our writer')
    assert result['case_conflict']
    assert store.raw('NEW.md') == b'other writer'
    assert store.raw('new.md') == b'our writer'
