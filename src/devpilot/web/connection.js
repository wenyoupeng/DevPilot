'use strict';
function downloadText(name,text){const url=URL.createObjectURL(new Blob([text],{type:'text/plain;charset=utf-8'}));const a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
async function renderConnection(root){
 const actor=session.user.username,company=currentCompany,data=await api('connection');if(!session||session.user.username!==actor||currentCompany!==company||currentView!=='connection')return;
 const intro=el('div','connection-intro');intro.append(el('h2','','把知识带进每一次排查'),el('p','muted','一次接入，统一规则。先查历史、核对现场，验证后由你决定是否记录。'));
 const info=el('div','connection-version');info.append(badge('规则 '+data.version),el('span','muted',data.knowledge_path),el('span','muted',data.tools.length+' 个知识工具'));
 const actions=el('div','actions'),installer=el('a','primary','下载本地接入工具');installer.href='/api/admin/connection/installer?knowledge_path='+encodeURIComponent(currentCompany);installer.download='devpilot-client.py';actions.append(installer,button('复制统一流程',()=>navigator.clipboard.writeText(data.workflow).then(()=>toast('流程已复制')),'secondary'));intro.append(info,actions);root.append(intro);
 const purpose={kb_list:'按需浏览目录与项目映射',kb_resolve_project:'按 Git 地址定位当前公司项目',kb_search:'搜索历史知识，返回相关性及来源',kb_read:'读取原文、行号与版本指纹',kb_preview_save:'校验并预览待写内容',kb_confirm_save:'展示预览并确认提交；不支持时聊天确认',kb_save:'确认后提交新知识到收件箱',kb_propose_update:'提交修改建议，保留原文',kb_sync_status:'查看入库、镜像与Git同步状态'};const tools=el('details','connection-tool-list'),summary=el('summary','','查看工具职责');tools.append(summary);for(const name of data.tools)tools.append(el('p','',toolTitle(name)+'：'+purpose[name]));intro.append(tools);
 const layout=el('div','connection-layout'),nav=el('nav','connection-nav'),body=el('div','connection-body');nav.setAttribute('aria-label','接入指南章节');const sections=[];
 for(const item of data.sections){const section=el('section','connection-section');section.id='connect-'+item.id;section.append(el('h2','',item.title),markdown(item.body));body.append(section);const b=button(item.title,()=>section.scrollIntoView({behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth',block:'start'}),'connection-nav-item');nav.append(b);sections.push(section);}
 const rules=el('section','connection-section');rules.append(el('h2','','按客户端获取规则'));const tabs=el('div','actions'),code=el('pre','rule-source'),commands=el('div','actions');let selected='codex';
 for(const [key,label] of [['codex','Codex'],['devin','Devin'],['cursor','Cursor'],['codebuddy','CodeBuddy'],['claude','Claude Code']])tabs.append(button(label,()=>{selected=key;code.textContent=data.rules[key];},'secondary'));
 code.textContent=data.rules[selected];commands.append(button('复制规则',()=>navigator.clipboard.writeText(data.rules[selected]).then(()=>toast('规则已复制'))),button('下载规则',()=>downloadText('devpilot-knowledge-'+selected+'-'+data.version+'.md',data.rules[selected])));
 rules.append(tabs,code,commands,el('p','guide','配置文件检查不能证明AI每次都遵守。安装后必须新建会话检查规则版本、公司项目，以及实际检索调用。'));body.append(rules);
 if(session.user.role==='admin'){
  const management=el('section','connection-section');management.append(el('h2','','公司与项目登记'),el('p','muted','项目用于组织知识；公司访问由账号管理分配。新公司将在下一次镜像刷新时初始化。'));
  const f=el('form'),name=el('input'),mapping=el('textarea'),message=el('p','error');name.value=company;name.required=true;name.setAttribute('aria-label','公司名称');mapping.value=JSON.stringify(data.management_projects||data.projects,null,2);mapping.rows=7;mapping.required=true;mapping.setAttribute('aria-label','项目别名映射');const l=el('label','','公司名称'),m=el('label','','仓库目录名 → 项目名称（JSON）');l.append(name);m.append(mapping);const save=el('button','primary','保存公司与项目');save.type='submit';f.append(l,m,message,save);
  f.onsubmit=async e=>{e.preventDefault();save.disabled=true;try{await api('companies',{name:name.value,projects:JSON.parse(mapping.value)});toast('配置已保存，稍后重新安装客户端以更新项目映射');}catch(err){message.textContent=err.message;}finally{save.disabled=false;}};
  management.append(f,button('前往账号管理分配公司',()=>navigate('users'),'secondary'));body.append(management);
 }
 layout.append(nav,body);root.append(layout);
}
