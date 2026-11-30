// DevPilot 知识库 Agent 端到端 provider（走真实接口 /client/eval/jobs → 轮询 ai/result）。
// 仅使用 DEVPILOT_MCP_AUTH（兼容 WEN_KB_MCP_AUTH）中账号绑定的 Bearer Key，不兑换后台会话，不落盘、不打印。
// 评测账号 demo_admin 在服务器 devpilot.service 中经 DEVPILOT_AI_UNLIMITED_OWNERS 豁免配额，
// 其余账号仍受 3/min、50/day、pending≤2 限制——异常拒绝会如实反映为测试失败。
const BASE = (process.env.DEVPILOT_BASE_URL || process.env.WEN_BASE_URL || 'https://demo.example.com').replace(/\/+$/, '');
const MCP_AUTH = process.env.DEVPILOT_MCP_AUTH || process.env.WEN_KB_MCP_AUTH;
const KB_PATH = process.env.DEVPILOT_KB_PATH || process.env.WEN_KB_PATH || '';
const POLL_MS = Number(process.env.EVAL_AGENT_POLL_MS || 5000);
const TIMEOUT_MS = Number(process.env.EVAL_AGENT_TIMEOUT_MS || 600000);

let configPromise = null;

async function evaluationConfig(kb) {
  if (!configPromise) configPromise = (async () => {
    const got = await request('/client/eval/settings', { headers: { 'X-Knowledge-Path': encodeURIComponent(kb) } });
    if (got.authFail || !got.res.ok) throw new Error('无法读取统一模型配置，需要管理员权限');
    const config = await got.res.json();
    if (!config.config_revision) throw new Error('服务版本尚不支持统一评测配置');
    return config;
  })().catch(error => { configPromise = null; throw error; });
  return configPromise;
}

function failOut(question, error, extra) {
  return {
    output: Object.assign({
      tool: 'agent_ask', question, status: 'error', isError: true,
      error, markdown: '', citations: [], sources: [], missing_information: [],
      confidence: null, evidence_status: null, model: null, job_id: null,
      conversation_id: null, latency_ms: null, polls: 0,
      engine: 'admin_api_queue',
    }, extra || {}),
  };
}

async function request(path, opts) {
  const key = MCP_AUTH;
  if (!/^Bearer kbm_[A-Za-z0-9_-]{43}$/.test(key)) return { authFail: true };
  const res = await fetch(BASE + path, Object.assign({}, opts, { headers: Object.assign({}, opts.headers, { Authorization: key }) }));
  return res.status === 401 ? { authFail: true } : { res };
}

module.exports = class DevPilotAgentAskProvider {
  constructor(options) {
    this.providerId = (options && options.id) || 'devpilot-agent-ask';
    this.config = (options && options.config) || {};
  }

  id() {
    return this.providerId;
  }

  async callApi(prompt, context) {
    const vars = (context && context.vars) || {};
    const question = vars.question || prompt;
    const started = Date.now();
    const kb = KB_PATH || vars.knowledge_path || '';
    if (!/^Bearer kbm_[A-Za-z0-9_-]{43}$/.test(MCP_AUTH)) return failOut(question, '缺少账号绑定的 MCP Key，请重新安装接入配置', { source: 'auth' });
    let config;
    try { config = await evaluationConfig(kb); }
    catch (error) { return failOut(question, error.message, { source: 'configuration' }); }

    const submit = await request('/client/eval/jobs', {
      method: 'POST',
      headers: {
        Origin: BASE,
        'Content-Type': 'application/json',
        'X-Knowledge-Path': encodeURIComponent(kb),
      },
      body: JSON.stringify({ kind: 'ask', question, source: 'eval', expected_config_revision: config.config_revision }),
    });
    if (submit.authFail) return failOut(question, 'Key 无效或已撤销', { source: 'auth' });
    const subBody = await submit.res.json().catch(() => null);
    if (!submit.res.ok || !subBody || !subBody.job_id) {
      const msg = (subBody && subBody.error) || ('HTTP ' + submit.res.status);
      return failOut(question, '任务提交失败：' + msg, { source: 'submit', http_status: submit.res.status });
    }
    const jobId = subBody.job_id;

    let polls = 0;
    let row = null;
    while (Date.now() - started < TIMEOUT_MS) {
      await new Promise((r) => setTimeout(r, polls === 0 ? 1500 : POLL_MS));
      polls++;
      const got = await request('/client/eval/result?id=' + jobId, {
        headers: { 'X-Knowledge-Path': encodeURIComponent(kb) },
      });
      if (got.authFail) return failOut(question, '轮询中 Key 失效或已撤销', { job_id: jobId, polls });
      if (!got.res.ok) {
        return failOut(question, '结果查询失败 HTTP ' + got.res.status, { job_id: jobId, polls, http_status: got.res.status });
      }
      row = await got.res.json().catch(() => null);
      if (!row) return failOut(question, '结果响应非 JSON', { job_id: jobId, polls });
      if (row.status && !['queued', 'running'].includes(row.status)) break;
    }
    const latency = Date.now() - started;
    if (!row || ['queued', 'running'].includes(row.status)) {
      return failOut(question, '等待超时（>' + TIMEOUT_MS + 'ms），最后状态=' + (row && row.status), {
        job_id: jobId, conversation_id: subBody.conversation_id, latency_ms: latency, polls, status: row ? row.status : 'unknown',
      });
    }
    const done = row.status === 'done';
    const r = row.result || {};
    return {
      output: {
        tool: 'agent_ask', question,
        status: row.status, isError: !done,
        error: done ? null : (row.error || '任务状态=' + row.status),
        job_id: jobId, conversation_id: subBody.conversation_id,
        model: r.model || row.model || subBody.model || null,
        latency_ms: latency, polls,
        markdown: r.markdown || '',
        citations: Array.isArray(r.citations) ? r.citations : [],
        sources: Array.isArray(r.sources) ? r.sources : [],
        missing_information: Array.isArray(r.missing_information) ? r.missing_information : [],
        confidence: r.confidence === undefined ? null : r.confidence,
        evidence_status: r.evidence_status || null,
        engine: 'admin_api_queue',
        provider: r.provider || row.provider || subBody.provider || null,
        config_revision: subBody.config_revision,
      },
      metadata: { job_id: jobId, status: row.status, model: r.model || row.model,
        selected_provider: config.provider, selected_model: config[config.provider + '_model'],
        fallback_enabled: config.fallback_enabled, config_revision: config.config_revision },
    };
  }
};
