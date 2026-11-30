"""真实 Milvus Lite 与双用户权限验收：只在隔离 Linux 环境、临时数据上执行。

- 需要 pymilvus + milvus-lite（pyproject [vectors] extra）与 Linux；缺失即整体
  skip，绝不用假向量库冒充通过。
- 双用户用例需要 root（useradd/runuser/setfacl），在隔离虚拟机里创建临时用户。
- 运行：KB_STATE=<临时目录> python -m pytest tests/test_index_milvus_live.py -v
"""

import os
import shutil
import subprocess
import sys
import textwrap
import time
import types

import pytest

pymilvus = pytest.importorskip("pymilvus", reason="需要 pymilvus/milvus-lite")
pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="真实 Milvus Lite 验收限隔离 Linux 环境"
)

from devpilot.knowledge import index_tasks, vectors
from devpilot.knowledge.index_worker import Consumer

COMPANY = "live验收公司"
DOC_PATH = "项目/P/live.md"
DOC = "# 实时验收\n\n真实 Milvus Lite 集成验收正文，包含足够长度用于切块。" * 4


def fake_embed(texts):
    """本地确定性向量：不依赖外部 embedding 服务；Milvus 本体是真实组件。"""
    return [[0.01] * vectors.DIM for _ in texts]


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_STATE", str(tmp_path / "state"))
    db_path = str(tmp_path / "index-tasks.sqlite3")
    monkeypatch.setenv("KB_INDEX_TASK_DB", db_path)
    for store in vectors.VectorStore._stores.values():
        try:
            if store._client is not None:
                store._client.close()
        except Exception:
            pass
    vectors.VectorStore._stores.clear()
    return {"db": db_path, "tmp": tmp_path}


def test_real_milvus_publish_search_and_delete(live_env):
    """真实 Milvus：建集合 → 发布 → 三路召回真实返回 → 删除路径收敛。"""

    store = vectors.VectorStore.get(COMPANY)
    store.ensure_collection(1.2, 0.75)
    assert store.ready()
    doc_sha, keep, why, meta = vectors.scan_blocks(DOC_PATH, DOC.encode())
    rows, entries = vectors.build_rows(DOC_PATH, doc_sha, keep, fake_embed)
    with store.write_lock:
        vectors.publish_document(store, DOC_PATH, doc_sha, entries, rows)
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == doc_sha
    hits = store.search_leg("sparse_text", ["Milvus"], "", 10)
    assert hits and hits[0]["doc_sha"] == doc_sha
    dense = store.search_leg("dense", [[0.01] * vectors.DIM], "", 10)
    assert dense and all(h["chunk_id"] in {c for c, _, _ in entries} for h in dense)
    published = vectors.published_chunks(COMPANY, [DOC_PATH])
    assert published[DOC_PATH] == {c for c, _, _ in entries}
    with store.write_lock:
        store.delete_path(DOC_PATH)
        vectors.ledger_forget(COMPANY, DOC_PATH)
    assert store.search_leg("sparse_text", ["Milvus"], "", 10) == []
    assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == ""


def test_second_process_cannot_open_milvus_dir(live_env):
    """单进程锁：devpilot 持有数据目录时第二进程打开必须失败。"""
    store = vectors.VectorStore.get(COMPANY)
    store.ensure_collection()
    db_file = store.dir / "index.db"
    assert db_file.exists()
    script = textwrap.dedent(
        """
        import sys
        from pymilvus import MilvusClient
        MilvusClient(%r)
        print("UNEXPECTED-OPEN-OK")
        sys.exit(0)
    """
        % str(db_file)
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert proc.returncode != 0 or "UNEXPECTED-OPEN-OK" not in proc.stdout


def test_consumer_consumes_task_on_real_store(live_env):
    """真实 store + 临时任务库：消费者线程自动领取、发布、心跳留痕。"""

    sha = __import__("hashlib").sha256(DOC.encode()).hexdigest()
    db = index_tasks.connect(live_env["db"])
    index_tasks.apply_manifest(db, COMPANY, {DOC_PATH: sha})
    db.close()
    kb = types.SimpleNamespace(raw=lambda p: DOC.encode())
    consumer = Consumer(
        lambda c: kb,
        db_path=live_env["db"],
        embedder_for=lambda c: fake_embed,
        cfg_for=lambda c: {},
        poll_s=0.1,
    )
    consumer.start()
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha:
                break
            time.sleep(0.2)
        assert vectors.ledger_doc_sha(COMPANY, DOC_PATH) == sha
        store = vectors.VectorStore.get(COMPANY)
        assert set(vectors._path_rows(store, DOC_PATH))
    finally:
        consumer.shutdown(timeout=30)
    conn = index_tasks.connect(live_env["db"], readonly=True)
    row = dict(conn.execute("SELECT status,result FROM index_tasks").fetchone())
    worker = dict(conn.execute("SELECT * FROM worker_state").fetchone())
    conn.close()
    assert row["status"] == "done" and row["result"] == "ok"
    assert worker["last_ok"]


def test_alias_swap_and_generation(live_env):
    """重建换代：begin_rebuild → finish_rebuild 别名原子切换，generation 变更。"""
    store = vectors.VectorStore.get(COMPANY)
    store.ensure_collection()
    gen0 = vectors.collection_generation(store)
    target = store.begin_rebuild()
    assert target != store.name and target.startswith(store.name + "_v")
    store.finish_rebuild(target)
    gen1 = vectors.collection_generation(store)
    assert gen1 == target and gen1 != gen0


@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: 0)() != 0
    or not all(shutil.which(c) for c in ("useradd", "runuser", "setfacl")),
    reason="双用户 WAL/SHM 权限验收需要 root + useradd/runuser/setfacl",
)
def test_dual_user_task_db_wal_permissions(live_env, tmp_path):
    """agentops/devpilot 两类用户经共享组+默认 ACL 共用 WAL 任务库：
    用户A建库入队，用户B连接领取/读状态，-wal/-shm 权限不阻塞。"""
    for u in ("kbacceptw", "kbacceptr"):
        subprocess.run(["useradd", "-M", "-N", "-g", "kbidx", u], check=False, capture_output=True)
    subprocess.run(["groupadd", "-f", "kbidx"], check=True, capture_output=True)
    for u in ("kbacceptw", "kbacceptr"):
        subprocess.run(["usermod", "-a", "-G", "kbidx", u], check=False, capture_output=True)
    shared = tmp_path / "indexing"
    shared.mkdir(mode=0o2770)
    shutil.chown(shared, group="kbidx")
    subprocess.run(["setfacl", "-d", "-m", "g:kbidx:rwx", str(shared)], check=True)
    db = str(shared / "index-tasks.sqlite3")

    def as_user(user, code):
        return subprocess.run(
            [
                "runuser",
                "-u",
                user,
                "--",
                "bash",
                "-c",
                "umask 0007; exec %s -c %s" % (sys.executable, repr(code)),
            ],
            env={
                "KB_INDEX_TASK_DB": db,
                "PYTHONPATH": os.pathsep.join(sys.path[:1] + [os.path.abspath("src")]),
            },
            capture_output=True,
            text=True,
            timeout=60,
        )

    writer = textwrap.dedent(
        """
        from devpilot.knowledge import index_tasks
        db = index_tasks.connect()
        index_tasks.apply_manifest(db, %r, {'项目/P/a.md': 'a' * 64})
        db.close()
        print('WROTE')
    """
        % COMPANY
    )
    proc = as_user("kbacceptw", writer)
    assert proc.returncode == 0 and "WROTE" in proc.stdout, proc.stderr

    reader = textwrap.dedent("""
        from devpilot.knowledge import index_tasks
        db = index_tasks.connect(readonly=True)
        n = db.execute('SELECT COUNT(*) FROM index_tasks').fetchone()[0]
        assert n == 1, n
        db.close()
        print('READ-OK')
    """)
    proc = as_user("kbacceptr", reader)
    assert proc.returncode == 0 and "READ-OK" in proc.stdout, proc.stderr

    claimer = textwrap.dedent("""
        from devpilot.knowledge import index_tasks
        db = index_tasks.connect()
        task = index_tasks.claim(db, 'consumer-1')
        assert task and task['status'] != 'done'
        db.close()
        print('CLAIMED')
    """)
    proc = as_user("kbacceptr", claimer)
    assert proc.returncode == 0 and "CLAIMED" in proc.stdout, proc.stderr
    # -wal/-shm 必须按共享组权限落盘，第二用户能开 WAL 读写
    wal = subprocess.run(["ls", "-l", shared], capture_output=True, text=True).stdout
    assert "-wal" in wal and "kbidx" in wal
