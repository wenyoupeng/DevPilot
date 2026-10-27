'use strict';
const roleLabel={admin:'平台管理员',owner:'公司负责人',viewer:'公司普通成员'};
async function renderUsers(root){
 const data=await api('users'),platform=session.user.role==='admin',c=card(platform?'账号与公司':'本公司成员');
 $('.card-title',c).append(button('创建账号',()=>{
  const f=$('#account-form');f.reset();$('#account-error').textContent='';
  const roles=f.elements.namedItem('role');roles.replaceChildren();
  for(const role of platform?['viewer','owner','admin']:['viewer']){const o=el('option','',roleLabel[role]);o.value=role;roles.append(o);}
  const companies=f.elements.namedItem('company');companies.replaceChildren();for(const company of data.companies){const o=el('option','',company.name);o.value=company.name;companies.append(o);}
  roles.onchange=()=>{companies.disabled=roles.value==='admin';companies.required=!companies.disabled;$('#account-company-label').hidden=companies.disabled;};roles.onchange();$('#account-dialog').showModal();
 },'primary'));
 c.append(table(['账号','角色','绑定公司','状态','管理'],data.users.map(u=>{
  const actions=el('div','user-actions'),manageable=u.id!==session.user.id&&(platform||u.role==='viewer');
  if(u.role!=='admin'&&(u.id===session.user.id||session.user.role==='owner'&&u.role==='viewer'))actions.append(button('查看 / 撤销 Key',()=>showKeys(u),'text-button'));
  if(manageable){
   actions.append(button(u.enabled?'停用':'启用',async()=>{if(!confirm((u.enabled?'停用':'启用')+'账号 '+u.username+'？'))return;await api('users/enabled',{id:u.id,enabled:!u.enabled});await navigate('users');},'text-button'),button('重置密码',()=>showReset(u),'text-button'));
   if(platform&&u.role!=='admin'&&u.identity_version===1)actions.append(button(u.role==='owner'?'设为普通成员':'设为负责人',async()=>{if(!confirm('调整 '+u.username+' 的公司权限？'))return;await api('users/role',{id:u.id,role:u.role==='owner'?'viewer':'owner'});await navigate('users');},'text-button'));
  }
  return [u.username,roleLabel[u.role]||u.role,u.company||'无公司',u.identity_version!==1?'待迁移':(u.enabled?'已启用':'已停用'),actions];
 })));
 root.append(c,el('p','guide','公司绑定创建后不可切换；跨公司工作请使用独立账号。公司负责人只能创建和管理本公司普通成员。'));
 if(platform){
  const companyCard=card('公司与项目登记'),f=el('form'),name=el('input'),mapping=el('textarea'),err=el('p','error'),pick=el('select');
  pick.append(el('option','','新建公司'));for(const company of data.companies){const o=el('option','',company.name);o.value=company.name;pick.append(o);}pick.onchange=()=>{const company=data.companies.find(c=>c.name===pick.value);name.value=company?.name||'';mapping.value=JSON.stringify(company?.projects||{},null,2);};pick.onchange();
  name.required=true;mapping.required=true;mapping.rows=6;const nl=el('label','','公司名称'),ml=el('label','','项目别名到登记项目名称（JSON）');nl.append(name);ml.append(mapping);const save=el('button','primary','保存公司与项目');save.type='submit';f.append(pick,nl,ml,err,save);
  f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{await api('companies',{name:name.value,projects:JSON.parse(mapping.value)});await navigate('users');toast('公司与项目已登记');}catch(e){err.textContent=e.message;}finally{save.disabled=false;}};companyCard.append(f);root.append(companyCard);
 }
}
function accountDialog(title){const d=el('dialog','account-access-dialog');d.append(el('h2','',title));d.onclose=()=>d.remove();document.body.append(d);return d;}
async function showKeys(user){
 const d=accountDialog('MCP Key · '+user.username+' · '+currentCompany),list=el('div'),secret=el('div'),err=el('p','error');
 const load=async()=>{const data=await api('keys?user_id='+user.id);list.replaceChildren(table(['名称','末四位','状态','操作'],data.keys.map(k=>[k.name,k.suffix,k.enabled?'启用':'已撤销',k.enabled?button('撤销',async()=>{if(!confirm('撤销后使用此 Key 的客户端会立即无法连接，继续？'))return;await api('keys/revoke',{id:k.id});await load();},'text-button'):'—'])));};
 const f=el('form'),name=el('input');name.required=true;name.maxLength=60;name.value='本地开发客户端';const l=el('label','','Key 名称');l.append(name);const create=el('button','primary','生成新 Key');create.type='submit';f.append(l,create);
 f.onsubmit=async e=>{e.preventDefault();create.disabled=true;err.textContent='';try{const data=await api('keys',{user_id:user.id,name:name.value});secret.replaceChildren(el('p','guide','此 Key 只显示本次，请复制到本地安装器。关闭后无法找回，丢失请撤销并重新生成。'));const input=el('input');input.value=data.token;input.readOnly=true;input.setAttribute('aria-label','新生成的 MCP Key');input.autocomplete='off';secret.append(input,button('复制 Key',()=>navigator.clipboard.writeText(input.value).then(()=>toast('已复制，请勿发送到聊天')),'secondary'));await load();}catch(error){err.textContent=error.message;}finally{create.disabled=false;}};
 if(user.id!==session.user.id)f.hidden=true;
 d.append(el('p','muted','每个账号自行创建 Key。Key 绑定唯一公司，明文仅在创建时显示一次。'),list,f,secret,err,button('关闭',()=>{secret.replaceChildren();d.close();},'secondary'));d.showModal();try{await load();}catch(error){err.textContent=error.message;}
}
