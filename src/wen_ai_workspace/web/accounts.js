'use strict';
async function renderUsers(root){
 const data=await api('users'),c=card('账号与公司');
 $('.card-title',c).append(button('创建账号',()=>{$('#account-form').reset();$('#account-error').textContent='';$('#account-dialog').showModal();},'primary'));
 c.append(table(['账号','后台角色','公司访问','状态','管理'],data.users.map(u=>{
  const actions=el('div','user-actions');
  actions.append(button('分配公司',()=>showCompanyAccess(u,data.companies),'text-button'),button('MCP Key',()=>showKeys(u),'text-button'));
  if(u.username!==session.user.username)actions.append(button(u.enabled?'停用':'启用',async()=>{if(!confirm((u.enabled?'停用':'启用')+'账号 '+u.username+'？'))return;await api('users/enabled',{id:u.id,enabled:!u.enabled});await navigate('users');},'text-button'),button('修改后台角色',async()=>{const role=u.role==='admin'?'viewer':'admin';if(!confirm('修改 '+u.username+' 的后台角色？公司分配保持不变。'))return;await api('users/role',{id:u.id,role});await navigate('users');},'text-button'),button('重置密码',()=>showReset(u),'text-button'));
  return [u.username,badge(u.role==='admin'?'管理员':'普通账号'),(u.companies||[]).join('；')||'未分配',badge(u.enabled?'已启用':'已停用',u.enabled?'':'warn'),actions];
 })));
 root.append(c,el('p','guide','分配公司后，账号可访问该公司的全部项目和共享知识，并可提交知识。MCP Key 仅绑定公司；撤销公司分配、停用账号或撤销 Key 后立即失效。'));
}
function accountDialog(title){const d=el('dialog','account-access-dialog');d.append(el('h2','',title));d.onclose=()=>d.remove();document.body.append(d);return d;}
function showCompanyAccess(user,companies){
 const d=accountDialog('分配公司 · '+user.username),f=el('form'),select=el('select'),err=el('p','error');
 for(const c of companies){const o=el('option','',c.name);o.value=c.name;select.append(o);}select.value=currentCompany;
 const membership=el('input');membership.type='checkbox';const fill=()=>{membership.checked=user.companies.includes(select.value);};select.onchange=fill;fill();
 const label=el('label','','公司');label.append(select);const memberLabel=el('label','model-check');memberLabel.append(membership,document.createTextNode('允许访问此公司'));f.append(label,memberLabel,el('p','guide','加入公司后可访问全部项目和共享知识，并可提交知识。'),err);
 const save=el('button','primary','保存公司分配');save.type='submit';f.append(save,button('取消',()=>d.close(),'secondary'));
 f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{await api('companies/membership',{username:user.username,company:select.value,enabled:membership.checked});d.close();toast('公司分配已更新');await navigate('users');}catch(error){err.textContent=error.message;}finally{save.disabled=false;}};
 d.append(f);d.showModal();
}
async function showKeys(user){
 const d=accountDialog('MCP Key · '+user.username+' · '+currentCompany),list=el('div'),secret=el('div'),err=el('p','error');
 const load=async()=>{const data=await api('keys?user_id='+user.id);list.replaceChildren(table(['名称','末四位','状态','操作'],data.keys.map(k=>[k.name,k.suffix,k.enabled?'启用':'已撤销',k.enabled?button('撤销',async()=>{if(!confirm('撤销后使用此 Key 的客户端会立即无法连接，继续？'))return;await api('keys/revoke',{id:k.id});await load();},'text-button'):'—'])));};
 const f=el('form'),name=el('input');name.required=true;name.maxLength=60;name.value='本地开发客户端';const l=el('label','','Key 名称');l.append(name);const create=el('button','primary','生成新 Key');create.type='submit';f.append(l,create);
 f.onsubmit=async e=>{e.preventDefault();create.disabled=true;err.textContent='';try{const data=await api('keys',{user_id:user.id,name:name.value});secret.replaceChildren(el('p','guide','此 Key 只显示本次，请复制到本地安装器。关闭后无法找回，丢失请撤销并重新生成。'));const input=el('input');input.value=data.token;input.readOnly=true;input.setAttribute('aria-label','新生成的 MCP Key');input.autocomplete='off';secret.append(input,button('复制 Key',()=>navigator.clipboard.writeText(input.value).then(()=>toast('已复制，请勿发送到聊天')),'secondary'));await load();}catch(error){err.textContent=error.message;}finally{create.disabled=false;}};
 d.append(el('p','muted','网页登录仍用账号密码。MCP Key 仅适用于当前公司；服务器只保存 Key 哈希，不保存明文。'),list,f,secret,err,button('关闭',()=>{secret.replaceChildren();d.close();},'secondary'));d.showModal();try{await load();}catch(error){err.textContent=error.message;}
}
