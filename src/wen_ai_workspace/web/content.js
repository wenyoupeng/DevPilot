'use strict';

function disposeContent(){document.querySelectorAll('.content-editor,.prompt-reader').forEach(d=>d.remove());}

function contentGuard(root) {
 const epoch=navigationEpoch, actor=session.user.username;
 return ()=>root.isConnected&&epoch===navigationEpoch&&session?.user.username===actor;
}
function contentField(form,label,name,value='',multiline=false) {
 const wrap=el('label','content-field',label),input=el(multiline?'textarea':'input');
 input.name=name;input.value=value;wrap.append(input);form.append(wrap);return input;
}
function contentSelect(label,options,value) {
 const wrap=el('label','content-field',label),input=el('select');
 input.setAttribute('aria-label',label);
 for(const [key,title] of options){const option=el('option','',title);option.value=key;input.append(option);}
 input.value=value;wrap.append(input);return {wrap,input};
}
function contentEditor(title,build,onSave) {
 const dialog=el('dialog','content-editor'),form=el('form'),heading=el('div','dialog-title');
 let dirty=false,saving=false;heading.append(el('h2','',title));
 const close=button('关闭',()=>{if(!saving&&(!dirty||confirm('有未保存的修改，确定关闭？')))dialog.close();},'text-button');heading.append(close);form.append(heading);
 const collect=build(form),error=el('p','error'),save=el('button','primary','保存');save.type='submit';
 form.append(error,save);form.oninput=()=>dirty=true;
 dialog.oncancel=e=>{if(saving||dirty&&!confirm('有未保存的修改，确定关闭？'))e.preventDefault();};
 form.onsubmit=async e=>{e.preventDefault();saving=true;save.disabled=true;close.disabled=true;error.textContent='';
  try{await onSave(collect());dirty=false;dialog.close();}catch(e){error.textContent=e.message;}finally{saving=false;save.disabled=false;close.disabled=false;}
 };
 dialog.onclose=()=>dialog.remove();dialog.append(form);document.body.append(dialog);dialog.showModal();
}

const promptScopes={public:'公共',company:'公司',private:'私有'};
async function renderPrompts(root) {
 const valid=contentGuard(root),role=session.user.role;let round=0,categories=[],selectedCategory='';
 const categoryBar=el('div','prompt-categories');categoryBar.setAttribute('role','group');categoryBar.setAttribute('aria-label','提示词分类');
 const toolbar=el('form','content-toolbar'),query=el('input');query.placeholder='搜索提示词';query.setAttribute('aria-label','搜索提示词');query.maxLength=200;
 const scope=contentSelect('范围',[['all','全部'],...Object.entries(promptScopes)],'all');
 const search=el('button','secondary','搜索');search.type='submit';toolbar.append(scope.wrap,query,search);
 const layout=el('div','prompt-library'),catalog=el('section','prompt-directory'),detail=el('section','prompt-detail');catalog.setAttribute('aria-label','提示词列表');detail.setAttribute('aria-label','提示词详情');layout.append(catalog);root.append(categoryBar,toolbar,layout);
 function showCategories() {
  const focused=categoryBar.contains(document.activeElement)?document.activeElement.dataset.category:undefined;
  categoryBar.replaceChildren(el('span','prompt-category-label','分类'));
  for(const [value,label] of [['','全部'],...categories.map(name=>[name,name])]){
   const choice=el('button','prompt-category',label);choice.type='button';
   choice.onclick=async()=>{selectedCategory=value;try{await load();}catch(e){if(valid())toast(e.message);}};
   choice.dataset.category=value;choice.setAttribute('aria-pressed',String(value===selectedCategory));categoryBar.append(choice);
   if(value===focused)choice.focus({preventScroll:true});
  }
 }
 const edit=(p,onSaved)=>contentEditor(p?.id?'编辑提示词':'自定义提示词',form=>{
  const title=contentField(form,'标题','title',p?.title);title.required=true;title.maxLength=100;
  const choices=role==='admin'?['private','public']:role==='owner'?['private','company']:['private'];
  const visibility=contentSelect('范围',choices.map(k=>[k,promptScopes[k]]),p?.scope||((choices.includes(scope.input.value)&&scope.input.value!=='all')?scope.input.value:'private'));
  if(p?.id)visibility.input.disabled=true;form.append(visibility.wrap,el('p','guide','公共：所有账号可见；公司：本公司可见；私有：仅本人可见。'));
  const classification=contentField(form,'分类','category',p?.category||selectedCategory||categories[0]||'自定义');classification.required=true;classification.maxLength=30;
  const options=el('datalist');options.id='prompt-categories-'+crypto.randomUUID();classification.setAttribute('list',options.id);
  for(const name of categories){const option=el('option');option.value=name;options.append(option);}form.append(options);
  const summary=contentField(form,'用途说明','summary',p?.summary);summary.maxLength=300;
  const body=contentField(form,'提示词正文','body',p?.body,true);body.required=true;body.maxLength=16000;body.rows=14;
  return ()=>({...p,title:title.value,scope:visibility.input.value,category:classification.value,summary:summary.value,body:body.value});
 },async value=>{const saved=await api('prompts/save',value);if(valid()){if(onSaved)onSaved(saved);scope.input.value=saved.scope;selectedCategory=saved.category;await load();toast('提示词已保存');}});
 toolbar.append(button('自定义提示词',()=>edit(null),'primary'));
 function show(p) {
  if(!valid())return;detail.replaceChildren();
  document.querySelectorAll('.prompt-reader').forEach(d=>d.remove());
  const reader=el('dialog','prompt-reader'),readerHead=el('div','prompt-reader-head');
  reader.setAttribute('aria-label',p.title);
  let busy=false;
  const canClose=()=>!busy&&(editor.value===p.body||confirm('有未保存的修改，确定关闭？'));
  readerHead.append(el('span','','提示词详情'),button('关闭',()=>{if(canClose())reader.close();},'text-button'));
  reader.oncancel=e=>{if(!canClose())e.preventDefault();};
  reader.append(readerHead,detail);reader.onclose=()=>reader.remove();document.body.append(reader);reader.showModal();
  const heading=el('div','prompt-heading');heading.append(badge(promptScopes[p.scope]),badge(p.category,'gray'),el('h2','',p.title));
  if(p.summary)heading.append(el('p','',p.summary));detail.append(heading);
  const editor=el('textarea','prompt-preview prompt-input');editor.value=p.body;editor.rows=14;editor.maxLength=16000;editor.setAttribute('aria-label','提示词正文，可直接修改');
  detail.append(el('p','muted','直接修改正文，一键复制。需要保留修改时请保存。'));
  const actions=el('div','content-actions');actions.append(button('一键复制',async()=>{await navigator.clipboard.writeText(editor.value);toast('提示词已复制');},'primary'));
  async function mutate(action){if(busy)return;busy=true;editor.readOnly=true;try{await action();}finally{busy=false;editor.readOnly=false;}}
  if(p.can_edit)actions.append(button('保存修改',()=>mutate(async()=>{p=await api('prompts/save',{...p,body:editor.value});editor.value=p.body;if(valid())await load();toast('修改已保存');})),button('编辑信息',()=>{if(!busy)edit({...p,body:editor.value},()=>reader.close());},'text-button'),button('删除',()=>mutate(async()=>{if(!confirm('删除“'+p.title+'”？'))return;await api('prompts/delete',{id:p.id,revision:p.revision});reader.close();if(valid()){await load();toast('提示词已删除');}}),'text-button'));
  if(p.scope!=='private')actions.append(button('另存为私有',()=>edit({title:p.title+'（我的副本）',scope:'private',category:p.category,summary:p.summary,body:editor.value}),'secondary'));
  actions.append(button('恢复已保存内容',()=>{editor.value=p.body;},'text-button'));
  detail.append(editor,actions);
 }
 async function load() {
  const request=++round;search.disabled=true;categoryBar.setAttribute('aria-busy','true');
  try{const data=await api('prompts?'+new URLSearchParams({q:query.value,scope:scope.input.value,category:selectedCategory}));if(!valid()||request!==round)return;
   categories=data.categories;
   if(selectedCategory&&!categories.includes(selectedCategory)){selectedCategory='';return await load();}showCategories();
   catalog.replaceChildren(el('p','prompt-count',(selectedCategory||'全部提示词')+' · '+data.items.length+' 条'));
   for(const p of data.items){
    const row=el('article','prompt-entry'),b=button('',()=>show(p),'prompt-entry-main');b.dataset.prompt=p.id;
    b.append(el('small','prompt-entry-category',p.category),el('strong','',p.title));if(p.summary)b.append(el('span','',p.summary));
    const actions=el('div','prompt-entry-actions');actions.append(el('span','muted',promptScopes[p.scope]),button('复制',async()=>{await navigator.clipboard.writeText(p.body);toast('提示词已复制');},'secondary'),button('查看',()=>show(p),'text-button'));
    row.append(b,actions);catalog.append(row);
   }
   if(!data.items.length)catalog.append(el('p','empty',query.value||selectedCategory?'没有匹配的提示词，请调整分类或搜索条件。':'这里还没有提示词，可以添加自定义内容。'));
  }finally{if(valid()&&request===round){search.disabled=false;categoryBar.setAttribute('aria-busy','false');}}
 }
 toolbar.onsubmit=async e=>{e.preventDefault();try{await load();}catch(e){if(valid())toast(e.message);}};
 scope.input.onchange=async()=>{try{await load();}catch(e){if(valid())toast(e.message);}};await load();
}

const todoStates={pending:'待办',doing:'进行中',done:'已完成'},todoPriorities={high:'P0',normal:'P1',low:'P2'};
const todoStatusFilters=[['all','全部'],['active','未完成'],['done','已完成'],['skipped','不打算完成']];
const todoStatusMatch={all:()=>true,active:t=>t.status!=='done',done:t=>t.status==='done'&&t.resolution!=='skipped',skipped:t=>t.status==='done'&&t.resolution==='skipped'};
function todoKnowledge(text){const i=(text||'').indexOf('面试知识点');return i<0?[text||'','']:[text.slice(0,i).trim(),text.slice(i).trim()];}
async function renderTodos(root) {
 const valid=contentGuard(root);let items=[],selected=null;
 root.append(el('p','todo-intro','把重要的事情一件件做好。仅你本人可见。'));
 const quick=el('form','todo-quick'),title=el('input');title.placeholder='添加一条待办';title.setAttribute('aria-label','新增待办标题');title.maxLength=200;title.required=true;
 const add=el('button','primary','添加');add.type='submit';const quickError=el('p','error');quick.append(title,add);root.append(quick,quickError);
 const toolbar=el('div','todo-toolbar'),query=el('input');query.type='search';query.placeholder='搜索待办';query.setAttribute('aria-label','搜索待办');
 const statusFilter=contentSelect('状态',todoStatusFilters,'all');
 const summary=el('div','todo-summary');toolbar.append(query,statusFilter.wrap,summary);
 const layout=el('div','todo-layout'),catalog=el('div','todo-catalog'),panel=el('section','todo-panel');
 catalog.setAttribute('role','listbox');catalog.setAttribute('aria-label','待办清单');panel.setAttribute('aria-label','待办详情');
 layout.append(catalog,panel);root.append(toolbar,layout);
 async function load(){const data=await api('todos');if(valid()){items=data.items;draw();}}
 async function change(t,status,resolution=''){try{await api('todos/save',{...t,status,resolution,outcome_note:status==='done'?t.outcome_note||'':''});if(valid()){await load();toast(status==='done'?(resolution?'已移至不打算完成':'已移至已完成'):'已重新打开');}}catch(e){if(valid())toast(e.message);}}
 const edit=t=>contentEditor('编辑待办',form=>{
  const title=contentField(form,'模块 / 功能','title',t.title);title.required=true;title.maxLength=200;
  const notes=contentField(form,'具体实现内容','notes',t.notes,true);notes.rows=6;notes.maxLength=10000;
  const problem=contentField(form,'解决什么问题','problem',t.problem||'',true);problem.rows=3;problem.maxLength=10000;
  let outcome=null;if(t.status==='done'){outcome=contentField(form,t.resolution==='skipped'?'不打算完成的说明':'完成说明','outcome_note',t.outcome_note||'',true);outcome.rows=2;outcome.maxLength=500;}
  const priority=contentSelect('优先级',Object.entries(todoPriorities),t.priority);form.append(priority.wrap);
  return ()=>({...t,title:title.value,notes:notes.value,problem:problem.value,outcome_note:outcome?outcome.value:t.outcome_note||'',priority:priority.input.value});
 },async value=>{await api('todos/save',value);if(valid()){await load();toast('待办已保存');}});
 function block(label,text,extra=''){const s=el('section','todo-block '+extra);s.append(el('h3','todo-block-label',label),el('div','todo-block-text',text));return s;}
 function drawPanel(t){
  if(!t){panel.append(el('p','todo-panel-empty','选择左侧一条待办查看详情。'));return;}
  const header=el('div','todo-panel-head'),titleRow=el('div','todo-panel-heading');
  titleRow.append(el('p','todo-view-meta',todoPriorities[t.priority]+' · '+todoStates[t.status]+(t.resolution==='skipped'?'（不打算完成）':'')),el('h2','todo-panel-title',t.title));
  const actions=el('div','todo-panel-actions');
  if(t.status!=='done'){
   const done=button('√',()=>change(t,'done'),'todo-action complete'),skip=button('×',()=>change(t,'done','skipped'),'todo-action skip');
   done.title='标记完成';done.setAttribute('aria-label','标记完成：'+t.title);skip.title='不打算完成';skip.setAttribute('aria-label','不打算完成：'+t.title);
   actions.append(done,skip,button('编辑',()=>edit(t),'todo-edit'));
  }else{
   actions.append(button('重新打开',()=>change(t,'pending'),'todo-edit'),button('编辑',()=>edit(t),'todo-edit'),
    button('删除',async()=>{if(!confirm('删除待办“'+t.title+'”？'))return;try{await api('todos/delete',{id:t.id,revision:t.revision});if(valid()){selected=null;await load();}}catch(e){if(valid())toast(e.message);}},'todo-edit'));
  }
  header.append(titleRow,actions);panel.append(header);
  const [doing,knowledge]=todoKnowledge(t.notes),body=el('div','todo-panel-body');
  if(t.problem)body.append(block('解决什么问题',t.problem));
  if(doing)body.append(block('具体实现内容',doing));
  if(knowledge)body.append(block('面试知识点',knowledge,'knowledge'));
  if(t.outcome_note)body.append(block(t.resolution==='skipped'?'不打算完成的说明':'完成说明',t.outcome_note));
  if(!doing&&!t.problem&&!knowledge&&!t.outcome_note)body.append(el('p','todo-panel-empty','这条待办还没有补充说明，点「编辑」填写。'));
  panel.append(body);
 }
 function draw(){
  const word=query.value.trim().toLocaleLowerCase(),match=t=>!word||(t.title+' '+t.notes+' '+(t.problem||'')+' '+(t.outcome_note||'')+' '+todoPriorities[t.priority]).toLocaleLowerCase().includes(word);
  const filter=statusFilter.input.value,shown=items.filter(t=>todoStatusMatch[filter](t)&&match(t));
  const active=shown.filter(t=>t.status!=='done'),finished=shown.filter(t=>t.status==='done'&&t.resolution!=='skipped'),skipped=shown.filter(t=>t.status==='done'&&t.resolution==='skipped');
  summary.textContent=filter==='all'?items.filter(t=>t.status!=='done').length+' 条待办':shown.length+' 条'+todoStatusFilters.find(([key])=>key===filter)[1];
  let current=shown.find(t=>t.id===selected)||shown[0]||null;
  selected=current?current.id:null;
  catalog.replaceChildren();panel.replaceChildren();
  const choice=(t,history)=>{const b=el('button','todo-choice'+(history?' todo-history-choice':'')+(t.id===selected?' selected':''));b.type='button';b.setAttribute('role','option');b.setAttribute('aria-selected',String(t.id===selected));
   b.onclick=()=>{selected=t.id;draw();};
   if(!history)b.append(el('span','todo-priority '+t.priority,todoPriorities[t.priority]));
   b.append(el('span','todo-choice-title',t.title));return b;};
  const flat=filter!=='all',list=flat?shown:active;
  if(!list.length)catalog.append(el('p','todo-empty',word?'没有匹配的待办。':flat?'该状态下暂无待办。':'当前没有待办。'));
  for(const t of list)catalog.append(choice(t));
  if(!flat)for(const [label,rows] of [['已完成',finished],['不打算完成',skipped]]){
   const section=el('details','todo-history-section'),head=el('summary');head.append(el('span','',label),el('span','todo-history-count',String(rows.length)));section.append(head);
   if(!rows.length)section.append(el('p','todo-history-empty','暂无记录'));
   for(const t of rows)section.append(choice(t,true));
   catalog.append(section);
  }
  drawPanel(current);
 }
 catalog.onkeydown=e=>{
  if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;
  const list=[...catalog.querySelectorAll('.todo-choice')],i=list.indexOf(document.activeElement);
  if(i<0)return;e.preventDefault();
  const next=list[i+(e.key==='ArrowDown'?1:-1)];if(next){next.focus();next.click();}
 };
 quick.onsubmit=async e=>{e.preventDefault();add.disabled=true;quickError.textContent='';try{await api('todos/save',{title:title.value});if(valid()){title.value='';await load();title.focus();}}catch(e){if(valid())quickError.textContent=e.message;}finally{add.disabled=false;}};
 query.oninput=draw;statusFilter.input.onchange=draw;await load();
}
