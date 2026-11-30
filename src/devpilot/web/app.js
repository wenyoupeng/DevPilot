'use strict';
const $ = (selector, root=document) => root.querySelector(selector);
const el = (tag, cls, text) => { const node=document.createElement(tag); if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node; };
let currentCompany='';
const NAV_CATEGORIES=[
 {id:'knowledge',label:'知识检索',short:'检索',icon:'search'},
 {id:'create',label:'内容与技能',short:'创作',icon:'edit'},
 {id:'service',label:'AI 基础服务',short:'服务',icon:'grid'},
 {id:'ops',label:'运营与组织',short:'组织',icon:'users'},
];
const NAV_ITEMS=[
 {id:'ai',view:'ai',cat:'knowledge',label:'知识问答',icon:'chat',kw:['问答','ask','chat','提问'],fav:true},
 {id:'library',view:'library',cat:'knowledge',label:'知识文档',icon:'book',kw:['文档','知识库','library','docs','目录'],fav:true},
 {id:'glossary',view:'glossary',cat:'knowledge',label:'名词速查',icon:'file',kw:['名词','术语','glossary','对照'],fav:true},
 {id:'reviews',kind:'link',cat:'knowledge',label:'知识审核',icon:'check',kw:['审核','review','建议','修改建议'],roles:['owner'],fav:true,href:c=>'/admin/reviews?knowledge_path='+encodeURIComponent(c)},
 {id:'retrieval',view:'retrieval',cat:'knowledge',label:'检索配置',icon:'search',kw:['检索','索引','retrieval','打分'],fav:true},
 {id:'prompts',view:'prompts',cat:'create',label:'Prompt 广场',icon:'chat',kw:['提示词','prompt','广场'],fav:true},
 {id:'skills',view:'skills',cat:'create',label:'Skills',icon:'book',kw:['技能','skill','技能库','公司技能'],fav:true},
 {id:'skill-factory',view:'skill-factory',cat:'create',label:'Skill Factory',icon:'tools',kw:['技能工厂','factory','工厂','制作技能'],fav:true},
  {id:'employees',view:'employees',cat:'create',label:'数字工作室',icon:'users',kw:['员工','数字工作室','研发组','employee'],fav:true},
 {id:'overview',view:'overview',cat:'service',label:'服务概览',icon:'grid',kw:['概览','状态','overview','运行'],fav:true},
 {id:'eval',view:'eval',cat:'service',label:'评测结果',icon:'check',kw:['评测','eval','指标','通过率'],fav:true},
 {id:'models',view:'models',cat:'service',label:'模型配置',icon:'settings',kw:['模型','model','配置','引擎'],fav:true},
 {id:'proxy',view:'proxy',cat:'service',label:'代理线路',icon:'link',kw:['代理','proxy','线路','订阅'],fav:true},
 {id:'tools',view:'tools',cat:'service',label:'工具目录',icon:'tools',kw:['工具','tool','mcp','测试'],fav:true},
 {id:'connection',view:'connection',cat:'service',label:'客户端接入',icon:'link',kw:['接入','客户端','client','codex','cursor','安装'],fav:true},
 {id:'events',view:'events',cat:'ops',label:'调用记录',icon:'clock',kw:['记录','调用','events','日志','检索明细'],fav:true},
 {id:'todos',view:'todos',cat:'ops',label:'我的待办',icon:'check',kw:['待办','todo','任务','想法'],fav:true},
 {id:'users',view:'users',cat:'ops',label:'账号与公司',icon:'users',kw:['账号','公司','成员','users','key'],fav:true},
 {id:'settings',view:'settings',cat:'account',label:'账号设置',icon:'settings',kw:['设置','密码','settings','mcp','key'],fav:true},
];
const NAV_VIEWS=new Set([...NAV_ITEMS.map(i=>i.view).filter(Boolean),'rd','rd-settings']);
let session=null, overview=null, currentView=NAV_VIEWS.has(new URLSearchParams(location.search).get('view'))?new URLSearchParams(location.search).get('view'):(NAV_VIEWS.has(storageGet(sessionStorage,'devpilot-view'))?storageGet(sessionStorage,'devpilot-view'):'overview'), busy=false, navigationEpoch=0;
let navLastUrl=location.href||'';
const labels={prompts:['Prompt 广场','公共、公司与私有提示词，直接修改、一键复制。'],todos:['我的待办','先记下想法，再逐步推进。'],skills:['Skills','把可复用的方法，发布为有版本的公司技能。'],'skill-factory':['Skill Factory','与 AI 制作技能，检查文件变化，再交付给本地执行。'],employees:['数字工作室','点一位同事，给他派活、看进度或调整配置。'],models:['模型配置','统一选择知识问答与评测使用的引擎和模型。'],retrieval:['检索配置','调整各公司知识检索的模式与打分参数。'],proxy:['代理线路','查看服务器线路状态、延迟和订阅。'],eval:['评测结果','从指标变化，找到值得核对的每一道题。'],ai:['知识问答','让经验成为依据，让记录成为方法。'],overview:['服务概览','你的知识服务运行状态，一目了然。'],tools:['工具目录与测试','查看 MCP 能力，直接验证每个工具的返回结果。'],library:['知识库','浏览当前公司知识库中的经验与文档。'],glossary:['名词速查','检索与知识库术语的大白话对照，以及它们在项目里的落点。'],events:['调用记录','查看调用结果和本人的检索明细。'],users:['账号与公司','管理账号、公司访问和 MCP 专用 Key。'],connection:['客户端接入','将知识服务接入你的 Codex、Cursor 等客户端。'],settings:['账号设置','管理当前账号的登录密码。']};
const RD_PAGE_LABEL=['研发组','按项目管理员工、任务、检查与交付状态。'];
const toolTitles={kb_list:'浏览知识库',kb_resolve_project:'定位项目',kb_search:'检索知识',kb_read:'读取文档',kb_preview_save:'预览知识记录',kb_confirm_save:'确认提交知识',kb_save:'提交新知识',kb_propose_update:'提交修改建议',kb_sync_status:'查看同步状态',kb_ai_ask:'知识问答',kb_ai_report:'生成报告',kb_ai_result:'查看问答结果'};
const toolTitle=name=>toolTitles[name]||name;
const descriptions={kb_ai_ask:'使用已配置的模型理解问题、选择资料并回答',kb_ai_report:'基于本期真实记录整理日报或周报草稿',kb_ai_result:'查看 AI 任务进度和结果',kb_list:'浏览 Markdown 文档与文件夹',kb_search:'按关键词检索文档和内容',kb_read:'读取文档片段与版本指纹',kb_preview_save:'预览文档内容，不执行写入',kb_save:'提交新文档到收件箱',kb_propose_update:'为已有文档提交独立修改建议',kb_sync_status:'查看知识库同步与镜像状态'};
function toast(text){const t=$('#toast');t.textContent=text;t.hidden=false;setTimeout(()=>t.hidden=true,3200);}
async function api(path,body){const options={credentials:'same-origin',headers:{'X-Knowledge-Path':encodeURIComponent(currentCompany)}};if(body!==undefined){options.method='POST';options.headers={...options.headers,'Content-Type':'application/json','X-CSRF-Token':session?.csrf||''};options.body=JSON.stringify(body);}const response=await fetch('/api/admin/'+path,options);let data;try{data=await response.json();}catch{throw Error('服务暂时不可用，请稍后再试');}if(session?.user?.role==='guest'&&path==='ai/jobs')guestBannerRefresh();if(!response.ok){if(response.status===401&&path!=='login'&&path!=='guest/login'){session=null;showLogin();}throw Error(data.error||'请求失败');}return data;}
function button(text,fn,cls='secondary'){const n=el('button',cls,text);n.type='button';n.onclick=async()=>{if(n.disabled)return;n.disabled=true;try{await fn();}catch(e){toast(e.message);}finally{n.disabled=false;}};return n;}
function badge(text,style=''){return el('span','badge '+style,text);}
function card(title){const c=el('section','card');const top=el('div','card-title');top.append(el('h2','',title));c.append(top);return c;}
function timeText(stamp){return stamp?new Date(stamp*1000).toLocaleString('zh-CN',{hour12:false}):'—';}
function table(headings,rows,cls){const wrap=el('div','table-wrap'),t=el('table',cls||''),head=el('thead'),tr=el('tr');headings.forEach(x=>tr.append(el('th','',x)));head.append(tr);t.append(head);const body=el('tbody');rows.forEach(row=>{const r=el('tr');row.forEach(x=>{const d=el('td');d.append(x instanceof Node?x:document.createTextNode(String(x)));r.append(d);});body.append(r);});t.append(body);wrap.append(t);if(!rows.length)wrap.append(el('div','empty','还没有记录，工具调用后会在这里显示。'));return wrap;}
function showLogin(){disposeAI();disposeSkills();disposeContent();if(typeof disposeRD==='function')disposeRD();$('#guest-banner')?.remove();currentCompany='';document.body.classList.remove('nav-open','nav-pop','nav-collapsed');if(typeof navReset==='function')navReset();$('#dashboard').hidden=true;$('#login').hidden=false;$('#password').value='';}
function allowedViews(){
 if(session.user.role==='guest')return ['ai','library','employees'];
 const all=Object.keys(labels).filter(x=>x!=='rd');
 let views=session.user.role==='admin'?['overview','users','models','retrieval','proxy','events','settings','prompts','todos','glossary','ai']:session.user.role==='owner'?all.filter(x=>!['models','proxy','retrieval','todos'].includes(x)):all.filter(x=>!['models','proxy','retrieval','users','eval','todos'].includes(x));
 if(session.user.role==='owner'&&(session.user.company||currentCompany)==='personal')views.push('rd','rd-settings');
 return views;
}
function guestBannerRefresh(){const b=$('#guest-banner');if(!b||!session||session.user.role!=='guest')return;api('guest/status').then(data=>{const n=$('#guest-remaining');if(n&&data.guest)n.textContent=String(data.guest.remaining);}).catch(()=>{});}
function guestBannerEnsure(){
 if(!session||session.user.role!=='guest')return;
 let b=$('#guest-banner');
 if(b)b.remove();
 b=el('div','guest-banner');b.id='guest-banner';
 const text=el('span','guest-banner-text');text.append(document.createTextNode('访客模式 · '+(session.user.company||'')+' · 今日剩余提问 '),el('strong',''),document.createTextNode(' 次'));
 text.querySelector('strong').id='guest-remaining';
 const switcher=el('button','text-button','切换公司');switcher.type='button';
 switcher.onclick=async()=>{const companies=session.guest?.companies||['acme-travel','acme-hotel'];const other=companies.find(x=>x!==session.user.company)||companies[0];try{const data=await api('guest/login',{company:other});session={...session,...data};await enter();toast('已切换到 '+data.user.company);}catch(e){toast(e.message);}};
 const quit=el('button','text-button','退出');quit.type='button';
 quit.onclick=async()=>{try{await api('logout',{});}finally{session=null;showLogin();}};
 b.append(text,switcher,quit);
 const topbar=$('.topbar');if(topbar)topbar.after(b);else $('.main-wrap').prepend(b);
 guestBannerRefresh();
}
async function enter(){
 currentCompany='';
 const roster=await api('companies'),platform=session.user.role==='admin';
 currentCompany=platform?'':session.user.company;
 if(!platform&&!currentCompany)throw Error('账号尚未完成公司绑定，请联系管理员');
 let select=$('#company-select');if(select)select.remove();
 if(platform){
  select=el('select');select.id='company-select';select.setAttribute('aria-label','配置目标公司');
  for(const c of roster.all_companies){const o=el('option','',c.name);o.value=c.name;select.append(o);}
  currentCompany=select.value;select.onchange=()=>{currentCompany=select.value;if(typeof disposeRD==='function')disposeRD();if(typeof navOnCompanyChange==='function')navOnCompanyChange();if(['models','retrieval','ai'].includes(currentView))navigate(currentView,{mode:'replace'});};$('.topbar').prepend(select);
 }
 const allowed=allowedViews();if(!allowed.includes(currentView))currentView=platform?'overview':'ai';
 $('.avatar').textContent=session.user.username.slice(0,1).toUpperCase();$('#login').hidden=true;$('#dashboard').hidden=false;$('#identity').textContent=session.user.username;
 if(typeof navBuild==='function')navBuild();
 if(session.user.role==='guest')guestBannerEnsure();else $('#guest-banner')?.remove();
 await navigate(currentView,{mode:'replace'});
}
async function loadOverview(){overview=await api('overview');$('#updated').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});}
async function navigate(view,opts={}){
 if(!allowedViews().includes(view))return false;
 if(!skillMayLeave())return false;
 const urlParams=new URLSearchParams(location.search);urlParams.set('view',view);if(!['skills','skill-factory'].includes(view)){urlParams.delete('skill');urlParams.delete('draft');urlParams.delete('version');}
 if(opts.mode==='pop'){}else if(opts.mode==='replace')history.replaceState(null,'','/admin/?'+urlParams);else history.pushState(null,'','/admin/?'+urlParams);
 navLastUrl=location.href;
 disposeAI();disposeSkills();disposeContent();if(typeof disposeRD==='function')disposeRD();const epoch=++navigationEpoch;currentView=view;$('#workspace-company').textContent=currentCompany;$('#company-icon').textContent=currentCompany.slice(0,1);$('#company-footer').textContent='DevPilot · '+currentCompany+'知识库';storageSet(sessionStorage,'devpilot-view',view);document.body.classList.remove('nav-open');$('#mobile-nav').setAttribute('aria-expanded','false');$('main').classList.toggle('chat-page',view==='ai');
 const displayCompany=session.user.role==='admin'?'平台管理':currentCompany;
 $('#workspace-company').textContent=displayCompany;$('#company-icon').textContent=displayCompany.slice(0,1);$('#company-select')?.toggleAttribute('hidden',!['models','retrieval','ai'].includes(view));
  const [title,description]=view==='rd'?RD_PAGE_LABEL:view==='rd-settings'?['平台配置','设置研发组的执行范围与运行参数。']:labels[view];$('#breadcrumb').textContent=title;$('#page-title').textContent=title;$('#page-description').textContent=view==='library'?'浏览'+currentCompany+'知识库中的经验与文档。':description;$('.workspace>div').firstChild.textContent=displayCompany;$('.workspace-icon').textContent=displayCompany.slice(0,1);$('.main-footer>span').textContent='DevPilot · '+displayCompany;
  const navCat=['rd','rd-settings'].includes(view)?'create':NAV_ITEMS.find(i=>i.view===view)?.cat||'';$('#breadcrumb-cat').textContent=NAV_CATEGORIES.find(c=>c.id===navCat)?.label||(navCat?'账号':'工作空间');
 if(typeof navOnNavigate==='function')navOnNavigate(view);
 const activeNavView=['rd','rd-settings'].includes(view)?'employees':view;document.querySelectorAll('[data-view]').forEach(n=>{n.classList.toggle('active',n.dataset.view===activeNavView);if(n.dataset.view===activeNavView)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');});
 $('#global-error').textContent='';const content=$('#content');content.replaceChildren(el('div','empty','正在加载…'));
 try{if(session.user.role!=='guest')await loadOverview();if(epoch!==navigationEpoch||!session)return;content.replaceChildren();await ({prompts:renderPrompts,todos:renderTodos,skills:renderSkills,'skill-factory':renderSkillFactory,employees:renderDigitalStudio,rd:renderRD,'rd-settings':renderRDSettings,models:renderModels,retrieval:renderRetrieval,glossary:renderGlossary,proxy:renderProxy,eval:renderEval,overview:renderOverview,ai:renderAI,tools:renderTools,library:renderLibrary,events:renderEvents,users:renderUsers,connection:renderConnection,settings:renderSettings}[view])(content);}
 catch(e){if(epoch===navigationEpoch){disposeAI();disposeSkills();disposeContent();if(typeof disposeRD==='function')disposeRD();$('#global-error').textContent=e.message;content.replaceChildren();}}
}
function eventsTable(events){return table(['工具 / 操作','账号','结果','耗时','时间'],events.map(r=>[toolTitles[r.action]?toolTitle(r.action):({ai_submitted:'提交 AI 任务',login:'账号登录',password_changed:'修改密码',user_created:'创建账号',user_disabled:'停用账号',user_enabled:'启用账号',user_role_changed:'修改权限',user_password_reset:'重置账号密码'}[r.action]||r.action),r.actor,badge(r.ok?'成功':'失败',r.ok?'':'warn'),r.duration_ms+' ms',timeText(r.at)]),'departures');}
function renderOverview(root){if(overview.platform){const c=card('平台运行概览');c.append(el('p','',String(overview.companies)+' 家公司 · '+String(overview.accounts)+' 个账号'),el('p','muted','平台管理员负责配置与运行维护。公司业务请使用独立公司账号。'),eventsTable(overview.events.slice(0,10)));root.append(c);return;}const calls=overview.statistics.filter(r=>r.action.startsWith('kb_'));const success=calls.filter(r=>r.ok).length;const library=overview.status.library||{};const noteCount=library.notes??library.exported_notes??library.exported??library.note_count;const stats=el('div','stats');[['MCP 服务','1','知识库 · Streamable HTTP','link'],['可用工具',String(overview.tools.length),'查询、读取与协作文档','tools'],['知识文档',noteCount===undefined?'—':String(noteCount),'来自最近一次知识库镜像','book'],['近 7 天调用',String(calls.length),calls.length?'成功率 '+Math.round(success/calls.length*100)+'%':'工具调用后自动记录','clock']].forEach(([label,value,sub,symbol])=>{const c=el('div','stat');const sym=el('span','stat-symbol');sym.append(icon(symbol,20));c.append(el('div','stat-label',label),el('strong','',value),el('small','',sub),sym);stats.append(c);});root.append(stats);const cols=el('div','columns'),service=card('服务状态');$('.card-title',service).append(badge('● 在线'));service.append(el('div','service-name',currentCompany+'知识库'),el('div','service-description','知识检索与文档协作 · 账号绑定 Key 验证'));const endpoint=el('div','endpoint');endpoint.append(el('code','',overview.endpoint),button('复制',()=>navigator.clipboard.writeText(overview.endpoint).then(()=>toast('已复制连接地址')),'text-button'));service.append(endpoint);[['验证方式','MCP：Bearer Key · 网页：账号密码'],['账号数据','SQLite · 密码和Key仅存哈希'],['知识库刷新',overview.status.snapshot_stale?'状态快照待更新':'状态快照正常'],['当前权限',session.user.role==='admin'?'管理员':'普通账号']].forEach(([a,b])=>{const r=el('div','detail-row');r.append(el('span','',a),el('span','',b));service.append(r);});const chart=card('最近 7 天调用趋势');$('.card-title',chart).append(el('span','muted',calls.length+' 次调用'));const bars=el('div','chart');const days=Array.from({length:7},(_,i)=>{const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-6+i);return {date:d,count:calls.filter(x=>new Date(x.at*1000).toDateString()===d.toDateString()).length};});const max=Math.max(1,...days.map(x=>x.count));days.forEach(d=>{const c=el('div','chart-column'),b=el('div','chart-bar');b.style.height=(d.count/max*90+2)+'px';c.append(el('span','',d.count),b,el('small','',(d.date.getMonth()+1)+'/'+d.date.getDate()));bars.append(c);});chart.append(bars,el('p','chart-caption','仅统计实际工具调用；登录与页面刷新不计入。'));cols.append(service,chart);root.append(cols);const recent=card('最近活动');$('.card-title',recent).append(button('查看全部',()=>navigate('events'),'text-button'));recent.append(eventsTable(overview.events.slice(0,5)));root.append(recent);}
function renderTools(root){const grid=el('div','tool-grid');overview.tools.forEach(t=>{const c=card('');$('.card-title',c).remove();c.classList.add('tool-card');c.append(badge(t.write?'写入 · 需确认':'只读',t.write?'warn':''),el('h3','tool-title',toolTitle(t.name)),el('p','',descriptions[t.name]),button('打开工具',()=>showTool(root,t),'text-button'));grid.append(c);});root.append(grid);}
function showTool(root,tool){$('.tool-detail',root)?.remove();const c=card('测试 '+toolTitle(tool.name));c.classList.add('tool-detail');const form=el('form'),fields=el('div','form-grid');tool.parameters.forEach(p=>{const l=el('label','',p.name+(p.required?' *':''));let input=el(p.name==='content'?'textarea':'input');input.name=p.name;input.required=p.required;if(p.type==='integer'){input.type='number';input.step='1';}if(p.default!==null)input.value=p.default;l.append(input);fields.append(l);});form.append(fields);const output=el('pre','result');output.hidden=true;const submit=el('button','primary',tool.write?'确认并提交':'执行测试');submit.type='submit';const a=el('div','actions');a.append(submit);form.append(a);if(tool.write)form.append(el('p','guide','提交只会创建新文档或独立修改建议，原文不会被覆盖。请先用预览工具检查内容。'));form.onsubmit=async e=>{e.preventDefault();if(tool.write&&!confirm('确认将这份内容提交到知识库收件箱？'))return;const args={};tool.parameters.forEach(p=>{const value=form.elements[p.name].value;if(value!==''||p.type==='string')args[p.name]=p.type==='integer'?Number(value):value;});submit.disabled=true;try{const r=await api('tool',{name:tool.name,arguments:args,confirmed:tool.write});output.textContent=JSON.stringify(r.result,null,2);}catch(error){output.textContent=error.message;}finally{output.hidden=false;submit.disabled=false;}};c.append(form,output);root.append(c);c.scrollIntoView({behavior:'smooth',block:'start'});}
async function callTool(name,args){return (await api('tool',{name,arguments:args})).result;}
async function renderLibrary(root){const layout=el('div','library-layout'),browse=card('文档目录'),preview=card('文档预览');const search=el('form','search-row'),input=el('input');input.placeholder='搜索知识库';input.setAttribute('aria-label','搜索知识库');const go=el('button','secondary','搜索');go.type='submit';search.append(input,go);const path=el('div','muted',currentCompany),files=el('div','file-list');browse.append(search,path,files);preview.append(el('p','muted','选择左侧文档，查看内容与来源。'));layout.append(browse,preview);root.append(layout);async function read(name){const data=await callTool('kb_read',{path:name,start_line:1,line_count:200});preview.replaceChildren(el('h2','note-heading',name),el('p','muted','文档前200行，保留原文内容'),markdown(data.content??data.text??JSON.stringify(data,null,2)));}
async function list(directory=''){const data=await callTool('kb_list',{directory,limit:100,offset:0});path.textContent=currentCompany+(directory?'/'+directory:'');files.replaceChildren();if(directory)files.append(button('↑ 返回上一级',()=>list(directory.split('/').slice(0,-1).join('/')),'text-button'));const entries=data.entries||data.items||[];entries.forEach(x=>{const folder=x.kind==='directory';const name=x.path??(directory?directory+'/':'')+x.name;files.append(button((folder?'文件夹 / ':'')+(x.name||name.split('/').pop()),()=>folder?list(name):read(name),'file-item'));});if(data.truncated||data.next_offset!==null)files.append(el('p','muted','当前显示部分条目，可通过搜索定位文档。'));if(!entries.length)files.append(el('p','empty','此目录暂无文档。'));}
search.onsubmit=async e=>{e.preventDefault();go.disabled=true;try{if(!input.value.trim())return await list();const data=await callTool('kb_search',{query:input.value.trim(),limit:20});files.replaceChildren();(data.results||data.matches||[]).forEach(x=>{const b=button(x.path,()=>read(x.path),'file-item');b.append(el('small','',(x.excerpt||x.text||'').slice(0,100)));files.append(b);});if(!files.children.length)files.append(el('p','empty','没有找到匹配文档。'));}catch(e){toast(e.message);}finally{go.disabled=false;}};await list();}
async function renderEvents(root){if(overview.platform){const c=card('最近 50 条活动');c.append(eventsTable(overview.events));root.append(c);return;}const searches=overview.search_statistics.filter(r=>r.action==='kb_search'&&r.ok&&r.search_matches!==null&&r.search_matches!==undefined),hits=searches.filter(r=>r.search_matches>0).length;const summary=card('本人近 7 天检索有结果率');summary.append(el('p','',searches.length?Math.round(hits/searches.length*100)+'%（'+hits+' / '+searches.length+' 次）':'暂无可统计的检索记录'),el('p','guide','仅统计 MCP 成功且检索完整的请求；有结果不代表结果相关或完整召回。'));const c=card('最近 50 条活动');c.append(eventsTable(overview.events));const detail=card('本人最近检索明细'),data=await api('search-details');for(const row of data.records){const d=el('details');d.append(el('summary','',timeText(row.at)));const pre=el('pre','result'),statuses={contains_sensitive_data:'检测到疑似凭据，明细未保存',too_large:'明细超过 128 KiB，未保存',response_unavailable:'无法解析 MCP 响应，未保存返回值'};pre.textContent=row.result?.recording_status?statuses[row.result.recording_status]||row.result.recording_status:JSON.stringify({请求参数:row.arguments,返回值:row.result},null,2);d.append(pre);detail.append(d);}if(!data.records.length)detail.append(el('p','empty','暂无检索明细。'));root.append(summary,detail,c,el('p','guide','操作记录和检索明细各保留最近 5,000 条，页面显示本人最近 50 条；包含疑似凭据或超过 128 KiB 时只记录状态。'));}
function showReset(user){const d=el('dialog','account-reset-dialog'),f=el('form');f.append(el('h2','','重置 '+user.username+' 的密码'));const l=el('label','','新密码'),i=el('input');i.type='password';i.minLength=12;i.maxLength=128;i.required=true;i.autocomplete='new-password';l.append(i);const err=el('p','error'),s=el('button','primary','保存新密码');s.type='submit';const footer=el('div','account-dialog-footer');footer.append(button('取消',()=>d.close(),'secondary'),s);f.append(l,err,footer);f.onsubmit=async e=>{e.preventDefault();s.disabled=true;try{await api('users/password',{id:user.id,password:i.value});i.value='';d.close();toast('密码已重置，该账号需重新登录');}catch(e){err.textContent=e.message;}finally{s.disabled=false;}};d.append(f);d.onclose=()=>d.remove();document.body.append(d);d.showModal();}
function renderSettings(root){const c=card('修改登录密码');c.classList.add('settings-card');c.append(el('p','muted','当前账号：'+session.user.username));const f=el('form');[['current','当前密码','current-password'],['password','新密码','new-password'],['repeat','确认新密码','new-password']].forEach(([name,title,autocomplete])=>{const l=el('label','',title),i=el('input');i.name=name;i.type='password';i.autocomplete=autocomplete;i.required=true;i.maxLength=128;if(name!=='current')i.minLength=12;l.append(i);f.append(l);});const err=el('p','error'),b=el('button','primary','更新密码');b.type='submit';f.append(err,b);f.onsubmit=async e=>{e.preventDefault();if(f.password.value!==f.repeat.value){err.textContent='两次新密码不一致';return;}b.disabled=true;try{await api('password',{current:f.current.value,password:f.password.value});f.reset();session=null;showLogin();toast('密码已更新，请重新登录');}catch(e){err.textContent=e.message;}finally{b.disabled=false;}};c.append(f,el('p','guide','更新后，后台登录会话失效。MCP Key 独立管理；疑似泄漏时请在 Key 管理中撤销。'));if(session.user.role!=='admin')c.append(button('管理我的 MCP Key',()=>showKeys(session.user),'secondary'));root.append(c);}
$('#login-form').onsubmit=async e=>{e.preventDefault();const b=$('button',e.target);b.disabled=true;$('#login-error').textContent='';try{const password=$('#password').value;$('#password').value='';session=await api('login',{username:$('#username').value,password});await enter();}catch(error){$('#login-error').textContent=error.message;}finally{b.disabled=false;}};
$('#logout').onclick=async()=>{disposeAI();disposeSkills();disposeContent();if(typeof disposeRD==='function')disposeRD();try{await api('logout',{});}finally{session=null;showLogin();}};
$('#refresh').onclick=()=>navigate(currentView,{mode:'replace'});
$('#close-dialog').onclick=()=>$('#account-dialog').close();
$('#cancel-account').onclick=()=>$('#account-dialog').close();
$('#account-form').onsubmit=async e=>{e.preventDefault();const f=e.target,b=$('button[type=submit]',f);b.disabled=true;try{await api('users',{username:f.username.value,password:f.password.value,role:f.elements.namedItem('role').value,company:f.elements.namedItem('role').value==='admin'?null:f.elements.namedItem('company').value});f.reset();$('#account-dialog').close();toast('账号已创建');await navigate('users');}catch(error){$('#account-error').textContent=error.message;}finally{b.disabled=false;}};
$('#guest-login').onclick=async()=>{const b=$('#guest-login');b.disabled=true;$('#login-error').textContent='';try{session=await api('guest/login',{company:$('#guest-company').value});await enter();}catch(error){$('#login-error').textContent=error.message;}finally{b.disabled=false;}};
api('session').then(async data=>{if(data.user){session=data;await enter();}else{showLogin();if(data.guest_mode)$('#guest-entry').hidden=false;if(!data.configured)$('#login-error').textContent='管理员账号尚未初始化，请先完成服务器部署。';}}).catch(error=>{showLogin();$('#login-error').textContent=error.message;});

// Stable geometry, no font-dependent decorative glyphs.
document.querySelectorAll('[data-icon]').forEach(node=>node.append(icon(node.dataset.icon,18)));
$('#mobile-nav').onclick=()=>{const open=document.body.classList.toggle('nav-open');$('#mobile-nav').setAttribute('aria-expanded',String(open));};
$('#nav-backdrop').onclick=()=>{document.body.classList.remove('nav-open');$('#mobile-nav').setAttribute('aria-expanded','false');};
document.addEventListener('keydown',event=>{if(event.key==='Escape'){document.body.classList.remove('nav-open');$('#mobile-nav').setAttribute('aria-expanded','false');}});
const clock=()=>{const n=new Date(),p=x=>String(x).padStart(2,'0');$('#board-clock').textContent=p(n.getHours())+':'+p(n.getMinutes())+':'+p(n.getSeconds());};clock();setInterval(clock,1000);

