'use strict';
let skillsEpoch=0, skillsDirty=false;
const skillsTimers=new Set(),skillsDialogs=new Set();
const skillStatus={draft:'草稿',pending:'待审核',approved:'已审核',rejected:'已退回',superseded:'草稿已修改',unqueued:'等待入队',queued:'待同步',syncing:'同步中',pushed:'已发布',published:'已发布',failed:'同步失败'};
function disposeSkills(){skillsEpoch++;for(const t of skillsTimers)clearTimeout(t);skillsTimers.clear();for(const d of skillsDialogs)d.remove();skillsDialogs.clear();skillsDirty=false;}
function skillMayLeave(){if(skillsDirty&&!window.confirm('有未保存的草稿修改，离开后这些修改将丢失。是否离开？'))return false;if(window.modelsDirty&&!window.confirm('模型配置有未保存的修改，离开后这些修改将丢失。是否离开？'))return false;return true;}
window.addEventListener('beforeunload',e=>{if(skillsDirty||window.modelsDirty){e.preventDefault();e.returnValue='';}});
function skillLater(fn,delay){const timer=setTimeout(()=>{skillsTimers.delete(timer);fn();},delay);skillsTimers.add(timer);}
function skillGuard(root){const company=currentCompany,actor=session?.user.username,epoch=skillsEpoch;return ()=>root.isConnected&&currentCompany===company&&session?.user.username===actor&&epoch===skillsEpoch;}
function skillParams(view,values={}){const p=new URLSearchParams();p.set('view',view);p.set('company',currentCompany);for(const [k,v] of Object.entries(values))p.set(k,String(v));history.replaceState(null,'','/admin/?'+p);}
function skillDialog(title){const d=el('dialog','skill-dialog'),head=el('div','dialog-title');head.append(el('h2','',title),button('关闭',()=>d.close(),'text-button'));d.append(head);document.body.append(d);skillsDialogs.add(d);d.addEventListener('close',()=>{skillsDialogs.delete(d);d.remove();},{once:true});return d;}
function skillField(label,value='',multiline=false){const wrap=el('label','',label),input=el(multiline?'textarea':'input');input.value=value;wrap.append(input);return {wrap,input};}
function skillMessages(report){const box=el('div','skill-validation');box.append(badge(report.valid?'静态校验通过':'需要修订',report.valid?'':'warn'));for(const text of report.errors||[])box.append(el('p','error',text));for(const text of report.warnings||[])box.append(el('p','muted',text));box.append(el('small','muted',report.notice));return box;}
function skillBlobDownload(name,bytes){const url=URL.createObjectURL(new Blob([bytes])),a=el('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);}
function skillFileDownload(file){if(file.download_url){const a=el('a');a.href=file.download_url;a.download=file.path.split('/').pop();a.click();return;}const bytes='text' in file?new TextEncoder().encode(file.text):Uint8Array.from(atob(file.data),x=>x.charCodeAt(0));skillBlobDownload(file.path.split('/').pop(),bytes);}

function skillCreateDialog(importing=false,after){
 const epoch=skillsEpoch,valid=()=>!!session&&epoch===skillsEpoch&&currentView==='skills',company=currentCompany,d=skillDialog(importing?'导入技能或流程':'创建技能草稿'),form=el('form'),error=el('p','error');
 const title=skillField('名称'),slug=skillField('技能标识（小写英文、数字和连字符）'),description=skillField('用途与触发场景','',true),kind=el('select'),kindLabel=el('label','','类型');
 for(const [value,text] of [['skill','标准技能包'],['workflow','Markdown 流程']]){const option=el('option','',text);option.value=value;kind.append(option);}kindLabel.append(kind);title.input.required=slug.input.required=true;title.input.maxLength=100;slug.input.pattern='[a-z0-9]+(-[a-z0-9]+)*';slug.input.maxLength=64;description.input.maxLength=2000;
 form.append(title.wrap,slug.wrap,kindLabel,description.wrap);
 const upload=el('input');upload.type='file';upload.accept='.zip,.md';if(importing){const label=el('label','','ZIP 或 Markdown 文件');upload.required=true;label.append(upload);form.append(label,el('p','muted','ZIP 最大10 MiB、解压后30 MiB、最多300个文件。仅导入文件，不执行脚本。'));}
 const submit=el('button','primary',importing?'导入为个人草稿':'创建草稿');submit.type='submit';form.append(error,submit);d.append(form);
 form.onsubmit=async event=>{event.preventDefault();submit.disabled=true;error.textContent='';try{
  const value={title:title.input.value,slug:slug.input.value,kind:kind.value,description:description.input.value,tags:[],dependencies:''};
  if(importing){const file=upload.files[0];if(!file||file.size>10*1024*1024)throw Error('请选择不超过10 MiB的 ZIP 或 Markdown');if(file.name.toLowerCase().endsWith('.zip')){const bytes=new Uint8Array(await file.arrayBuffer());let binary='';for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));value.format='zip';value.data=btoa(binary);}else{value.format='markdown';value.text=await file.text();}}
  else value.files=[{path:kind.value==='skill'?'SKILL.md':'WORKFLOW.md',text:kind.value==='skill'?'---\nname: '+value.slug+'\ndescription: '+JSON.stringify(value.description||'待补充用途与触发场景')+'\n---\n\n# '+value.title+'\n\n## 使用条件\n待补充\n\n## 输入\n待补充\n\n## 步骤\n待补充\n\n## 输出\n待补充\n\n## 验收\n待补充\n':'# '+value.title+'\n\n## 输入\n待补充\n\n## 步骤\n待补充\n\n## 输出\n待补充\n\n## 验收\n待补充\n'}];
  if(!valid()||company!==currentCompany)return;const draft=await api(importing?'skills/import':'skills/create',value);if(!valid()||company!==currentCompany)return;d.close();if(after)await after(draft.id);
 }catch(e){error.textContent=e.message;}finally{submit.disabled=false;}};d.showModal();title.input.focus();
}

function skillFilesViewer(files){
 const layout=el('div','skill-file-viewer'),list=el('div','skill-files'),body=el('div','skill-file-body');layout.append(list,body);
 function show(file){body.replaceChildren();for(const b of list.children)b.classList.toggle('selected',b.dataset.path===file.path);const head=el('div','skill-file-heading');head.append(el('strong','',file.path),button('下载此文件',()=>skillFileDownload(file),'text-button'));body.append(head);
  if('text' in file){if(file.path.endsWith('.md')){const tabs=el('div','actions'),preview=el('div');preview.append(markdown(file.text));tabs.append(button('预览',()=>preview.replaceChildren(markdown(file.text)),'text-button'),button('原文',()=>preview.replaceChildren(el('pre','skill-code',file.text)),'text-button'));body.append(tabs,preview);}else body.append(el('pre','skill-code',file.text));}
  else body.append(el('p','muted','二进制或大型资源。下载后使用本地应用查看。'));
 }
 for(const file of files){const b=button(file.path,()=>show(file),'skill-file');b.dataset.path=file.path;list.append(b);}if(files.length)show(files[0]);return layout;
}

async function renderSkills(root){
 const valid=skillGuard(root),company=currentCompany;let scope='published',serial=0;
 const toolbar=el('div','skill-toolbar'),tabs=el('div','skill-tabs'),filters=el('div','skill-filters'),search=el('input'),kind=el('select'),tag=el('input'),list=el('div','skill-list'),detail=el('section','skill-detail');
 search.placeholder='搜索名称、标识或用途';search.setAttribute('aria-label','搜索技能');tag.placeholder='筛选标签';tag.setAttribute('aria-label','标签');
 for(const [value,text] of [['','全部类型'],['skill','技能包'],['workflow','流程文档']]){const option=el('option','',text);option.value=value;kind.append(option);}kind.setAttribute('aria-label','技能类型');
 const tabButtons={};for(const [value,text] of [['published','公司技能'],['mine','我的草稿'],...(session.user.role==='owner'?[['reviews','待我审核']]:[])]){const b=button(text,async()=>{scope=value;skillParams('skills');await load();},'skill-tab');tabs.append(b);tabButtons[value]=b;}
 const actions=el('div','actions');actions.append(button('导入',()=>skillCreateDialog(true,openDraft)),button('新建技能',()=>skillCreateDialog(false,openDraft),'primary'));toolbar.append(tabs,actions);filters.append(search,kind,tag);root.append(toolbar,filters,list,detail);
 async function load(){const token=++serial;for(const [value,b] of Object.entries(tabButtons)){b.classList.toggle('active',value===scope);b.setAttribute('aria-pressed',String(value===scope));}list.replaceChildren(el('p','empty','正在加载技能…'));detail.replaceChildren();
  try{const q=new URLSearchParams({scope,q:search.value,kind:kind.value,tag:tag.value.trim()}),data=await api('skills/catalog?'+q);if(!valid()||token!==serial)return;list.replaceChildren();
   for(const item of data.items){const row=el('article','skill-row'),name=button(item.title,()=>scope==='mine'?showDraft(item.id):scope==='reviews'?showReview(item.review_id):showPublished(item.id,item.version),'skill-name'),main=el('div','skill-row-main'),meta=el('div','skill-row-meta');main.append(name,el('p','muted',item.description||'尚未填写用途'));meta.append(badge(item.kind==='skill'?'技能包':'流程'),el('code','',item.slug),badge(skillStatus[item.status]||item.status));for(const t of item.tags)meta.append(el('span','skill-tag',t));main.append(meta);row.append(main);if(item.version)row.append(el('span','skill-version','v'+item.version));if(scope==='mine')row.append(button('删除草稿',async()=>{if(!window.confirm('删除此未发布草稿？已有发布记录的技能会保留。'))return;await api('skills/delete',{id:item.id});if(valid())await load();},'text-button'));list.append(row);}
   if(!data.items.length){const empty=el('div','skill-empty');empty.append(icon('book',28),el('h2','',scope==='published'?'还没有已发布技能':scope==='mine'?'创建你的第一份技能草稿':'没有待审核技能'),el('p','muted',scope==='published'?'导入或新建草稿，审核并同步到 Gitee 后会显示在这里。':'新建或导入后即可提交审核，发布后加入公司技能库。'));list.append(empty);}if(data.bounded)list.append(el('p','muted','仅展示最近500条，请使用筛选缩小范围。'));
  }catch(e){if(valid())list.replaceChildren(el('p','error',e.message));}
 }
 async function openDraft(id){scope='mine';await load();await showDraft(id);}
 async function showDraft(id){const token=++serial;detail.replaceChildren(el('p','empty','正在读取草稿…'));try{const draft=await api('skills/draft?id='+encodeURIComponent(id));if(!valid()||token!==serial)return;detail.replaceChildren();
  const head=el('div','skill-detail-heading'),copy=el('div'),buttons=el('div','actions');copy.append(el('h2','',draft.title),el('p','muted',draft.description||''));head.append(copy,buttons);
  buttons.append(button('提交审核',async()=>{await api('skills/submit',{id,revision:draft.revision});if(!valid())return;toast('已提交审核，内容尚未推送 Gitee');await load();},'primary'),button('删除草稿',async()=>{if(!window.confirm('删除此未发布草稿及待审核申请？已有发布记录的技能会保留。'))return;await api('skills/delete',{id});if(valid())await load();},'text-button'));
  detail.append(head,el('p','skill-release-info',(draft.kind==='skill'?'技能包':'流程文档')+' · 标识 '+draft.slug+' · 修订 '+draft.revision),skillMessages(draft.validation),skillFilesViewer(draft.files),el('p','guide','草稿仅本人可见；管理员审核通过并确认 Gitee 同步后发布。'));detail.scrollIntoView({block:'start',behavior:'smooth'});
 }catch(e){if(valid())detail.replaceChildren(el('p','error',e.message));}}
 async function showPublished(id,version){const token=++serial;detail.replaceChildren(el('p','empty','正在读取版本…'));try{const pub=await api('skills/published?'+new URLSearchParams({id,version:String(version)}));if(!valid()||token!==serial)return;skillParams('skills',{skill:id,version:pub.version});detail.replaceChildren();
  const head=el('div','skill-detail-heading'),copy=el('div'),buttons=el('div','actions');copy.append(el('h2','',pub.title),el('p','muted',pub.description));head.append(copy,buttons);
  const human=location.origin+'/admin/?'+new URLSearchParams({view:'skills',company,skill:id,version:String(pub.version)}),machine=location.origin+'/client/skills/'+id+'/versions/'+pub.version+'/manifest';
  buttons.append(button('下载 ZIP',()=>{const a=el('a');a.href='/api/admin/skills/download?'+new URLSearchParams({id,version:String(pub.version),knowledge_path:company});a.download=pub.slug+'-v'+pub.version+'.zip';a.click();}),button('复制网页链接',()=>navigator.clipboard.writeText(human).then(()=>toast('链接已复制'))),button('给本地 AI',()=>navigator.clipboard.writeText('请使用已配置的公司凭据读取此技能版本：'+machine+'\n先读取 manifest，再按需读取入口文件和参考资料。也可用本地 WEN_KB_CLIENT helper：skills read --url "'+machine+'" --company "'+company+'"。按技能说明在本地执行，平台静态校验不代表已执行验证。').then(()=>toast('AI读取说明已复制')),'primary'),button('复制为草稿',()=>cloneDialog(pub)));
  const versions=el('select');versions.setAttribute('aria-label','发布版本');for(const release of pub.versions){const option=el('option','','v'+release.version);option.value=release.version;versions.append(option);}versions.value=pub.version;versions.onchange=()=>showPublished(id,Number(versions.value));detail.append(head,versions,el('p','skill-release-info','v'+pub.version+' · Git '+pub.git_commit),el('p','muted','依赖：'+(pub.dependencies||'未声明额外依赖')),skillFilesViewer(pub.files),el('p','guide','撤销平台访问不会收回已下载或克隆的文件。脚本需在本地核对后执行。'));detail.scrollIntoView({block:'start',behavior:'smooth'});
 }catch(e){if(valid())detail.replaceChildren(el('p','error',e.message));}}
 function cloneDialog(pub){const d=skillDialog('复制为个人草稿'),slug=skillField('新技能标识',pub.slug.slice(0,50)+'-copy'),message=el('p','error');d.append(slug.wrap,message,button('创建草稿',async()=>{try{const draft=await api('skills/clone',{id:pub.id,version:pub.version,slug:slug.input.value});if(!valid())return;d.close();await openDraft(draft.id);}catch(e){message.textContent=e.message;}},'primary'));d.showModal();}
 async function showReview(id){const token=++serial;try{const review=await api('skills/review?id='+encodeURIComponent(id));if(!valid()||token!==serial)return;detail.replaceChildren();const title=el('h2','',review.snapshot.title+' · 审核快照'),note=skillField('审核备注','',true),error=el('p','error'),actions=el('div','actions');
  actions.append(button('退回修改',()=>decide('reject')),button('通过并同步到 Gitee',()=>decide('approve'),'primary'));detail.append(title,el('p','muted','提交人：'+review.owner+' · 修订 '+review.revision),skillMessages(review.validation));const diff=el('details'),summary=el('summary','','查看与已发布版本的差异');diff.append(summary,el('pre','skill-code',review.diff||'内容无变化'));diff.open=true;detail.append(diff,skillFilesViewer(review.snapshot.files),note.wrap,error,actions);detail.scrollIntoView({block:'start',behavior:'smooth'});
  async function decide(decision){try{const result=await api('skills/decide',{id,decision,sha256:review.sha256,note:note.input.value});if(!valid())return;toast(result.status==='queued'?'审核通过，等待 Gitee 同步':'已退回');await load();}catch(e){if(valid())error.textContent=e.message;}}
 }catch(e){if(valid())detail.replaceChildren(el('p','error',e.message));}}
 search.oninput=()=>skillLater(()=>{if(valid())load();},250);kind.onchange=tag.onchange=load;
 await load();const params=new URLSearchParams(location.search);if(valid()&&params.get('skill'))await showPublished(params.get('skill'),params.get('version')||1);
}
