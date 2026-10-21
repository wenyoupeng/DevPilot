'use strict';
let disposeAI=()=>{};
async function renderAI(root){
 disposeAI();let stream=null,alive=true,conversation='',activeJob=null,pending=null;
 const storageKey='wen-chat-'+session.user.username;
 disposeAI=()=>{alive=false;stream?.close();};
 const layout=el('div','chat-layout'),side=card('我的会话'),main=el('div'),transcript=card('持续问答'),composer=card('提问与报告');
 const list=el('div','chat-list'),status=el('p','muted','正在检查服务…'),error=el('p','error');
 side.append(button('+ 新会话',()=>openConversation(''),'primary'),el('p','muted','仅本人可见 · 保留30天'),list);transcript.append(el('p','empty','提出问题，或选择会话继续。'));
 const form=el('form'),kind=el('select');[['ask','知识库问答'],['daily','日报草稿'],['weekly','周报草稿']].forEach(([value,text])=>{const o=el('option','',text);o.value=value;kind.append(o);});
 const question=el('textarea');question.maxLength=2000;question.placeholder='输入问题，也可以接着上一轮追问…';question.setAttribute('aria-label','问题');question.required=true;
 const dates=el('div','form-grid'),start=el('input'),end=el('input');start.type=end.type='date';start.setAttribute('aria-label','开始日期');end.setAttribute('aria-label','结束日期');const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());start.value=end.value=today;
 const l1=el('label','','开始日期'),l2=el('label','','结束日期');l1.append(start);l2.append(end);dates.append(l1,l2);dates.hidden=true;
 const notes=el('textarea');notes.maxLength=12000;notes.placeholder='本期实际工作记录：完成事项、结果、问题和下一步计划。';notes.setAttribute('aria-label','工作记录');notes.hidden=true;
 const actions=el('div','actions'),submit=el('button','primary','发送'),stop=button('停止生成',async()=>{if(activeJob)await api('ai/cancel',{id:activeJob});});submit.type='submit';stop.hidden=true;actions.append(submit,stop);form.append(kind,question,dates,notes,error,actions);
 composer.append(form,status,el('p','guide','按语义检索原文 · Codex 优先，失败转交 Devin · 草稿不会自动保存。历史最多12轮／32000字符，超过部分会截断。'));main.append(transcript,composer);layout.append(side,main);root.append(layout);
 kind.onchange=()=>{question.hidden=kind.value!=='ask';question.required=kind.value==='ask';dates.hidden=notes.hidden=kind.value==='ask';};
 function busy(v){submit.disabled=v;stop.hidden=!v;}
 function stateText(v){return {queued:'等待处理',running:'正在生成',done:'完成',failed:'失败',cancelled:'已停止'}[v]||v;}
 async function refreshList(){const data=await api('ai/conversations');if(!alive)return;list.replaceChildren();data.conversations.forEach(c=>{const b=button(c.title,()=>openConversation(c.id),'file-item');if(c.id===conversation)b.classList.add('active-conversation');b.append(el('small','muted',timeText(c.updated)));list.append(b);});}
 function displayError(v){try{const e=JSON.parse(v);return (e.code||'错误')+'：'+e.message+'\n追踪编号：'+(e.job_id||'')+'\n'+(e.attempts||[]).map(a=>a.provider+' / '+a.stage+' / 第'+a.attempt+'次：'+(a.message||a.status)).join('\n');}catch{return v;}}
 function renderAnswer(box,job){
  box.replaceChildren(el('h3','',job.kind==='ask'?'知识库回答':(job.kind==='daily'?'日报草稿':'周报草稿')));
  if(job.status!=='done'){box.append(el('pre',job.status==='failed'?'error note':'note',job.status==='failed'?displayError(job.error||'任务失败'):stateText(job.status)));if(job.status==='failed')box.append(button('重新执行本轮',()=>send({kind:job.kind,question:job.question,start_date:job.start_date,end_date:job.end_date,work_notes:job.work_notes},true),'secondary'));return;}
  const a=job.result;box.append(el('p','muted',(a.provider||'codex')+' · '+a.model+' · '+(a.generated_at||timeText(job.finished))),el('pre','note',a.markdown));
  if(a.confidence){const c=el('div','evidence-card');c.append(el('strong','','证据置信度：'+a.confidence.label),el('p','muted',a.confidence.meaning));a.confidence.reasons.forEach(r=>c.append(el('p','',r)));box.append(c);}
  if(a.missing_information?.length){box.append(el('h4','','待补充信息'));const ul=el('ul');a.missing_information.forEach(r=>ul.append(el('li','',r)));box.append(ul);}
  box.append(el('h4','','回答来源'));if(!a.citations?.length)box.append(el('p','muted','没有有效原文引用。用户提供的工作记录未经独立核实。'));
  (a.citations||[]).forEach(c=>{const d=el('details','source-detail');d.append(el('summary','',c.path+' · 第'+c.start_line+'–'+c.end_line+'行'),el('pre','note',c.excerpt||'旧记录未保存摘录'),el('small','muted','版本 SHA256：'+c.sha256));d.append(button('核对当前原文',async()=>{try{const r=await callTool('kb_read',{path:c.path,start_line:c.start_line,line_count:Math.min(200,c.end_line-c.start_line+1)});d.append(el('pre','note',(r.sha256===c.sha256?'版本一致':'文档已更新，请重新核实')+'\n'+r.content));}catch(e){toast(e.message);}},'text-button'));box.append(d);});
  if(a.attempts?.length){const d=el('details');d.append(el('summary','','查看执行与切换记录'),el('pre','note',a.attempts.map(x=>x.provider+' / '+x.model+' / '+x.stage+' / 第'+x.attempt+'次：'+(x.message||x.status)).join('\n')));box.append(d);}
  const buttons=el('div','actions');buttons.append(button('复制回答',async()=>{await navigator.clipboard.writeText(a.markdown);toast('已复制');}));if(session.user.role==='admin')buttons.append(button('预览保存到知识库',()=>saveAnswer(job,box),'secondary'));box.append(buttons,el('p','guide',a.notice));
 }
 async function saveAnswer(job,box){
  const a=job.result,path='MCP收件箱/AI草稿/'+job.job_id+'.md';const content=a.markdown+'\n\n## 生成与证据\n引擎：'+(a.provider||'codex')+' / '+a.model+'\n生成时间：'+a.generated_at+'\n证据等级：'+(a.confidence?.label||'旧记录未评级')+'\n\n'+(a.citations||[]).map(c=>c.path+'：'+c.start_line+'-'+c.end_line+'；SHA256 '+c.sha256).join('\n')+'\n\n## 用户提供的记录（未经独立核实）\n'+(job.work_notes||'无')+'\n\n> AI草稿，请人工复核。\n';
  try{const preview=await callTool('kb_preview_save',{path,content});const section=el('div');section.append(el('h4','','保存预览'),el('pre','note',preview.diff||JSON.stringify(preview,null,2)),button('确认保存新文档',async()=>{if(!confirm('确认将本次回答作为新文档保存到共享知识库？'))return;await api('tool',{name:'kb_save',arguments:{path,content},confirmed:true});section.remove();toast('已提交知识库收件箱');},'primary'));box.append(section);}catch(e){toast(e.message);}
 }
 function watch(job,box){
  if(!alive)return;stream?.close();activeJob=job.job_id;busy(true);let text='';const progress=el('p','guide','正在连接…'),draft=el('pre','note','');box.replaceChildren(progress,el('p','muted','生成中的草稿，引用待校验。'),draft);
  const source=new EventSource('/api/admin/ai/events?id='+encodeURIComponent(job.job_id));stream=source;const on=(name,fn)=>source.addEventListener(name,e=>{if(alive&&stream===source)fn(e);});
  on('snapshot',e=>{const x=JSON.parse(e.data);text=x.text||'';draft.textContent=text;progress.textContent=stateText(x.status);});
  on('delta',e=>{text+=JSON.parse(e.data).text;draft.textContent=text;});on('reset',()=>{text='';draft.textContent='';});
  on('stage',e=>{const x=JSON.parse(e.data);progress.textContent=x.provider+' · '+x.model+' · '+(x.stage==='select'?'选择资料':'整理回答')+' · 第'+x.attempt+'次';});
  on('attempt',e=>{const x=JSON.parse(e.data);if(x.status==='failed')progress.textContent=x.provider+'：'+x.message;});on('retry',e=>{const x=JSON.parse(e.data);progress.textContent=x.provider+' 将于'+x.wait_seconds+'秒后重试';});
  on('fallback',e=>{const x=JSON.parse(e.data);progress.textContent='Codex 失败，Devin '+x.model+' 正在分析并接管：'+(x.error?.message||'');});
  on('expired',()=>{stream.close();busy(false);progress.textContent='登录已失效，请刷新后重新登录';});
  on('complete',async()=>{stream.close();try{const result=await api('ai/result?id='+job.job_id);if(!alive||stream!==source)return;renderAnswer(box,result);await refreshList();}catch(e){error.textContent=e.message;}finally{if(alive&&stream===source){activeJob=null;busy(false);}}});source.onerror=()=>{if(!alive||stream!==source)return;progress.textContent='连接暂时中断，正在恢复；任务不会重复提交。';};
 }
 async function openConversation(id){
  stream?.close();stream=null;if(id!==conversation)pending=null;conversation=id;sessionStorage.setItem(storageKey,id);activeJob=null;busy(false);transcript.replaceChildren(el('h2','','持续问答'));
  if(id){try{const data=await api('ai/history?id='+encodeURIComponent(id));if(!alive||conversation!==id)return;data.messages.forEach(job=>{transcript.append(el('div','chat-question',job.question||job.work_notes||job.kind));const box=el('section','chat-answer');transcript.append(box);if(['running','queued'].includes(job.status))watch(job,box);else renderAnswer(box,job);});}catch(e){error.textContent=e.message;conversation='';sessionStorage.removeItem(storageKey);}}else transcript.append(el('p','empty','开始新会话。对话仅本人可见。'));await refreshList();
 }
 async function send(payload,retry=false){
  if(activeJob)return;submit.disabled=true;error.textContent='';if(!pending||retry)pending={id:crypto.randomUUID(),payload};
  try{const job=await api('ai/jobs',{...pending.payload,conversation_id:conversation,request_id:pending.id});if(!alive)return;pending=null;conversation=job.conversation_id;sessionStorage.setItem(storageKey,conversation);question.value='';notes.value='';await openConversation(conversation);}catch(e){error.textContent=e.message+'；再次发送会复用请求编号，避免重复任务。';}finally{submit.disabled=!!activeJob;}
 }
 form.onsubmit=e=>{e.preventDefault();send({kind:kind.value,question:kind.value==='ask'?question.value:'',start_date:kind.value==='ask'?'':start.value,end_date:kind.value==='ask'?'':end.value,work_notes:kind.value==='ask'?'':notes.value});};
 if(session.user.role==='admin'){
  const config=card('AI 引擎设置'),f=el('form'),current=await api('ai/settings');if(!alive)return;[['codex_model','Codex 模型'],['devin_model','Devin 备用模型'],['retries','Codex 临时故障重试次数（0–2）']].forEach(([name,label])=>{const l=el('label','',label),i=el('input');i.name=name;i.value=current[name];i.required=true;if(name==='retries'){i.type='number';i.min=0;i.max=2;}l.append(i);f.append(l);});const b=el('button','secondary','保存引擎设置');b.type='submit';f.append(b);f.onsubmit=async e=>{e.preventDefault();try{await api('ai/settings',{codex_model:f.codex_model.value,devin_model:f.devin_model.value,retries:Number(f.retries.value)});toast('已保存，仅影响新任务');}catch(e){toast(e.message);}};config.append(f);side.append(config);
 }
 const info=await api('ai/jobs');if(!alive)return;status.textContent=(info.worker.online?'服务在线':'服务未就绪')+' · 按需代理';await openConversation(sessionStorage.getItem(storageKey)||'');
}
