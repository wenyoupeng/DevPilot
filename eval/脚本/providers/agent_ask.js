// Wen 知识库 Agent 端到端 provider（评测直跑模式）。
// 链路：ssh <target> <venv-python> /var/lib/kb-eval/bin/eval_agent.py
//   → 服务器上直接执行 wen_ai_workspace.ai.worker.process_job（与线上同一管线：编目→选源→回答→引用校验）。
// 不经 /api/admin/ai/jobs 队列，不占账号配额（3/min、50/day、pending≤2 均不涉及），
// 也不写会话/任务库。输出结构与断言兼容：{status, markdown, citations, sources, missing_information, ...}。
const { execFile } = require('child_process');
const fs = require('fs');
const path = require('path');

const TIMEOUT_MS = Number(process.env.EVAL_AGENT_TIMEOUT_MS || 300000);

function syncConfig() {
  // eval/脚本/providers/agent_ask.js → eval/同步配置.json
  try {
    const conf = JSON.parse(fs.readFileSync(path.join(__dirname, '..', '..', '同步配置.json'), 'utf8'));
    return {
      target: conf.ssh_target || 'aliyun',
      base: conf.remote_base || '/var/lib/kb-eval',
    };
  } catch (e) {
    return { target: 'aliyun', base: '/var/lib/kb-eval' };
  }
}

function failOut(question, error, extra) {
  return {
    output: Object.assign({
      tool: 'agent_ask', question, status: 'error', isError: true,
      error, markdown: '', citations: [], sources: [], missing_information: [],
      confidence: null, evidence_status: null, model: null,
      job_id: null, conversation_id: null, latency_ms: null, polls: 0,
      engine: 'server_direct_process_job',
    }, extra || {}),
  };
}

function sshAgent(question, company, target, base) {
  const remote = ['/opt/kb-mcp/venv/bin/python', base + '/bin/eval_agent.py'];
  return new Promise((resolve) => {
    execFile(
      'ssh',
      ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', target].concat(remote),
      { timeout: TIMEOUT_MS, maxBuffer: 16 * 1024 * 1024 },
      (err, stdout, stderr) => resolve({ err, stdout: String(stdout || ''), stderr: String(stderr || '') })
    ).stdin.end(JSON.stringify({ question, company }));
  });
}

module.exports = class WenAgentAskProvider {
  constructor(options) {
    this.providerId = (options && options.id) || 'wen-agent-ask';
    this.config = (options && options.config) || {};
    const conf = syncConfig();
    this.sshTarget = process.env.EVAL_SSH_TARGET || conf.target;
    this.remoteBase = conf.base;
  }

  id() {
    return this.providerId;
  }

  async callApi(prompt, context) {
    const vars = (context && context.vars) || {};
    const question = vars.question || prompt;
    const company = process.env.WEN_KB_PATH || vars.knowledge_path || '中国旅游集团';
    const started = Date.now();

    const r = await sshAgent(question, company, this.sshTarget, this.remoteBase);
    if (r.err && r.err.killed) {
      return failOut(question, '服务端执行超时（>' + TIMEOUT_MS + 'ms）', { latency_ms: Date.now() - started });
    }
    let payload = null;
    try {
      payload = JSON.parse(r.stdout.trim().split('\n').pop() || 'null');
    } catch (e) { /* 保持 null */ }
    if (!payload) {
      const detail = (r.stderr || r.stdout || (r.err && r.err.message) || '未知错误').slice(0, 400);
      return failOut(question, '远端调用失败：' + detail, { latency_ms: Date.now() - started });
    }
    if (payload.status !== 'done') {
      return {
        output: {
          tool: 'agent_ask', question, status: 'failed', isError: true,
          error: typeof payload.error === 'string' ? payload.error : JSON.stringify(payload.error),
          markdown: '', citations: [], sources: [], missing_information: [],
          confidence: null, evidence_status: null, model: null,
          job_id: null, conversation_id: null,
          latency_ms: payload.latency_ms || (Date.now() - started), polls: 0,
          engine: payload.engine || 'server_direct_process_job',
        },
        metadata: { status: 'failed', engine: payload.engine },
      };
    }
    const res = payload.result || {};
    return {
      output: {
        tool: 'agent_ask', question,
        status: 'done', isError: false, error: null,
        job_id: null, conversation_id: null,
        model: res.model || null,
        latency_ms: payload.latency_ms || (Date.now() - started), polls: 0,
        markdown: res.markdown || '',
        citations: Array.isArray(res.citations) ? res.citations : [],
        sources: Array.isArray(res.sources) ? res.sources : [],
        missing_information: Array.isArray(res.missing_information) ? res.missing_information : [],
        confidence: res.confidence === undefined ? null : res.confidence,
        evidence_status: res.evidence_status || null,
        engine: payload.engine || 'server_direct_process_job',
      },
      metadata: { status: 'done', model: res.model, engine: payload.engine },
    };
  }
};
