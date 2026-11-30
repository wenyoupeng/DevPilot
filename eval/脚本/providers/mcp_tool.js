// DevPilot 知识库 MCP 只读工具 provider。
// 每题通过 vars 指定 tool/arguments，向服务器发起真实 JSON-RPC tools/call。
// 凭据只取进程环境变量 DEVPILOT_MCP_AUTH（兼容 WEN_KB_MCP_AUTH，由调用脚本从 HKCU 注入），不落盘、不打印。
const MCP_AUTH = process.env.DEVPILOT_MCP_AUTH || process.env.WEN_KB_MCP_AUTH;
const KB_PATH = process.env.DEVPILOT_KB_PATH || process.env.WEN_KB_PATH || '';
const READ_ONLY = new Set(['kb_list', 'kb_search', 'kb_read', 'kb_sync_status']);

module.exports = class DevPilotMcpToolProvider {
  constructor(options) {
    this.providerId = (options && options.id) || 'devpilot-mcp-tool';
    this.config = (options && options.config) || {};
  }

  id() {
    return this.providerId;
  }

  async callApi(prompt, context) {
    const vars = (context && context.vars) || {};
    const tool = vars.tool || 'kb_search';
    const args = Object.assign({}, vars.arguments || {});
    const knowledgePath = KB_PATH || vars.knowledge_path || '';
    if (knowledgePath && !('knowledge_path' in args)) args.knowledge_path = knowledgePath;
    if (!READ_ONLY.has(tool)) {
      return {
        output: { tool, arguments: args, isError: true, error: '评测只允许只读工具：' + tool + ' 被拒绝', source: 'provider_guard' },
        metadata: { tool, blocked: true },
      };
    }
    const auth = MCP_AUTH;
    if (!/^Bearer kbm_[A-Za-z0-9_-]{43}$/.test(auth)) {
      return {
        output: { tool, arguments: args, isError: true, error: '缺少本机 DEVPILOT_MCP_AUTH 环境变量，无法真实调用', source: 'missing_credential' },
        metadata: { tool },
      };
    }
    const url = process.env.MCP_URL || 'https://demo.example.com/mcp';
    const started = Date.now();
    const maxRetries = Number(process.env.EVAL_BUSY_RETRIES || 5);
    // Key 按访问频率限流；busy/rate_limited 属瞬时状态，有限重试并如实记录次数。
    // 61+ 题批量跑会触发 MCP 侧限流窗口，递增退避（1.5s/3s/4.5s/6s/7.5s+抖动）覆盖该窗口。
    for (let attempt = 0; ; attempt++) {
      const once = await this._call(url, auth, tool, args);
      if (once.retryable && attempt < maxRetries) {
        await new Promise((r) => setTimeout(r, 1500 * (attempt + 1) + Math.random() * 500));
        continue;
      }
      once.output.latency_ms = Date.now() - started;
      once.output.retries = attempt;
      once.metadata = Object.assign(once.metadata || {}, { tool });
      return once;
    }
  }

  async _call(url, auth, tool, args) {
    try {
      const controller = new AbortController();
      const timeoutMs = Number(process.env.EVAL_REQUEST_TIMEOUT_MS || 60000);
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      const response = await fetch(url, {
        method: 'POST',
        headers: {
          Authorization: auth,
          'Content-Type': 'application/json',
          Accept: 'application/json, text/event-stream',
          'MCP-Protocol-Version': '2025-11-25',
        },
        body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: tool, arguments: args } }),
        signal: controller.signal,
      });
      clearTimeout(timer);
      const raw = await response.text();
      let payload;
      try {
        payload = JSON.parse(raw);
      } catch (e) {
        return {
          output: { tool, arguments: args, isError: true, error: '非JSON响应 HTTP ' + response.status + '：' + raw.slice(0, 300), source: 'transport' },
          metadata: { httpStatus: response.status },
        };
      }
      const protoError = payload.error ? String(payload.error.message || payload.error) : null;
      if (protoError) {
        const busy = response.status === 429 || /busy|rate_limited/i.test(protoError);
        return {
          output: { tool, arguments: args, isError: true, error: protoError, source: 'protocol', http_status: response.status },
          metadata: { httpStatus: response.status },
          retryable: busy,
        };
      }
      const result = payload.result || {};
      let structured = result.structuredContent;
      let contentText = '';
      if (Array.isArray(result.content) && result.content.length && result.content[0].text) {
        contentText = String(result.content[0].text);
        if (!structured) {
          try { structured = JSON.parse(contentText); } catch (e) { structured = { text: contentText }; }
        }
      }
      return {
        output: {
          tool,
          arguments: args,
          structured: structured === undefined ? null : structured,
          isError: !!result.isError,
          error: result.isError ? ((structured && structured.error) || contentText.slice(0, 300) || '工具返回错误') : null,
          http_status: response.status,
          source: 'mcp',
        },
        metadata: { httpStatus: response.status },
      };
    } catch (err) {
      const message = err && err.name === 'AbortError' ? '请求超时（>' + (process.env.EVAL_REQUEST_TIMEOUT_MS || 60000) + 'ms）' : '调用失败：' + (err && err.message);
      return {
        output: { tool, arguments: args, isError: true, error: message, source: 'transport' },
        metadata: {},
        retryable: true,
      };
    }
  }
};
