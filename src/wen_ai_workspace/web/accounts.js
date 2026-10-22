'use strict';
async function renderUsers(root){
 const data=await api('users'),c=card('账号与项目权限');
 $('.card-title',c).append(button('创建账号',()=>{$('#account-form').reset();$('#account-error').textContent='';$('#account-dialog').showModal();},'primary'));
 c.append(table(['账号','后台角色','项目访问','状态','管理'],data.users.map(u=>{
  const actions=el('div','user-actions');
  actions.append(button('分配项目',()=>showProjectAccess(u,data.companies),'text-button'),button('MCP Key',()=>showKeys(u),'text-button'));
  if(u.username!==session.user.username)actions.append(button(u.enabled?'停用':'启用',async()=>{if(!confirm((u.enabled?'停用':'启用')+'账号 '+u.username+'？'))return;await api('users/enabled',{id:u.id,enabled:!u.enabled});await navigate('users');},'text-button'),button('修改后台角色',async()=>{const role=u.role==='admin'?'viewer':'admin';if(!confirm('修改 '+u.username+' 的后台角色？项目授权保持独立管理。'))return;await api('users/role',{id:u.id,role});await navigate('users');},'text-button'),button('重置密码',()=>showReset(u),'text-button'));
  const permissions=(u.companies||[]).map(c=>c.name+'：'+(c.all_projects?'全项目'+(c.all_projects==='write'?'可写':'只读'):Object.keys(c.permissions).length+' 个项目')).join('；')||'未授权';
  return [u.username,badge(u.role==='admin'?'管理员':'普通账号'),permissions,badge(u.enabled?'已启用':'已停用',u.enabled?'':'warn'),actions];
 })));
 root.append(c,el('p','guide','后台角色与知识项目授权分开管理。新账号默认没有项目权限；MCP 仅接受账号绑定的 Key。Key 的只读/可写上限与项目授权取交集，撤销项目或停用账号立即影响下一次访问。'));
}
function accountDialog(title){const d=el('dialog','account-access-dialog');d.append(el('h2','',title));d.onclose=()=>d.remove();document.body.append(d);return d;}
function showProjectAccess(user,companies){
 const d=accountDialog('分配项目 · '+user.username),f=el('form'),select=el('select'),area=el('div'),err=el('p','error');
 for(const c of companies){const o=el('option','',c.name);o.value=c.name;select.append(o);}select.value=currentCompany;
 const label=el('label','','公司');label.append(select);f.append(label,area,err);
 let fields={},shared,all,membership;
 const permission=(value='')=>{const input=el('select');for(const [id,text] of [['','无权限'],['read','只读'],['write','可读可写']]){const o=el('option','',text);o.value=id;input.append(o);}input.value=value;return input;};
 function fill(){area.replaceChildren();fields={};const roster=companies.find(c=>c.name===select.value),assigned=user.companies.find(c=>c.name===select.value);
  membership=el('input');membership.type='checkbox';membership.checked=!!assigned;const memberLabel=el('label','model-check');memberLabel.append(membership,document.createTextNode('允许进入此公司'));area.append(memberLabel);
  all=permission(assigned?.all_projects||'');const allLabel=el('label','','全项目授权（含以后新增项目）');allLabel.append(all);area.append(allLabel);
  for(const name of [...new Set(Object.values(roster.projects))].sort()){const input=permission(assigned?.all_projects?'':assigned?.permissions[name]||'');const l=el('label','',name);l.append(input);area.append(l);fields[name]=input;}
  shared=el('input');shared.type='checkbox';shared.checked=!!assigned?.shared_read;const l=el('label','model-check');l.append(shared,document.createTextNode('允许读取公司共享知识'));area.append(l,el('p','guide','选择全项目授权时，单项目选择不生效。只分配具体项目时，不会自动授权以后新增的项目。'));
 }
 select.onchange=fill;fill();const save=el('button','primary','保存权限');save.type='submit';f.append(save,button('取消',()=>d.close(),'secondary'));
 f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{await api('companies/membership',{username:user.username,company:select.value,enabled:membership.checked});if(membership.checked){const projects={};if(!all.value)for(const [name,input] of Object.entries(fields))if(input.value)projects[name]=input.value;await api('users/projects',{username:user.username,company:select.value,projects,shared_read:shared.checked,all_projects:all.value});}d.close();toast('项目权限已更新');await navigate('users');}catch(error){err.textContent=error.message;}finally{save.disabled=false;}};
 d.append(f);d.showModal();
}
async function showKeys(user){
 const d=accountDialog('MCP Key · '+user.username+' · '+currentCompany),list=el('div'),secret=el('div'),err=el('p','error');
 const load=async()=>{const data=await api('keys?user_id='+user.id);list.replaceChildren(table(['名称','权限上限','末四位','状态','操作'],data.keys.map(k=>[k.name,k.role==='write'?'可写':'只读',k.suffix,k.enabled?'启用':'已撤销',k.enabled?button('撤销',async()=>{if(!confirm('撤销后使用此 Key 的客户端会立即无法连接，继续？'))return;await api('keys/revoke',{id:k.id});await load();},'text-button'):'—'])));};
 const f=el('form'),name=el('input'),role=el('select');name.required=true;name.maxLength=60;name.value='本地开发客户端';const l=el('label','','Key 名称');l.append(name);for(const [id,text] of [['read','只读'],['write','可读可写（仍受项目权限限制）']]){const o=el('option','',text);o.value=id;role.append(o);}const r=el('label','','权限上限');r.append(role);const create=el('button','primary','生成新 Key');create.type='submit';f.append(l,r,create);
 f.onsubmit=async e=>{e.preventDefault();create.disabled=true;err.textContent='';try{const data=await api('keys',{user_id:user.id,name:name.value,role:role.value});secret.replaceChildren(el('p','guide','此 Key 只显示本次，请复制到本地安装器。关闭后无法找回，丢失请撤销并重新生成。'));const input=el('input');input.value=data.token;input.readOnly=true;input.setAttribute('aria-label','新生成的 MCP Key');input.autocomplete='off';secret.append(input,button('复制 Key',()=>navigator.clipboard.writeText(input.value).then(()=>toast('已复制，请勿发送到聊天')),'secondary'));await load();}catch(error){err.textContent=error.message;}finally{create.disabled=false;}};
 d.append(el('p','muted','网页登录仍用账号密码。MCP Key 仅适用于当前公司；服务器只保存 Key 哈希，不保存明文。'),list,f,secret,err,button('关闭',()=>{secret.replaceChildren();d.close();},'secondary'));d.showModal();try{await load();}catch(error){err.textContent=error.message;}
}
