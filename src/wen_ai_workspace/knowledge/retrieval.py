"""Unified retrieval entry: one algorithm behind MCP, web and review search.

Phase 1 exposes the lexical FTS5/BM25 engine with tunable weights; later
phases plug Milvus hybrid recall and rerank in behind retrieve() without
changing caller contracts. Per-company settings live in the kb-mcp state
store (KB_STATE), editable only by platform administrators.
"""
import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path

RETRIEVAL_DEFAULTS = {'mode': 'lexical', 'lexical_candidates': 300, 'top_k': 10,
                      'coverage_floor': 0.5, 'title_bonus': 5.0, 'identifier_bonus': 2.0,
                      'resolved_bonus': 0.2, 'bm25_title_weight': 5.0,
                      'bm25_body_weight': 1.0, 'coverage_weight': 3.0}
_MODES = {'lexical'}
_BOUNDS = {'lexical_candidates': (50, 1000, int), 'top_k': (1, 30, int),
           'coverage_floor': (0.0, 1.0, float), 'title_bonus': (0.0, 20.0, float),
           'identifier_bonus': (0.0, 10.0, float), 'resolved_bonus': (0.0, 5.0, float),
           'bm25_title_weight': (0.0, 20.0, float), 'bm25_body_weight': (0.0, 10.0, float),
           'coverage_weight': (0.0, 10.0, float)}


def retrieval_settings(value):
    """Validate a full retrieval config; unknown keys are rejected."""
    if not isinstance(value, dict) or set(value) - set(RETRIEVAL_DEFAULTS):
        raise ValueError('无效检索设置')
    result = dict(RETRIEVAL_DEFAULTS, **value)
    if result['mode'] not in _MODES:
        raise ValueError('无效检索模式')
    for key, (low, high, kind) in _BOUNDS.items():
        item = result[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not low <= item <= high:
            raise ValueError('检索参数超出允许范围')
        if kind is int and not float(item).is_integer():
            raise ValueError('检索参数超出允许范围')
        result[key] = kind(item)
    return result


def retrieval_revision(company, config):
    return hashlib.sha256(json.dumps([company, config], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _merged(value):
    """Defaults plus any known stored keys; forward-compatible on read."""
    return retrieval_settings({k: v for k, v in (value or {}).items() if k in RETRIEVAL_DEFAULTS})


def _store_path():
    return Path(os.environ.get('KB_STATE', '/var/lib/kb-mcp')) / 'settings.sqlite3'


def _connect():
    db = sqlite3.connect(_store_path(), timeout=5)
    db.execute('CREATE TABLE IF NOT EXISTS company_retrieval('
               'company TEXT PRIMARY KEY, value TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0)')
    return db


def _migrate_legacy(db, company):
    """One-shot import from the jobs-queue store; returns (value, revision) or None."""
    jobs_db = Path(os.environ.get('KB_AI_QUEUE', '/var/lib/kb-ai-queue')) / 'jobs.sqlite3'
    try:
        old = sqlite3.connect(f'file:{jobs_db}?mode=ro', uri=True, timeout=3)
        try:
            row = old.execute('SELECT value FROM company_retrieval WHERE company=?', (company,)).fetchone()
        finally:
            old.close()
    except (OSError, sqlite3.Error):
        return None
    if not row:
        return None
    merged = _merged(json.loads(row[0]))
    value = json.dumps(merged, ensure_ascii=False)
    db.execute('INSERT INTO company_retrieval VALUES(?,?,1)', (company, value))
    return value, 1


def load_config(company):
    """Per-company retrieval config; lookup failures fall back to defaults, never raise."""
    try:
        db = _connect()
        try:
            row = db.execute('SELECT value,revision FROM company_retrieval WHERE company=?', (company,)).fetchone()
            if not row:
                row = _migrate_legacy(db, company)
        finally:
            db.close()
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning('检索配置读取失败，回退默认配置 company=%s err=%s', company, exc)
        return {'retrieval': dict(RETRIEVAL_DEFAULTS), 'revision': ''}
    stored = json.loads(row[0]) if row else {}
    merged = _merged(stored)
    return {'retrieval': merged, 'revision': retrieval_revision(company, merged) if row else ''}


def save_config(company, value, expected_revision):
    """Atomic optimistic update: BEGIN IMMEDIATE serializes writers; stale revisions rejected."""
    merged = retrieval_settings(value)
    db = _connect()
    try:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT value,revision FROM company_retrieval WHERE company=?', (company,)).fetchone()
        if not row:
            row = _migrate_legacy(db, company)
        stored = _merged(json.loads(row[0])) if row else dict(RETRIEVAL_DEFAULTS)
        if row and expected_revision != retrieval_revision(company, stored):
            raise ValueError('检索配置已被修改，请刷新页面后重试')
        next_rev = (row[1] if row else 0) + 1
        db.execute('INSERT INTO company_retrieval VALUES(?,?,?) '
                   'ON CONFLICT(company) DO UPDATE SET value=excluded.value,revision=excluded.revision',
                   (company, json.dumps(merged, ensure_ascii=False), next_rev))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
    return {'retrieval': merged, 'revision': retrieval_revision(company, merged)}


def company_config(company):
    """Best-effort per-company config; retrieval must never fail on lookup."""
    return load_config(company)['retrieval']


def retrieve(kb, query, limit=None, project='', doc_type='', config=None):
    cfg = _merged(config)
    limit = limit if limit else cfg['top_k']
    from wen_ai_workspace.knowledge.search import search
    result = search(kb, query, limit, project, doc_type, cfg)
    company = getattr(kb, 'company', '') or Path(kb.root).name
    result['retrieval'] = {'mode': cfg['mode'], 'candidates': cfg['lexical_candidates'],
                           'coverage_floor': cfg['coverage_floor'], 'matched': len(result['matches']),
                           'config_revision': retrieval_revision(company, cfg)[:16]}
    result['retrieval_mode'] = cfg['mode']
    return result
