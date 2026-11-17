"""索引任务队列与进程内消费者的测试：假 embedding + 假向量库，不碰真 Milvus/模型。

跨平台：只依赖 SQLite 与纯 Python 代码路径（dir_fd 知识库读写不在此处覆盖）。
"""
import hashlib
import json
import os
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
    ledger.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)',
                   ('c1', COMPANY, DOC_PATH, ledger_sha, 1, 3))   # 账本内为已发布块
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


# ---------- 补充场景：版本去重 / 租约 / 崩溃恢复 / 指纹 / 生命周期 ----------


def _task_row(env, task_id):
    conn = index_tasks.connect(env['db'], readonly=True)
    row = dict(conn.execute('SELECT * FROM index_tasks WHERE id=?', (task_id,)).fetchone())
    conn.close()
    return row


def test_stale_delete_cannot_remove_newer_revision(env):
    """旧 delete 晚于新 upsert 执行：期望已换代 → superseded，新版本切片与账本保留。"""
    db = task_db(env)
    sha_a = hashlib.sha256(DOC.encode()).hexdigest()
    new_doc = '# 新版\n\n更新后的正文内容，长度足够切块。' * 3
    sha_b = hashlib.sha256(new_doc.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    index_tasks.apply_manifest(db, COMPANY, {})                    # rev2 delete
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})     # rev3 upsert
    db.execute("UPDATE index_tasks SET status='done' WHERE revision=1")
    db.execute("UPDATE index_tasks SET next_run_at=999999 WHERE op='delete'")
    db.close()
    files = {DOC_PATH: new_doc.encode()}
    consumer = consumer_for(env, files)
    row = run_task(env, consumer)                                  # rev3 先发布
    assert row['op'] == 'upsert' and row['result'] == 'ok'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_b
    db = task_db(env)
    db.execute("UPDATE index_tasks SET next_run_at=0 WHERE op='delete'")
    db.close()
    row = run_task(env, consumer)                                  # 旧 delete 晚执行
    assert row['op'] == 'delete' and row['result'] == 'superseded'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_b      # 新版本不被删
    assert all(r['doc_sha'] == sha_b for r in env['store'].rows.values())


def test_delete_then_recreate_same_content(env):
    """delete 完成后同 sha 重建：新 revision 正常发布，不被历史唯一约束吞掉。"""
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    assert run_task(env, consumer)['result'] == 'ok'
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {})                    # rev2 delete
    db.close()
    assert run_task(env, consumer)['result'] == 'deleted'
    db = task_db(env)
    stats = index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    assert stats['upserts'] == 1                                   # rev3 同 sha 重建
    assert run_task(env, consumer)['result'] == 'ok'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha


def test_expired_claim_token_cannot_write_back(env):
    """租约易主后，旧 token 的续租/完成/失败/交还回写全部失效。"""
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    task = index_tasks.claim(db, 'w1', now=1000.0)
    db.execute('UPDATE index_tasks SET heartbeat_at=10')
    assert index_tasks.recover(db, now=10000.0)['requeued'] == 1
    task2 = index_tasks.claim(db, 'w2', now=10001.0)
    assert task2 and task2['claim_token'] != task['claim_token']
    assert not index_tasks.heartbeat(db, task['id'], task['claim_token'], now=10002.0)
    assert not index_tasks.finish(db, task['id'], task['claim_token'], 'ok', now=10003.0)
    assert not index_tasks.release(db, task['id'], task['claim_token'], now=10003.0)
    assert not index_tasks.fail_or_requeue(db, task, task['claim_token'], 'x', now=10003.0)
    row = db.execute('SELECT status,claim_token FROM index_tasks').fetchone()
    assert row['status'] == 'running' and row['claim_token'] == task2['claim_token']
    db.close()


def test_worker_abandons_publish_when_lease_lost(env):
    """心跳发现租约已被回收：放弃处理，未发布、不回写，任务等租约兜底。"""
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    task = index_tasks.claim(db, 'w1')
    db.execute("UPDATE index_tasks SET claim_token='taken-over' WHERE id=?", (task['id'],))
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    consumer._execute_guarded(task)
    assert not env['store'].rows                                   # 未发布
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ''
    assert _task_row(env, task['id'])['status'] == 'running'       # 回写未生效


def test_embedding_failure_preserves_old_index(env):
    """embedding 抛错：旧版本向量与账本完整，任务退避回 pending 而非 done/dead。"""
    db = task_db(env)
    sha_a = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    assert run_task(env, consumer)['result'] == 'ok'
    old_rows = dict(env['store'].rows)

    new_doc = '# 标题\n\n这里是正文内容，更新版本。\n\n## 第二节\n\n更多正文二。'
    sha_b = hashlib.sha256(new_doc.encode()).hexdigest()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})
    task = index_tasks.claim(db, 'w')
    db.close()
    files = {DOC_PATH: new_doc.encode()}
    consumer = consumer_for(env, files)

    def boom(texts):
        raise RuntimeError('embedding timeout')
    consumer.embedder_for = lambda c: boom
    consumer._execute_guarded(task)
    row = _task_row(env, task['id'])
    assert row['status'] == 'pending' and 'embedding timeout' in row['last_error']
    assert row['attempts'] == 1
    assert env['store'].rows == old_rows                           # 旧索引未动
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_a


def test_embedding_bad_shape_preserves_old_index(env):
    """embedding 数量/维度非法：发布前被校验拦截，旧索引完整、任务退避。"""
    db = task_db(env)
    sha_a = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    assert run_task(env, consumer)['result'] == 'ok'
    old_rows = dict(env['store'].rows)

    new_doc = '# 标题\n\n这里是正文内容，再次更新。\n\n## 第二节\n\n更多正文三。'
    sha_b = hashlib.sha256(new_doc.encode()).hexdigest()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})
    task = index_tasks.claim(db, 'w')
    db.close()
    files = {DOC_PATH: new_doc.encode()}
    consumer = consumer_for(env, files)
    consumer.embedder_for = lambda c: (lambda texts: [[0.0] * 8 for _ in texts])
    consumer._execute_guarded(task)
    row = _task_row(env, task['id'])
    assert row['status'] == 'pending' and '维度' in row['last_error']
    assert env['store'].rows == old_rows
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_a


def test_crash_after_ledger_commit_converges_without_reembedding(env):
    """账本提交后、stale 清理前崩溃：重试走 already_indexed，不重复 embedding。"""
    db = task_db(env)
    sha_a = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    db.close()
    files = {DOC_PATH: DOC.encode()}
    consumer = consumer_for(env, files)
    assert run_task(env, consumer)['result'] == 'ok'
    old_ids = set(env['store'].rows)

    new_doc = '# 标题\n\n这里是正文内容，第三版。\n\n## 第二节\n\n更多正文四。'
    sha_b = hashlib.sha256(new_doc.encode()).hexdigest()
    files[DOC_PATH] = new_doc.encode()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})
    task = index_tasks.claim(db, 'w')
    db.close()

    store = env['store']
    gate = {'armed': True}

    class CrashOnce(FakeClient):
        def delete(self, collection, filter=''):
            if gate['armed']:
                gate['armed'] = False
                raise RuntimeError('crash after ledger commit')
            return super().delete(collection, filter)
    store.client = lambda: CrashOnce(store.rows)
    consumer._execute_guarded(task)
    row = _task_row(env, task['id'])
    assert row['status'] == 'pending'                              # 失败退避
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_b      # 账本已提交
    assert old_ids <= set(store.rows)                              # stale 残留未清

    counter = {'n': 0}
    def counting_embed(texts):
        counter['n'] += len(texts)
        return fake_embed(texts)
    consumer.embedder_for = lambda c: counting_embed
    store.client = lambda: FakeClient(store.rows)                  # 恢复
    db = task_db(env)
    db.execute('UPDATE index_tasks SET next_run_at=0')
    db.close()
    row = run_task(env, consumer)
    assert row['status'] == 'done' and row['result'] == 'already_indexed'
    assert counter['n'] == 0                                       # 未重复 embedding
    assert all(r['doc_sha'] == sha_b for r in store.rows.values())
    assert not (old_ids & set(store.rows))                         # stale 已清理
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha_b


def test_crash_before_task_ack_recovers_via_lease(env, monkeypatch):
    """发布完成但 finish 前崩溃：租约回收重领，already_indexed 收敛不重复 embedding。"""
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    task = index_tasks.claim(db, 'w1')
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    real_finish = index_tasks.finish
    monkeypatch.setattr(index_tasks, 'finish', lambda *a, **k: False)  # finish 不可达
    consumer._execute_guarded(task)                                # _LeaseLost → 放弃
    monkeypatch.setattr(index_tasks, 'finish', real_finish)
    row = _task_row(env, task['id'])
    assert row['status'] == 'running'                              # 任务留在 running
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha        # 发布已生效
    db = task_db(env)
    db.execute('UPDATE index_tasks SET heartbeat_at=0')            # 租约过期
    assert index_tasks.recover(db, lease_s=600.0)['requeued'] == 1
    db.close()
    counter = {'n': 0}
    consumer.embedder_for = lambda c: (lambda texts: counter.__setitem__('n', counter['n'] + len(texts)) or fake_embed(texts))
    row = run_task(env, consumer)
    assert row['status'] == 'done' and row['result'] == 'already_indexed'
    assert counter['n'] == 0


def test_same_doc_sha_different_index_fingerprint(env):
    """同 doc_sha、不同索引指纹：目标块集合不同 → 完整重发布；读侧只见目标块。

    注意：本测试只断言发布完成后的收敛态，旧块在断言前已被清理，
    因此此前发现不了"账本提交后、旧块删除前"窗口内读侧放行旧块的问题；
    窗口场景由 test_retrieval_uses_published_chunk_ids_in_cleanup_window 覆盖。"""
    path = DOC_PATH
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    store = env['store']
    old_cid = hashlib.sha1(f'LEGACY_FP:{path}:{sha}:1'.encode()).hexdigest()
    store.rows[old_cid] = {'chunk_id': old_cid, 'path': path, 'doc_sha': sha}
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, path, sha, 0))
    ledger.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)', (old_cid, COMPANY, path, sha, 1, 3))
    ledger.commit()
    ledger.close()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    row = run_task(env, consumer)
    assert row['result'] == 'ok'                                   # 指纹不符不视为已索引
    target = {vectors.chunk_id(path, sha, b['start'])
              for b in vectors.scan_blocks(path, DOC.encode())[1]}
    assert set(store.rows) == target                               # 旧指纹块被清
    assert all(r['doc_sha'] == sha for r in store.rows.values())
    # 收敛态断言升级为 chunk 级：账本已发布集合恰为目标集合，读侧只放行这些块
    assert vectors.published_chunks(COMPANY, [path]) == {path: target}
    assert vectors.fresh_doc_shas(COMPANY) == {path: sha}


def test_retrieval_uses_published_chunk_ids_in_cleanup_window(env, monkeypatch):
    """账本已提交、stale 块未清理的窗口内，并发检索只能命中已发布 chunk_id。

    复现阻塞问题：指纹换代后新旧块同 doc_sha 并存于 Milvus；旧读侧只核对
    doc_sha，两块都放行。修复后按账本 chunks 清单过滤。"""
    from wen_ai_workspace.knowledge import retrieval
    path = DOC_PATH
    doc_sha, keep, why, meta = vectors.scan_blocks(path, DOC.encode())
    new_ids = {vectors.chunk_id(path, doc_sha, b['start']) for b in keep}
    old_cid = hashlib.sha1(f'LEGACY_FP:{path}:{doc_sha}:1'.encode()).hexdigest()
    store = env['store']
    # 窗口现场：账本已提交新清单（发布点），Milvus 中旧指纹块尚未删除
    store.rows[old_cid] = {'chunk_id': old_cid, 'path': path, 'doc_sha': doc_sha}
    for cid in new_ids:
        store.rows[cid] = {'chunk_id': cid, 'path': path, 'doc_sha': doc_sha}
    ledger = vectors._meta_db()
    ledger.execute('INSERT INTO docs VALUES(?,?,?,?)', (COMPANY, path, doc_sha, 0))
    for cid in new_ids:
        ledger.execute('INSERT INTO chunks VALUES(?,?,?,?,?,?)',
                       (cid, COMPANY, path, doc_sha, 1, 3))
    ledger.commit()
    ledger.close()
    new_hit = {'chunk_id': sorted(new_ids)[0], 'path': path, 'doc_sha': doc_sha,
               'start': 1, 'end': 3, 'heading': '', 'text': 'new', 'distance': 0.9}
    old_hit = {'chunk_id': old_cid, 'path': path, 'doc_sha': doc_sha,
               'start': 1, 'end': 3, 'heading': '', 'text': 'stale', 'distance': 0.95}
    # 旧块在 dense+bm25 两路都召回且融合分更高：只要它通过过滤就一定会赢
    store.hits = {'dense': [old_hit, new_hit], 'sparse_text': [old_hit],
                  'sparse_ident': []}
    monkeypatch.setattr(vectors.VectorStore, 'get', classmethod(lambda cls, c: store))
    monkeypatch.setattr(vectors, 'embed_query', lambda *a, **k: [0.0] * vectors.DIM)
    kb = types.SimpleNamespace(raw=lambda p: DOC.encode(), allowed_projects=None,
                               shared_read=True, company=COMPANY)
    cfg = retrieval._merged({'mode': 'hybrid'})
    result = retrieval._hybrid(kb, COMPANY, 'q', 10, '', '', cfg)
    assert len(result['matches']) == 1
    assert result['matches'][0]['legs'] == {'dense': 1}            # 只来自已发布块
    # 仅旧块被召回时：一个命中都不能有（旧实现会错误返回该文档）
    store.hits = {'dense': [], 'sparse_text': [old_hit], 'sparse_ident': []}
    result = retrieval._hybrid(kb, COMPANY, 'q', 10, '', '', cfg)
    assert result['matches'] == []


def test_enqueue_failure_rolls_back_next_scan_compensates(env):
    """入队事务失败整体回滚：期望状态无污染；下轮同样清单补入，diff 收敛。"""
    db = task_db(env)
    sha = 'a' * 64
    ro = index_tasks.connect(env['db'], readonly=True)
    with pytest.raises(sqlite3.Error):
        index_tasks.apply_manifest(ro, COMPANY, {DOC_PATH: sha})   # 只读库写失败
    ro.close()
    assert index_tasks.expected(db, COMPANY, DOC_PATH) is None     # 事务回滚无污染
    ro = index_tasks.connect(env['db'], readonly=True)
    report = index_tasks.diff_report(ro, COMPANY, {DOC_PATH: sha})
    ro.close()
    assert report['missing_or_changed'] == [DOC_PATH]              # 差异可观测
    assert index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})['upserts'] == 1
    ro = index_tasks.connect(env['db'], readonly=True)
    report = index_tasks.diff_report(ro, COMPANY, {DOC_PATH: sha})
    ro.close()
    assert report['missing_or_changed'] == [] and report['expected_but_not_visible'] == []
    db.close()


def test_first_boot_schema_and_readonly_guards(tmp_path):
    """首次建库自动迁移；只读连接绝不迁移、版本过新明确报错、缺文件不创建。"""
    path = str(tmp_path / 'tasks.sqlite3')
    db = index_tasks.connect(path)
    assert db.execute('PRAGMA user_version').fetchone()[0] == index_tasks.SCHEMA_VERSION
    names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'expected_state', 'index_tasks', 'worker_state'} <= names
    db.execute('PRAGMA user_version=99')
    db.close()
    with pytest.raises(ValueError, match='schema'):
        index_tasks.connect(path, readonly=True)
    with pytest.raises(sqlite3.Error):
        index_tasks.connect(str(tmp_path / 'absent.sqlite3'), readonly=True)
    assert not (tmp_path / 'absent.sqlite3').exists()              # 只读不建库


def test_restart_recovers_inflight_task(env):
    """进程重启：旧 worker 的 running 租约过期被回收，新 worker 领取并完成任务。"""
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    stale = index_tasks.claim(db, 'old-worker', now=1000.0)
    db.execute('UPDATE index_tasks SET heartbeat_at=1000')
    assert index_tasks.recover(db, now=1601.0, lease_s=600.0)['requeued'] == 1
    task = index_tasks.claim(db, 'new-worker', now=1602.0)
    assert task and task['id'] == stale['id']
    assert task['claim_token'] != stale['claim_token']             # 新租约换代
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    consumer._execute(task)
    row = _task_row(env, task['id'])
    assert row['status'] == 'done' and row['result'] == 'ok'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha


def test_stop_before_embedding_releases_and_refunds(env):
    """停机信号先于 embedding：任务交还 pending 并退还 attempt，可立即再领。"""
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY,
                               {DOC_PATH: hashlib.sha256(DOC.encode()).hexdigest()})
    task = index_tasks.claim(db, 'w')
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    consumer._stop.set()
    consumer._execute_guarded(task)
    row = _task_row(env, task['id'])
    assert row['status'] == 'pending' and row['attempts'] == 0     # 退还 attempt
    assert not env['store'].rows
    db = task_db(env)
    assert index_tasks.claim(db, 'w2')                             # 立即可再领
    db.close()


def test_two_companies_same_path_same_sha_no_crosstalk(env, monkeypatch):
    """两家公司同路径同内容：任务与 chunks 账本 (company,chunk_id) 主键都不冲突。"""
    other = '另一家公司'
    store2 = FakeStore(other)
    monkeypatch.setitem(vectors.VectorStore._stores, other, store2)
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    index_tasks.apply_manifest(db, other, {DOC_PATH: sha})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: DOC.encode()})
    seen = set()
    for _ in range(2):
        row = run_task(env, consumer)
        assert row['status'] == 'done' and row['result'] == 'ok'
        seen.add(row['company'])
    assert seen == {COMPANY, other}
    ledger = vectors._meta_db()
    per_company = {r[0]: r[1] for r in ledger.execute(
        'SELECT company,COUNT(*) FROM chunks GROUP BY company')}
    ledger.close()
    assert set(per_company) == {COMPANY, other}
    assert len(set(per_company.values())) == 1                     # 各自独立同量
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha
    assert vectors.ledger_doc_sha(other, DOC_PATH) == sha
    assert set(env['store'].rows) == set(store2.rows)              # 同 chunk_id 不冲突


def test_zero_chunks_withdraws_old_index_and_not_reenqueued(env):
    """正常文档变空块：旧索引撤回、skipped_sha 记账、同 sha 不重复排队。"""
    db = task_db(env)
    sha_a = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_a})
    db.close()
    files = {DOC_PATH: DOC.encode()}
    consumer = consumer_for(env, files)
    assert run_task(env, consumer)['result'] == 'ok'
    assert env['store'].rows

    empty_doc = '# 只有标题\n'
    sha_b = hashlib.sha256(empty_doc.encode()).hexdigest()
    files[DOC_PATH] = empty_doc.encode()
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})
    db.close()
    row = run_task(env, consumer)
    assert row['result'] == 'skipped_zero_chunks'
    assert not env['store'].rows                                   # 旧块已撤回
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ''
    ledger = vectors._meta_db()
    skipped = ledger.execute('SELECT doc_sha FROM skipped_sha WHERE company=? AND path=?',
                             (COMPANY, DOC_PATH)).fetchone()
    reason = ledger.execute('SELECT reason FROM skipped WHERE company=? AND path=?',
                            (COMPANY, DOC_PATH)).fetchone()
    ledger.close()
    assert skipped[0] == sha_b and reason[0] == 'zero_chunks'
    db = task_db(env)
    stats = index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha_b})
    db.close()
    assert stats['unchanged'] == 1 and stats['upserts'] == 0       # 不重复排队


def test_sensitive_only_doc_withdraws_index(env):
    """全文疑似凭据：sensitive_only 撤索引并记账，不留旧知识。"""
    doc = ('# 凭据记录\n\napi_key: "abcdefghijklmnop"\n\n'
           '这是正文段落，用来凑足切块的最小长度要求，继续补充文字内容。')
    db = task_db(env)
    sha = hashlib.sha256(doc.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    consumer = consumer_for(env, {DOC_PATH: doc.encode()})
    row = run_task(env, consumer)
    assert row['result'] == 'skipped_sensitive_only'
    assert not env['store'].rows
    ledger = vectors._meta_db()
    reason = ledger.execute('SELECT reason FROM skipped WHERE company=? AND path=?',
                            (COMPANY, DOC_PATH)).fetchone()
    ledger.close()
    assert reason[0] == 'sensitive_only'


def test_prune_done_only_removes_aged(env):
    """done 任务保留期外的清理：只删到期行，新完成记录保留。"""
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    db.execute("UPDATE index_tasks SET status='done',done_at=1000")
    assert index_tasks.prune_done(db, now=1000 + 31 * 86400) == 1
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'b' * 64})
    db.execute("UPDATE index_tasks SET status='done',done_at=?", (1000 + 31 * 86400,))
    assert index_tasks.prune_done(db, now=1000 + 31 * 86400) == 0
    db.close()


def test_lifecycle_consumer_processes_then_stops(env):
    """lifespan 启动消费者自动消费；退出后不再领取新任务。"""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from wen_ai_workspace.knowledge import index_worker
    db = task_db(env)
    sha = hashlib.sha256(DOC.encode()).hexdigest()
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    kb = types.SimpleNamespace(raw=lambda p: DOC.encode())
    app = Starlette()
    index_worker.install(app, lambda c: kb, db_path=env['db'],
                         embedder_for=lambda c: fake_embed,
                         cfg_for=lambda c: {}, poll_s=0.05)
    with TestClient(app):
        deadline = time.time() + 5
        while vectors.ledger_doc_sha(COMPANY, DOC_PATH) != sha and time.time() < deadline:
            time.sleep(0.05)
        assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha    # 已自动消费
        assert env['store'].rows
    db = task_db(env)
    new_doc = '# 标题\n\n第二轮内容，确认消费者已停止。' * 2
    index_tasks.apply_manifest(db, COMPANY,
                               {DOC_PATH: hashlib.sha256(new_doc.encode()).hexdigest()})
    row = db.execute('SELECT status,result FROM index_tasks ORDER BY id').fetchall()
    db.close()
    assert row[0]['status'] == 'done' and row[0]['result'] == 'ok'
    time.sleep(0.5)                                                # poll_s 的十倍
    conn = index_tasks.connect(env['db'], readonly=True)
    last = dict(conn.execute('SELECT * FROM index_tasks ORDER BY id DESC LIMIT 1').fetchone())
    worker = dict(conn.execute('SELECT * FROM worker_state').fetchone())
    conn.close()
    assert last['status'] == 'pending'                             # 停机后不再领取
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha        # 仍是第一版
    assert worker['last_poll']                                     # 消费者心跳留痕


def test_lifecycle_consumer_disabled_without_task_db(env, monkeypatch):
    """未配置 KB_INDEX_TASK_DB：lifespan 不启动消费者，任务保持 pending。"""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from wen_ai_workspace.knowledge import index_worker
    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY,
                               {DOC_PATH: hashlib.sha256(DOC.encode()).hexdigest()})
    db.close()
    monkeypatch.delenv('KB_INDEX_TASK_DB')
    app = Starlette()
    index_worker.install(app, lambda c: types.SimpleNamespace(raw=lambda p: DOC.encode()),
                         db_path=env['db'], embedder_for=lambda c: fake_embed,
                         cfg_for=lambda c: {}, poll_s=0.05)
    with TestClient(app):
        time.sleep(0.4)
    conn = index_tasks.connect(env['db'], readonly=True)
    row = dict(conn.execute('SELECT status FROM index_tasks').fetchone())
    conn.close()
    assert row['status'] == 'pending'
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ''


def test_cli_init_status_retry_dead_reconcile(tmp_path, monkeypatch, capsys):
    """只读/管理 CLI 的退出码：init、status、retry-dead、reconcile 全返回 0。"""
    db_path = str(tmp_path / 'tasks.sqlite3')
    assert index_tasks.main(['--db', db_path, 'init']) == 0
    assert index_tasks.main(['--db', db_path, 'status']) == 0
    out = capsys.readouterr().out
    assert '消费者' in out and 'pending' in out
    assert index_tasks.main(['--db', db_path, 'retry-dead', '--company', COMPANY]) == 0
    # 手工造一个 dead 任务再复活
    db = index_tasks.connect(db_path)
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: 'a' * 64})
    db.execute("UPDATE index_tasks SET status='dead'")
    db.close()
    assert index_tasks.main(['--db', db_path, 'retry-dead', '--company', COMPANY]) == 0
    assert '已复活 dead 任务 1 条' in capsys.readouterr().out
    # reconcile：需要真实账本文件
    monkeypatch.setenv('KB_STATE', str(tmp_path / 'state'))
    vectors._meta_db().close()
    meta = str(tmp_path / 'state' / 'vectors-meta.sqlite3')
    assert index_tasks.main(['--db', db_path, 'reconcile', '--company', COMPANY,
                             '--meta', meta]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['expected_total'] == 1 and report['missing_in_index'] == [DOC_PATH]


def test_manifest_read_errors_block_deletes(env, monkeypatch, tmp_path):
    """镜像读失败与扫描截断同等：incomplete → 下游不产生 delete。

    复现旧实现的误删：visible_manifest 对 kb.raw 读失败的文档静默剔除且
    incomplete=False → enqueue-missing --apply 的 allow_deletes=True →
    对"存在但读失败"的文档产生 delete。此测试只走公开入口，旧实现下
    因业务断言失败，不依赖新函数名。"""
    from wen_ai_workspace.knowledge import core

    body = b'# t\n\n' + b'x' * 200

    class FakeKB:
        def __init__(self, *args, **kwargs):
            pass

        def _notes(self, directory='', depth=0, budget=None, scan_state=None):
            yield '项目/P/good.md'
            yield '项目/P/bad.md'

        def raw(self, path):
            if path == '项目/P/bad.md':
                raise OSError('read failed')
            return body

    monkeypatch.setattr(core, 'Knowledge', FakeKB)
    roster = tmp_path / 'roster.json'
    roster.write_text(json.dumps([{'name': COMPANY, 'projects': {'P': 'P'}}]),
                      encoding='utf-8')
    manifest, incomplete, _ = index_tasks.visible_manifest(
        COMPANY, str(roster), str(tmp_path / 'mirror'))
    good_sha = hashlib.sha256(body).hexdigest()
    assert manifest == {'项目/P/good.md': good_sha}
    assert incomplete                                          # 旧实现为 False

    db = task_db(env)
    index_tasks.apply_manifest(db, COMPANY, {
        '项目/P/good.md': good_sha, '项目/P/bad.md': 'b' * 64})   # 历史：两篇都索引过
    db.execute("UPDATE index_tasks SET status='done'")
    stats = index_tasks.apply_manifest(
        db, COMPANY, manifest, allow_deletes=not incomplete)
    exp = index_tasks.expected(db, COMPANY, '项目/P/bad.md')
    deletes = db.execute("SELECT COUNT(*) c FROM index_tasks WHERE op='delete'"
                         ).fetchone()['c']
    db.close()
    assert stats['deletes'] == 0
    assert exp['deleted'] == 0                                 # 期望不得被删
    assert deletes == 0                                        # 不得产生 delete 任务


@pytest.mark.skipif(os.name != 'posix',
                    reason='visible_manifest 需要 dir_fd；POSIX 环境执行')
def test_visible_manifest_and_enqueue_missing_dry_run(tmp_path, capsys):
    """镜像清单 → dry-run 差异 → apply 入队 → 再 dry-run 收敛（POSIX 专属）。"""
    mirror_root = tmp_path / 'mirror'
    proj = mirror_root / COMPANY / '项目' / 'P'
    proj.mkdir(parents=True)
    body = '# t\n\n' + '正文 ' * 60
    (proj / 'a.md').write_text(body, encoding='utf-8')
    roster = tmp_path / 'roster.json'
    roster.write_text(json.dumps([{'name': COMPANY, 'projects': {'P': 'P'}}]),
                      encoding='utf-8')
    manifest, incomplete, _ = index_tasks.visible_manifest(
        COMPANY, str(roster), str(mirror_root))
    assert not incomplete
    assert manifest == {'项目/P/a.md': hashlib.sha256(body.encode()).hexdigest()}
    db_path = str(tmp_path / 'tasks.sqlite3')
    index_tasks.main(['--db', db_path, 'init'])
    args = ['--db', db_path, 'enqueue-missing', '--company', COMPANY,
            '--roster', str(roster), '--mirror', str(mirror_root)]
    assert index_tasks.main(args) == 0                      # dry-run
    assert 'missing_or_changed' in capsys.readouterr().out
    assert index_tasks.main(args + ['--apply']) == 0        # 实际入队
    assert index_tasks.main(args) == 0
    report = json.loads(capsys.readouterr().out.split('dry-run 差异: ', 1)[1])
    assert report['missing_or_changed'] == []
