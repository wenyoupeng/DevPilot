"""Milvus Lite per-company hybrid index plus Bailian embed/rerank clients.

the DevPilot backend is the only process opening the vectors directory (milvus-lite allows
one process per data directory; verified in the phase-3 spike). Schema:
chunk text runs through the Jieba analyzer into a BM25 sparse field, a
pre-tokenized identifier field through the standard analyzer, and a dense
1024-dim field for Bailian text-embedding-v4. A SQLite sidecar records chunk
metadata so retrieval only returns chunks whose doc_sha matches the freshest
indexed revision (plan 3.9 consistency).

Index writes arrive through the index_tasks queue consumed by the resident
worker inside this process; query-time reads never trigger indexing. Every
writer (worker publish, admin build/rebuild/reconcile) holds the per-company
store.write_lock.
"""

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import typing
from pathlib import Path

from devpilot.config import data_path
from devpilot.knowledge.chunking import chunks as split_chunks
from devpilot.knowledge.chunking import frontmatter

DIM = 1024
EMBED_MODEL = "text-embedding-v4"
EMBED_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
RERANK_MODEL = "gte-rerank-v2"
RERANK_URL = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
INDEX_VERSION = 1
MAX_DOC_CHUNKS = 512
META_SCHEMA_VERSION = 1
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_log = logging.getLogger(__name__)


class BailianUnavailable(ValueError):
    pass


class RetryableIndexError(RuntimeError):
    """发布复核失败等可重试的索引错误；调用方负责延迟重试而非判死。"""


# 索引指纹进 chunk_id：切块语义、embedding 模型或维度变化时同一正文
# 产生不同索引，目标块集合随之整体变化，不会被"同 doc_sha"误复用。
INDEX_FP = hashlib.sha256(f"{INDEX_VERSION}:{EMBED_MODEL}:{DIM}".encode()).hexdigest()[:16]


def chunk_id(path, doc_sha, start):
    return hashlib.sha1(
        f"{INDEX_FP}:{path}:{doc_sha}:{start}".encode(), usedforsecurity=False
    ).hexdigest()


def _state_dir():
    return Path(os.environ.get("KB_STATE", "/var/lib/devpilot"))


def _meta_path():
    return _state_dir() / "vectors-meta.sqlite3"


def _meta_db():
    """账本可写连接（仅 DevPilot 后端）：连接时按 user_version 做事务内加法式迁移。"""
    _meta_path().parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(_meta_path(), timeout=10)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    _migrate_meta(db)
    return db


def _meta_ro():
    """账本只读连接（seed/对账 CLI）：绝不迁移，版本过新明确报错。"""
    uri = str(_meta_path()).replace("\\", "/")
    db = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=10)
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > META_SCHEMA_VERSION:
        db.close()
        raise ValueError("向量账本 schema 版本过新，请先升级服务端")
    return db


def _migrate_meta(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > META_SCHEMA_VERSION:
            raise ValueError("向量账本 schema 版本过新，请先升级服务端")
        if version < 1:
            _apply_meta_v1(db)
            db.execute("PRAGMA user_version=1")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _apply_meta_v1(db):
    """旧代码兼容的加法迁移：同列序 chunks 复合主键 + skipped_sha 副表。"""
    # executescript 会隐式提交事务，BEGIN IMMEDIATE 内必须逐条 execute。
    for ddl in (
        "CREATE TABLE IF NOT EXISTS docs(company TEXT,path TEXT,doc_sha TEXT,indexed REAL,PRIMARY KEY(company,path))",
        "CREATE TABLE IF NOT EXISTS skipped(company TEXT,path TEXT,reason TEXT,indexed REAL,PRIMARY KEY(company,path))",
        "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT)",
        "CREATE TABLE IF NOT EXISTS skipped_sha(company TEXT,path TEXT,doc_sha TEXT,PRIMARY KEY(company,path))",
    ):
        db.execute(ddl)
    has_chunks = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
    ).fetchone()
    if not has_chunks:
        db.execute(
            "CREATE TABLE chunks(chunk_id TEXT,company TEXT,path TEXT,"
            "doc_sha TEXT,start_line INTEGER,end_line INTEGER,"
            "PRIMARY KEY(company,chunk_id))"
        )
    else:
        pk = [
            r[0]
            for r in db.execute(
                "SELECT name FROM pragma_table_info('chunks') WHERE pk>0 ORDER BY pk"
            )
        ]
        if pk != ["company", "chunk_id"]:
            db.execute(
                "CREATE TABLE chunks_v2(chunk_id TEXT,company TEXT,path TEXT,"
                "doc_sha TEXT,start_line INTEGER,end_line INTEGER,"
                "PRIMARY KEY(company,chunk_id))"
            )
            db.execute(
                "INSERT OR IGNORE INTO chunks_v2 SELECT chunk_id,company,path,doc_sha,start_line,end_line FROM chunks"
            )
            db.execute("DROP TABLE chunks")
            db.execute("ALTER TABLE chunks_v2 RENAME TO chunks")
    db.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(company,path)")


def ident_tokens(text):
    """Pre-tokenized identifier field: camel/snake identifiers lowered and split."""
    out = []
    for m in IDENT.findall(text):
        out.append(m.lower())
        for p in re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", m).replace("_", " ").split():
            out.append(p.lower())
    return " ".join(dict.fromkeys(out))


def doc_scalars(path):
    parts = path.split("/")
    project = parts[1] if len(parts) > 2 and parts[0] == "项目" else ""
    if "故障案例" in parts:
        doc_type = "bug"
    elif "需求规格" in parts:
        doc_type = "req"
    elif parts[-1] == "项目说明.md":
        doc_type = "spec"
    elif parts[0] == "共享知识":
        doc_type = "shared"
    else:
        doc_type = "doc"
    return project, doc_type


def bailian_key(company):
    """Current Bailian API key via the model-config secret channel; '' when unset."""
    # 仅离线评测用：设置了该变量就直接用它，不读线上任务库；线上服务不设置，行为不变。
    eval_key = os.environ.get("KB_EVAL_BAILIAN_KEY", "")
    if eval_key:
        return eval_key
    try:
        from devpilot.ai.jobs import Jobs

        jobs = Jobs(data_path("AI_QUEUE", "/var/lib/devpilot/ai-queue", "/var/lib/kb-ai-queue"))
        public = jobs.settings(company=company)
        revision = public.get("bailian_credential_revision", "")
        if not revision:
            return ""
        return jobs.api_key(revision, company, provider="bailian")
    except Exception as exc:
        _log.warning("百炼密钥读取失败，向量通道不可用 company=%s err=%s", company, exc)
        return ""


def gateway_endpoint():
    """部署级 LLM 网关推理入口：配置后 embedding/rerank 经网关代理，
    厂商密钥只托管在网关渠道，本进程不再需要解密任何密钥。
    返回 (base, token)；未配置返回 ('', '')，调用方回落到厂商直连。"""
    base = os.environ.get("KB_GATEWAY_BASE_URL", "").strip().rstrip("/")
    token = os.environ.get("KB_GATEWAY_API_KEY", "").strip()
    if base and token:
        return base, token
    return "", ""


def _post(url, payload, key, timeout):
    import httpx

    with httpx.Client(trust_env=False, timeout=timeout) as client:
        resp = client.post(url, json=payload, headers={"Authorization": "Bearer " + key})
    if resp.status_code != 200:
        raise BailianUnavailable(f"百炼接口异常 {resp.status_code}")
    return resp.json()


def embed_texts(key, texts, timeout=3.0):
    """Bailian text-embedding-v4, batches of 10, OpenAI-compatible response.
    One retry per batch for transient network failures.
    配置网关时经网关代理，key 参数被网关令牌取代。"""
    import httpx

    base, token = gateway_endpoint()
    url = base + "/embeddings" if base else EMBED_URL
    key = token or key

    out = []
    for i in range(0, len(texts), 10):
        payload = {
            "model": EMBED_MODEL,
            "input": texts[i : i + 10],
            "dimensions": DIM,
            "encoding_format": "float",
        }
        for attempt in (1, 2):
            try:
                data = _post(url, payload, key, timeout)
                break
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == 2:
                    raise
                time.sleep(1)
        rows = sorted(data["data"], key=lambda x: x["index"])
        out.extend(r["embedding"] for r in rows)
    return out


def rerank_key(company):
    """rerank 凭据：网关模式返回 ''（认证由网关令牌承担）；直连模式取公司百炼 key。"""
    if gateway_endpoint()[0]:
        return ""
    key = bailian_key(company)
    if not key:
        raise BailianUnavailable("未配置百炼 API Key")
    return key


def rerank_texts(key, query, documents, timeout=3.0):
    """gte-rerank-v2; returns relevance scores aligned with documents.
    网关模式走 OpenAI 风格的 /rerank 中继，直连模式用 DashScope 原生协议。"""
    if not documents:
        return []
    base, token = gateway_endpoint()
    if base:
        data = _post(
            base + "/rerank",
            {
                "model": RERANK_MODEL,
                "query": query,
                "documents": documents,
                "top_n": len(documents),
            },
            token,
            timeout,
        )
        rows = data.get("results") or []
    else:
        data = _post(
            RERANK_URL,
            {
                "model": RERANK_MODEL,
                "input": {"query": query, "documents": documents},
                "parameters": {"top_n": len(documents), "return_documents": False},
            },
            key,
            timeout,
        )
        rows = data["output"]["results"]
    scores = [0.0] * len(documents)
    for row in rows:
        scores[row["index"]] = row["relevance_score"]
    return scores


_qv_lock = threading.Lock()
_qv_cache: dict[tuple[str, str], tuple[list[float], float]] = {}


def embed_query(company, query, timeout=3.0):
    """Query embedding with a small per-company LRU cache; '' key -> unavailable.
    网关模式下完全不触碰密钥解密路径：进程零密钥是设计目标而非副作用。"""
    base, _token = gateway_endpoint()
    key = "" if base else bailian_key(company)
    if not key and not base:
        raise BailianUnavailable("未配置百炼 API Key")
    stamp = hashlib.sha256((key or base).encode()).hexdigest()[:12] + "|" + query
    with _qv_lock:
        hit = _qv_cache.get((company, stamp))
        if hit and time.time() - hit[1] < 300:
            return hit[0]
    vec = embed_texts(key, [query], timeout)[0]
    with _qv_lock:
        if len(_qv_cache) > 512:
            _qv_cache.clear()
        _qv_cache[(company, stamp)] = (vec, time.time())
    return vec


class VectorStore:
    """One company's Milvus Lite index; per-company data directory, single writer."""

    _stores: typing.ClassVar[dict[str, "VectorStore"]] = {}
    _stores_lock = threading.Lock()

    def __init__(self, company):
        self.company = company
        self.name = "kb_" + hashlib.sha256(company.encode()).hexdigest()[:12]
        self.dir = _state_dir() / "vectors" / self.name
        self._client = None
        self._lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.indexing = False
        self.last_result = {}

    def exists(self):
        """磁盘文件检查，仅用于状态展示；不代表索引可用。"""
        return (self.dir / "index.db").exists()

    def ready(self):
        """别名可解析到 collection；空目录先短路，探测本身不建空库。"""
        if not self.exists():
            return False
        try:
            return self._resolve()
        except Exception:
            return False

    @classmethod
    def get(cls, company):
        with cls._stores_lock:
            store = cls._stores.get(company)
            if store is None:
                store = cls._stores[company] = cls(company)
            return store

    def client(self):
        with self._lock:
            if self._client is None:
                from pymilvus import MilvusClient

                self.dir.mkdir(parents=True, exist_ok=True)
                self._client = MilvusClient(str(self.dir / "index.db"))
                if self._client.has_collection(self.name):
                    self._client.load_collection(self.name)
            return self._client

    def available(self):
        if not self.exists():
            return False
        try:
            return self._resolve()
        except Exception as exc:
            _log.warning("Milvus 不可用 company=%s err=%s", self.company, exc)
            return False

    @staticmethod
    def _schema(client):
        from pymilvus import DataType, Function, FunctionType

        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(
            field_name="chunk_id", datatype=DataType.VARCHAR, is_primary=True, max_length=64
        )
        schema.add_field(
            field_name="text",
            datatype=DataType.VARCHAR,
            max_length=8192,
            enable_analyzer=True,
            analyzer_params={"tokenizer": "jieba"},
        )
        schema.add_field(
            field_name="ident",
            datatype=DataType.VARCHAR,
            max_length=4096,
            enable_analyzer=True,
            analyzer_params={"tokenizer": "standard"},
        )
        schema.add_field(field_name="sparse_text", datatype=DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field(field_name="sparse_ident", datatype=DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field(field_name="dense", datatype=DataType.FLOAT_VECTOR, dim=DIM)
        for f in ("path", "project", "doc_type", "status", "heading", "doc_sha"):
            schema.add_field(field_name=f, datatype=DataType.VARCHAR, max_length=512)
        schema.add_field(field_name="start_line", datatype=DataType.INT64)
        schema.add_field(field_name="end_line", datatype=DataType.INT64)
        schema.add_function(
            Function(
                name="bm25_text",
                function_type=FunctionType.BM25,
                input_field_names=["text"],
                output_field_names=["sparse_text"],
            )
        )
        schema.add_function(
            Function(
                name="bm25_ident",
                function_type=FunctionType.BM25,
                input_field_names=["ident"],
                output_field_names=["sparse_ident"],
            )
        )
        return schema

    def _resolve(self):
        """The access name is an alias; resolve() follows it to a physical collection."""
        try:
            self.client().describe_collection(self.name)
            return True
        except Exception:
            return False

    def _create(self, name, bm25_k1, bm25_b):
        client = self.client()
        schema = self._schema(client)
        ip = client.prepare_index_params()
        ip.add_index(field_name="dense", index_type="FLAT", metric_type="COSINE")
        for f in ("sparse_text", "sparse_ident"):
            ip.add_index(
                field_name=f,
                index_type="SPARSE_INVERTED_INDEX",
                metric_type="BM25",
                params={"bm25_k1": bm25_k1, "bm25_b": bm25_b},
            )
        client.create_collection(collection_name=name, schema=schema, index_params=ip)

    def ensure_collection(self, bm25_k1=1.2, bm25_b=0.75):
        if self._resolve():
            return
        self._create(self.name + "_v1", bm25_k1, bm25_b)
        self.client().create_alias(collection_name=self.name + "_v1", alias=self.name)

    def begin_rebuild(self, bm25_k1=1.2, bm25_b=0.75):
        """New physical collection for a full rebuild (model/tokenizer change)."""
        target = self.name + "_v" + str(int(time.time()))
        self._create(target, bm25_k1, bm25_b)
        return target

    def finish_rebuild(self, target):
        """Atomically move the alias, then drop superseded physical collections."""
        client = self.client()
        client.alter_alias(collection_name=target, alias=self.name)
        for old in client.list_collections():
            if old.startswith(self.name + "_v") and old != target:
                client.drop_collection(old)

    def delete_path(self, path, collection=None):
        self.client().delete(
            collection or self.name, filter="path == " + json.dumps(path, ensure_ascii=False)
        )

    def insert(self, rows, collection=None):
        if not rows:
            return
        client = self.client()
        for i in range(0, len(rows), 100):
            client.insert(collection or self.name, rows[i : i + 100])

    def search_leg(self, kind, data, expr, limit):
        """One recall leg: 'dense' (vector data) or 'sparse_text'/'sparse_ident' (text)."""
        client = self.client()
        metric = "COSINE" if kind == "dense" else "BM25"
        hits = client.search(
            self.name,
            data=data,
            anns_field=kind,
            search_params={"metric_type": metric},
            limit=limit,
            filter=expr or "",
            output_fields=[
                "chunk_id",
                "path",
                "doc_sha",
                "start_line",
                "end_line",
                "heading",
                "text",
                "status",
            ],
        )
        out = []
        for h in hits[0] if hits else []:
            e = h.get("entity", h)
            out.append(
                {
                    "chunk_id": e.get("chunk_id") or h.get("id"),
                    "path": e["path"],
                    "doc_sha": e.get("doc_sha", ""),
                    "start": e["start_line"],
                    "end": e["end_line"],
                    "heading": e.get("heading", ""),
                    "text": e.get("text", ""),
                    "distance": h.get("distance", 0.0),
                }
            )
        return out

    def chunk_ids(self, collection=None):
        client = self.client()
        ids = set()
        for row in client.query(
            collection or self.name, filter="", output_fields=["chunk_id"], limit=16384
        ):
            ids.add(row.get("chunk_id") or row.get("id"))
        return ids


def make_embedder(company, timeout=30.0):
    if gateway_endpoint()[0]:
        return lambda texts: embed_texts("", texts, timeout)
    key = bailian_key(company)
    if not key:
        raise BailianUnavailable("未配置百炼 API Key")
    return lambda texts: embed_texts(key, texts, timeout)


def collection_generation(store):
    """物理 collection 名（重建换名即换代）；不支持 describe_alias 时返回 ''。"""
    try:
        return store.client().describe_alias(store.name).get("collection_name", "")
    except Exception:
        return ""


def _path_rows(store, path, collection=None):
    rows = store.client().query(
        collection or store.name,
        filter="path == " + json.dumps(path, ensure_ascii=False),
        output_fields=["chunk_id"],
        limit=16384,
    )
    return [r.get("chunk_id") or r.get("id") for r in rows]


def ledger_doc_sha(company, path):
    db = _meta_db()
    try:
        row = db.execute(
            "SELECT doc_sha FROM docs WHERE company=? AND path=?", (company, path)
        ).fetchone()
        return row[0] if row else ""
    finally:
        db.close()


def ledger_forget(company, path):
    """删除该路径全部账本记录（docs/chunks/skipped/skipped_sha）。"""
    db = _meta_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        for table in ("docs", "chunks", "skipped", "skipped_sha"):
            db.execute(f"DELETE FROM {table} WHERE company=? AND path=?", (company, path))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def scan_blocks(path, raw):
    """读一次原文切块+敏感扫描，不落库不 embedding。

    返回 (doc_sha, keep, skipped_reason, meta)；超块数上限抛 ValueError。
    """
    text = raw.decode("utf-8-sig")
    doc_sha = hashlib.sha256(raw).hexdigest()
    meta, _ = frontmatter(text)
    blocks = split_chunks(path, text)
    if not blocks:
        return doc_sha, [], "zero_chunks", meta
    from devpilot.sync.engine import sensitive_text

    keep = [b for b in blocks if not sensitive_text(b["text"])]
    if len(keep) < len(blocks):
        _log.warning("向量索引跳过含疑似凭据的块 path=%s 跳过=%d", path, len(blocks) - len(keep))
    if not keep:
        return doc_sha, [], "sensitive_only", meta
    if len(keep) > MAX_DOC_CHUNKS:
        raise ValueError("too_many_chunks")
    return doc_sha, keep, "", meta


def build_rows(path, doc_sha, keep, embed, status=""):
    """构造可插入行并调 embed(texts) 取向量；校验数量/维度/数值有效性。"""
    entries, rows, texts = [], [], []
    project, doc_type = doc_scalars(path)
    for c in keep:
        body = c["text"][:8000]
        entries.append((chunk_id(path, doc_sha, c["start"]), c["start"], c["end"]))
        rows.append(
            {
                "chunk_id": entries[-1][0],
                "text": body,
                "ident": ident_tokens(body)[:4000],
                "dense": None,
                "path": path,
                "project": project,
                "doc_type": doc_type,
                "doc_sha": doc_sha,
                "status": status,
                "heading": c["heading"][:500],
                "start_line": c["start"],
                "end_line": c["end"],
            }
        )
        texts.append(body)
    vecs = embed(texts)
    if len(vecs) != len(rows):
        raise RetryableIndexError("embedding 返回数量不符")
    for row, vec in zip(rows, vecs, strict=False):
        if len(vec) != DIM or not all(map(math.isfinite, vec)):
            raise ValueError("embedding 维度或数值非法")
        row["dense"] = vec
    return rows, entries


def publish_document(store, path, doc_sha, entries, rows, skipped_reason="", collection=None):
    """单文档发布协议；调用方必须持有 store.write_lock 并已复核守卫条件。

    顺序：补齐目标块 → 复核目标集合完整 → 账本事务提交（发布点）→ 清理陈旧块。
    账本提交前崩溃：旧版本在账本与 Milvus 中都完好；提交后崩溃：新旧并存但
    读侧 fresh 只放行账本版本，重试或下次发布清理非目标 chunk_id。
    """
    target = collection or store.name
    client = store.client()
    target_ids = {cid for cid, _, _ in entries}
    existing = set(_path_rows(store, path, target))
    store.insert([r for r in rows if r["chunk_id"] not in existing], target)
    present = set(_path_rows(store, path, target))
    if not target_ids <= present:
        raise RetryableIndexError(
            "新切片复核不完整 path={} 缺={}.format(path, len(target_ids - present))"
        )
    db = _meta_db()
    try:
        now = time.time()
        db.execute("BEGIN IMMEDIATE")
        if skipped_reason:
            db.execute("DELETE FROM docs WHERE company=? AND path=?", (store.company, path))
            db.execute("DELETE FROM chunks WHERE company=? AND path=?", (store.company, path))
            db.execute(
                "INSERT OR REPLACE INTO skipped VALUES(?,?,?,?)",
                (store.company, path, skipped_reason, now),
            )
            db.execute(
                "INSERT OR REPLACE INTO skipped_sha VALUES(?,?,?)", (store.company, path, doc_sha)
            )
        else:
            db.execute("DELETE FROM skipped WHERE company=? AND path=?", (store.company, path))
            db.execute("DELETE FROM skipped_sha WHERE company=? AND path=?", (store.company, path))
            db.execute(
                "INSERT OR REPLACE INTO docs VALUES(?,?,?,?)", (store.company, path, doc_sha, now)
            )
            db.execute("DELETE FROM chunks WHERE company=? AND path=?", (store.company, path))
            db.executemany(
                "INSERT INTO chunks VALUES(?,?,?,?,?,?)",
                [(cid, store.company, path, doc_sha, s, e) for cid, s, e in entries],
            )
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    stale = [cid for cid in present if cid not in target_ids]
    for i in range(0, len(stale), 100):
        client.delete(target, filter="chunk_id in " + json.dumps(stale[i : i + 100]))
    return {
        "published_chunks": len(target_ids),
        "removed_stale": len(stale),
        "skipped": skipped_reason,
    }


def build_index(kb, company, cfg, rebuild=False):
    """Admin-triggered full or incremental index build; serialized by write_lock."""
    store = VectorStore.get(company)
    if not store.write_lock.acquire(blocking=False):
        raise ValueError("索引构建正在进行中")
    try:
        store.indexing = True
        store.ensure_collection(cfg.get("bm25_k1", 1.2), cfg.get("bm25_b", 0.75))
        embedder = make_embedder(company, cfg.get("embedding_timeout_s", 10.0))
        if not rebuild:
            stats = index_pass(kb, company, embedder)
            store.last_result = stats
            return stats
        target = store.begin_rebuild(cfg.get("bm25_k1", 1.2), cfg.get("bm25_b", 0.75))
        try:
            stats = index_pass(kb, company, embedder, collection=target)
            store.finish_rebuild(target)
            db = _meta_db()
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES(?,?)",
                ("index_version:" + company, str(INDEX_VERSION)),
            )
            db.commit()
            db.close()
            store.last_result = stats
            return stats
        except Exception:
            with contextlib.suppress(Exception):
                store.client().drop_collection(target)
            raise
    finally:
        store.indexing = False
        store.write_lock.release()


def build_status(company):
    store = VectorStore.get(company)
    result = {
        "exists": store.exists(),
        "ready": store.ready(),
        "indexing": store.indexing,
        "last_result": store.last_result,
    }
    try:
        with _meta_db() as db:
            result["docs"] = db.execute(
                "SELECT COUNT(*) FROM docs WHERE company=?", (company,)
            ).fetchone()[0]
            result["chunks"] = db.execute(
                "SELECT COUNT(*) FROM chunks WHERE company=?", (company,)
            ).fetchone()[0]
            result["skipped"] = [
                r[0]
                for r in db.execute(
                    "SELECT path FROM skipped WHERE company=?", (company,)
                ).fetchall()
            ]
            row = db.execute(
                "SELECT value FROM meta WHERE key=?", ("index_version:" + company,)
            ).fetchone()
            result["index_version"] = int(row[0]) if row else 0
    except (OSError, sqlite3.Error):
        pass
    return result


def fresh_doc_shas(company):
    """path -> freshest indexed doc_sha; ledger failure raises so callers degrade."""
    db = _meta_db()
    try:
        return {
            r[0]: r[1]
            for r in db.execute("SELECT path,doc_sha FROM docs WHERE company=?", (company,))
        }
    finally:
        db.close()


def doc_indexed_times(company):
    """path -> 发布时间戳（账本提交点）；与 doc_sha 同事务写入，可作 system time。"""
    db = _meta_db()
    try:
        return {
            r[0]: r[1]
            for r in db.execute("SELECT path,indexed FROM docs WHERE company=?", (company,))
        }
    finally:
        db.close()


def published_chunks(company, paths):
    """账本已发布的 chunk_id 集合：path -> {chunk_id,...}，按命中路径限定。

    账本 chunks 清单与 docs.doc_sha 在同一事务提交（发布点）；指纹换代后
    同 doc_sha 的旧块在清理完成前仍短暂留在 Milvus，读侧只放行清单内块。"""
    if not paths:
        return {}
    db = _meta_db()
    try:
        out = {}
        marks = ",".join("?" * len(paths))
        for r in db.execute(
            f"SELECT path,chunk_id FROM chunks WHERE company=? AND path IN ({marks})",
            (company, *paths),
        ):
            out.setdefault(r[0], set()).add(r[1])
        return out
    finally:
        db.close()


def reconcile(company):
    """Compare sidecar metadata with the collection; repair drift both ways."""
    store = VectorStore.get(company)
    with store.write_lock:
        try:
            with _meta_db() as db:
                meta = {
                    r[0]
                    for r in db.execute("SELECT chunk_id FROM chunks WHERE company=?", (company,))
                }
        except (OSError, sqlite3.Error):
            return {"ok": False}
        milvus = store.chunk_ids()
        extra = milvus - meta
        for cid in extra:
            store.client().delete(store.name, filter="chunk_id == " + json.dumps(cid))
    return {"ok": True, "missing_in_milvus": len(meta - milvus), "removed_extra": len(extra)}


def filter_expr(kb, project, doc_type):
    """Scalar pre-filter mirroring Knowledge.visible() authorization rules."""
    conds = []
    if doc_type == "case":
        conds.append('doc_type == "bug"')
    elif doc_type == "requirement":
        conds.append('doc_type == "req"')
    elif doc_type == "project":
        conds.append('doc_type == "spec"')
    elif doc_type == "shared":
        conds.append('doc_type == "shared"')
    if project:
        conds.append(
            "(project == " + json.dumps(project, ensure_ascii=False) + ' or doc_type == "shared")'
        )
    elif kb.allowed_projects is not None:
        scope = [
            "project == " + json.dumps(p, ensure_ascii=False) for p in sorted(kb.allowed_projects)
        ]
        if kb.shared_read:
            scope.append('doc_type == "shared"')
        conds.append("(" + " or ".join(scope) + ")" if scope else 'doc_type == "none"')
    if not kb.shared_read:
        conds.append('doc_type != "shared"')
    return " and ".join("(" + c + ")" for c in conds)


def _index_target(store, path, raw, embedder, target):
    """重建期向新 collection 写入：新集合为空，先删后插无并发读风险。"""
    doc_sha, keep, why, meta = scan_blocks(path, raw)
    if why:
        return [], why
    rows, entries = build_rows(path, doc_sha, keep, embedder, meta.get("status", ""))
    store.delete_path(path, target)
    store.insert(rows, target)
    return entries, ""


def _index_note(store, db, company, name, raw, known, embedder, collection, stats, progress):
    if collection is not None:
        digest = hashlib.sha256(raw).hexdigest()
        if known.get(name) == digest:
            stats["unchanged"] += 1
            return
        entries, why = _index_target(store, name, raw, embedder, collection)
        now = time.time()
        if why:
            stats["skipped"] += 1
            db.execute("INSERT OR REPLACE INTO skipped VALUES(?,?,?,?)", (company, name, why, now))
            db.execute("INSERT OR REPLACE INTO skipped_sha VALUES(?,?,?)", (company, name, digest))
            db.execute("DELETE FROM docs WHERE company=? AND path=?", (company, name))
            db.execute("DELETE FROM chunks WHERE company=? AND path=?", (company, name))
        else:
            db.execute("DELETE FROM skipped WHERE company=? AND path=?", (company, name))
            db.execute("DELETE FROM skipped_sha WHERE company=? AND path=?", (company, name))
            db.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?,?)", (company, name, digest, now))
            db.execute("DELETE FROM chunks WHERE company=? AND path=?", (company, name))
            db.executemany(
                "INSERT INTO chunks VALUES(?,?,?,?,?,?)",
                [(cid, company, name, digest, s, e) for cid, s, e in entries],
            )
            stats["indexed"] += 1
            stats["chunks"] += len(entries)
        if progress:
            progress(stats)
        return
    # 正式索引走单文档发布协议：目标块集合不完整才重新 embedding。
    digest, keep, why, meta = scan_blocks(name, raw)
    target_ids = {chunk_id(name, digest, b["start"]) for b in keep}
    present = set(_path_rows(store, name)) if target_ids else set()
    if not why and known.get(name) == digest and target_ids <= present:
        stats["unchanged"] += 1
    elif why:
        publish_document(store, name, digest, [], [], skipped_reason=why)
        stats["skipped"] += 1
    else:
        rows, entries = build_rows(name, digest, keep, embedder, meta.get("status", ""))
        publish_document(store, name, digest, entries, rows)
        stats["indexed"] += 1
        stats["chunks"] += len(entries)
    if progress:
        progress(stats)


def index_pass(kb, company, embedder, progress=None, collection=None):
    """Incremental pass over visible notes; skips unchanged doc_sha. Records
    zero-chunk documents in 'skipped'/'skipped_sha' for content governance."""
    store = VectorStore.get(company)
    store.ensure_collection()
    db = _meta_db()
    try:
        known = {
            r[0]: r[1]
            for r in db.execute("SELECT path,doc_sha FROM docs WHERE company=?", (company,))
        }
        seen, stats = set(), {"indexed": 0, "skipped": 0, "unchanged": 0, "chunks": 0}
        for name in kb._notes():
            try:
                raw = kb.raw(name)
            except (OSError, ValueError):
                continue
            seen.add(name)
            _index_note(store, db, company, name, raw, known, embedder, collection, stats, progress)
        if collection is None:  # 只对正式索引做删除对账，重建期不动线上数据
            for old in set(known) - seen:
                store.delete_path(old)
                for table in ("docs", "chunks", "skipped", "skipped_sha"):
                    db.execute(f"DELETE FROM {table} WHERE company=? AND path=?", (company, old))
        db.commit()
        return stats
    finally:
        db.close()
