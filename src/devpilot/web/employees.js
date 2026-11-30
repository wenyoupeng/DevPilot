'use strict';
let employeeTimer=null,employeeEpoch=0,employeeQR=null,employeeSelected=null,employeeParts=null,employeeReportCache={};
const employeeStates={queued:'等待执行',running:'采集中',needs_login:'等待扫码',needs_verification:'需要人工验证',policy_blocked:'旧版规则拦截',completed:'已完成',partial:'部分完成',failed:'未完成',cancelled:'已取消'};
const employeeTerminal=['completed','partial','failed','cancelled','policy_blocked'];
const loginStates={valid:['已登录',''],expired:['需要重新登录','warn'],verification:['需要人工验证','warn'],unknown:['未探活','gray']};
function disposeEmployees(){employeeEpoch++;employeeSelected=null;employeeParts=null;if(employeeTimer)clearTimeout(employeeTimer);employeeTimer=null;if(employeeQR)URL.revokeObjectURL(employeeQR);employeeQR=null;employeeReportCache={};}
async function employeeDownload(id,format){
 const response=await fetch('/api/admin/employees/tasks/'+id+'/'+format,{credentials:'same-origin',headers:{'X-Knowledge-Path':encodeURIComponent(currentCompany)}});
 if(!response.ok)throw Error('下载失败，请确认当前公司、登录状态和结果是否就绪');
 const blob=await response.blob(),url=URL.createObjectURL(blob),a=el('a');a.href=url;a.download=(response.headers.get('Content-Disposition')?.match(/filename="([^"]+)"/)||[])[1]||'jobs.'+(format==='json'?'json':'md');a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
function judgeCell(judge){
 const cell=el('div','employee-judge');
 if(!judge){cell.append(badge('未判断','gray'));return cell;}
 cell.append(badge(judge.verdict,judge.verdict==='推荐'?'':judge.verdict==='不建议'?'warn':'gray'),el('small','','加班风险 '+judge.overtime_risk+' · 技术匹配 '+judge.tech_match),el('p','',judge.reason));
 for(const flag of judge.red_flags||[])cell.append(el('small','employee-flag',flag.type+'：“'+flag.quote+'”'));
 return cell;
}
function employeeBadges(emp,tasks){
 const cfg=emp.config||{},mine=tasks.filter(t=>(t.parameters.employee||'boss_jobs')===emp.id),active=mine.filter(t=>!employeeTerminal.includes(t.status));
 const login=mine.some(t=>t.status==='needs_login')?'expired':(cfg.login_state||'unknown');
 const today=new Date().toLocaleDateString('sv-SE'),done=mine.filter(t=>t.status==='completed'&&new Date(t.created*1000).toLocaleDateString('sv-SE')===today).length;
 const row=el('div','employee-badges'),state=loginStates[login]||loginStates.unknown;
 row.append(badge(state[0],state[1]),badge(cfg.enabled?'每天 '+cfg.time+' 采集':'定时未启用',cfg.enabled?'':'gray'),
  badge(active.length?'进行中 '+active.length+' 项':(done?'今日已完成 '+done+' 项':'今日未运行'),active.length?'warn':'gray'));
 return row;
}
async function renderEmployees(root){
 disposeEmployees();const epoch=employeeEpoch,company=currentCompany;
 const data=await api('employees/catalog');if(epoch!==employeeEpoch)return;
 if(!data.employees.length){root.append(el('div','empty','当前公司还没有数字员工。切换到“personal”可使用职位采集员。'));return;}
 const status=el('p','guide',data.worker_online?'员工服务在线，任务串行执行。':'员工服务暂未在线，任务会排队执行；请联系管理员检查服务。');root.append(status);
 const grid=el('div','tool-grid employee-grid'),detailWrap=el('div');root.append(grid,detailWrap);
 function cardFor(emp,state){
  const c=card('');$('.card-title',c).remove();c.classList.add('tool-card','employee-card');
  c.append(el('h3','',emp.name),el('p','',emp.description||''),employeeBadges(emp,state.tasks),
   button('配置与任务',()=>{if(employeeSelected!==emp.id){employeeSelected=emp.id;employeeParts=null;lastDetail='';buildDetail(state);}detailWrap.scrollIntoView({behavior:'smooth',block:'start'});},'text-button'));
  return c;
 }
 function buildDetail(state){
  detailWrap.replaceChildren();const emp=state.employees.find(e=>e.id===employeeSelected);if(!emp){employeeParts=null;return;}
  const cfg=emp.config||{},wrap=el('div','employee-detail'),parts={};
  const head=card(emp.name);parts.badges=el('span');$('.card-title',head).append(parts.badges);
  head.append(el('p','',emp.description||''),el('p','guide','每个采集方向生成一条独立任务，结果只保留在你的账号下。不会投递简历、发起聊天或收藏职位；遇到验证码、安全验证或限流时暂停。'));
  const loginCard=card('登录状态');parts.login=el('div');loginCard.append(parts.login);
  const setup=card('员工设置'),form=el('form','employee-form'),fields=el('div','form-grid');
  function input(name,label,value,type='text'){const wrap=el('label','',label),f=el('input');f.name=name;f.type=type;f.value=value;wrap.append(f);fields.append(wrap);return f;}
  input('time','每天定时（北京时间）',cfg.time||'17:00','time');
  const limit=input('limit','每个方向详情数量（1–50）',cfg.limit||20,'number');limit.min=1;limit.max=50;limit.step=1;
  input('city','城市代码（默认北京）',cfg.city||'101010100').pattern='[0-9]{9}';
  function select(name,label,values,current){const wrap=el('label','',label),f=el('select');f.name=name;for(const v of values){const o=el('option','',v);o.value=v;if(v===current)o.selected=true;f.append(o);}wrap.append(f);fields.append(wrap);}
  select('degree','学历',['不限','学历不限','大专及以下','初中及以下','高中','中专/中技','大专','本科','硕士','博士'],cfg.degree||'不限');
  select('experience','经验',['不限','经验不限','在校/应届','1年以内','1-3年','3-5年','5-10年','10年以上'],cfg.experience||'不限');
  for(const [name,label] of [['salary_min','月薪下限（千元，0不限）'],['salary_max','月薪上限（千元，0不限）']]){const f=input(name,label,cfg[name]||0,'number');f.min=0;f.max=300;f.step=1;}
  const kwLabel=el('label','','采集方向（每行一个关键词）'),kw=el('textarea');kw.name='keywords';kw.value=(cfg.keywords||[]).join('\n');kw.rows=4;kw.maxLength=360;kwLabel.append(kw);
  const profileLabel=el('label','','求职者画像（填写后由平台模型逐条判断职位；留空则不判断）'),profile=el('textarea');profile.name='profile';profile.value=cfg.profile||'';profile.rows=3;profile.maxLength=1000;profile.placeholder='例如：北京，28岁，.NET 背景，正在做 AI 应用项目，期望月薪下限 17K';profileLabel.append(profile);
  const enableLabel=el('label','employee-check',''),enable=el('input');enable.type='checkbox';enable.name='enabled';enable.checked=cfg.enabled!==false;enableLabel.append(enable,document.createTextNode('启用每天定时采集'));
  const error=el('p','error'),actions=el('div','actions'),save=el('button','primary','保存设置');save.type='submit';
  const runNow=button('立即采集一次',async()=>{const result=await api('employees/run',{employee:emp.id});
   toast('已提交 '+result.submitted.length+' 个采集任务'+(result.skipped.length?'，'+result.skipped.length+' 个未能入队：'+result.skipped[0].error:''));await refresh();},'secondary');
  actions.append(save,runNow);
  form.append(fields,kwLabel,profileLabel,enableLabel,error,actions,el('p','guide','“立即采集”会按上面的方向各提交一条任务；同一小时内重复点击只会复用已有任务，不会产生重复。任务串行执行，接口间隔约7–9秒。'));
  form.onsubmit=async e=>{e.preventDefault();save.disabled=true;error.textContent='';
   try{const body={employee:emp.id,enabled:enable.checked,keywords:kw.value.split('\n').map(x=>x.trim()).filter(Boolean)};
    for(const item of new FormData(form)){const [k,v]=item;if(['enabled','keywords'].includes(k))continue;body[k]=['limit','salary_min','salary_max'].includes(k)?Number(v):v;}
    const saved=await api('employees/config',body);emp.config=saved.config;toast('设置已保存');}
   catch(err){error.textContent=err.message;}finally{save.disabled=false;}};
  setup.append(form);
  const reportCard=card('员工汇报');parts.report=el('div');reportCard.append(parts.report);
  const history=card('任务记录');parts.history=el('div');history.append(parts.history);
  const detailCard=card('任务详情');parts.detail=el('div');detailCard.append(parts.detail);
  const work=el('div','employee-work');work.append(history,detailCard);
  wrap.append(head,loginCard,setup,reportCard,work);detailWrap.append(wrap);employeeParts=parts;
 }
 async function paintReport(state){
  const emp=state.employees.find(e=>e.id===employeeSelected);if(!emp||!employeeParts||epoch!==employeeEpoch)return;
  const body=employeeParts.report,mine=state.tasks.filter(t=>(t.parameters.employee||'boss_jobs')===emp.id),
   latest=mine.filter(t=>t.has_result).sort((a,b)=>b.created-a.created)[0];
  if(!latest){body.replaceChildren(el('p','empty','完成一次采集后，这里展示最新汇报；历史汇报在任务记录中逐条查看。'));return;}
  const key=latest.id+':'+latest.updated;
  if(!employeeReportCache[key]){const r=await api('employees/tasks/'+latest.id+'?after=');if(epoch!==employeeEpoch||!employeeParts)return;if(r.result)employeeReportCache[key]=r.result;}
  const result=employeeReportCache[key];if(!result){body.replaceChildren(el('p','muted','汇报载入中…'));return;}
  const reports=mine.filter(t=>t.has_result).length;
  body.replaceChildren(el('p','',badge(employeeStates[latest.status]||latest.status),' ',latest.parameters.keyword+' · '+timeText(latest.created)+' · '+result.count+' 条职位'+(reports>1?'（共 '+reports+' 个方向已出汇报）':'')));
  if(result.daily_diff&&result.daily_diff.baseline_available){const n=(result.daily_diff.new_ids||[]).length;body.append(el('p','employee-diff',n?'较昨日样本新增 '+n+' 个职位':'与昨日样本一致，无新增职位'));}
  else body.append(el('p','muted','昨日无同条件记录，首次采集不标注新增。'));
  if(result.judge_summary){const s=result.judge_summary;body.append(el('p','','模型判断：推荐 '+s['推荐']+' · 一般 '+s['一般']+' · 不建议 '+s['不建议']+(s['未判断']?' · 未判断 '+s['未判断']:'')+(result.judge_pending?'（还有 '+result.judge_pending+' 条在排队判断）':'')));}
  else if(result.judge_pending)body.append(el('p','muted','已提交 '+result.judge_pending+' 条给平台模型判断，完成后自动显示。'));
  body.append(table(['判断','职位 / 公司','薪资','学历 / 经验'],result.jobs.map(j=>[judgeCell(j.judge),j.jobName+' / '+j.brandName,j.salaryDesc,(j.jobDegree||'—')+' / '+(j.jobExperience||'—')])));
  const actions=el('div','actions');actions.append(button('下载 JSON',()=>employeeDownload(latest.id,'json')),button('下载 Markdown',()=>employeeDownload(latest.id,'markdown')));
  const full=el('details');full.append(el('summary','','查看完整汇总报告'),el('pre','employee-report',result.report));
  body.append(actions,full);
 }
 let selected=null,busy=false,lastDetail='';
 async function show(row){
  const after=lastDetail.startsWith(row.id+':')?lastDetail.split(':')[2]:'';
  const r=await api('employees/tasks/'+row.id+'?after='+encodeURIComponent(after));if(epoch!==employeeEpoch||selected!==row.id||!employeeParts)return;
  const signature=[r.id,r.status,r.updated,r.progress,r.has_result].join(':');if(signature===lastDetail)return;lastDetail=signature;
  const body=employeeParts.detail;
  body.replaceChildren(badge(employeeStates[r.status]||r.status,r.status==='policy_blocked'?'warn':''),el('p','',r.message),el('p','muted',r.parameters.keyword+' · '+r.progress+'/'+r.parameters.limit+' 条详情'));
  if(r.status==='needs_login')body.append(el('p','guide','等待扫码：请到上方“登录状态”中查看二维码并验证。'));
  if(!employeeTerminal.includes(r.status))body.append(button('取消任务',async()=>{await api('employees/tasks/'+r.id+'/cancel',{});await refresh();},'text-button'));
  if(r.status==='policy_blocked')body.append(el('p','guide','这是旧版 robots 检查停止的历史任务。当前版本已移除该检查，请使用实际参数新建任务。'));
  if(r.status==='needs_verification')body.append(el('p','guide','需要在官方页面完成人工验证；请勿反复提交相同任务触发更多限流。'));
  if(r.result){
   const actions=el('div','actions');actions.append(button('下载 JSON',()=>employeeDownload(r.id,'json')),button('下载 Markdown',()=>employeeDownload(r.id,'markdown')));body.append(actions);
   body.append(table(['判断','职位 / 公司','薪资','学历 / 经验'],r.result.jobs.map(j=>[judgeCell(j.judge),j.jobName+' / '+j.brandName,j.salaryDesc,j.jobDegree+' / '+j.jobExperience])));
   const report=el('details');report.append(el('summary','','查看完整汇总报告'),el('pre','employee-report',r.result.report));body.append(report);
  }
 }
 async function paintLogin(state){
  const emp=state.employees.find(e=>e.id===employeeSelected);if(!emp||!employeeParts||epoch!==employeeEpoch)return;
  const body=employeeParts.login,cfg=emp.config||{},mine=state.tasks.filter(t=>(t.parameters.employee||'boss_jobs')===emp.id),pending=mine.find(t=>t.status==='needs_login');
  const text=loginStates[cfg.login_state]||loginStates.unknown;
  body.replaceChildren(el('p','',pending?'BOSS 登录已失效，请用官方 APP 扫码；扫码完成后点击下方“已扫码，验证登录”。':('当前登录状态：'+text[0]+(cfg.login_checked?'，检查于 '+timeText(cfg.login_checked):'，员工服务会定期检查。'))));
  if(pending){
   if(pending.has_qr){const response=await fetch('/api/admin/employees/tasks/'+pending.id+'/qr',{credentials:'same-origin',headers:{'X-Knowledge-Path':encodeURIComponent(company)}});if(response.ok&&epoch===employeeEpoch&&employeeParts){if(employeeQR)URL.revokeObjectURL(employeeQR);employeeQR=URL.createObjectURL(await response.blob());const image=el('img','employee-qr');image.alt='BOSS官方登录二维码，仅供当前账号扫码';image.src=employeeQR;body.append(image);}}
   const actions=el('div','actions');actions.append(button('已扫码，验证登录',async()=>{await api('employees/tasks/'+pending.id+'/check',{});},'primary'),button('取消任务',async()=>{await api('employees/tasks/'+pending.id+'/cancel',{});},'text-button'));body.append(actions);
  }
  const picker=el('input');picker.type='file';picker.accept='.json,application/json';picker.style.display='none';
  const importBtn=button('导入登录态文件',()=>picker.click(),'text-button');
  const importMsg=el('p','guide','也可以在自己电脑上登录后导出登录态再导入：运行 tools/boss_session_export.py，登录成功后上传生成的 boss-session.json。');
  picker.addEventListener('change',async()=>{
   if(!picker.files||!picker.files[0])return;
   try{
    const data=JSON.parse(await picker.files[0].text());
    const result=await api('employees/session',data);
    importMsg.textContent='已导入 '+result.imported+' 条登录凭证，员工下次启动时生效。';
   }catch(e){importMsg.textContent='导入失败：'+(e.message||'文件格式不正确');}
   picker.value='';
  });
  body.append(el('div','actions',importBtn),picker,importMsg);
 }
 async function refresh(){
  if(busy||epoch!==employeeEpoch)return;busy=true;
  try{const state=await api('employees/catalog');if(epoch!==employeeEpoch)return;
   status.textContent=state.worker_online?'员工服务在线，任务串行执行。':'员工服务离线，当前任务仍保留。';
   grid.replaceChildren(...state.employees.map(e=>cardFor(e,state)));
   const emp=state.employees.find(e=>e.id===employeeSelected);
   if(emp){if(!employeeParts)buildDetail(state);employeeParts.badges.replaceChildren(employeeBadges(emp,state.tasks));await paintLogin(state);await paintReport(state);
    const rows=state.tasks.filter(t=>(t.parameters.employee||'boss_jobs')===emp.id),body=employeeParts.history;body.replaceChildren();
    if(!rows.length)body.append(el('p','empty','尚未安排任务。'));
    for(const row of rows){const entry=button('',async()=>{selected=row.id;lastDetail='';await show(row);},'employee-task'+(selected===row.id?' selected':''));entry.append(el('strong','',row.parameters.keyword),el('span','',employeeStates[row.status]||row.status),el('small','',timeText(row.created)));body.append(entry);}
    if(selected&&!rows.some(r=>r.id===selected))selected=null;
    if(!selected&&rows.length)selected=rows[0].id;
    if(selected)await show({id:selected});else employeeParts.detail.replaceChildren(el('p','empty','选择一条任务查看详情。'));
   }
  }catch(e){if(epoch===employeeEpoch)status.textContent='状态刷新失败：'+e.message;}finally{busy=false;if(epoch===employeeEpoch)employeeTimer=setTimeout(refresh,6000);}
 }
 await refresh();
}
