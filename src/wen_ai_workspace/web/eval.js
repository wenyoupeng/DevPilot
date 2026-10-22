'use strict';
// All archive content is text or the existing safe Markdown renderer, never HTML.
async function renderEval(root){
 const epoch=navigationEpoch,company=currentCompany;
 const live=()=>root.isConnected&&currentView==='eval'&&epoch===navigationEpoch&&company===currentCompany;
 const state={page:1,suite:'',outcome:'',start:'',end:'',run:null,casePage:1,failed:false,request:0,caseRequest:0,compareRequest:0};
 const fmt=v=>v===null||v===undefined||v===''?'未记录':String(v);
 const percent=v=>typeof v==='number'?(v*100).toFixed(1)+'%':'未记录';
 const ms=v=>typeof v==='number'?(v/1000).toFixed(2)+' 秒':'未记录';
 const stamp=v=>v?new Date(v).toLocaleString('zh-CN',{hour12:false}):'未记录';
 const outcome={passed:'通过',assertion_failed:'断言未通过',request_error:'请求错误',timeout:'超时'};
 const metricName={pass_rate:'通过率',hit_at_1:'Hit@1',hit_at_3:'Hit@3',latency_p50_ms:'P50 耗时',latency_p95_ms:'P95 耗时'};
 const label=(text,input)=>{const l=el('label','eval-field');l.append(el('span','',text),input);return l;};
 const select=(items)=>{const n=el('select');items.forEach(([value,text])=>{const o=el('option','',text);o.value=value;n.append(o);});return n;};
 const fact=(name,value)=>{const n=el('div','eval-fact');n.append(el('span','muted',name),el('strong','',value));return n;};
 const note=el('p','eval-notice','评测按当前测试题与断言计分。关键词、引用检查通过，不代表回答事实已全面验证；模型置信度与评测得分分别展示。');
 const toolbar=el('form','eval-toolbar');
 const suite=select([['','全部类型'],['检索','检索评测'],['端到端','端到端问答'],['冒烟','冒烟测试']]);
 const status=select([['','全部结果'],['passed','全部通过'],['failed','包含失败']]);
 const start=el('input'),end=el('input');start.type=end.type='date';
 toolbar.append(label('评测类型',suite),label('运行结果',status),label('开始日期',start),label('结束日期',end));
 const apply=el('button','primary','筛选');apply.type='submit';toolbar.append(apply);
 const overview=el('div','eval-overview'),history=card('运行历史'),detail=el('section','eval-detail'),compare=card('两次运行对比');
 root.append(note,toolbar,overview,history,detail,compare);
 toolbar.onsubmit=async e=>{e.preventDefault();Object.assign(state,{page:1,suite:suite.value,outcome:status.value,start:start.value,end:end.value});await load();};
 function pager(page,total,size,change){const n=el('div','eval-pager');const prev=button('上一页',()=>change(page-1)),next=button('下一页',()=>change(page+1));prev.disabled=page<=1;next.disabled=page*size>=total;n.append(el('span','muted',`共 ${total} 条 · 第 ${page} / ${Math.max(1,Math.ceil(total/size))} 页`),prev,next);return n;}
 function trend(rows){
  const wrap=el('div','eval-trend');wrap.append(el('h3','','通过率轨迹'));
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 600 125');svg.setAttribute('role','img');svg.setAttribute('aria-label','同类评测历史通过率，按时间排列；版本变化处以空心圆标记');
  const draw=(tag,attrs)=>{const n=document.createElementNS(svg.namespaceURI,tag);Object.entries(attrs).forEach(([k,v])=>n.setAttribute(k,String(v)));svg.append(n);return n;};
  [0,50,100].forEach(y=>{draw('line',{x1:35,x2:585,y1:108-y*.9,y2:108-y*.9,stroke:'#e3e7ef'});const text=draw('text',{x:0,y:112-y*.9,fill:'#6d7688','font-size':11});text.textContent=y+'%';});
  let previous=null;
  rows.forEach((r,i)=>{const p=r.metrics.pass_rate;if(typeof p!=='number')return;const x=rows.length===1?310:45+i*530/(rows.length-1),y=108-Math.max(0,Math.min(1,p))*90;const changed=previous&&(r.test_set_sha256!==previous.r.test_set_sha256||r.eval_rules_sha256!==previous.r.eval_rules_sha256);
   if(previous&&!changed)draw('line',{x1:previous.x,y1:previous.y,x2:x,y2:y,stroke:'#5872cc','stroke-width':2});
   const point=draw('circle',{cx:x,cy:y,r:4,fill:changed?'white':'#5872cc',stroke:'#5872cc','stroke-width':2});const title=document.createElementNS(svg.namespaceURI,'title');title.textContent=`${r.run_id}：${percent(p)}${changed?'，测试集或规则变化':''}`;point.append(title);previous={x,y,r};
  });wrap.append(svg,el('p','muted','仅展示最近 100 份筛选结果。测试集或规则改变时断开连线；不连接不同类型。'));return wrap;
 }
 function renderOverview(data){
  overview.replaceChildren();const groups=Map.groupBy?Map.groupBy(data.trend,r=>r.suite):new Map();
  if(!Map.groupBy)data.trend.forEach(r=>{if(!groups.has(r.suite))groups.set(r.suite,[]);groups.get(r.suite).push(r);});
  for(const [name,rows] of groups){const r=rows[rows.length-1],m=r.metrics,section=el('section','eval-suite');section.append(el('h2','',name==='端到端'?'端到端问答':name+'评测'),el('p','muted',stamp(r.finished_at)));
   const facts=el('div','eval-facts');facts.append(fact('通过率',percent(m.pass_rate)),fact('通过 / 总数',`${fmt(m.passed)} / ${fmt(m.total)}`),fact('P50 / P95',`${ms(m.latency_p50_ms)} / ${ms(m.latency_p95_ms)}`));
   if(name==='检索')facts.append(fact('Hit@1 / Hit@3',`${percent(m.hit_at_1)} / ${percent(m.hit_at_3)}`));
   section.append(facts,trend(rows));overview.append(section);
  }
  if(!groups.size)overview.append(el('div','empty','还没有匹配的评测归档。请在本机运行评测并执行同步，再刷新本页。'));
 }
 async function load(){
  const token=++state.request;history.replaceChildren(el('h2','','运行历史'),el('p','muted','正在读取归档…'));
  try{const q=new URLSearchParams({page:state.page,page_size:25,suite:state.suite,outcome:state.outcome,start:state.start,end:state.end});const data=await api('eval/runs?'+q);if(!live()||token!==state.request)return;
   renderOverview(data);history.replaceChildren(el('h2','','运行历史'));
   if(data.invalid_archives)history.append(el('p','eval-notice',`${data.invalid_archives} 份归档未通过校验，已跳过；其他记录仍可查看。`));
   const changes=new Map(),previous=new Map();data.trend.forEach(r=>{const old=previous.get(r.suite);if(old)changes.set(r.run_id,{tests:old.test_set_sha256!==r.test_set_sha256,rules:old.eval_rules_sha256!==r.eval_rules_sha256});previous.set(r.suite,r);});
   history.append(table(['运行 / 时间','类型','通过 / 总数','通过率','P95','版本与详情','操作'],data.runs.map(r=>{const n=el('div','eval-run-name');n.append(el('strong','',r.run_id),el('small','muted',stamp(r.finished_at)));const tags=el('div','eval-tags');
    if(changes.get(r.run_id)?.tests)tags.append(badge('测试集变化','warn'));
    if(changes.get(r.run_id)?.rules)tags.append(badge('规则变化','warn'));
    if(r.knowledge_base.dirty)tags.append(badge('知识库有未提交修改','warn'));
    if(!r.eval_rules_sha256||r.eval_rules_sha256==='unavailable')tags.append(badge('版本未记录','warn'));
    tags.append(badge(r.details_available?'含逐题详情':'仅摘要',r.details_available?'':'warn'));
    return [n,r.suite,`${fmt(r.metrics.passed)} / ${fmt(r.metrics.total)}`,percent(r.metrics.pass_rate),ms(r.metrics.latency_p95_ms),tags,button('查看详情',()=>openRun(r.run_id),'text-button')];})));
   history.append(pager(state.page,data.total,25,async p=>{state.page=p;await load();}));renderCompareForm(data.runs);
  }catch(e){if(live()&&token===state.request)history.replaceChildren(el('p','error',e.message),button('重新加载',load));}
 }
 async function openRun(id){
  state.run=id;state.casePage=1;state.failed=false;const token=++state.caseRequest;detail.replaceChildren(el('p','muted','正在加载运行详情…'));
  const r=await api('eval/runs/'+encodeURIComponent(id));if(!live()||token!==state.caseRequest)return;
  const box=card('运行详情'),close=button('收起',()=>{state.run=null;++state.caseRequest;detail.replaceChildren();},'text-button');$('.card-title',box).append(close);box.append(el('h3','',id));
  const versions=el('dl','eval-versions');[['统一模型配置',r.engine_config?.length?r.engine_config.map(x=>(x.selected_provider||'')+' / '+(x.selected_model||'')+' · '+(x.config_revision||'').slice(0,12)).join('；'):'未记录'],['运行时间',stamp(r.finished_at)],['归档时间',new Date(r.archived_at*1000).toLocaleString('zh-CN')],['测试集',fmt(r.test_set)],['测试集 SHA256',fmt(r.test_set_sha256)],['规则 SHA256',fmt(r.eval_rules_sha256)],['知识库版本',fmt(r.knowledge_base.head)],['知识库未提交修改',r.knowledge_base.dirty===null||r.knowledge_base.dirty===undefined?'未记录':r.knowledge_base.dirty?'是':'否'],['服务版本',fmt(r.mcp_service_version)],['模型',r.models.join('、')||'未记录'],['Promptfoo / Node',fmt(r.promptfoo_version)+' / '+fmt(r.node_version)]].forEach(([k,v])=>versions.append(el('dt','',k),el('dd','',v)));box.append(versions);
  const scores=r.metrics.assertions||{};if(Object.keys(scores).length)box.append(table(['断言','通过 / 总数','平均数值得分'],Object.entries(scores).map(([k,v])=>[k,`${v.passed} / ${v.total}`,v.score===null?'未记录':v.score.toFixed(3)])));
  const cases=el('div'),answer=el('div','eval-answer');box.append(cases,answer);detail.replaceChildren(box);detail.scrollIntoView({behavior:'smooth',block:'start'});
  if(!r.details_available){box.append(el('p','eval-notice',r.details_error?'补充详情校验失败。原运行摘要仍可查看，请检查详情同步。':'此运行尚未补充逐题详情；可使用本机已有报告补充，无需重新评测。'),markdown(r.summary));return;}
  const toggle=el('input');toggle.type='checkbox';const l=el('label','eval-toggle');l.append(toggle,document.createTextNode('只看失败题'));cases.before(l);toggle.onchange=async()=>{state.failed=toggle.checked;state.casePage=1;await loadCases();};
  async function loadCases(){
   const t=++state.caseRequest;const q=new URLSearchParams({page:state.casePage,page_size:25,outcome:state.failed?'failed':''});const data=await api('eval/runs/'+id+'/cases?'+q);if(!live()||state.run!==id||t!==state.caseRequest)return;
   answer.replaceChildren();cases.replaceChildren(table(['编号 / 问题','结果','得分','耗时','重试','详情'],data.cases.map(c=>{const q=el('div','eval-question');q.append(el('strong','',c.test_id),el('span','',c.question||c.description));return [q,badge(outcome[c.outcome]||c.outcome,c.passed?'':'warn'),fmt(c.score),ms(c.latency_ms),fmt(c.retries),button('展开',()=>openCase(c.case_id),'text-button')];})),pager(state.casePage,data.total,25,async p=>{state.casePage=p;await loadCases();}));
  }
  async function openCase(ident){
   const t=++state.caseRequest,c=await api('eval/runs/'+id+'/cases/'+ident);if(!live()||state.run!==id||t!==state.caseRequest)return;
   answer.replaceChildren(el('h3','',c.test_id+' · '+(c.question||c.description)),el('p','muted',`引擎：${fmt(c.runtime_provider)}；模型：${fmt(c.model)}；模型置信度：${fmt(c.confidence)}；证据状态：${fmt(c.evidence_status)}`));
   if(c.error)answer.append(el('p','error',c.error));
   if(c.expected_checkpoints?.length)answer.append(el('h4','','预期检查点'),el('p','',c.expected_checkpoints.join('、')));
   const sources=(name,rows)=>{if(rows?.length)answer.append(el('h4','',name),table(['路径','起止行','标题 / 分数'],rows.map(s=>[s.path||'未记录',`${fmt(s.start_line??s.line)} – ${fmt(s.end_line)}`,s.title||fmt(s.score)])));};
   sources('预期来源',c.expected_sources);answer.append(el('h4','','实际回答'),c.answer?markdown(c.answer):el('p','muted','此题没有文本回答，请查看检索结果与断言。'));
   sources('引用',c.citations);sources('候选来源',c.sources);sources('检索命中',c.hits);
   answer.append(el('h4','','断言评分'),table(['断言','通过状态','数值得分','原因'],c.assertions.map(a=>[a.name,a.passed?'通过':'未通过',fmt(a.score),a.reason||'未记录'])));answer.scrollIntoView({behavior:'smooth',block:'start'});
  }
  await loadCases();
 }
 function renderCompareForm(rows){
  ++state.compareRequest;compare.replaceChildren(el('h2','','两次运行对比'),el('p','muted','在当前列表中选择同类运行。先选基线，再选待比较运行；缺少的题目不会计为通过。'));
  if(rows.length<2){compare.append(el('p','muted','至少需要两份同类归档。'));return;}
  const options=rows.map(r=>[r.run_id,r.run_id+' · '+r.suite]);const a=select(options),b=select(options);a.selectedIndex=1;b.selectedIndex=0;const controls=el('div','eval-toolbar'),result=el('div');
  controls.append(label('基线运行',a),label('待比较运行',b),button('开始对比',async()=>{const t=++state.compareRequest;const d=await api('eval/compare?'+new URLSearchParams({before:a.value,after:b.value}));if(!live()||t!==state.compareRequest)return;result.replaceChildren(el('p','eval-notice',d.notice));
   result.append(table(['指标','基线','待比较','变化'],Object.keys(metricName).map(k=>{const render=k.startsWith('latency')?ms:percent;const delta=d.deltas[k];return [metricName[k],render(d.before.metrics[k]),render(d.after.metrics[k]),delta===null||delta===undefined?'不作整体判断':(delta>0?'+':'')+(k.startsWith('latency')?(delta/1000).toFixed(2)+' 秒':(delta*100).toFixed(1)+' 个百分点')];})));
   if(!d.before.details_available||!d.after.details_available)result.append(el('p','eval-notice','部分运行没有逐题详情，题目差异不完整，请先补充归档。'));
   const changes={added:'新增题目',removed:'缺少题目',regression:'新增失败',recovered:'恢复通过',unchanged:'结果未变'};
   result.append(table(['题目','变化','基线得分 / 耗时','待比较得分 / 耗时'],d.changes.map(c=>[c.test_id+' '+(c.question||''),badge(changes[c.change],c.change==='regression'?'warn':''),c.before?`${fmt(c.before.score)} / ${ms(c.before.latency_ms)}`:'未包含',c.after?`${fmt(c.after.score)} / ${ms(c.after.latency_ms)}`:'未包含'])));
  }));compare.append(controls,result);
 }
 await load();
}
