'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../src/wen_ai_workspace/web/app.js'), 'utf8');
const startup = source.slice(0, source.indexOf('async function loadOverview()'));

test('公司切换后初始化请求不携带上一个账号的公司', async () => {
  const nodes = new Map();
  const document = {body:{classList:{remove(){}}}, querySelector(key){
    if (!nodes.has(key)) nodes.set(key,{hidden:false,value:'',textContent:''});
    return nodes.get(key);
  }, querySelectorAll(){return []}, createElement(){return {}}};
  let header;
  const context = vm.createContext({document,location:{search:''},sessionStorage:{getItem(){return ''}},
    URLSearchParams,encodeURIComponent,disposeAI(){},disposeEmployees(){},disposeSkills(){},disposeContent(){},
    fetch:async (url,opts)=>{header=opts.headers['X-Knowledge-Path'];throw Error('probe complete');}});
  vm.runInContext(startup, context);
  await vm.runInContext("currentCompany='上一个公司'; session={user:{role:'viewer',company:'当前公司'}}; enter().catch(e=>{if(e.message!=='probe complete')throw e;})", context);
  assert.equal(header, '');
  vm.runInContext("currentCompany='上一个公司'; showLogin()", context);
  assert.equal(vm.runInContext('currentCompany', context), '');
});
