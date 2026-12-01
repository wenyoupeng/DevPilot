"""索引队列常驻消费者：DevPilot 后端进程内唯一索引执行者。

Milvus Lite 单进程约束决定了消费者必须是本进程的一个线程，而不是独立
进程/服务。线程在 ASGI lifespan 内启动与停止：停机先停止领取，处于准备
阶段的任务在批间检查点交还 pending，发布阶段（秒级）做完再退出。
检索请求路径不触发任何索引动作。
"""

import contextlib
import hashlib
import logging
import os
import platform
import secrets
import threading
import time
from contextlib import asynccontextmanager

from devpilot.knowledge import index_tasks, vectors

_log = logging.getLogger(__name__)

POLL_S = float(os.environ.get("KB_INDEX_POLL_S", "10"))
LEASE_S = float(os.environ.get("KB_INDEX_LEASE_S", "600"))
EMBED_BATCH = 10


class _Release(Exception):
    """停机交还或内容漂移：任务放回 pending，不算失败。"""

    def __init__(self, next_run_at=None, refund=True):
        self.next_run_at = next_run_at
        self.refund = refund


class _LeaseLost(Exception):
    """心跳发现租约已被回收：放弃处理，所有回写会因 token 不匹配成为 no-op。"""


class Consumer:
    """单线程轮询消费者：回收过期租约 → 原子领取一条 → 执行 → 立即再领。"""

    def __init__(
        self,
        kb_for,
        db_path=None,
        embedder_for=None,
        cfg_for=None,
        poll_s=None,
        lease_s=None,
        now=time.time,
    ):
        self.kb_for = kb_for
        self.db_path = db_path or index_tasks.default_path()
        self.embedder_for = embedder_for or self._default_embedder
        self.cfg_for = cfg_for or self._default_cfg
        self.poll_s = POLL_S if poll_s is None else poll_s
        self.lease_s = LEASE_S if lease_s is None else lease_s
        self._now = now
        self._stop = threading.Event()
        self._thread = None
        self.worker_id = "{}:{}:{}".format(
            platform.node() or "host", os.getpid(), secrets.token_hex(4)
        )

    @staticmethod
    def _default_embedder(company):
        cfg = Consumer._default_cfg(company)
        return vectors.make_embedder(company, cfg.get("embedding_timeout_s", 10.0))

    @staticmethod
    def _default_cfg(company):
        from devpilot.knowledge.retrieval import company_config

        return company_config(company)

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="kb-index-consumer")
        self._thread.start()

    def shutdown(self, timeout=90.0):
        self._stop.set()
        thread = self._thread
        if thread:
            thread.join(timeout)
            if thread.is_alive():
                _log.warning("索引消费者未在 %ss 内退出，任务由租约回收兜底", timeout)

    def _loop(self):
        _log.info("索引消费者启动 worker=%s db=%s", self.worker_id, self.db_path)
        while not self._stop.is_set():
            try:
                db = index_tasks.connect(self.db_path)
                try:
                    index_tasks.recover(db, self._now(), self.lease_s)
                    index_tasks.prune_done(db, self._now())
                    index_tasks.worker_beat(db, self.worker_id, self._now())
                    task = index_tasks.claim(db, self.worker_id, self._now())
                finally:
                    db.close()
            except Exception as exc:
                _log.warning("索引任务库暂不可用，下轮重试 err=%s", exc)
                self._stop.wait(self.poll_s)
                continue
            if task is None:
                self._stop.wait(self.poll_s)
                continue
            self._execute_guarded(task)

    def _execute_guarded(self, task):
        ok = False
        try:
            self._execute(task)
            ok = True
        except _Release as rel:
            try:
                db = index_tasks.connect(self.db_path)
                index_tasks.release(
                    db, task["id"], task["claim_token"], self._now(), rel.next_run_at, rel.refund
                )
                db.close()
            except Exception as exc:
                _log.warning("任务交还失败，租约回收兜底 id=%s err=%s", task["id"], exc)
        except _LeaseLost:
            _log.info("任务租约已易主，放弃执行 id=%s", task["id"])
        except Exception as exc:
            _log.warning("索引任务执行失败 id=%s path=%s err=%s", task["id"], task["doc_path"], exc)
            try:
                db = index_tasks.connect(self.db_path)
                dead = index_tasks.fail_or_requeue(db, task, task["claim_token"], exc, self._now())
                db.close()
                if dead and task["attempts"] >= task["max_attempts"]:
                    _log.error(
                        "索引任务进入 dead id=%s path=%s err=%s", task["id"], task["doc_path"], exc
                    )
            except Exception as inner:
                _log.error("任务失败回写失败 id=%s err=%s", task["id"], inner)
        with contextlib.suppress(Exception):
            db = index_tasks.connect(self.db_path)
            index_tasks.worker_beat(db, self.worker_id, self._now(), ok=ok)
            db.close()

    def _finish(self, db, task, result):
        if not index_tasks.finish(db, task["id"], task["claim_token"], result, self._now()):
            raise _LeaseLost()

    def _requeue_drift(self, db, task, why):
        """原文/期望状态与任务不一致：按退避交还，让后续轮次或新任务收敛。"""
        if not index_tasks.release(
            db,
            task["id"],
            task["claim_token"],
            self._now(),
            self._now() + index_tasks.backoff(task["attempts"]),
            refund=False,
        ):
            raise _LeaseLost()
        _log.info("任务因 %s 重新排队 id=%s path=%s", why, task["id"], task["doc_path"])

    def _expected_current(self, db, task):
        exp = index_tasks.expected(db, task["company"], task["doc_path"])
        return exp and exp["revision"] == task["revision"]

    def _beat(self, db, task):
        if not index_tasks.heartbeat(db, task["id"], task["claim_token"], self._now()):
            raise _LeaseLost()

    def _finish_skipped(self, db, task, store, path, doc_sha, skipped_reason):
        with store.write_lock:
            if not self._expected_current(db, task):
                self._finish(db, task, "superseded")
                return
            vectors.publish_document(store, path, doc_sha, [], [], skipped_reason=skipped_reason)
            self._finish(db, task, "skipped_" + skipped_reason)

    def _finish_indexed(self, db, task, store, path, doc_sha, entries, target_ids):
        with store.write_lock:
            if not self._expected_current(db, task):
                self._finish(db, task, "superseded")
                return True
            if target_ids <= set(vectors._path_rows(store, path)):
                vectors.publish_document(store, path, doc_sha, entries, [])
                self._finish(db, task, "already_indexed")
                return True
            # 目标块集合不完整（指纹换代/半截历史）：走完整重新发布。
            return False

    def _publish_final(self, db, task, store, kb, path, doc_sha, generation, entries, rows):
        with store.write_lock:
            if not self._expected_current(db, task):
                self._finish(db, task, "superseded")
                return
            try:
                raw2 = kb.raw(path)
            except (OSError, ValueError):
                self._requeue_drift(db, task, "read_error")
                return
            if hashlib.sha256(raw2).hexdigest() != task["target_sha"]:
                self._requeue_drift(db, task, "content_drift")
                return
            current_gen = vectors.collection_generation(store)
            if current_gen != generation:
                # 物理 collection 换代但 embedding 指纹（模型/维度/版本）未变：
                # 已备好的向量仍有效，新集合同样需要本文档，继续发布。
                _log.info("索引代际变化 path=%s %s→%s，继续发布", path, generation, current_gen)
            vectors.publish_document(store, path, doc_sha, entries, rows)
            self._finish(db, task, "ok")

    def _execute_delete(self, db, task, store, exp, company, path):
        if not exp["deleted"]:
            self._finish(db, task, "superseded")
            return
        with store.write_lock:
            if not self._expected_current(db, task):
                self._finish(db, task, "superseded")
                return
            store.delete_path(path)
            vectors.ledger_forget(company, path)
            self._finish(db, task, "deleted")

    def _execute(self, task):
        company, path, op = task["company"], task["doc_path"], task["op"]
        db = index_tasks.connect(self.db_path)
        try:
            exp = index_tasks.expected(db, company, path)
            if not exp or exp["revision"] != task["revision"]:
                self._finish(db, task, "superseded")
                return
            store = vectors.VectorStore.get(company)
            if op == "delete":
                self._execute_delete(db, task, store, exp, company, path)
                return
            if exp["deleted"]:
                self._finish(db, task, "superseded")
                return
            kb = self.kb_for(company)
            try:
                raw = kb.raw(path)
            except FileNotFoundError:
                self._requeue_drift(db, task, "file_missing")
                return
            except (OSError, ValueError):
                self._requeue_drift(db, task, "read_error")
                return
            if hashlib.sha256(raw).hexdigest() != task["target_sha"]:
                # 期望未更新说明 export 还没采样到新内容：退避重试而非判死。
                self._requeue_drift(db, task, "content_drift")
                return
            doc_sha, keep, skipped_reason, meta = vectors.scan_blocks(path, raw)
            entries = [
                (vectors.chunk_id(path, doc_sha, b["start"]), b["start"], b["end"]) for b in keep
            ]
            target_ids = {cid for cid, _, _ in entries}
            cfg = self.cfg_for(company)
            with store.write_lock:
                store.ensure_collection(cfg.get("bm25_k1", 1.2), cfg.get("bm25_b", 0.75))
            if skipped_reason:
                self._finish_skipped(db, task, store, path, doc_sha, skipped_reason)
                return
            if vectors.ledger_doc_sha(company, path) == task["target_sha"] and self._finish_indexed(
                db, task, store, path, doc_sha, entries, target_ids
            ):
                return
            generation = vectors.collection_generation(store)
            embedder = self.embedder_for(company)
            [b["text"][:8000] for b in keep]

            def embed(batch_texts):
                out = []
                for i in range(0, len(batch_texts), EMBED_BATCH):
                    if self._stop.is_set():
                        raise _Release()
                    out.extend(embedder(batch_texts[i : i + EMBED_BATCH]))
                    self._beat(db, task)
                return out

            rows, entries = vectors.build_rows(path, doc_sha, keep, embed, meta.get("status", ""))
            target_ids = {cid for cid, _, _ in entries}
            self._beat(db, task)
            self._publish_final(db, task, store, kb, path, doc_sha, generation, entries, rows)
        finally:
            db.close()


def install(app, kb_for, **kwargs):
    """随 devpilot 的 ASGI lifespan 启停消费者；与检索 socket 是否配置无关。"""
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        consumer = None
        if os.environ.get("KB_INDEX_TASK_DB") and os.environ.get("KB_INDEX_CONSUMER", "1") != "0":
            consumer = Consumer(kb_for, **kwargs)
            consumer.start()
        try:
            async with previous(application) as state:
                yield state
        finally:
            if consumer:
                consumer.shutdown()

    app.router.lifespan_context = lifespan
