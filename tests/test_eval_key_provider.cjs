const test = require('node:test');
const assert = require('node:assert/strict');
const key = 'Bearer kbm_' + 'a'.repeat(43);
process.env.DEVPILOT_MCP_AUTH = key;
process.env.DEVPILOT_KB_PATH = 'acme-travel';

test('检索 Provider 接受 Key 并只调用 MCP', async () => {
  global.fetch = async (url, options) => {
    assert.equal(options.headers.Authorization, key);
    assert.ok(url.endsWith('/mcp'));
    const body = JSON.parse(options.body);
    assert.equal(body.params.arguments.knowledge_path, 'acme-travel');
    return { status:200, ok:true, text:async()=>JSON.stringify({result:{structuredContent:{matches:[]}}}) };
  };
  const Provider = require('../eval/脚本/providers/mcp_tool.js');
  const result = await new Provider().callApi('', {vars:{tool:'kb_search', arguments:{query:'test'}}});
  assert.equal(result.output.isError, false);
});

test('问答 Provider 使用 Key 评测接口，配置失败后可恢复', async () => {
  let settings = 0;
  global.fetch = async (url, options) => {
    assert.equal(options.headers.Authorization, key);
    assert.equal(options.headers.Cookie, undefined);
    assert.ok(!url.includes('/api/admin/'));
    if (url.endsWith('/settings')) {
      settings++;
      if (settings===1) throw Error('temporary offline');
      return {ok:true,status:200,json:async()=>({provider:'magpie',magpie_model:'devin/swe-2',config_revision:'a'.repeat(64)})};
    }
    if (url.endsWith('/jobs')) {
      assert.equal(JSON.parse(options.body).source,'eval');
      return {ok:true,status:200,json:async()=>({job_id:'job',conversation_id:'conversation'})};
    }
    assert.ok(url.includes('/client/eval/result?id='));
    return {ok:true,status:200,json:async()=>({status:'done',result:{markdown:'fixture',citations:[],sources:[]}})};
  };
  const Provider = require('../eval/脚本/providers/agent_ask.js');
  const provider = new Provider();
  assert.equal((await provider.callApi('test',{})).output.isError,true);
  assert.equal((await provider.callApi('test',{})).output.isError,false);
  assert.equal(settings,2);
});

test('检索 Provider 兼容读取旧 WEN_KB 凭据与路径', async () => {
  const modernAuth = process.env.DEVPILOT_MCP_AUTH;
  const modernPath = process.env.DEVPILOT_KB_PATH;
  delete process.env.DEVPILOT_MCP_AUTH;
  delete process.env.DEVPILOT_KB_PATH;
  process.env.WEN_KB_MCP_AUTH = key;
  process.env.WEN_KB_PATH = 'legacy-company';
  try {
    global.fetch = async (url, options) => {
      assert.equal(options.headers.Authorization, key);
      const body = JSON.parse(options.body);
      assert.equal(body.params.arguments.knowledge_path, 'legacy-company');
      return { status:200, ok:true, text:async()=>JSON.stringify({result:{structuredContent:{matches:[]}}}) };
    };
    const providerPath = require.resolve('../eval/脚本/providers/mcp_tool.js');
    delete require.cache[providerPath];
    const Provider = require(providerPath);
    const result = await new Provider().callApi('', {vars:{tool:'kb_search', arguments:{query:'test'}}});
    assert.equal(result.output.isError, false);
  } finally {
    delete process.env.WEN_KB_MCP_AUTH;
    delete process.env.WEN_KB_PATH;
    if (modernAuth) process.env.DEVPILOT_MCP_AUTH = modernAuth;
    if (modernPath) process.env.DEVPILOT_KB_PATH = modernPath;
  }
});
