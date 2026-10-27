'use strict';

function disposeContent(){document.querySelectorAll('.content-editor').forEach(d=>d.remove());}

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
 const valid=contentGuard(root),role=session.user.role;let round=0;
 const toolbar=el('form','content-toolbar'),query=el('input');query.placeholder='搜索提示词';query.setAttribute('aria-label','搜索提示词');query.maxLength=200;
 const scope=contentSelect('范围',[['all','全部'],...Object.entries(promptScopes)],'all'),search=el('button','secondary','搜索');search.type='submit';toolbar.append(scope.wrap,query,search);
 const layout=el('div','prompt-layout'),catalog=el('section','prompt-catalog'),detail=el('section','prompt-detail');catalog.setAttribute('aria-label','提示词列表');detail.setAttribute('aria-label','提示词详情');layout.append(catalog,detail);root.append(toolbar,layout);
 const edit=p=>contentEditor(p?.id?'编辑提示词':'自定义提示词',form=>{
  const title=contentField(form,'标题','title',p?.title);title.required=true;title.maxLength=100;
  const choices=role==='admin'?['private','public']:role==='owner'?['private','company']:['private'];
  const visibility=contentSelect('范围',choices.map(k=>[k,promptScopes[k]]),p?.scope||((choices.includes(scope.input.value)&&scope.input.value!=='all')?scope.input.value:'private'));
  if(p?.id)visibility.input.disabled=true;form.append(visibility.wrap,el('p','guide','公共：所有账号可见；公司：本公司可见；私有：仅本人可见。'));
  const body=contentField(form,'提示词正文','body',p?.body,true);body.required=true;body.maxLength=16000;body.rows=14;
  return ()=>({...p,title:title.value,scope:visibility.input.value,category:p?.category||'自定义',summary:p?.summary||'',body:body.value});
 },async value=>{await api('prompts/save',value);if(valid()){scope.input.value=value.scope;await load();toast('提示词已保存');}});
 toolbar.append(button('自定义提示词',()=>edit(null),'primary'));
 function show(p) {
  if(!valid())return;detail.replaceChildren();
  for(const item of catalog.querySelectorAll('[data-prompt]')){const selected=item.dataset.prompt===p.id;item.classList.toggle('selected',selected);item.setAttribute('aria-pressed',String(selected));}
  const heading=el('div','prompt-heading');heading.append(badge(promptScopes[p.scope]),el('h2','',p.title));detail.append(heading);
  const editor=el('textarea','prompt-preview prompt-input');editor.value=p.body;editor.rows=14;editor.maxLength=16000;editor.setAttribute('aria-label','提示词正文，可直接修改');
  detail.append(el('p','muted','直接修改正文，一键复制。需要保留修改时请保存。'));
  const actions=el('div','content-actions');actions.append(button('一键复制',async()=>{await navigator.clipboard.writeText(editor.value);toast('提示词已复制');},'primary'));
  if(p.can_edit)actions.append(button('保存修改',async()=>{p=await api('prompts/save',{...p,body:editor.value});toast('修改已保存');}),button('编辑标题',()=>edit({...p,body:editor.value}),'text-button'),button('删除',async()=>{if(!confirm('删除“'+p.title+'”？'))return;await api('prompts/delete',{id:p.id,revision:p.revision});if(valid()){await load();toast('提示词已删除');}},'text-button'));
  if(p.scope!=='private')actions.append(button('另存为私有',()=>edit({title:p.title+'（我的副本）',scope:'private',body:editor.value}),'secondary'));
  actions.append(button('恢复已保存内容',()=>{editor.value=p.body;},'text-button'));
  detail.append(editor,actions);
 }
 async function load() {
  const request=++round;search.disabled=true;
  try{const data=await api('prompts?'+new URLSearchParams({q:query.value,scope:scope.input.value}));if(!valid()||request!==round)return;
   layout.classList.toggle('single-prompt',data.items.length<=1);catalog.replaceChildren(el('p','prompt-count',data.items.length+' 个提示词'));
   for(const p of data.items){const b=button('',()=>show(p),'prompt-choice');b.dataset.prompt=p.id;b.append(el('strong','',p.title),el('small','',promptScopes[p.scope]));catalog.append(b);}
   if(data.items.length)show(data.items[0]);else detail.replaceChildren(el('p','empty','这里还没有提示词，可以添加自定义内容。'));
  }finally{if(valid()&&request===round)search.disabled=false;}
 }
 toolbar.onsubmit=async e=>{e.preventDefault();try{await load();}catch(e){if(valid())toast(e.message);}};
 scope.input.onchange=async()=>{try{await load();}catch(e){if(valid())toast(e.message);}};await load();
}

const todoStates={pending:'待办',doing:'进行中',done:'已完成'},todoPriorities={high:'高优先级',normal:'普通',low:'低优先级'};
async function renderTodos(root) {
 const valid=contentGuard(root);let items=[];
 root.append(el('p','muted','仅你本人可见。记下后续想做的功能、改进和零散想法。'));
 const quick=el('form','todo-quick'),title=el('input');title.placeholder='想到一个功能，先记在这里…';title.setAttribute('aria-label','新增待办标题');title.maxLength=200;title.required=true;
 const add=el('button','primary','记下待办');add.type='submit';const quickError=el('p','error');quick.append(title,add);root.append(quick,quickError);
 const toolbar=el('div','content-toolbar'),query=el('input');query.placeholder='搜索待办和补充说明';query.setAttribute('aria-label','搜索待办');
 const state=contentSelect('状态',[['','全部状态'],...Object.entries(todoStates)],'');toolbar.append(query,state.wrap);
 const summary=el('div','todo-summary'),list=el('div','todo-list');root.append(summary,toolbar,list);
 async function load(){const data=await api('todos');if(valid()){items=data.items;draw();}}
 const edit=t=>contentEditor('编辑待办',form=>{
  const title=contentField(form,'标题','title',t.title);title.required=true;title.maxLength=200;
  const notes=contentField(form,'补充说明','notes',t.notes,true);notes.rows=8;notes.maxLength=10000;notes.placeholder='为什么想做、期望效果、相关链接…';
  const status=contentSelect('状态',Object.entries(todoStates),t.status),priority=contentSelect('优先级',Object.entries(todoPriorities),t.priority);form.append(status.wrap,priority.wrap);
  return ()=>({...t,title:title.value,notes:notes.value,status:status.input.value,priority:priority.input.value});
 },async value=>{await api('todos/save',value);if(valid()){await load();toast('待办已保存');}});
 function draw(){
  summary.replaceChildren();for(const [key,label] of Object.entries(todoStates))summary.append(el('span','',label+' '+items.filter(t=>t.status===key).length));
  const word=query.value.trim().toLocaleLowerCase(),filtered=items.filter(t=>(!state.input.value||t.status===state.input.value)&&(!word||(t.title+' '+t.notes).toLocaleLowerCase().includes(word)));
  list.replaceChildren();if(!filtered.length)list.append(el('div','empty',items.length?'没有符合筛选条件的待办。':'还没有待办，先记下一个想法。'));
  for(const t of filtered){
   const row=el('article','todo-row'+(t.status==='done'?' is-done':'')),body=el('div','todo-body'),heading=el('div','todo-heading');
   heading.append(el('h2','',t.title),badge(todoStates[t.status],t.status==='done'?'':'warn'));if(t.priority!=='normal')heading.append(badge(todoPriorities[t.priority],t.priority==='high'?'warn':''));body.append(heading);
   if(t.notes)body.append(el('p','todo-notes',t.notes));body.append(el('small','muted','更新于 '+timeText(t.updated)));
   const actions=el('div','content-actions');actions.append(button(t.status==='done'?'重新打开':'标记完成',async()=>{await api('todos/save',{...t,status:t.status==='done'?'pending':'done'});if(valid())await load();}),button('编辑',()=>edit(t),'text-button'),button('删除',async()=>{if(!confirm('删除待办“'+t.title+'”？'))return;await api('todos/delete',{id:t.id,revision:t.revision});if(valid())await load();},'text-button'));
   row.append(body,actions);list.append(row);
  }
 }
 quick.onsubmit=async e=>{e.preventDefault();add.disabled=true;quickError.textContent='';try{await api('todos/save',{title:title.value});if(valid()){title.value='';await load();title.focus();}}catch(e){if(valid())quickError.textContent=e.message;}finally{add.disabled=false;}};
 query.oninput=draw;state.input.onchange=draw;await load();
}
