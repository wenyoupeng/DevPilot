"""索引任务队列与进程内消费者的测试：假 embedding + 假向量库，不碰真 Milvus/模型。

跨平台：只依赖 SQLite 与纯 Python 代码路径（dir_fd 知识库读写不在此处覆盖）。
"""
import hashlib
import json
import sqlite3
import threading
import time
import types

import pytest

from wen_ai_workspace.knowledge import index_tasks, vectors
from wen_ai_workspace.knowledge.index_worker import Consumer


COMPANY = '测试公司'
DOC_PATH = '项目/P/a.md'
DOC = '# 标题\n\n这里是正文内容，用于切块与发布协议测试。\n\n## 第二节\n\n更多正文。'


class FakeClient:
    def __init__(self, rows):
        self.rows = rows

    def query(self, collection, filter='', output_fields=None, limit=16384):
        if filter.startswith('path == '):
            path = json.loads(filter[len('path == '):])
            return [{'chunk_id': cid} for cid, r in self.rows.items()
                    if r['path'] == path]
        raise AssertionError('未识别的查询条件: ' + filter)

    def delete(self, collection, filter=''):
        if filter.startswith('chunk_id in '):
            for cid in json.loads(filter[len('chunk_id in '):]):
                self.rows.pop(cid, None)
            return
        raise AssertionError('未识别的删除条件: ' + filter)


class FakeStore:
    """最小向量库替身：chunk_id -> row；不实现 Milvus 语义，只验证写入序列。"""

    def __init__(self, company):
        self.company = company
        self.name = 'fake_' + company
        self.rows = {}
        self.hits = {'dense': [], 'sparse_text': [], 'sparse_ident': []}
        self.write_lock = threading.Lock()
        self.indexing = False
        self.last_result = {}

    def client(self):
        return FakeClient(self.rows)

    def available(self):
        return True

    def search_leg(self, kind, data, expr, limit):
        return self.hits[kind]

    def ensure_collection(self, *args, **kwargs):
        return None

    def insert(self, rows, collection=None):
        for r in rows:
            self.rows[r['chunk_id']] = dict(r)

    def delete_path(self, path, collection=None):
        for cid in [c for c, r in self.rows.items() if r['path'] == path]:
            del self.rows[cid]


def fake_embed(texts):
    return [[0.01] * vectors.DIM for _ in texts]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv('KB_STATE', str(tmp_path / 'state'))
    db_path = str(tmp_path / 'index-tasks.sqlite3')
    monkeypatch.setenv('KB_INDEX_TASK_DB', db_path)
    store = FakeStore(COMPANY)
    monkeypatch.setitem(vectors.VectorStore._stores, COMPANY, store)
    return {'db': db_path, 'store': store, 'tmp': tmp_path}


def task_db(env):
    return index_tasks.connect(env['db'])


def test_manifest_idempotent_and_aba_reenqueue(env):
    db = task_db(env)
    sha_a, sha_b = 'a' * 64, 'b' * 64
    first = index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    assert first['upserts'] == 1
    # 同一清单重复导出：expected 未变 → 不产生新任务
    assert index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})['upserts'] == 0
    # A → B：revision 2
    assert index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})['upserts'] == 1
    # 终结 rev1 与 rev2 的任务后回到 A：永久唯一键会吞掉，revision 模型不会
    db.execute("UPDATE index_tasks SET status='done'")
    assert index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})['upserts'] == 1
    rows = db.execute('SELECT revision,target_sha,status FROM index_tasks ORDER BY revision').fetchall()
    assert [r['revision'] for r in rows] == [1, 2, 3]
    assert rows[2]['target_sha'] == sha_a and rows[2]['status'] == 'pending'
    db.close()


def test_manifest_delete_only_when_complete(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    db.execute("UPDATE index_tasks SET status='done'")
    # 扫描不完整：已导出 upsert 允许，绝不产生 delete
    stats = index_tasks.apply_manifest(db, COMPANY, {}, allow_deletes=False)
    assert stats['deletes'] == 0
    assert index_tasks.expected(db, COMPANY, DOC_PATH)['deleted'] == 0
    stats = index_tasks.apply_manifest(db, COMPANY, {}, allow_deletes=True)
    assert stats['deletes'] == 1
    assert index_tasks.expected(db, COMPANY, DOC_PATH)['deleted'] == 1
    db.close()


def test_claim_single_winner(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    db.close()
    winners, barrier = [], threading.Barrier(2)

    def worker():
        conn = index_tasks.connect(env['db'])
        barrier.wait()
        winners.append(index_tasks.claim(conn, 'w'))
        conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for w in winners if w) == 1


def test_fail_retry_backoff_and_dead(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    task = index_tasks.claim(db, 'w', now=1000.0)
    task['max_attempts'] = 2
    db.execute('UPDATE index_tasks SET max_attempts=2')
    assert index_tasks.fail_or_requeue(db, task, task['claim_token'], 'boom', now=1010.0)
    row = db.execute('SELECT * FROM index_tasks').fetchone()
    assert row['status'] == 'pending' and row['next_run_at'] > 1010.0
    assert row['last_error'] == 'boom'
    # 到期后再领再失败：attempts 已达上限 → dead
    db.execute('UPDATE index_tasks SET next_run_at=0')
    task = index_tasks.claim(db, 'w', now=1030.0)
    assert index_tasks.fail_or_requeue(db, task, task['claim_token'], 'boom2', now=1031.0)
    row = db.execute('SELECT * FROM index_tasks').fetchone()
    assert row['status'] == 'dead' and row['last_error'] == 'boom2'
    db.close()


def test_lease_recovery_respects_attempts(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    task = index_tasks.claim(db, 'w1', now=1000.0)
    # 心跳活着：不回收
    assert index_tasks.heartbeat(db, task['id'], task['claim_token'], now=1050.0)
    assert index_tasks.recover(db, now=1050.0, lease_s=600.0) == {'requeued': 0, 'dead': 0}
    # 旧 token 续租失败；心跳过期 → 回收为 pending
    db.execute('UPDATE index_tasks SET heartbeat_at=100')
    assert index_tasks.recover(db, now=10000.0, lease_s=600.0)['requeued'] == 1
    row = db.execute('SELECT status,claim_token,heartbeat_at FROM index_tasks').fetchone()
    assert row['status'] == 'pending' and row['claim_token'] is None
    # 回收次数达上限 → dead
    db.execute('UPDATE index_tasks SET attempts=5')
    task = index_tasks.claim(db, 'w2', now=10001.0)
    db.execute('UPDATE index_tasks SET heartbeat_at=100')
    assert index_tasks.recover(db, now=20000.0, lease_s=600.0)['dead'] == 1
    db.close()


def consumer_for(env, files):
    kb = types.SimpleNamespace(raw=lambda p: files[p])
    return Consumer(lambda c: kb, db_path=env['db'],
                    embedder_for=lambda c: fake_embed, cfg_for=lambda c: {})


def run_task(env, consumer):
    db = index_tasks.connect(env['db'])
    task = index_tasks.claim(db, consumer.worker_id)
    db.close()
    assert task is not None
    consumer._execute(task)
    conn = index_tasks.connect(env['db'], readonly=True)
    row = dict(conn.execute('SELECT * FROM index_tasks WHERE id=?', (task['id'],)).fetchone())
    conn.close()
    return row


def test_worker_upsert_publishes_and_finishes(env):
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    row = run_task(env, consumer_for(env, {DOC_PATH: DOC.encode()}))
    assert row['status'] == 'done' and row['result'] == 'ok'
    store = env['store']
    assert all(r['doc_sha'] == sha and r['path'] == DOC_PATH for r in store.rows.values())
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha
    assert store.rows  # 有切片入库


def test_worker_delete_task_clears_store_and_ledger(env):
    store = env['store']
    store.rows['c1'] = {'chunk_id': 'c1', 'path': DOC_PATH, 'doc_sha': 'x'}
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, DOC_PATH, 'x', 0))
    ledger.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)', ('c1', COMPANY, DOC_PATH, 'x', 1, 2))
    ledger.commit()
    ledger.close()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'x'})  # rev1 upsert → done
    db.execute("UPDATE index_tasks SET status='done'")
    index_tasks.apply_manifest(db, COMPANY, {})  # rev2 delete
    db.close()
    row = run_task(env, consumer_for(env, {}))
    assert row['status'] == 'done' and row['result'] == 'deleted'
    assert not store.rows
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ''


def test_superseded_task_never_publishes(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})  # rev1
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'b' * 64})  # rev2（rev1 任务仍在）
    db.execute("UPDATE index_tasks SET status='done' WHERE revision=2")
    db.close()
    row = run_task(env, consumer_for(env, {DOC_PATH: b'stale'}))
    assert row['status'] == 'done' and row['result'] == 'superseded'
    assert not env['store'].rows
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ''


def test_content_drift_requeues_then_manifest_resolves(env):
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    db.close()
    files = {DOC_PATH: b'changed before task ran'}
    consumer = consumer_for(env, files)
    row = run_task(env, consumer)
    # 期望未更新：暂态漂移 → 退避回 pending，不算 dead 也不算 done
    assert row['status'] == 'pending' and row['attempts'] == 1 and row['next_run_at'] > 0
    # 下一轮 export 把期望推进到真实 sha：旧任务 superseded，新任务正常发布
    db = task_db(env)
    real_sha = hashlib.sha256(files[DOC_PATH]).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: real_sha})
    db.execute('UPDATE index_tasks SET next_run_at=0')
    db.close()
    stale = run_task(env, consumer)
    assert stale['status'] == 'done' and stale['result'] == 'superseded'
    row = run_task(env, consumer)
    assert row['status'] == 'done' and row['result'] == 'ok'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == real_sha


def test_publish_crash_before_ledger_commit_retries_clean(env, monkeypatch):
    """账本提交前崩溃：孤儿新块被下次发布接管，最终只剩目标集合。"""
    path = DOC_PATH
    old_sha = '0' * 64
    store = env['store']
    # 旧版本已在库且在账本
    old_cid = vectors.chunk_id(path, old_sha, 1)
    store.rows[old_cid] = {'chunk_id': old_cid, 'path': path, 'doc_sha': old_sha}
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, path, old_sha, 0))
    ledger.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)', (old_cid, COMPANY, path, old_sha, 1, 5))
    ledger.commit()
    ledger.close()
    new_sha, keep, why, meta = vectors.scan_blocks(path, DOC.encode())
    rows, entries = vectors.build_rows(path, new_sha, keep, fake_embed)
    # 第一次发布：插入新块后、账本提交前崩溃（_meta_db 抛错一次）
    real_db = vectors._meta_db
    calls = {'n': 0}
    def flaky():
        calls['n'] += 1
        if calls['n'] == 1:
            raise sqlite3.OperationalError('injected crash')
        return real_db()
    monkeypatch.setattr(vectors, '_meta_db', flaky)
    with store.write_lock:
        with pytest.raises(sqlite3.OperationalError):
            vectors.publish_document(store, path, new_sha, entries, rows)
    monkeypatch.setattr(vectors, '_meta_db', real_db)
    # 崩溃后：账本仍是旧版（新旧块并存，读侧 fresh 只放行旧块）
    assert vectors.ledger_doc_sha(COMPANY, path) == old_sha
    assert len(store.rows) == 1 + len(entries)
    # 重试：断点续插 + 账本发布 + 清理旧块
    with store.write_lock:
        vectors.publish_document(store, path, new_sha, entries, rows)
    assert vectors.ledger_doc_sha(COMPANY, path) == new_sha
    assert {r['chunk_id'] for r in store.rows.values()} == {cid for cid, _, _ in entries}


def test_publish_partial_insert_resumes(env):
    """半截插入的幂等续插：只补缺失块，目标集合完整后才提交账本。"""
    path = DOC_PATH
    store = env['store']
    new_sha, keep, why, meta = vectors.scan_blocks(path, DOC.encode())
    rows, entries = vectors.build_rows(path, new_sha, keep, fake_embed)
    target = {cid for cid, _, _ in entries}
    # 模拟上次崩溃留下的半截插入（不在账本里的孤儿）
    for r in rows[:len(rows) // 2]:
        store.rows[r['chunk_id']] = dict(r)
    inserted = {'n': 0}
    real_insert = store.insert
    def counting(rows_, collection=None):
        inserted['n'] += len(rows_)
        real_insert(rows_, collection)
    store.insert = counting
    with store.write_lock:
        vectors.publish_document(store, path, new_sha, entries, rows)
    assert inserted['n'] == len(target) - len(rows) // 2  # 只补缺失
    assert set(store.rows) == target
    assert vectors.ledger_doc_sha(COMPANY, path) == new_sha


def test_seed_expected_and_reconcile_report(env):
    db = task_db(env)
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, '共享知识/a.md', 's' * 64, 0))
    ledger.execute('INSERT INTO skipped VALUES(?,?,?,?)', (COMPANY, 'b.md', 'zero_chunks', 0))
    ledger.execute('INSERT INTO skipped_sha VALUES(?,?,?)', (COMPANY, 'b.md', 't' * 64))
    ledger.commit()
    ledger.close()
    seeded = index_tasks.seed_expected(db, vectors._meta_ro(), COMPANY)
    assert seeded == 2
    report = index_tasks.reconcile_report(
        index_tasks.connect(env['db'], readonly=True), vectors._meta_ro(), COMPANY)
    assert report['expected_total'] == 2 and not report['missing_in_index']
    db.close()


def test_hybrid_drops_stale_hits_without_mismatched_excerpt(env, monkeypatch):
    """并发更新期：账本 sha 与当前文件 sha 漂移 → 命中丢弃、stale_dropped 计数。"""
    from wen_ai_workspace.knowledge import retrieval
    store = env['store']
    content = b'# T\n\nnew body after republish'
    ledger_sha = 'f' * 64  # 账本还记着旧版，命中也来自旧版
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, DOC_PATH, ledger_sha, 0))
    ledger.commit()
    ledger.close()
    hit = {'chunk_id': 'c1', 'path': DOC_PATH, 'doc_sha': ledger_sha,
           'start': 1, 'end': 3, 'heading': '', 'text': 'old body', 'distance': 0.9}
    store.hits = {'dense': [hit], 'sparse_text': [hit], 'sparse_ident': []}
    monkeypatch.setattr(vectors.VectorStore, 'get', classmethod(lambda cls, c: store))
    monkeypatch.setattr(vectors, 'embed_query', lambda *a, **k: [0.0] * vectors.DIM)
    kb = types.SimpleNamespace(raw=lambda p: content, allowed_projects=None,
                               shared_read=True, company=COMPANY)
    cfg = retrieval._merged({'mode': 'hybrid'})
    result = retrieval._hybrid(kb, COMPANY, '查询', 10, '', '', cfg)
    # 命中 doc_sha 与当前文件 sha 不符 → 丢弃且不返回错配正文
    assert result['matches'] == [] and result['stale_dropped'] == 1


def test_hybrid_drops_hits_missing_from_ledger(env, monkeypatch):
    """账本缺失路径的命中直接被严格 fresh 过滤（不再兜底放行）。"""
    from wen_ai_workspace.knowledge import retrieval
    store = env['store']
    vectors._meta_db().close()  # 建空账本
    hit = {'chunk_id': 'c1', 'path': '项目/P/x.md', 'doc_sha': 'z',
           'start': 1, 'end': 2, 'heading': '', 'text': 'x', 'distance': 0.9}
    store.hits = {'dense': [hit], 'sparse_text': [], 'sparse_ident': []}
    monkeypatch.setattr(vectors.VectorStore, 'get', classmethod(lambda cls, c: store))
    monkeypatch.setattr(vectors, 'embed_query', lambda *a, **k: [0.0] * vectors.DIM)
    kb = types.SimpleNamespace(raw=lambda p: b'# x', allowed_projects=None,
                               shared_read=True, company=COMPANY)
    result = retrieval._hybrid(kb, COMPANY, 'q', 10, '', '', retrieval._merged({'mode': 'hybrid'}))
    assert result['matches'] == []
