"""Unified retrieval entry: one algorithm behind MCP, web and review search.

Phase 1 exposes the lexical FTS5/BM25 engine with tunable weights; later
phases plug Milvus hybrid recall and rerank in behind retrieve() without
changing caller contracts. Per-company settings live in the jobs store and
are editable only by platform administrators.
"""
import hashlib
import json
import os

RETRIEVAL_DEFAULTS = {'mode': 'lexical', 'lexical_candidates': 300, 'top_k': 10,
                      'coverage_floor': 0.5, 'title_bonus': 5.0, 'identifier_bonus': 2.0,
                      'resolved_bonus': 0.2}
_MODES = {'lexical'}
_BOUNDS = {'lexical_candidates': (50, 1000, int), 'top_k': (1, 30, int),
           'coverage_floor': (0.0, 1.0, float), 'title_bonus': (0.0, 20.0, float),
           'identifier_bonus': (0.0, 10.0, float), 'resolved_bonus': (0.0, 5.0, float)}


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
        result[key] = kind(item)
    return result


def retrieval_revision(company, config):
    return hashlib.sha256(json.dumps([company, config], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _merged(value):
    """Defaults plus any known stored keys; forward-compatible on read."""
    return retrieval_settings({k: v for k, v in (value or {}).items() if k in RETRIEVAL_DEFAULTS})


def company_config(company):
    """Best-effort per-company config; retrieval must never fail on lookup."""
    try:
        from wen_ai_workspace.ai.jobs import Jobs
        return Jobs(os.environ.get('KB_AI_QUEUE', '/var/lib/kb-ai-queue')).retrieval(company)['retrieval']
    except (OSError, ValueError, KeyError, TypeError):
        return dict(RETRIEVAL_DEFAULTS)


def retrieve(kb, query, limit=10, project='', doc_type='', config=None):
    cfg = _merged(config)
    from wen_ai_workspace.knowledge.search import search
    result = search(kb, query, limit, project, doc_type, cfg)
    result['retrieval'] = {'mode': cfg['mode'], 'candidates': cfg['lexical_candidates'],
                           'coverage_floor': cfg['coverage_floor'], 'matched': len(result['matches'])}
    result['retrieval_mode'] = cfg['mode']
    return result
