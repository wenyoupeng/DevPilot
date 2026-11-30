'use strict';
const roleLabel={admin:'平台管理员',owner:'公司负责人',viewer:'公司普通成员'};
const gitProjectStatusLabels={available:'分支可用',empty:'空仓库',missing:'未拉取',no_ssh_remote:'缺 SSH 地址',rd_disabled:'研发组未启用',failed:'拉取失败',error:'读取异常'};
function gitProjectBadge(project){
 const status=project.status||'missing';
 const style=status==='available'?'':status==='empty'||status==='missing'||status==='no_ssh_remote'?'warn':status==='rd_disabled'?'gray':'bad';
 return badge(gitProjectStatusLabels[status]||status,style);
}
function gitProjectBranches(project){
 const values=[...new Set([...(project.branches||[]),...(project.remote_branches||[])])].sort();
 const wrap=el('div','account-branch-list');
 if(!values.length){wrap.append(el('span','muted','暂无分支'));return wrap;}
 for(const branch of values)wrap.append(badge(branch,branch===(project.default_branch||project.remote_default_branch)?'':'gray'));
 return wrap;
}
function accountProjectRow(company,project){
 const row=el('div','account-project-row');
 const head=el('div','account-project-head'),title=el('div','account-project-title');
 title.append(el('strong','',project.name),gitProjectBadge(project));
 head.append(title);
 const meta=el('div','account-project-meta');
 const bits=[];
 if(project.default_branch)bits.push('默认分支 '+project.default_branch);
 if(project.remote_default_branch&&project.remote_default_branch!==project.default_branch)bits.push('远端默认 '+project.remote_default_branch);
 const branchCount=new Set([...(project.branches||[]),...(project.remote_branches||[])]).size;
 bits.push(branchCount+' 个分支');
 if(project.connectivity==='ok')bits.push('SSH 可连接');
 else if(project.connectivity==='failed')bits.push('SSH 连接失败');
 else bits.push('连接未检查');
 meta.textContent=bits.join(' · ');
 const remote=el('code','account-project-remote',project.remote||(project.remotes||[])[0]||'未配置 SSH 地址');
 const message=el('p','account-project-message');
 const error=project.connection_error||project.error||'';
 if(error)message.textContent=error;
 const actions=el('div','account-project-actions');
 if(project.rd_enabled){
  const probe=button('检查连接',async()=>{
   message.textContent='正在检查 SSH 连接…';
   try{const result=await api('git-projects/probe',{name:company,project:project.name});row.replaceWith(accountProjectRow(company,result.project));}
   catch(error){message.textContent=error.message;}
  },'text-button');
  const pull=button('重新拉取',async()=>{
   message.textContent='正在重新拉取全部分支…';
   try{const result=await api('git-projects/pull',{name:company,project:project.name});row.replaceWith(accountProjectRow(company,result.project));toast(result.project.error?'项目仓库拉取失败':'项目仓库已重新拉取');}
   catch(error){message.textContent=error.message;}
  },'text-button');
  actions.append(probe,pull);
 }else actions.append(el('span','muted','研发组仓库同步仅用于「personal」'));
 head.append(actions);
 row.append(head,remote,meta,gitProjectBranches(project),message);
 return row;
}
function accountProjectList(company,projects){
 const wrap=el('div','account-project-list');
 const head=el('div','account-project-list-head');
 head.append(el('h3','','项目仓库'),el('span','muted','拉取全部远端分支，检查研发组能否操作 Git 仓库'));
 wrap.append(head);
 if(!projects.length)wrap.append(el('p','empty','这家公司还没有登记带 Git 地址的项目。'));
 for(const project of projects)wrap.append(accountProjectRow(company,project));
 return wrap;
}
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
   actions.append(button('删除',async()=>{if(!confirm('删除账号 '+u.username+'？该账号将从列表移除，会话和 Key 立即失效，无法恢复。历史数据保留，用户名不可重新使用。'))return;try{await api('users/delete',{id:u.id});await navigate('users');toast('账号已删除');}catch(error){toast(error.message);}},'text-button'));
   actions.append(button(u.enabled?'停用':'启用',async()=>{if(!confirm((u.enabled?'停用':'启用')+'账号 '+u.username+'？'))return;await api('users/enabled',{id:u.id,enabled:!u.enabled});await navigate('users');},'text-button'),button('重置密码',()=>showReset(u),'text-button'));
   if(platform&&u.role!=='admin'&&u.identity_version===1)actions.append(button(u.role==='owner'?'设为普通成员':'设为负责人',async()=>{if(!confirm('调整 '+u.username+' 的公司权限？'))return;await api('users/role',{id:u.id,role:u.role==='owner'?'viewer':'owner'});await navigate('users');},'text-button'));
  }
  return [u.username,roleLabel[u.role]||u.role,u.company||'无公司',u.identity_version!==1?'待迁移':(u.enabled?'已启用':'已停用'),actions];
 })));
 root.append(c,el('p','guide','公司绑定创建后不可切换；跨公司工作请使用独立账号。公司负责人只能创建和管理本公司普通成员。'));
 if(platform||session.user.role==='owner'){
  const companyCard=card('公司与项目登记'),f=el('form'),name=el('input'),err=el('p','error'),pick=el('select');
  const gitMapping=el('textarea');gitMapping.rows=5;gitMapping.value='{}';const gl=el('label','','Git 地址别名（项目名称到地址数组的 JSON；项目集合自动取这里的项目名，知识库按 Git 地址识别项目，研发组登记会自动维护）');gl.append(gitMapping);
  const projectPanel=el('div');let projectSeq=0;
  async function loadProjects(){
   const seq=++projectSeq,companyName=pick.value;
   const company=data.companies.find(c=>c.name===companyName);name.value=company?.name||'';
   projectPanel.replaceChildren();
   if(!company){gitMapping.value='{}';return;}
   projectPanel.replaceChildren(el('p','muted','正在读取项目仓库状态…'));
   try{
    const gitData=await api('git-projects?name='+encodeURIComponent(company.name));
    if(seq!==projectSeq)return;
    gitMapping.value=JSON.stringify(gitData.aliases,null,2);
    projectPanel.replaceChildren(accountProjectList(company.name,gitData.projects||[]));
   }catch(e){if(seq===projectSeq){err.textContent=e.message;projectPanel.replaceChildren();}}
  }
  if(platform)pick.append(el('option','','新建公司'));for(const company of data.companies){const o=el('option','',company.name);o.value=company.name;pick.append(o);}name.disabled=!platform;pick.onchange=loadProjects;pick.onchange();
  name.required=true;const nl=el('label','','公司名称');nl.append(name);const save=el('button','primary','保存公司与项目');save.type='submit';f.append(pick,nl,gl,err,save);
  f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{const aliases=JSON.parse(gitMapping.value);const r=await api('companies',{name:name.value,git_aliases:aliases});await navigate('users');toast('公司与项目已登记'+(r.cloning?.length?'，正在后台拉取：'+r.cloning.join('、'):''));}catch(e){err.textContent=e.message;}finally{save.disabled=false;}};companyCard.append(f,projectPanel);root.append(companyCard);
 }
}
function accountDialog(title){const d=el('dialog','account-access-dialog');const head=el('div','account-dialog-head'),heading=el('h2','',title),close=button('×',()=>d.close(),'account-dialog-close');close.setAttribute('aria-label','关闭');head.append(heading,close);d.append(head);d.onclose=()=>d.remove();document.body.append(d);return d;}
async function showKeys(user){
 const d=accountDialog('MCP Key'),list=el('div','key-list'),secret=el('div','key-secret'),err=el('p','error');
 const load=async()=>{const data=await api('keys?user_id='+user.id);list.replaceChildren(table(['名称','末四位','状态','操作'],data.keys.map(k=>[k.name,k.suffix,k.enabled?'启用':'已撤销',k.enabled?button('撤销',async()=>{if(!confirm('撤销后使用此 Key 的客户端会立即无法连接，继续？'))return;await api('keys/revoke',{id:k.id});await load();},'text-button'):'—'])));};
 const f=el('form','key-create-form'),name=el('input');name.required=true;name.maxLength=60;name.value='本地开发客户端';const l=el('label','','Key 名称');l.append(name);const create=el('button','primary','生成新 Key');create.type='submit';f.append(l,create);
 f.onsubmit=async e=>{e.preventDefault();create.disabled=true;err.textContent='';try{const data=await api('keys',{user_id:user.id,name:name.value});secret.replaceChildren(el('strong','','新 Key 已生成'),el('p','','仅显示这一次，请复制并妥善保存。'));const input=el('input');input.value=data.token;input.readOnly=true;input.setAttribute('aria-label','新生成的 MCP Key');input.autocomplete='off';const copy=button('复制 Key',async()=>{try{await navigator.clipboard.writeText(input.value);toast('已复制，请勿发送到聊天');}catch(e){err.textContent='复制失败，请手动复制 Key。';}},'secondary');const secretRow=el('div','key-secret-row');secretRow.append(input,copy);secret.append(secretRow);await load();}catch(error){err.textContent=error.message;}finally{create.disabled=false;}};
 if(user.id!==session.user.id)f.hidden=true;
 const meta=el('p','account-dialog-meta',user.username+' · '+currentCompany),intro=el('p','account-dialog-intro','每个账号自行创建 Key，Key 绑定唯一公司。'),listHeading=el('div','key-section-title');listHeading.append(el('h3','','已签发的 Key'));const footer=el('div','account-dialog-footer');footer.append(button('关闭',()=>{secret.replaceChildren();d.close();},'secondary'));d.append(meta,intro,listHeading,list,f,secret,err,footer);d.showModal();try{await load();}catch(error){err.textContent=error.message;}
}
