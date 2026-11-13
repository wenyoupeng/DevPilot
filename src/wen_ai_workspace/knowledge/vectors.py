"""Milvus Lite per-company hybrid index plus Bailian embed/rerank clients.

kb-mcp is the only process opening the vectors directory (milvus-lite allows
one process per data directory; verified in the phase-3 spike). Schema:
chunk text runs through the Jieba analyzer into a BM25 sparse field, a
pre-tokenized identifier field through the standard analyzer, and a dense
1024-dim field for Bailian text-embedding-v4. A SQLite sidecar records chunk
metadata so retrieval only returns chunks whose doc_sha matches the freshest
indexed revision (plan 3.9 consistency). Index writes happen on the
sync/import completion path; query-time reads are read-only.
"""
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from wen_ai_workspace.knowledge.chunking import chunks as split_chunks
from wen_ai_workspace.knowledge.chunking import frontmatter

DIM = 1024
EMBED_MODEL = 'text-embedding-v4'
EMBED_URL = 'https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings'
RERANK_MODEL = 'gte-rerank-v2'
RERANK_URL = 'https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank'
INDEX_VERSION = 1
IDENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]{2,}')
_log = logging.getLogger(__name__)


class BailianUnavailable(ValueError):
    pass


def _state_dir():
    return Path(os.environ.get('KB_STATE', '/var/lib/kb-mcp'))


def _meta_path():
    return _state_dir() / 'vectors-meta.sqlite3'


def _meta_db():
    db = sqlite3.connect(_meta_path(), timeout=10)
    db.execute('PRAGMA busy_timeout=5000')
    db.executescript(
        'CREATE TABLE IF NOT EXISTS docs('
        'company TEXT,path TEXT,doc_sha TEXT,indexed REAL,PRIMARY KEY(company,path));'
        'CREATE TABLE IF NOT EXISTS chunks('
        'chunk_id TEXT PRIMARY KEY,company TEXT,path TEXT,doc_sha TEXT,'
        'start_line INTEGER,end_line INTEGER);'
        'CREATE TABLE IF NOT EXISTS skipped('
        'company TEXT,path TEXT,reason TEXT,indexed REAL,PRIMARY KEY(company,path));'
        'CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT);')
    return db


def ident_tokens(text):
    """Pre-tokenized identifier field: camel/snake identifiers lowered and split."""
    out = []
    for m in IDENT.findall(text):
        out.append(m.lower())
        for p in re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', m).replace('_', ' ').split():
            out.append(p.lower())
    return ' '.join(dict.fromkeys(out))


def doc_scalars(path):
    parts = path.split('/')
    project = parts[1] if len(parts) > 2 and parts[0] == '项目' else ''
    if '故障案例' in parts:
        doc_type = 'bug'
    elif '需求规格' in parts:
        doc_type = 'req'
    elif parts[-1] == '项目说明.md':
        doc_type = 'spec'
    elif parts[0] == '共享知识':
        doc_type = 'shared'
    else:
        doc_type = 'doc'
    return project, doc_type


def bailian_key(company):
    """Current Bailian API key via the model-config secret channel; '' when unset."""
    # 仅离线评测用：设置了该变量就直接用它，不读线上任务库；线上服务不设置，行为不变。
    eval_key = os.environ.get('KB_EVAL_BAILIAN_KEY', '')
    if eval_key:
        return eval_key
    try:
        from wen_ai_workspace.ai.jobs import Jobs
        jobs = Jobs(os.environ.get('KB_AI_QUEUE', '/var/lib/kb-ai-queue'))
        public = jobs.settings(company=company)
        revision = public.get('bailian_credential_revision', '')
        if not revision:
            return ''
        return jobs.api_key(revision, company, provider='bailian')
    except Exception as exc:
        _log.warning('百炼密钥读取失败，向量通道不可用 company=%s err=%s', company, exc)
        return ''


def _post(url, payload, key, timeout):
    import httpx
    with httpx.Client(trust_env=False, timeout=timeout) as client:
        resp = client.post(url, json=payload,
                           headers={'Authorization': 'Bearer ' + key})
    if resp.status_code != 200:
        raise BailianUnavailable(f'百炼接口异常 {resp.status_code}')
    return resp.json()


def embed_texts(key, texts, timeout=3.0):
    """Bailian text-embedding-v4, batches of 10, OpenAI-compatible response.
    One retry per batch for transient network failures."""
    import httpx
    out = []
    for i in range(0, len(texts), 10):
        payload = {'model': EMBED_MODEL, 'input': texts[i:i + 10],
                   'dimensions': DIM, 'encoding_format': 'float'}
        for attempt in (1, 2):
            try:
                data = _post(EMBED_URL, payload, key, timeout)
                break
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt == 2:
                    raise
                time.sleep(1)
        rows = sorted(data['data'], key=lambda x: x['index'])
        out.extend(r['embedding'] for r in rows)
    return out


def rerank_texts(key, query, documents, timeout=3.0):
    """gte-rerank-v2; returns relevance scores aligned with documents."""
    if not documents:
        return []
    data = _post(RERANK_URL, {'model': RERANK_MODEL,
                              'input': {'query': query, 'documents': documents},
                              'parameters': {'top_n': len(documents), 'return_documents': False}},
                 key, timeout)
    scores = [0.0] * len(documents)
    for row in data['output']['results']:
        scores[row['index']] = row['relevance_score']
    return scores


_qv_lock = threading.Lock()
_qv_cache = {}


def embed_query(company, query, timeout=3.0):
    """Query embedding with a small per-company LRU cache; '' key -> unavailable."""
    key = bailian_key(company)
    if not key:
        raise BailianUnavailable('未配置百炼 API Key')
    stamp = hashlib.sha256(key.encode()).hexdigest()[:12] + '|' + query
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

    _stores = {}
    _stores_lock = threading.Lock()

    def __init__(self, company):
        self.company = company
        self.name = 'kb_' + hashlib.sha256(company.encode()).hexdigest()[:12]
        self.dir = _state_dir() / 'vectors' / self.name
        self._client = None
        self._lock = threading.Lock()
        self.indexing = False
        self.last_dirty = 0.0
        self.last_result = {}

    def exists(self):
        """Cheap on-disk check; avoids opening the single-process database."""
        return (self.dir / 'index.db').exists()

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
                self._client = MilvusClient(str(self.dir / 'index.db'))
                if self._client.has_collection(self.name):
                    self._client.load_collection(self.name)
            return self._client

    def available(self):
        try:
            self.client()
            return True
        except Exception as exc:
            _log.warning('Milvus 不可用 company=%s err=%s', self.company, exc)
            return False

    @staticmethod
    def _schema(client):
        from pymilvus import DataType, Function, FunctionType
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field(field_name='chunk_id', datatype=DataType.VARCHAR,
                         is_primary=True, max_length=64)
        schema.add_field(field_name='text', datatype=DataType.VARCHAR, max_length=8192,
                         enable_analyzer=True, analyzer_params={'tokenizer': 'jieba'})
        schema.add_field(field_name='ident', datatype=DataType.VARCHAR, max_length=4096,
                         enable_analyzer=True, analyzer_params={'tokenizer': 'standard'})
        schema.add_field(field_name='sparse_text', datatype=DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field(field_name='sparse_ident', datatype=DataType.SPARSE_FLOAT_VECTOR)
        schema.add_field(field_name='dense', datatype=DataType.FLOAT_VECTOR, dim=DIM)
        for f in ('path', 'project', 'doc_type', 'status', 'heading', 'doc_sha'):
            schema.add_field(field_name=f, datatype=DataType.VARCHAR, max_length=512)
        schema.add_field(field_name='start_line', datatype=DataType.INT64)
        schema.add_field(field_name='end_line', datatype=DataType.INT64)
        schema.add_function(Function(name='bm25_text', function_type=FunctionType.BM25,
                                     input_field_names=['text'],
                                     output_field_names=['sparse_text']))
        schema.add_function(Function(name='bm25_ident', function_type=FunctionType.BM25,
                                     input_field_names=['ident'],
                                     output_field_names=['sparse_ident']))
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
        ip.add_index(field_name='dense', index_type='FLAT', metric_type='COSINE')
        for f in ('sparse_text', 'sparse_ident'):
            ip.add_index(field_name=f, index_type='SPARSE_INVERTED_INDEX',
                         metric_type='BM25', params={'bm25_k1': bm25_k1, 'bm25_b': bm25_b})
        client.create_collection(collection_name=name, schema=schema, index_params=ip)

    def ensure_collection(self, bm25_k1=1.2, bm25_b=0.75):
        if self._resolve():
            return
        self._create(self.name + '_v1', bm25_k1, bm25_b)
        self.client().create_alias(collection_name=self.name + '_v1', alias=self.name)

    def begin_rebuild(self, bm25_k1=1.2, bm25_b=0.75):
        """New physical collection for a full rebuild (model/tokenizer change)."""
        target = self.name + '_v' + str(int(time.time()))
        self._create(target, bm25_k1, bm25_b)
        return target

    def finish_rebuild(self, target):
        """Atomically move the alias, then drop superseded physical collections."""
        client = self.client()
        client.alter_alias(collection_name=target, alias=self.name)
        for old in client.list_collections():
            if old.startswith(self.name + '_v') and old != target:
                client.drop_collection(old)

    def delete_path(self, path, collection=None):
        self.client().delete(collection or self.name,
                             filter='path == ' + json.dumps(path, ensure_ascii=False))

    def insert(self, rows, collection=None):
        if not rows:
            return
        client = self.client()
        for i in range(0, len(rows), 100):
            client.insert(collection or self.name, rows[i:i + 100])

    def search_leg(self, kind, data, expr, limit):
        """One recall leg: 'dense' (vector data) or 'sparse_text'/'sparse_ident' (text)."""
        client = self.client()
        metric = 'COSINE' if kind == 'dense' else 'BM25'
        hits = client.search(self.name, data=data, anns_field=kind,
                             search_params={'metric_type': metric}, limit=limit,
                             filter=expr or '',
                             output_fields=['chunk_id', 'path', 'doc_sha', 'start_line',
                                            'end_line', 'heading', 'text', 'status'])
        out = []
        for h in (hits[0] if hits else []):
            e = h.get('entity', h)
            out.append({'chunk_id': e.get('chunk_id') or h.get('id'), 'path': e['path'],
                        'doc_sha': e.get('doc_sha', ''), 'start': e['start_line'],
                        'end': e['end_line'], 'heading': e.get('heading', ''),
                        'text': e.get('text', ''), 'distance': h.get('distance', 0.0)})
        return out

    def chunk_ids(self, collection=None):
        client = self.client()
        ids = set()
        for row in client.query(collection or self.name, filter='',
                                output_fields=['chunk_id'], limit=16384):
            ids.add(row.get('chunk_id') or row.get('id'))
        return ids


def dirty_flag(company):
    return _state_dir() / 'vectors' / ('dirty-' + hashlib.sha256(company.encode()).hexdigest()[:12])


def mark_dirty(company):
    """Called by the export mirror process after it rewrites the library.
    Index writes stay inside the MCP process (milvus-lite is single-process)."""
    try:
        flag = dirty_flag(company)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.touch()
    except OSError as exc:
        _log.warning('向量索引脏标记写入失败 company=%s err=%s', company, exc)


def make_embedder(company, timeout=30.0):
    key = bailian_key(company)
    if not key:
        raise BailianUnavailable('未配置百炼 API Key')
    return lambda texts: embed_texts(key, texts, timeout)


def maybe_reindex(kb, company):
    """Consume the export dirty flag: run one incremental pass in a daemon
    thread inside the MCP process. Returns True when indexing was started."""
    flag = dirty_flag(company)
    try:
        stamp = flag.stat().st_mtime
    except OSError:
        return False
    store = VectorStore.get(company)
    if store.indexing or stamp <= store.last_dirty or not store.exists():
        if not store.exists():
            store.last_dirty = stamp
        return False
    store.last_dirty = stamp

    def work():
        store.indexing = True
        try:
            store.last_result = index_pass(kb, company, make_embedder(company))
            _log.info('向量索引增量完成 company=%s stats=%s', company, store.last_result)
        except Exception as exc:
            store.last_result = {'error': str(exc)[:200]}
            _log.warning('向量索引增量失败 company=%s err=%s', company, exc)
        finally:
            store.indexing = False

    threading.Thread(target=work, daemon=True).start()
    return True


def build_index(kb, company, cfg, rebuild=False):
    """Admin-triggered full or incremental index build; runs in the MCP process."""
    store = VectorStore.get(company)
    if store.indexing:
        raise ValueError('索引构建正在进行中')
    store.ensure_collection(cfg.get('bm25_k1', 1.2), cfg.get('bm25_b', 0.75))
    embedder = make_embedder(company, cfg.get('embedding_timeout_s', 10.0))
    if not rebuild:
        return index_pass(kb, company, embedder)
    target = store.begin_rebuild(cfg.get('bm25_k1', 1.2), cfg.get('bm25_b', 0.75))
    try:
        stats = index_pass(kb, company, embedder, collection=target)
        store.finish_rebuild(target)
        db = _meta_db()
        db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',
                   ('index_version:' + company, str(INDEX_VERSION)))
        db.commit()
        db.close()
        return stats
    except Exception:
        try:
            store.client().drop_collection(target)
        except Exception:
            pass
        raise


def build_status(company):
    store = VectorStore.get(company)
    result = {'exists': store.exists(), 'indexing': store.indexing,
              'last_result': store.last_result}
    try:
        with _meta_db() as db:
            result['docs'] = db.execute(
                'SELECT COUNT(*) FROM docs WHERE company=?', (company,)).fetchone()[0]
            result['chunks'] = db.execute(
                'SELECT COUNT(*) FROM chunks WHERE company=?', (company,)).fetchone()[0]
            result['skipped'] = [r[0] for r in db.execute(
                'SELECT path FROM skipped WHERE company=?', (company,)).fetchall()]
            row = db.execute('SELECT value FROM meta WHERE key=?',
                             ('index_version:' + company,)).fetchone()
            result['index_version'] = int(row[0]) if row else 0
    except (OSError, sqlite3.Error):
        pass
    return result


def fresh_doc_shas(company):
    """path -> freshest indexed doc_sha; query-time freshness filter (plan 3.9)."""
    try:
        with _meta_db() as db:
            return {r[0]: r[1] for r in db.execute(
                'SELECT path,doc_sha FROM docs WHERE company=?', (company,))}
    except (OSError, sqlite3.Error):
        return {}


def reconcile(company):
    """Compare sidecar metadata with the collection; repair drift both ways."""
    store = VectorStore.get(company)
    try:
        with _meta_db() as db:
            meta = {r[0] for r in db.execute(
                'SELECT chunk_id FROM chunks WHERE company=?', (company,))}
    except (OSError, sqlite3.Error):
        return {'ok': False}
    milvus = store.chunk_ids()
    extra = milvus - meta
    for cid in extra:
        store.client().delete(store.name, filter='chunk_id == ' + json.dumps(cid))
    return {'ok': True, 'missing_in_milvus': len(meta - milvus),
            'removed_extra': len(extra)}


def filter_expr(kb, project, doc_type):
    """Scalar pre-filter mirroring Knowledge.visible() authorization rules."""
    conds = []
    if doc_type == 'case':
        conds.append('doc_type == "bug"')
    elif doc_type == 'requirement':
        conds.append('doc_type == "req"')
    elif doc_type == 'project':
        conds.append('doc_type == "spec"')
    elif doc_type == 'shared':
        conds.append('doc_type == "shared"')
    if project:
        conds.append('(project == ' + json.dumps(project, ensure_ascii=False) +
                     ' or doc_type == "shared")')
    elif kb.allowed_projects is not None:
        scope = ['project == ' + json.dumps(p, ensure_ascii=False)
                 for p in sorted(kb.allowed_projects)]
        if kb.shared_read:
            scope.append('doc_type == "shared"')
        conds.append('(' + ' or '.join(scope) + ')' if scope else 'doc_type == "none"')
    if not kb.shared_read:
        conds.append('doc_type != "shared"')
    return ' and '.join('(' + c + ')' for c in conds)


def index_document(store, path, raw, embedder, collection=None):
    """Reindex one document: delete stale chunks, embed+insert fresh ones.
    Returns (entries, skipped_reason); entries = [(chunk_id, start, end)]."""
    text = raw.decode('utf-8-sig')
    doc_sha = hashlib.sha256(raw).hexdigest()
    meta, _ = frontmatter(text)
    blocks = split_chunks(path, text)
    if not blocks:
        return [], 'zero_chunks'
    from wen_ai_workspace.sync.engine import sensitive_text
    keep = [b for b in blocks if not sensitive_text(b['text'])]
    if len(keep) < len(blocks):
        _log.warning('向量索引跳过含疑似凭据的块 path=%s 跳过=%d', path, len(blocks) - len(keep))
    if not keep:
        return [], 'sensitive_only'
    store.delete_path(path, collection)
    project, doc_type = doc_scalars(path)
    status = meta.get('status', '')
    entries, rows = [], []
    for c in keep:
        body = c['text'][:8000]
        cid = hashlib.sha1(f'{path}:{doc_sha}:{c["start"]}'.encode()).hexdigest()
        entries.append((cid, c['start'], c['end']))
        rows.append({'chunk_id': cid, 'text': body, 'ident': ident_tokens(body)[:4000],
                     'dense': None, 'path': path, 'project': project, 'doc_type': doc_type,
                     'status': status, 'heading': c['heading'][:500], 'doc_sha': doc_sha,
                     'start_line': c['start'], 'end_line': c['end']})
    vecs = embedder([r['text'] for r in rows])
    for row, vec in zip(rows, vecs):
        row['dense'] = vec
    store.insert(rows, collection)
    return entries, ''


def index_pass(kb, company, embedder, progress=None, collection=None):
    """Incremental pass over visible notes; skips unchanged doc_sha. Records
    zero-chunk documents in 'skipped' for content governance."""
    store = VectorStore.get(company)
    store.ensure_collection()
    db = _meta_db()
    try:
        known = {r[0]: r[1] for r in db.execute(
            'SELECT path,doc_sha FROM docs WHERE company=?', (company,))}
        seen, stats = set(), {'indexed': 0, 'skipped': 0, 'unchanged': 0, 'chunks': 0}
        for name in kb._notes():
            try:
                raw = kb.raw(name)
            except (OSError, ValueError):
                continue
            seen.add(name)
            digest = hashlib.sha256(raw).hexdigest()
            if known.get(name) == digest:
                stats['unchanged'] += 1
                continue
            entries, why = index_document(store, name, raw, embedder, collection)
            now = time.time()
            if why:
                stats['skipped'] += 1
                db.execute('INSERT OR REPLACE INTO skipped VALUES(?,?,?,?)',
                           (company, name, why, now))
                db.execute('DELETE FROM docs WHERE company=? AND path=?', (company, name))
                db.execute('DELETE FROM chunks WHERE company=? AND path=?', (company, name))
                continue
            db.execute('DELETE FROM skipped WHERE company=? AND path=?', (company, name))
            db.execute('INSERT OR REPLACE INTO docs VALUES(?,?,?,?)',
                       (company, name, digest, now))
            db.execute('DELETE FROM chunks WHERE company=? AND path=?', (company, name))
            db.executemany('INSERT INTO chunks VALUES(?,?,?,?,?,?)',
                           [(cid, company, name, digest, s, e) for cid, s, e in entries])
            stats['indexed'] += 1
            stats['chunks'] += len(entries)
            if progress:
                progress(stats)
        if collection is None:  # 只对正式索引做删除对账，重建期不动线上数据
            for old in set(known) - seen:
                store.delete_path(old)
                db.execute('DELETE FROM docs WHERE company=? AND path=?', (company, old))
                db.execute('DELETE FROM chunks WHERE company=? AND path=?', (company, old))
        db.commit()
        return stats
    finally:
        db.close()
