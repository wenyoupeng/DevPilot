// Wen 知识库 Agent 端到端 provider（走真实接口 /api/admin/ai/jobs → 轮询 ai/result）。
// 凭据复用 WEN_KB_MCP_AUTH 的 Basic 解码（与登录接口同一账号体系），不落盘、不打印。
// 评测账号 wen_youpeng 在服务器 kb-mcp.service 中经 KB_AI_UNLIMITED_OWNERS 豁免配额，
// 其余账号仍受 3/min、50/day、pending≤2 限制——异常拒绝会如实反映为测试失败。
const BASE = (process.env.WEN_BASE_URL || 'https://39.105.127.172').replace(/\/+$/, '');
const POLL_MS = Number(process.env.EVAL_AGENT_POLL_MS || 5000);
const TIMEOUT_MS = Number(process.env.EVAL_AGENT_TIMEOUT_MS || 600000);

let session = null;    // { cookie, csrf }
let loginPromise = null; // 并发下共享同一次登录，避免挤占服务器 password_slots(2)
let configPromise = null;

async function evaluationConfig(kb) {
  if (!configPromise) configPromise = (async () => {
    const got = await request('/api/admin/ai/settings', { headers: { 'X-Knowledge-Path': encodeURIComponent(kb) } });
    if (got.authFail || !got.res.ok) throw new Error('无法读取统一模型配置，需要管理员权限');
    const config = await got.res.json();
    if (!config.config_revision) throw new Error('服务版本尚不支持统一评测配置');
    return config;
  })().catch(error => { configPromise = null; throw error; });
  return configPromise;
}

function decodeBasic() {
  const auth = process.env.WEN_KB_MCP_AUTH || '';
  if (!auth.startsWith('Basic ')) return null;
  const decoded = Buffer.from(auth.slice(6), 'base64').toString('utf8');
  const idx = decoded.indexOf(':');
  if (idx < 1) return null;
  return { username: decoded.slice(0, idx), password: decoded.slice(idx + 1) };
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

async function loginOnce() {
  const cred = decodeBasic();
  if (!cred) return null;
  // 登录走 scrypt 校验，服务器仅 2 个并发槽；429 为瞬时 busy，有限重试
  for (let attempt = 0; attempt < 5; attempt++) {
    const res = await fetch(BASE + '/api/admin/login', {
      method: 'POST',
      headers: { Origin: BASE, 'Content-Type': 'application/json' },
      body: JSON.stringify(cred),
    });
    if (res.status === 429) {
      await new Promise((r) => setTimeout(r, 1500 + attempt * 2000));
      continue;
    }
    if (!res.ok) return null;
    const body = await res.json().catch(() => null);
    const raw = (res.headers.getSetCookie ? res.headers.getSetCookie() : [])
      .map((c) => c.split(';')[0])
      .find((c) => c.startsWith('__Host-kb_admin=') || c.startsWith('kb_admin_preview='));
    if (!body || !body.csrf || !raw) return null;
    return { cookie: raw, csrf: body.csrf };
  }
  return null;
}

async function login() {
  if (!loginPromise) {
    loginPromise = loginOnce().finally(() => { loginPromise = null; });
  }
  return loginPromise;
}

async function request(path, opts) {
  const headers = Object.assign({ Cookie: session.cookie }, opts.headers || {});
  const res = await fetch(BASE + path, Object.assign({}, opts, { headers }));
  if (res.status === 401) {
    session = await login();
    if (!session) return { authFail: true };
    headers.Cookie = session.cookie;
    headers['X-CSRF-Token'] = session.csrf;
    return { res: await fetch(BASE + path, Object.assign({}, opts, { headers })) };
  }
  return { res };
}

module.exports = class WenAgentAskProvider {
  constructor(options) {
    this.providerId = (options && options.id) || 'wen-agent-ask';
    this.config = (options && options.config) || {};
  }

  id() {
    return this.providerId;
  }

  async callApi(prompt, context) {
    const vars = (context && context.vars) || {};
    const question = vars.question || prompt;
    const started = Date.now();
    const kb = process.env.WEN_KB_PATH || vars.knowledge_path || '';
    if (!session) session = await login();
    if (!session) return failOut(question, '登录失败：缺少 WEN_KB_MCP_AUTH 或账号密码错误', { source: 'auth' });
    let config;
    try { config = await evaluationConfig(kb); }
    catch (error) { return failOut(question, error.message, { source: 'configuration' }); }

    const submit = await request('/api/admin/ai/jobs', {
      method: 'POST',
      headers: {
        Origin: BASE,
        'Content-Type': 'application/json',
        'X-CSRF-Token': session.csrf,
        'X-Knowledge-Path': encodeURIComponent(kb),
      },
      body: JSON.stringify({ kind: 'ask', question, source: 'eval', expected_config_revision: config.config_revision }),
    });
    if (submit.authFail) return failOut(question, '会话建立失败（401 且重新登录失败）', { source: 'auth' });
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
      const got = await request('/api/admin/ai/result?id=' + jobId, {
        headers: { 'X-CSRF-Token': session.csrf, 'X-Knowledge-Path': encodeURIComponent(kb) },
      });
      if (got.authFail) return failOut(question, '轮询中会话失效且重新登录失败', { job_id: jobId, polls });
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
