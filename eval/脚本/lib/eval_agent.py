"""评测专用 Agent 直跑驱动（部署到服务器 /var/lib/kb-eval/bin/eval_agent.py）。

不经 /api/admin/ai/jobs 队列与账号配额（3/min、50/day、pending≤2 均不涉及），
直接执行与线上 worker 相同的 process_job 管线：目录编目→模型选源→带引用回答→服务端引用校验。
输入：stdin JSON {"question": "...", "company": "中国旅游集团"}
输出：stdout 单行 JSON：{"status":"done","result":{...},"latency_ms":N} 或 {"status":"failed","error":...}
运行身份：agentops；只读知识库，不写 ai queue、不写 vault。
"""
import json
import os
import sys
import time
from pathlib import Path

CODE_ROOT = '/opt/kb-mcp'
PYTHON_BIN = '/opt/kb-mcp/venv/bin/python'


def main():
    os.umask(0o007)
    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        print(json.dumps({'status': 'failed', 'error': 'stdin 非合法 JSON'}))
        return 2
    question = str(payload.get('question', '')).strip()
    if not question or len(question) > 2000:
        print(json.dumps({'status': 'failed', 'error': 'question 为空或超过 2000 字'}))
        return 2
    company = str(payload.get('company') or '中国旅游集团')

    os.environ.setdefault('KB_ROOT', '/var/lib/kb-mcp-library/中国旅游集团')
    os.environ.setdefault('KB_CODEX_BINARY',
        '/home/agentops/.local/share/codex/0.163.0/package/vendor/x86_64-unknown-linux-musl/bin/codex')
    os.environ.setdefault('CODEX_HOME', '/home/agentops/.codex')
    os.environ.setdefault('HOME', '/home/agentops')
    # 评测独立运行目录：不与线上 worker 的 /var/lib/kb-ai-run 交叉写运行产物
    run_root = Path(os.environ.get('KB_EVAL_RUN', '/var/lib/kb-eval/agent-run'))
    run_root.mkdir(mode=0o700, parents=True, exist_ok=True)

    if CODE_ROOT not in sys.path:
        sys.path.insert(0, CODE_ROOT)
    from wen_ai_workspace.ai.worker import process_job
    from wen_ai_workspace.knowledge.core import Knowledge
    from wen_ai_workspace.knowledge.tenants import segment

    segment(company)
    kb_root = Path(os.environ['KB_ROOT'])
    knowledge_root = kb_root if kb_root.name == company else kb_root.parent / company
    knowledge = Knowledge(knowledge_root, run_root, enforce_quota=False)

    job = {'kind': 'ask', 'question': question, 'start_date': '', 'end_date': '',
           'work_notes': '', 'context': '[]'}
    started = time.time()
    try:
        result = process_job(job, knowledge, run_root, os.environ['KB_CODEX_BINARY'])
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({'status': 'failed', 'engine': 'server_direct_process_job',
                          'error': str(error)[:500],
                          'latency_ms': int((time.time() - started) * 1000)}, ensure_ascii=False))
        return 4
    print(json.dumps({'status': 'done', 'engine': 'server_direct_process_job',
                      'result': result,
                      'latency_ms': int((time.time() - started) * 1000)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
