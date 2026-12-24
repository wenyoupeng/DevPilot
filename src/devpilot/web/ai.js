'use strict';
let disposeAI=()=>{};

async function renderAI(root){
 disposeAI();
 const actor=session.user.username,isAdmin=session.user.role==='admin',storageKey='devpilot-chat-'+actor+'-'+currentCompany,modelKey='devpilot-model-'+actor+'-'+currentCompany,schemeKey='devpilot-scheme-'+actor+'-'+currentCompany;
 let alive=true,stream=null,conversation='',activeJob=null,pending=null,revision=0,following=true,submitting=false;
 let modelChoice='',enabledModels=[];
 let conversations=[],kind='ask';const dialogs=new Set();
 const valid=()=>alive&&session?.user?.username===actor&&currentView==='ai';
 disposeAI=()=>{alive=false;stream?.close();dialogs.forEach(d=>d.remove());};

 const announce=el('span','sr-only');announce.setAttribute('role','status');announce.setAttribute('aria-live','polite');root.append(announce);
 const layout=el('div','chat-layout'),side=el('aside','conversation-panel');side.setAttribute('aria-label','会话列表');
 const sideHead=el('div','conversation-panel-head'),newChat=button('新会话',()=>openConversation(''),'primary new-conversation');newChat.prepend(icon('plus',16));
 const searchWrap=el('div','conversation-search'),search=el('input');search.type='search';search.placeholder='搜索会话';search.setAttribute('aria-label','搜索会话');searchWrap.append(icon('search'),search);
 sideHead.append(el('h2','','我的会话'),newChat,searchWrap);
 const list=el('div','conversation-list');list.setAttribute('role','list');list.setAttribute('aria-label','按日期分组的会话');
 const sideFooter=el('div','conversation-panel-footer');sideFooter.append(icon('shield'),el('span','','仅本人可见，保留30天'));side.append(sideHead,list,sideFooter);

 const workspace=el('section','chat-workspace'),toolbar=el('header','chat-toolbar');
 const toggle=iconButton('menu','展开或收起会话列表',()=>{const open=layout.classList.toggle('sessions-open');toggle.setAttribute('aria-expanded',String(open));});toggle.classList.add('conversation-toggle');toggle.setAttribute('aria-expanded','false');
 const heading=el('div','chat-heading'),title=el('h2','','新会话'),subtitle=el('p','','从知识库中寻找依据');title.tabIndex=-1;heading.append(title,subtitle);
 const toolbarActions=el('div','chat-toolbar-actions'),service=el('span','chat-service');service.append(el('span','dot'),el('span','','正在连接'));
 toolbarActions.append(service,iconButton('plus','开始新会话',()=>openConversation('')));
 if(isAdmin){const settingsButton=iconButton('settings','LLM 网关设置',()=>navigate('models'));toolbarActions.append(settingsButton);}toolbar.append(toggle,heading,toolbarActions);
 const scrollWrap=el('div','chat-scroll-wrap'),transcript=el('div','chat-transcript');transcript.tabIndex=0;transcript.setAttribute('aria-label','对话消息');
 const latest=button('回到最新',()=>scrollBottom(true),'chat-scroll-latest');latest.prepend(icon('down',14));latest.hidden=true;scrollWrap.append(transcript,latest);

 const composer=el('section','chat-composer'),form=el('form'),error=el('p','error');error.setAttribute('role','alert');
 const composerBox=el('div','composer-box'),composerTop=el('div','composer-top'),tabs=el('div','composer-tabs');tabs.setAttribute('role','group');tabs.setAttribute('aria-label','任务类型');
 const isGuest=session.user.role==='guest';
 const tabButtons={};for(const [value,label] of (isGuest?[['ask','问答']]:[['ask','问答'],['daily','日报'],['weekly','周报']])){const b=button(label,()=>setKind(value));b.setAttribute('aria-pressed',String(value==='ask'));if(value==='ask')b.classList.add('active');tabs.append(b);tabButtons[value]=b;}
 const schemePicker=el('select','scheme-picker');schemePicker.setAttribute('aria-label','问答方案');
 for(const [v,t] of [['ask','旧方案'],['ask_agent','Agent 方案']]){const o=el('option','',t);o.value=v;schemePicker.append(o);}
 const savedScheme=storageGet(sessionStorage,schemeKey);schemePicker.value=['ask','ask_agent'].includes(savedScheme)?savedScheme:'ask';
 schemePicker.onchange=()=>storageSet(sessionStorage,schemeKey,schemePicker.value);
 schemePicker.title='旧方案：一次检索后直接回答。Agent 方案：模型自行调用 kb_search / kb_read 逐步取证，过程可见';
 composerTop.append(tabs,schemePicker,el('span','composer-label','从原文出发，保留每一处依据'));
 const question=el('textarea');question.maxLength=2000;question.rows=2;question.placeholder='向知识库提问，或继续上一轮思考…';question.required=true;question.setAttribute('aria-label','问题');
 const dates=el('div','form-grid'),start=el('input'),end=el('input');start.type=end.type='date';start.required=end.required=false;
 const today=dayKey(Date.now()/1000);start.value=end.value=today;
 const startLabel=el('label','','开始日期'),endLabel=el('label','','结束日期');startLabel.append(start);endLabel.append(end);dates.append(startLabel,endLabel);dates.hidden=true;
 const notes=el('textarea');notes.rows=2;notes.maxLength=12000;notes.placeholder='记录本期真实完成的事项、结果与待办…';notes.setAttribute('aria-label','本期实际工作记录');notes.hidden=true;
 const bottom=el('div','composer-bottom'),sendHint=el('span','composer-hint','Enter 发送，Shift+Enter 换行'),buttons=el('div','composer-buttons');
 const submit=el('button','primary send-button','发送');submit.type='submit';submit.append(icon('send'));
 const stop=button('停止',async()=>{const ident=activeJob;if(ident)await api('ai/cancel',{id:ident});},'stop-button');stop.prepend(icon('stop'));stop.hidden=true;
 const modelPicker=el('span','model-picker');modelPicker.hidden=true;
 buttons.append(stop,modelPicker,submit);bottom.append(sendHint,buttons);composerBox.append(composerTop,dates,question,notes,bottom);form.append(error,composerBox);
 composer.append(form,el('p','composer-footnote','回答请核对来源。保存至共享知识库前，始终需要你的确认。'));
 workspace.append(toolbar,scrollWrap,composer);layout.append(side,workspace);root.append(layout);

 function dayKey(stamp){return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(stamp*1000));}
 function displayTitle(value){const clean=String(value||'').replace(/^\s*#{1,6}\s*/, '').replace(/\s+/g,' ').trim();return clean||'未命名会话';}
 function shortTime(stamp){return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(stamp*1000));}
 function usableModels(){return enabledModels.filter(m=>m.status!=='missing');}
 function renderModelPicker(data){
  modelChoice='';enabledModels=data?.models||[];modelPicker.replaceChildren();
  if(data?.provider!=='magpie'||!enabledModels.length){modelPicker.hidden=true;return;}
  modelPicker.hidden=false;
  const pick=id=>{modelChoice=id;storageSet(sessionStorage,modelKey,id);};
  const remembered=storageGet(sessionStorage,modelKey)||'',usable=usableModels();
  modelChoice=usable.some(m=>m.id===remembered)?remembered:(usable.find(m=>m.id===data.default)||usable[0]||{id:''}).id;
  if(enabledModels.length===1){const only=enabledModels[0],label=el('span','model-picker-label',only.id);label.title=only.id+(only.status==='missing'?' · 模型暂未在网关注册，可能调用失败':'');modelPicker.append(label);return;}
  const select=el('select','model-picker-select');select.setAttribute('aria-label','选择模型');
  for(const m of enabledModels){const o=el('option','',m.id===data.default?m.id+'（默认）':m.id);o.value=m.id;o.title=m.id;if(m.status==='missing'){o.disabled=true;o.textContent+='（失联）';o.title+=' · 模型暂未在网关注册';}select.append(o);}
  select.value=modelChoice;select.onchange=()=>pick(select.value);modelPicker.append(select);
 }
 function setBusy(){submit.disabled=!!activeJob||submitting;stop.hidden=!activeJob;}
 function atBottom(){return transcript.scrollHeight-transcript.clientHeight-transcript.scrollTop<90;}
 function scrollBottom(force=false){if(!force&&!following)return;requestAnimationFrame(()=>{if(!valid())return;transcript.scrollTop=transcript.scrollHeight;following=true;latest.hidden=true;});}
 transcript.addEventListener('scroll',()=>{following=atBottom();latest.hidden=following;},{passive:true});
 function grow(field){const keep=following;field.style.height='auto';field.style.height=Math.min(144,Math.max(51,field.scrollHeight))+'px';if(keep)scrollBottom();}
 for(const field of [question,notes]){
  field.addEventListener('input',()=>grow(field));
  field.addEventListener('keydown',event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing&&event.keyCode!==229){event.preventDefault();if(!submit.disabled)form.requestSubmit();}});
 }
 function setKind(value){
  kind=value;Object.entries(tabButtons).forEach(([name,b])=>{b.classList.toggle('active',name===value);b.setAttribute('aria-pressed',String(name===value));});
  const report=value!=='ask';question.hidden=report;question.required=!report;dates.hidden=notes.hidden=!report;start.required=end.required=report;schemePicker.hidden=report;
  if(value==='daily')start.value=end.value=today;
  if(value==='weekly'){const monday=new Date(today+'T00:00:00Z');monday.setUTCDate(monday.getUTCDate()-((monday.getUTCDay()+6)%7));start.value=monday.toISOString().slice(0,10);end.value=today;}
  submit.firstChild.textContent=report?'生成草稿':'发送';(report?notes:question).focus();scrollBottom();
 }
 function showWelcome(){
  const welcome=el('div','chat-welcome');welcome.append(el('div','welcome-sign','D'),el('h2','','从积累中，找到下一步。'),el('p','','查阅排障经验，梳理工作的来龙去脉，或把零散记录整理成一份报告。回答会尽可能给出原文依据。'));
  const prompts=el('div','welcome-prompts');
  if(isGuest){
   const cross=currentCompany==='acme-travel'
    ?['shield','ERR_PMS_CHANNEL_DRIFT 是什么原因？','跨租户隔离 · 应被拒绝或低置信回答','ERR_PMS_CHANNEL_DRIFT 是什么原因？']
    :['shield','OrderCreditService 占扣超时怎么排查？','跨租户隔离 · 应被拒绝或低置信回答','OrderCreditService 占扣额度超时 ERR_CREDIT_LOCK_TIMEOUT 怎么排查？'];
   for(const [symbol,label,description,value] of [
    ['tools','OrderCreditService 占扣超时怎么排查？','标识符召回 · 命中真实排障经验','OrderCreditService 占扣额度超时 ERR_CREDIT_LOCK_TIMEOUT 怎么排查？'],
    cross,
    ['book','DevPilot 为什么用 clone-per-task？','自身架构 · 而不是 git worktree','DevPilot 为什么用 clone-per-task 而不是 git worktree？'],
    ['search','Milvus 三路召回如何融合？','检索架构 · Python 侧 RRF','Milvus 三路召回和 Python 侧 RRF 是怎么融合的？']
   ]){const b=button('',()=>{setKind('ask');question.value=value;grow(question);question.focus();},'welcome-prompt');const copy=el('span');copy.append(el('strong','',label),el('small','',description));b.append(icon(symbol),copy);prompts.append(b);}
   welcome.append(prompts);transcript.append(welcome);return;
  }
  for(const [symbol,label,description,value] of [
   ['tools','遇到异常，从哪里开始？','参考已有的接口与数据排障经验','知识库中有哪些接口或数据异常的排查方法？请给出原文依据。'],
   ['book','把一套方法读明白','理解业务背景，接着问题继续追问','请从知识库中找到对账相关的操作方法，并说明注意事项。'],
   ['file','整理这一周的工作','从真实记录生成待审核的周报草稿','report']
  ]){const b=button('',()=>{if(value==='report'){setKind('weekly');notes.focus();}else{setKind('ask');question.value=value;grow(question);question.focus();}},'welcome-prompt');const copy=el('span');copy.append(el('strong','',label),el('small','',description));b.append(icon(symbol),copy);prompts.append(b);}
  welcome.append(prompts);transcript.append(welcome);
 }
 function renderList(){
  list.replaceChildren();const term=search.value.trim().toLocaleLowerCase();const filtered=conversations.filter(c=>displayTitle(c.title).toLocaleLowerCase().includes(term));let previous='';
  for(const c of filtered){
   const days=Math.round((Date.parse(today)-Date.parse(dayKey(c.updated)))/86400000),group=days<=0?'今天':days===1?'昨天':days<7?'最近七天':'更早';
   if(group!==previous){list.append(el('div','conversation-group',group));previous=group;}
   const row=el('div','conversation-row'+(c.id===conversation?' selected':''));row.setAttribute('role','listitem');row.dataset.conversation=c.id;
   const select=button('',()=>openConversation(c.id),'conversation-select');select.title=displayTitle(c.title);select.setAttribute('aria-label',displayTitle(c.title));if(c.id===conversation)select.setAttribute('aria-current','true');
   select.append(el('span','conversation-title',displayTitle(c.title)),el('span','conversation-meta',shortTime(c.updated)));
   const rename=iconButton('edit','重命名会话：'+displayTitle(c.title),()=>renameConversation(c,rename));
   const remove=iconButton('trash','删除会话：'+displayTitle(c.title),()=>deleteConversation(c,remove));remove.classList.add('delete-conversation');row.append(select,rename,remove);list.append(row);
  }
  if(!filtered.length)list.append(el('p','empty',term?'没有找到匹配的会话。':'还没有会话，开始一次提问。'));
 }
 async function refreshList(){const data=await api('ai/conversations');if(!valid())return;conversations=data.conversations;renderList();const selected=conversations.find(c=>c.id===conversation);if(selected)title.textContent=displayTitle(selected.title);}
 search.addEventListener('input',renderList);

 function dialog(titleText,returnFocus){
  const d=el('dialog','chat-settings-dialog'),head=el('div','dialog-title');head.append(el('h2','',titleText),iconButton('close','关闭',()=>d.close()));d.append(head);dialogs.add(d);document.body.append(d);d.addEventListener('close',()=>{dialogs.delete(d);d.remove();if(valid()&&returnFocus?.isConnected)returnFocus.focus();},{once:true});return d;
 }
 function renameConversation(c,trigger){
  const d=dialog('会话名称',trigger),f=el('form'),label=el('label','','名称'),input=el('input'),message=el('p','error'),save=el('button','primary','保存名称');save.type='submit';input.value=c.title||'';input.maxLength=60;input.required=true;label.append(input);f.append(label,message,save);d.append(f);
  f.onsubmit=async event=>{event.preventDefault();save.disabled=true;try{await api('ai/conversations/title',{id:c.id,title:input.value});if(!valid())return;d.close();await refreshList();if(!valid())return;const row=Array.from(list.children).find(r=>r.dataset.conversation===c.id);(row?.querySelector('.icon-button')||search).focus();toast('会话名称已更新');}catch(e){message.textContent=e.message;}finally{save.disabled=false;}};d.showModal();input.focus();input.select();
 }
 function deleteConversation(c,trigger){
  const d=dialog('删除会话',trigger),name=el('p','',displayTitle(c.title)),hint=el('p','muted','删除后，此会话及问答记录将不再显示或用于追问。已保存到知识库的文档不受影响。正在生成的回答需先停止。'),message=el('p','error'),actions=el('div','actions');message.setAttribute('role','alert');
  const cancel=button('取消',()=>d.close()),confirm=button('确认删除',async()=>{
   try{await api('ai/conversations/delete',{id:c.id});if(!valid())return;d.close();if(conversation===c.id)await openConversation('');await refreshList();if(!valid())return;search.focus();toast('会话已删除');}catch(e){message.textContent=e.message;}
  },'primary danger-button');actions.append(cancel,confirm);d.append(name,hint,message,actions);d.showModal();cancel.focus();
 }
 function statusText(value){return {queued:'排队中',running:'正在整理回答',done:'已完成',failed:'未完成',cancelled:'已停止'}[value]||value;}
 function friendlyError(value){try{const x=JSON.parse(value);return (x.code||'错误')+'：'+x.message+'\n追踪编号：'+(x.job_id||'')+'\n'+(x.attempts||[]).map(a=>a.provider+' / '+a.stage+' / 第'+a.attempt+'次：'+(a.message||a.status)).join('\n');}catch{return value;}}
 function answerLabel(box,text='DevPilot'){const label=el('div','answer-label');label.append(el('span','answer-mark','D'),el('span','',text));box.append(label);}
 function renderAnswer(box,job){
  box.replaceChildren();answerLabel(box,job.kind==='ask'?'DevPilot':job.kind==='ask_agent'?'DevPilot · Agent':job.kind==='daily'?'日报草稿':'周报草稿');
  if(job.status!=='done'){
   box.append(el('pre',job.status==='failed'?'error note':'note',job.status==='failed'?friendlyError(job.error||'任务失败，请重试'):statusText(job.status)));
   if(job.status==='failed'){
    const retry=el('span','answer-actions'),payload={kind:job.kind,question:job.question,start_date:job.start_date,end_date:job.end_date,work_notes:job.work_notes};
    retry.append(button('重新执行本轮',()=>send(payload,true),'text-button'));
    const other=usableModels().find(m=>m.id!==job.model);
    if(other)retry.append(button('换个模型重试（'+other.id+'）',()=>send({...payload,model:other.id},true),'text-button'));
    box.append(retry);
   }return;
  }
  const a=job.result;box.append(markdown(a.markdown));
  const meta=el('div','answer-meta');meta.append(el('span','',(a.provider||'magpie')+' / '+a.model));
  meta.append(el('span','',a.usage?'token '+(a.usage.prompt_tokens??'?')+'+'+(a.usage.completion_tokens??'?')+'='+(a.usage.total_tokens??'?'):'token 用量未返回'));
  if(a.agent)meta.append(el('span','','Agent '+a.agent.rounds+' 轮 · 工具 '+a.agent.tool_calls+' 次 · '+({completed:'正常结束',max_rounds:'轮数用尽',max_tool_calls:'调用数用尽',timeout:'超时收尾'}[a.agent.stop_reason]||a.agent.stop_reason)));
  if(a.confidence){const chip=button('证据：'+a.confidence.label,()=>evidence.open=!evidence.open,'evidence-chip'+(a.confidence.level==='low'?' low':''));chip.prepend(icon('shield',12));meta.append(chip);}
  box.append(meta);
  const evidence=el('details','answer-details');const evidenceSummary=el('summary','',a.citations?.length?'参考资料 '+a.citations.length+' 处':'证据与待补充信息');evidence.append(evidenceSummary);
  if(a.confidence){const details=el('div','evidence-card');details.append(el('p','muted',a.confidence.meaning));for(const reason of a.confidence.reasons)details.append(el('p','',reason));evidence.append(details);}
  if(a.missing_information?.length){const missing=el('ul');a.missing_information.forEach(text=>missing.append(el('li','',text)));evidence.append(el('h4','section-gap','待补充信息'),missing);}
  if(!a.citations?.length)evidence.append(el('p','muted','没有有效原文引用。用户提供的工作记录未经独立核实。'));
  for(const c of a.citations||[]){
   const item=el('details','source-detail');item.append(el('summary','',c.path+'，第'+c.start_line+'–'+c.end_line+'行'),el('pre','note',c.excerpt||'旧记录未保存摘录'),el('small','muted','版本 SHA256：'+c.sha256));
   if(!isAdmin)item.append(button('核对当前原文',async()=>{const r=await callTool('kb_read',{path:c.path,start_line:c.start_line,line_count:Math.min(200,c.end_line-c.start_line+1)});if(!valid())return;$('.current-source',item)?.remove();item.append(el('pre','note current-source',(r.sha256===c.sha256?'版本一致':'原文已更新，请复核')+'\n'+r.content));},'text-button'));evidence.append(item);
  }box.append(evidence);
  if(a.agent?.timeline?.length){const steps=el('details','answer-details');steps.open=true;steps.append(el('summary','','Agent 执行时间线（'+a.agent.tool_calls+' 次调用 · '+a.agent.rounds+' 轮）'));steps.append(timelineTable(a.agent.timeline));box.append(steps);}
  if(a.attempts?.length){const attempts=el('details','answer-details');attempts.append(el('summary','','执行记录'),el('pre','note',a.attempts.map(x=>x.provider+' / '+x.model+' / '+x.stage+' / 第'+x.attempt+'次：'+(x.message||x.status)+(x.usage?' · token '+x.usage.total_tokens:'')).join('\n')));box.append(attempts);}
  const actions=el('div','answer-actions');actions.append(iconButton('copy','复制回答',async()=>{await navigator.clipboard.writeText(a.markdown);toast('回答已复制');}));if(!isAdmin&&!isGuest)actions.append(button('预览保存',()=>saveAnswer(job,box),'text-button'));box.append(actions);
 }
 async function saveAnswer(job,box){
  const d=dialog('整理为知识后预览'),form=el('form'),path=el('input'),content=el('textarea'),message=el('p','error');path.placeholder='项目/项目名/故障案例/BUG-日期-编号-标题.md';path.setAttribute('aria-label','目标知识路径');path.required=true;content.value=job.result.markdown;content.rows=12;content.setAttribute('aria-label','待审核知识正文');content.required=true;const preview=el('button','primary','校验并预览');preview.type='submit';form.append(el('p','guide','AI回答与报告不能直接当作已验证故障案例。请按客户端接入中的格式补齐元数据、确认根因与实际验证证据；不会自动保存。'),path,content,message,preview);d.append(form);form.onsubmit=async e=>{e.preventDefault();preview.disabled=true;try{const target=path.value,text=content.value,result=await callTool('kb_preview_save',{path:target,content:text});if(!valid())return;d.close();const section=el('div','save-preview');section.append(el('h4','','保存预览'),el('pre','note',result.diff),button('确认保存此预览',async()=>{await api('tool',{name:'kb_save',arguments:{path:target,content:text,preview_id:result.preview_id},confirmed:true});section.remove();toast('已提交收件箱，尚未推送Git');},'primary'));box.append(section);scrollBottom(true);}catch(err){message.textContent=err.message;}finally{preview.disabled=false;}};d.showModal();path.focus();
 }
 function timelineTable(steps){
 const table=el('table','timeline-table'),head=el('tr');for(const t of ['#','轮次','工具','参数','结果','耗时','摘要'])head.append(el('th','',t));table.append(head);
 for(const s of steps){const tr=el('tr',s.status!=='ok'?'bad':'');tr.append(el('td','',String(s.seq)),el('td','','第'+s.round+'轮'),el('td','',s.tool),el('td','args',JSON.stringify(s.args||{})),el('td','',{ok:'成功',error:'失败',rejected:'已拒绝'}[s.status]||s.status),el('td','',s.ms+' ms'),el('td','',s.detail||''));table.append(tr);}
 return table;
}
function appendQuestion(job){const row=el('div','chat-question'),bubble=el('div','question-bubble');if(job.kind==='daily'||job.kind==='weekly')bubble.append(el('span','question-caption',(job.kind==='daily'?'日报':'周报')+' / '+job.start_date+' 至 '+job.end_date));else if(job.kind==='ask_agent')bubble.append(el('span','question-caption','Agent 方案 · 自主调用 kb_search / kb_read'));bubble.append(document.createTextNode(job.question||job.work_notes||'整理本期工作记录'));row.append(bubble);transcript.append(row);}
 function watch(job,box){
  if(!valid())return;stream?.close();let reconnectFailures=0,probing=false;activeJob=job.job_id;setBusy();let text='';box.replaceChildren();answerLabel(box);const progress=el('div','stream-progress'),label=el('span','','正在连接');label.setAttribute('role','status');progress.append(el('span','dot'),label);const draft=el('pre','draft-text');box.append(progress,draft,el('p','stream-caption','生成中的草稿，引用待校验。'));
  const agentSteps=el('details','answer-details agent-timeline');agentSteps.open=true;agentSteps.hidden=true;const agentTable=timelineTable([]);agentSteps.append(el('summary','','Agent 执行时间线'),agentTable);box.append(agentSteps);
  const source=new EventSource('/api/admin/ai/events?id='+encodeURIComponent(job.job_id)+'&knowledge_path='+encodeURIComponent(currentCompany));stream=source;
  source.onopen=()=>{reconnectFailures=0;};
  const on=(name,fn)=>source.addEventListener(name,event=>{if(valid()&&stream===source)fn(event);});
  on('snapshot',event=>{const x=JSON.parse(event.data);reconnectFailures=0;text=x.text||'';draft.textContent=text;label.textContent=statusText(x.status);scrollBottom();});
  on('delta',event=>{text+=JSON.parse(event.data).text;draft.textContent=text;scrollBottom();});
  on('reset',()=>{text='';draft.textContent='';});
  on('stage',event=>{const x=JSON.parse(event.data);label.textContent=({magpie:'Magpie',deepseek:'DeepSeek',zhipu:'智谱',custom:'自定义 API'}[x.provider]||x.provider)+' 正在'+({select:'查阅资料',answer:'整理回答',agent:'自主检索取证',agent_finalize:'按已有证据收尾'}[x.stage]||x.stage);});
  on('agent_stage',event=>{const x=JSON.parse(event.data);label.textContent=x.exhausted?'工具预算已用尽，正在收尾':'Agent 第 '+x.round+' 轮 · 已调用工具 '+x.tool_calls+' 次';});
  on('agent_step',event=>{const x=JSON.parse(event.data);agentSteps.hidden=false;agentTable.append(timelineTable([x]).lastChild);label.textContent='调用 '+x.tool+'：'+(x.status==='ok'?'成功':'失败');scrollBottom();});
  on('agent_done',event=>{const x=JSON.parse(event.data);label.textContent='取证结束：'+({completed:'正常结束',max_rounds:'达到轮数上限',max_tool_calls:'达到调用上限',timeout:'达到时间上限'}[x.stop_reason]||x.stop_reason)+'，正在整理回答';});
  on('attempt',event=>{const x=JSON.parse(event.data);if(x.status==='failed')label.textContent=x.provider+' 未完成本次调用，正在处理';});
  on('retry',event=>{const x=JSON.parse(event.data);label.textContent=x.wait_seconds+'秒后重试';});
  on('expired',()=>{source.close();activeJob=null;setBusy();label.textContent='登录已失效，请刷新并重新登录';});
  on('unavailable',async()=>{source.close();activeJob=null;setBusy();try{await openConversation('');await refreshList();if(valid())toast('此会话已删除或过期');}catch(e){if(valid())error.textContent=e.message;}});
  on('complete',async()=>{
   source.close();try{const result=await api('ai/result?id='+job.job_id);if(!valid()||stream!==source)return;renderAnswer(box,result);announce.textContent='本轮回答已更新，可查阅正文与参考资料';scrollBottom();await refreshList();}catch(e){if(valid())error.textContent=e.message;}finally{if(valid()&&stream===source){activeJob=null;setBusy();}}
  });source.onerror=async()=>{
   if(!valid()||stream!==source||probing)return;probing=true;reconnectFailures++;
   label.textContent='连接暂时中断，正在恢复，任务不会重复提交。';
   try{const identity=await api('session');if(valid()&&stream===source&&!identity.user){source.close();session=null;showLogin();return;}}catch{}finally{probing=false;}
   if(valid()&&stream===source&&reconnectFailures>=3){source.close();label.textContent='暂时无法恢复连接，任务仍保留在服务器。';box.append(button('重新连接回答',()=>watch(job,box),'text-button'));}
  };
 }
 async function openConversation(id){
  const focusChat=layout.classList.contains('sessions-open'),current=++revision;stream?.close();stream=null;if(id!==conversation)pending=null;conversation=id;storageSet(sessionStorage,storageKey,id);activeJob=null;setBusy();following=true;latest.hidden=true;error.textContent='';transcript.replaceChildren();layout.classList.remove('sessions-open');toggle.setAttribute('aria-expanded','false');
  title.textContent=displayTitle(conversations.find(c=>c.id===id)?.title||'新会话');subtitle.textContent=id?'正在加载历史记录':'从知识库中寻找依据';renderList();announce.textContent=id?'已切换会话':'已开始新会话';if(focusChat)title.focus();
  if(id){
   try{const data=await api('ai/history?id='+encodeURIComponent(id));if(!valid()||current!==revision)return;title.textContent=displayTitle(data.title);subtitle.textContent=data.messages.length+'轮记录，继续追问即可';
    for(const job of data.messages){appendQuestion(job);const box=el('section','chat-answer');transcript.append(box);if(['running','queued'].includes(job.status))watch(job,box);else renderAnswer(box,job);}scrollBottom(true);
   }catch(e){if(!valid()||current!==revision)return;error.textContent=e.message;conversation='';storageRemove(sessionStorage,storageKey);title.textContent='新会话';showWelcome();}
  }else{showWelcome();transcript.scrollTop=0;}
 }
 async function send(payload,retry=false){
  if(activeJob||submitting)return;submitting=true;setBusy();error.textContent='';const requestConversation=conversation,requestRevision=revision;
  const identity=JSON.stringify([requestConversation,payload]);if(!pending||retry||pending.identity!==identity)pending={id:crypto.randomUUID(),identity,payload};
  try{
   const job=await api('ai/jobs',{...pending.payload,conversation_id:requestConversation,request_id:pending.id});if(!valid())return;pending=null;
   if(requestRevision!==revision){await refreshList();return;}
   if(question.value===payload.question)question.value='';if(notes.value===payload.work_notes)notes.value='';question.style.height='';notes.style.height='';
   await refreshList();if(!valid()||requestRevision!==revision)return;
   conversation=job.conversation_id;storageSet(sessionStorage,storageKey,conversation);await openConversation(conversation);
  }catch(e){if(valid())error.textContent=e.message+'。如因网络中断，再次发送同样内容会复用请求编号。';}
  finally{submitting=false;if(valid())setBusy();}
 }
 form.onsubmit=event=>{event.preventDefault();const payload={kind:kind==='ask'?schemePicker.value:kind,question:kind==='ask'?question.value:'',start_date:kind==='ask'?'':start.value,end_date:kind==='ask'?'':end.value,work_notes:kind==='ask'?'':notes.value};if(modelChoice)payload.model=modelChoice;send(payload);};
 try{renderModelPicker(await api('ai/enabled-models'));}catch{}if(!valid())return;
 try{await refreshList();if(!valid())return;const status=await api('ai/jobs');if(!valid())return;service.lastChild.textContent=status.worker.online?'服务在线':'服务未就绪';service.title=status.worker.online?'AI 任务服务运行正常':'请稍后重试或联系管理员';const saved=storageGet(sessionStorage,storageKey)||'';await openConversation(conversations.some(c=>c.id===saved)?saved:'');}catch(e){if(valid())error.textContent=e.message;}
}
