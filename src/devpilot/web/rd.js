'use strict';

/*
 * 研发组页面每 3 秒静默轮询一次：只更新进行中的任务详情、员工任务列表与
 * 工位汇总，不重建表单，也不打断正在输入的内容；轮询失败一律静默。
 * 「数字工作室」把员工渲染成办公室工位上的小人，点小人打开抽屉完成
 * 派活、看任务、改配置；小人动画只是对上次读取快照的表现（见 studio.js）。
 */
let rdEpoch=0,rdState=null;

const RD_STATUS_LABELS={
 not_started:'未开始',queued:'排队中',running:'运行中',waiting_approval:'等待审批',
 waiting_user:'等待用户执行',waiting_info:'等待补信息',succeeded:'成功',failed:'失败',
 cancelling:'取消中',cancelled:'已取消',skipped:'跳过',paused:'已暂停'
};
const RD_PHASE_LABELS={pending:'待处理',running:'处理中',succeeded:'已完成',failed:'失败',skipped:'已跳过',cancelled:'已取消'};
const RD_CONFIG_LABELS={
 platform_settings:'平台配置',
 'employee.project_id':'所属项目','employee.memory':'Memory','employee.prompt':'Prompt',
 'employee.baseline_branch':'基线分支','employee.executor':'默认执行器','employee.model':'默认模型',
 'employee.tools':'工具','employee.skills':'Skills','employee.check_commands':'固定检查命令',
 'employee.rework_limit':'返工次数','employee.concurrency_limit':'员工并发上限',
 'platform.global_concurrency':'全局并发上限','platform.idle_timeout_seconds':'无进展超时时间',
 'platform.lease_duration_seconds':'租约期限','platform.lease_grace_seconds':'失联隔离宽限期',
 'platform.retry_limit':'故障重试上限','platform.retention_days':'执行输出保留期限',
 'platform.allowed_executors':'授权执行器','platform.allowed_models':'授权模型',
 'platform.allowed_tools':'授权工具','platform.allowed_skills':'授权 Skills',
 'platform.node_retry_limits':'节点级重试上限'
};
const RD_EVENT_LABELS={
 task_created:'任务已创建',cancel_requested:'已请求取消',human_decided:'人工决定已提交',
 human_rejected:'人工决定被拒绝',human_requested:'等待人工处理',
 node_queued:'节点已排队',node_skipped:'节点已跳过',attempt_started:'开始尝试',attempt_finished:'尝试结束',
 timeout_stop_pending:'等待确认进程停止',configuration_revalidated:'配置已补齐',
 dispatch_blocked_authorization:'执行授权阻塞',task_blocked_authorization:'任务授权阻塞',
 dispatch_blocked_missing_config:'缺少执行配置',retry_queued:'故障重试已排队',rework_queued:'代码返工已排队',
 lease_claimed:'Worker 已领取',lease_quarantined:'租约过期 · 隔离中',lease_reconciled:'租约已恢复 · 重新排队',
 lease_checkpoint_confirmed:'现场已保存',lease_exit_confirmed:'进程已确认退出',lease_released:'租约已释放',
 attempt_fenced:'尝试被中止',checkpoint_blocked:'现场保存受阻',attempt_paused:'转人工处理',cli_progress:'执行进展',
 cli_prompt:'下发提示词',artifact_publish_started:'开始保存产物',artifact_published:'产物已保存',
 artifact_publish_failed:'产物保存失败',artifact_publish_recovered:'产物已恢复',artifact_expired:'产物已过期',
 artifact_expiry_scheduled:'产物已计划清理',artifact_delete_failed:'产物清理失败',
 tool_call_decision:'工具调用决策',tool_approval_granted:'工具审批已生效'
};
const RD_HUMAN_LABELS={sql_feedback:'等待用户执行 SQL',missing_information:'补充任务信息',
 timeout:'无进展超时',cleanup_failed:'清理失败',rework_exhausted:'返工次数已用尽',retry_exhausted:'故障重试已用尽',
 execution_unavailable:'执行环境待配置',authorization_revoked:'执行授权已撤销',reconcile_required:'等待核对外部操作结果',
 execution_review:'继续执行确认',delivery_review:'隔离交付确认',delivery_reconcile:'交付结果待核对',knowledge_governance:'知识草稿确认',tool_approval:'工具调用审批'};
const RD_NODE_LABELS={
 validate:'校验任务',repository:'准备仓库',environment:'准备执行环境',execute:'执行任务',
 checks:'固定检查',human:'人工处理',delivery:'交付结果',knowledge:'知识沉淀',cleanup:'清理环境'
};
const RD_ARTIFACT_LABELS={
 cli_transcript:'执行输出',check_transcript:'检查输出',test_report:'测试报告',checks:'检查结果',
 diff:'代码差异',patch:'补丁',report:'报告',log:'日志',delivery_manifest:'交付清单',
 delivery_bundle:'交付包',delivery_receipt:'交付回执',knowledge_candidate:'知识草稿',
 cli_session:'执行会话',workspace_snapshot:'工作区快照'
};
const RD_ARTIFACT_STATUS_LABELS={
 available:'可用',publishing:'保存中',failed:'保存失败',expired:'已清理',deleting:'清理中',delete_failed:'清理失败'
};
const RD_STATUS_BADGES={succeeded:'',running:'board',queued:'gray',not_started:'gray',waiting_approval:'warn',waiting_user:'warn',waiting_info:'warn',failed:'bad',cancelling:'warn',cancelled:'gray',skipped:'gray',paused:'warn'};
const RD_TERMINAL=['succeeded','failed','cancelled','skipped'];
const RD_DRAWER_TABS=[['assign','派活'],['tasks','任务'],['memory','记忆'],['config','配置']];
const RD_PROMPT_PHRASES=['改动尽量小，不做无关重构','先补测试，再改实现','提交说明使用中文'];
let rdDrawerSeq=0;

function disposeRD(){
 rdEpoch++;
 if(rdState){
  if(rdState.idleTimer)clearInterval(rdState.idleTimer);
  if(rdState.pollTimer)clearInterval(rdState.pollTimer);
  if(rdState.drawer)rdState.drawer.close();
 }
 rdState=null;
}

function rdAlive(epoch){return !!rdState&&epoch===rdEpoch;}
function rdValue(value){return value===undefined||value===null?'':String(value);}
function rdGroup(tag,cls,...children){const node=el(tag,cls);node.append(...children.filter(Boolean));return node;}
function rdReadable(value){
 if(value===undefined||value===null)return '';
 if(typeof value==='string')return value;
 try{return JSON.stringify(value,null,2);}catch{return String(value);}
}
function rdStatus(value){const key=rdValue(value);return RD_STATUS_LABELS[key]||key||'未记录';}
function rdPhaseStatus(value){const key=rdValue(value);return RD_PHASE_LABELS[key]||key||'未记录';}
function rdNode(value){const key=rdValue(value);return RD_NODE_LABELS[key]||key||'未命名节点';}
function rdBadge(value){const key=rdValue(value);return badge(rdStatus(key),RD_STATUS_BADGES[key]||'gray');}
function rdLeaseBadge(lease){const status=lease&&lease.status;if(status!=='quarantined')return null;return badge('租约隔离 · 等待核对旧进程','warn');}
function rdHumanBadge(value){const key=rdValue(value);const labels={open:'待处理',accepted:'已接受',rejected:'已拒绝'};return badge(labels[key]||key||'未记录',key==='accepted'?'board':key==='rejected'?'bad':'warn');}
function rdConfigReason(value){
 const text=rdValue(value);
 const human=text.match(/^等待人工处理：(.+)$/);
 if(human)return RD_HUMAN_LABELS[human[1]]||'等待人工处理';
 return text.replace(/缺少配置：(.+)/,(all,fields)=>'缺少配置：'+fields.split(/[,，]\s*/).map(field=>RD_CONFIG_LABELS[field.trim()]||field.trim()).join('、'));
}
function rdEventLabel(value){const key=rdValue(value);return RD_EVENT_LABELS[key]||key||'状态变化';}
function rdEventSummary(event){
 const payload=event?.payload||{};
 if(event?.kind==='task_created'){
  const missing=Array.isArray(payload.missing)?payload.missing.map(item=>RD_CONFIG_LABELS[item]||item).join('、'):'';
  return missing?'任务已创建 · 缺少配置：'+missing:'任务已创建 · '+rdStatus(payload.status);
 }
 if(event?.kind==='cancel_requested')return '已请求取消任务';
 if(event?.kind==='human_decided')return '人工决定：'+rdValue(payload.decision||'已提交');
 if(event?.kind==='human_rejected')return '人工决定被拒绝';
 if(event?.kind==='cli_prompt')return '';
 if(event?.kind==='tool_call_decision'){
  const decision={allow:'自动允许',deny:'已拒绝',human:'转人工审批'}[rdValue(payload.decision)]||rdValue(payload.decision);
  return '工具 '+rdValue(payload.tool||'未知')+' · '+decision+(payload.reason?'：'+rdValue(payload.reason):'');
 }
 if(event?.kind==='tool_approval_granted')return '已把 '+rdValue(payload.tool)+' 加入当前任务授权'+(payload.operation?'，并批准 '+rdValue(payload.operation):'');
 if(event?.kind==='attempt_finished'){
  const result=payload.result||{};
  const text=[result.message,result.reason,payload.error].find(value=>typeof value==='string'&&value);
  return text?rdStatus(payload.status)+'：'+text:rdStatus(payload.status);
 }
 return [event?.message,event?.summary,event?.error,payload.message,payload.summary,payload.error,payload.reason]
  .find(value=>typeof value==='string'&&value)||'';
}
function rdItems(value){
 if(Array.isArray(value))return value.map(x=>String(x).trim()).filter(Boolean);
 return String(value||'').split(/[\n,，]/).map(x=>x.trim()).filter(Boolean);
}
function rdLines(value){
 if(Array.isArray(value))return value.map(x=>String(x).trim()).filter(Boolean);
 return String(value||'').split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
}
function rdTextLines(value){return Array.isArray(value)?value.join('\n'):rdValue(value);}
function rdNumber(value){
 if(value===undefined||value===null||value==='')return undefined;
 const n=Number(value);return Number.isFinite(n)?n:undefined;
}
function rdEmployeeId(employee){return rdValue(employee?.id||employee?.employee_id||employee?.project_id);}
function rdProjectId(project){return rdValue(project?.id||project?.project_id||project?.name);}
function rdProjectName(project){return rdValue(project?.name||project?.project||project?.display_name||rdProjectId(project));}
function rdTaskId(task){return rdValue(task?.id||task?.task_id);}

function rdControl(label,name,value,options={}){
 const wrapper=el('label','rd-field',label),id='rd-'+name+'-'+Math.random().toString(36).slice(2,8);
 let control=el(options.multiline?'textarea':(options.select?'select':'input'));
 control.id=id;control.name=name;control.required=!!options.required;
 if(options.multiline){control.rows=options.rows||4;control.value=rdValue(value);}
 else if(options.select){for(const item of options.options||[]){const option=el('option','',item.label??item);option.value=item.value??item;if((item.value??item)===value)option.selected=true;control.append(option);}}
 else {control.type=options.type||'text';control.value=rdValue(value);if(options.min!==undefined)control.min=String(options.min);if(options.max!==undefined)control.max=String(options.max);if(options.step!==undefined)control.step=String(options.step);}
 control.setAttribute('aria-label',label);wrapper.append(control);return {wrapper,control};
}

function rdFormActions(saveLabel='保存'){
 const actions=el('div','actions');const save=el('button','primary',saveLabel);save.type='submit';actions.append(save);return {actions,save};
}

function rdPanel(title,content,actions){
 const cardNode=card(title);if(actions){const titleNode=$('.card-title',cardNode);titleNode.append(actions);}
 if(content)cardNode.append(content);return cardNode;
}

function rdFormGroup(title,note){
 const group=el('section','rd-form-group');
 group.append(el('h3','',title));if(note)group.append(el('p','muted',note));
 return group;
}

function rdEmployeeSummary(employee){
 const counts=employee.summary||{};
 const waiting=(counts.waiting_approval||0)+(counts.waiting_user||0)+(counts.waiting_info||0);
 const bits=[];if(counts.running)bits.push('运行中 '+counts.running);if(counts.queued)bits.push('排队 '+counts.queued);if(waiting)bits.push('等待处理 '+waiting);
 return bits.join(' · ')||'暂无进行中的任务';
}

function rdNormalizeEmployees(data){
 const employees=Array.isArray(data?.employees)?data.employees:[];
 const projects=Array.isArray(data?.projects)?data.projects:[];
 return {employees,projects};
}

function rdNoticeIcon(){
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 for(const [key,value] of Object.entries({viewBox:'0 0 24 24',width:'22',height:'22',fill:'none',stroke:'currentColor','stroke-width':'1.6','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',focusable:'false'}))svg.setAttribute(key,value);
 const circle=document.createElementNS(svg.namespaceURI,'circle');circle.setAttribute('cx','12');circle.setAttribute('cy','12');circle.setAttribute('r','8.5');
 const stem=document.createElementNS(svg.namespaceURI,'path');stem.setAttribute('d','M12 7.4v5.4');
 const dot=document.createElementNS(svg.namespaceURI,'path');dot.setAttribute('d','M12 16.2v.6');
 svg.append(circle,stem,dot);return svg;
}

/* 卡点票：所有阻断入口共用。actions 可传按钮节点，或传 {label,onClick,className}；对象形式的 onClick 会收到按钮本身。 */
function rdBlocker({title,reason,actions=[],station}){
 const ticket=el('div','rd-blocker');ticket.setAttribute('role','status');
 const stub=el('div','rd-blocker-stub');
 if(station)stub.append(el('span','rd-blocker-station',station));
 else{stub.classList.add('rd-blocker-stub-icon');stub.append(rdNoticeIcon());}
 const tear=el('span','rd-blocker-tear');tear.setAttribute('aria-hidden','true');
 const body=el('div','rd-blocker-body');
 body.append(el('strong','rd-blocker-title',title));
 if(reason)body.append(el('p','rd-blocker-reason',reason));
 const nodes=[];
 actions.forEach((action,index)=>{
  if(!action)return;
  if(action instanceof Node){nodes.push(action);return;}
  const run=action.onClick||(()=>{});
  const node=button(action.label||'处理',()=>run(node),action.className||(index===0?'primary':'secondary'));
  nodes.push(node);
 });
 if(nodes.length)body.append(rdGroup('div','rd-blocker-actions',...nodes));
 ticket.append(stub,tear,body);return ticket;
}

function rdRequirementInfo(){
 const data=rdState?.requirementsData;
 return {enabled:!!data?.enabled,repositories:Array.isArray(data?.repositories)?data.repositories:[]};
}

function rdProjectRepositoryBound(projectId){
 const id=rdValue(projectId);
 return rdRequirementInfo().repositories.some(item=>rdValue(item.project_id)===id);
}

function rdTaskTotal(){
 return (rdState?.employees||[]).reduce((total,employee)=>total+Object.values(employee.summary||{}).reduce((sum,value)=>sum+(Number(value)||0),0),0);
}

function rdRouteStations(){
 const projects=rdState?.projects||[],employees=rdState?.employees||[];
 const requirement=rdRequirementInfo(),profiles=Array.isArray(rdState?.profilesData?.profiles)?rdState.profilesData.profiles:[];
 const confirmed=profiles.filter(item=>item.status==='confirmed').length;
 const profileTotal=Math.max(profiles.length,projects.length);
 const tasks=rdTaskTotal();
 const stations=[
  {key:'project',name:'登记项目',short:'项目',done:projects.length>0,status:projects.length?projects.length+' 个项目':'未登记'},
  {key:'employee',name:'招同事',short:'同事',done:employees.length>0,status:employees.length?employees.length+' 位同事':'办公室空着'},
 ];
 if(requirement.enabled){
  stations.push(
   {key:'repository',name:'绑仓库',short:'仓库',done:requirement.repositories.length>0,status:requirement.repositories.length?requirement.repositories.length+' 个仓库':'未绑定'},
   {key:'profile',name:'确认画像',short:'画像',done:confirmed>0,status:'已确认 '+confirmed+'/'+profileTotal},
  );
 }
 stations.push({key:'assign',name:'派第一个活',short:'派活',done:tasks>0,status:tasks?tasks+' 个历史任务':'未派活'});
 return stations;
}

async function rdLoadRouteExtras(epoch){
 const [requirements,profiles,changes]=await Promise.all([
  api('rd/requirements').catch(()=>null),
  api('rd/profiles').catch(()=>null),
  api('rd/profile-changes').catch(()=>null),
 ]);
 if(!rdAlive(epoch))return;
 rdState.requirementsData=requirements||{enabled:false,repositories:[],requirements:[]};
 rdState.profilesData=profiles||{profiles:[]};
 rdState.changesData=changes||{changes:[]};
 if(rdState.requirementsButton)rdState.requirementsButton.hidden=!rdRequirementInfo().enabled;
 rdRenderJourney();
}

async function rdReloadOfficeData(epoch){
 rdState?.loadErrorHost?.replaceChildren();
 await Promise.all([rdLoadOptions(epoch),rdLoadEmployees(epoch),rdLoadRouteExtras(epoch)]);
 rdQueueMissingProfileAnalysis(epoch);
}

async function rdReloadOffice(){
 try{await rdReloadOfficeData(rdEpoch);}
 catch(err){rdRenderOfficeError(err.message||'研发组读取失败');}
}

function rdRenderOfficeError(message){
 const host=rdState?.loadErrorHost;if(!host)return;
 const retry=button('重新读取',rdReloadOffice,'primary');
 host.replaceChildren(rdBlocker({
  title:'研发组暂时读不到数据',
  reason:(message||'研发组读取失败')+'。可以重试；如果一直这样，请联系平台管理员检查研发服务。',
  actions:[retry],station:'读取'
 }));
}

function rdRenderJourney(){
 rdRenderRoute();rdRenderReminders();
}

function rdRenderRoute(){
 const host=rdState?.routeHost;if(!host)return;
 host.replaceChildren();
 if(!rdState.readAt)return;
 const stations=rdRouteStations(),currentIndex=stations.findIndex(item=>!item.done),finished=currentIndex===-1;
 const route=el('ol','rd-route'+(finished?' rd-route--done':'')+(rdState.routeAnimated?'':' rd-route--animate'));
 route.setAttribute('aria-label','开工线路');
 stations.forEach((station,index)=>{
  const item=el('li','rd-route-stop'+(station.done?' done':'')+(!finished&&index===currentIndex?' current':''));
  item.style.setProperty('--i',String(index));item.style.setProperty('--delay',(index*70)+'ms');
  if(!finished&&index===currentIndex)item.setAttribute('aria-current','step');
  const before=el('span','rd-route-link rd-route-link-before'),after=el('span','rd-route-link rd-route-link-after'),dot=el('span','rd-route-dot');
  before.setAttribute('aria-hidden','true');after.setAttribute('aria-hidden','true');dot.setAttribute('aria-hidden','true');
  const text=el('span','rd-route-text');
  text.append(el('span','rd-route-name',station.name),el('small','rd-route-status',station.status));
  item.append(before,dot,text,after);route.append(item);
 });
 host.append(route);
 if(!finished){
  const station=stations[currentIndex],spec=rdRouteTicketSpec(station.key);
  if(spec){
   const wrap=el('div','rd-route-ticket');
   wrap.style.setProperty('--at',((currentIndex+.5)/stations.length*100).toFixed(3)+'%');
   wrap.append(rdBlocker(spec));host.append(wrap);
  }
 }
 if(!rdState.routeAnimated){
  rdState.routeAnimated=true;
  setTimeout(()=>{host.querySelector('.rd-route')?.classList.remove('rd-route--animate');},1000);
 }
}

function rdRouteTicketSpec(key){
 const first=(rdState?.employees||[])[0];
 if(key==='project')return{
  station:'项目',title:'还没有可用的 Git 项目',
  reason:'研发同事只能接手已登记 Git 地址的项目。登记后回到这里，线路会自动往下走。',
  actions:[{label:'去登记项目',onClick:()=>navigate('users')},{label:'重新读取',onClick:()=>rdReloadOffice()}]
 };
 if(key==='employee')return{
  station:'同事',title:'办公室还空着',
  reason:'招一位同事并绑定一个项目，他就能接活了。',
  actions:[{label:'招一位同事',onClick:btn=>rdOpenNewEmployee(btn)}]
 };
 if(key==='repository')return{
  station:'仓库',title:'需求还没有落地的仓库',
  reason:'绑定仓库后，产品组才能把需求交给研发同事。',
  actions:[{label:'绑定仓库',onClick:btn=>rdOpenRequirements(btn)}]
 };
 if(key==='profile'){
  const running=rdState?.profileAutomation?.running===true;
  return{
   station:'画像',title:running?'AI 正在自动建立项目画像':'项目画像等待确认',
   reason:running?'系统正在阅读仓库资料并起草画像，不需要你手写；完成后核对确认即可。':'AI 会阅读仓库资料自动起草画像，不需要你手写；核对确认后，需求归属判断就会启用。',
   actions:[{label:running?'查看分析进度':'查看项目地图',onClick:()=>rdGoProjectMap(rdEpoch)}]
  };
 }
 if(key==='assign')return{
  station:'派活',title:'还没有派过活',
  reason:'点一位同事，写下需求和验收条件就能开工。',
  actions:[{label:'给'+rdValue(first?.project_name||first?.project_id||'同事')+'派活',onClick:btn=>rdOpenEmployee(first,btn,'assign')}]
 };
 return null;
}

function rdRenderReminders(){
 const host=rdState?.reminderHost;if(!host)return;
 host.replaceChildren();
 const rows=[];
 for(const employee of rdState?.employees||[]){
  const summary=employee.summary||{},waiting=(summary.waiting_approval||0)+(summary.waiting_user||0)+(summary.waiting_info||0);
  const project=rdValue(employee.project_name||employee.project_id||'项目');
  if(waiting>0){
   const open=button('去处理',()=>rdOpenEmployee(employee,open,'tasks'),'secondary');
   rows.push(rdGroup('div','rd-reminder-row',el('p','',project+' 有 '+waiting+' 个任务等你处理'),open));
  }
  if(employee.project_authorized===false){
   const hire=button('招一位同事接手',()=>rdOpenNewEmployee(hire),'secondary');
   rows.push(rdGroup('div','rd-reminder-row',el('p','',project+' 的执行授权已撤销'),hire));
  }
 }
 const pending=(Array.isArray(rdState?.changesData?.changes)?rdState.changesData.changes:[]).filter(item=>item.status==='pending').length;
 if(pending){
  const confirm=button('去确认',()=>rdStudioGroup('product',rdEpoch),'secondary');
  rows.push(rdGroup('div','rd-reminder-row',el('p','',pending+' 条画像变更待确认'),confirm));
 }
 host.hidden=!rows.length;
 if(rows.length)host.append(el('div','rd-reminders-title','需要你处理'),...rows);
}

function rdFocusProjectMap(){
 const panel=rdState?.groupPanel;if(!panel)return false;
 const heading=Array.from(panel.querySelectorAll('h3')).find(item=>item.textContent.trim()==='项目地图');
 if(!heading)return false;
 heading.tabIndex=-1;
 heading.scrollIntoView({block:'start',behavior:studioReduced()?'auto':'smooth'});
 heading.focus({preventScroll:true});
 return true;
}

async function rdGoProjectMap(epoch){
 await rdStudioGroup('product',epoch);
 requestAnimationFrame(()=>rdFocusProjectMap());
}

function rdOptionItems(items,selected=[]){
 const values=new Set(),options=[];
 for(const item of items||[]){
  const value=rdValue(typeof item==='string'?item:(item?.id||item?.value));
  if(!value||values.has(value))continue;
  values.add(value);options.push({value,label:rdValue(typeof item==='string'?item:(item.label||value))});
 }
 for(const value of selected||[])if(value&&!values.has(value)){values.add(value);options.push({value,label:value+'（已保存）'});}
 return options;
}

function rdChoices(label,name,items,selected=[]){
 const wrapper=el('fieldset','rd-choice-field'),legend=el('legend','',label),choices=el('div','rd-choice-list');
 wrapper.append(legend,choices);
 const options=rdOptionItems(items,selected),chosen=new Set(selected||[]);
 if(!options.length)choices.append(el('p','muted rd-choice-empty','暂无可选项'));
 for(const option of options){
  const row=el('label','rd-choice'),input=el('input');input.type='checkbox';input.name=name;input.value=option.value;input.checked=chosen.has(option.value);
  const check=el('span','rd-choice-check');check.setAttribute('aria-hidden','true');check.append(icon('check',11));
  row.append(input,check,el('span','',option.label));choices.append(row);
 }
 return {wrapper,values:()=>Array.from(choices.querySelectorAll('input:checked'),input=>input.value)};
}

function rdAuthorized(field,items){
 const allowed=rdState.options?.settings?.[field];
 return Array.isArray(allowed)?(items||[]).filter(item=>allowed.includes(item.id)):(items||[]);
}
function rdExecutorOptions(selected){
 return rdOptionItems(rdAuthorized('allowed_executors',rdState.options?.executors),selected?[selected]:[]);
}
function rdModels(executor,selected){
 const available=rdState.options?.executors?.find(item=>item.id===executor)?.models||[];
 return rdOptionItems(rdAuthorized('allowed_models',available),selected?[selected]:[]);
}
function rdProjectCatalog(projectId){
 return (rdState.options?.projects||[]).find(item=>item.id===projectId)||{};
}
function rdBranchNames(info){
 return [...new Set((Array.isArray(info?.branches)?info.branches:[]).map(item=>rdValue(item.id??item)).filter(Boolean))].sort();
}
function rdRenderRepositoryPanel(panel,info){
 if(!panel)return;
 panel.replaceChildren();
 const status=rdValue(info?.repository_status||'unmapped');
 const labels={available:'分支可用',empty:'空仓库',unmapped:'未拉取'};
 const style=status==='available'?'':status==='empty'?'warn':'gray';
 const names=rdBranchNames(info),head=el('div','rd-repo-head');
 head.append(badge(labels[status]||status,style),el('span','muted',names.length+' 个分支'+(info?.default_branch?' · 默认 '+info.default_branch:'')));
 panel.append(head);
 const list=el('div','rd-branch-list');
 if(!names.length)list.append(el('span','muted','暂无分支'));else for(const branch of names)list.append(badge(branch,branch===info?.default_branch?'':'gray'));
 panel.append(list);
}
async function rdLoadOptions(epoch){
 const data=await api('rd/options');if(!rdAlive(epoch))return;
 rdState.options=data;
}

/* ---------- 办公室地板 ---------- */

async function rdLoadEmployees(epoch){
 const data=await api('rd/employees');if(!rdAlive(epoch))return;
 const normalized=rdNormalizeEmployees(data);
 rdState.employees=normalized.employees;rdState.projects=normalized.projects;rdState.readAt=new Date();
 rdRenderFloor();
 if(rdState.selectedEmployee){
  const found=rdState.employees.find(x=>rdEmployeeId(x)===rdState.selectedEmployee);
  if(found)await rdLoadEmployee(found,epoch);
  else{rdState.selectedEmployee=null;rdState.selectedTask=null;rdState.taskDetail=null;rdState.timelineEvents=[];rdState.timelineCursor=null;rdState.timelineCanPage=false;rdCloseDrawer();}
 }
}

function rdRenderFloor(){
 const floor=rdState?.floor;if(!floor)return;
 if(rdState.floorWrap)rdState.floorWrap.hidden=rdState.group!=='dev';
 const idleMem={};
 for(const desk of floor.querySelectorAll('.studio-desk[data-state="idle"]'))
  idleMem[desk.dataset.employee]={idle:desk.dataset.idle,next:desk._idleNext};
 floor.replaceChildren();
 for(const employee of rdState.employees){
  const desk=studioDesk(employee,(emp,node)=>rdOpenEmployee(emp,node));
  const mem=idleMem[rdEmployeeId(employee)];
  if(mem&&desk.dataset.state==='idle'&&mem.idle){
   desk.dataset.idle=mem.idle;if(mem.next)desk._idleNext=mem.next;
   const bubble=desk.querySelector('.studio-bubble');if(bubble)bubble.textContent=STUDIO_IDLE_BUBBLES[mem.idle]||mem.idle;
  }
  floor.append(desk);
 }
 floor.append(studioEmptyDesk(desk=>rdOpenNewEmployee(desk)));
 rdMarkFloor();
 rdRenderJourney();
 if(rdState.readAtNode)rdState.readAtNode.textContent=rdState.readAt?'状态读取于 '+rdState.readAt.toLocaleTimeString('zh-CN',{hour12:false}):'尚未读取';
}

/* 只刷新地板：任务状态变化后重读快照更新工位小人；员工抽屉开着时同步徽标与汇总，不重建抽屉内容。失败静默。 */
async function rdRefreshFloor(epoch){
 try{
  const data=await api('rd/employees');if(!rdAlive(epoch))return;
  const normalized=rdNormalizeEmployees(data);
  rdState.employees=normalized.employees;rdState.projects=normalized.projects;rdState.readAt=new Date();
  rdRenderFloor();
  const d=rdState.drawer;
  if(d?.kind==='employee'){
   const found=rdState.employees.find(x=>rdEmployeeId(x)===d.employeeId);
   if(found){const derived=studioDerive(found);d.badgeHost?.replaceChildren(badge(derived.badge[0],derived.badge[1]));if(d.subHost)d.subHost.textContent=rdEmployeeSummary(found);}
  }
 }catch{/* 地板刷新失败不打断当前操作 */}
}

function rdMarkFloor(){
 if(!rdState?.floor)return;
 for(const desk of rdState.floor.querySelectorAll('.studio-desk'))
  desk.classList.toggle('open',desk.dataset.employee===rdState.selectedEmployee&&rdState.drawer?.kind==='employee');
}

/* ---------- 抽屉 ---------- */

function rdCloseDrawer(){if(rdState?.drawer)rdState.drawer.close();}

/* 抽屉关闭后的焦点归还：trigger 可能已脱离文档（地板重建），按选择器找当前地板上的对应控件。 */
function rdDrawerFocus(trigger,selectors=[]){
 if(trigger&&trigger.isConnected){trigger.focus();return;}
 for(const sel of selectors){
  if(!sel)continue;const node=document.querySelector(sel);
  if(node&&node.isConnected){node.focus();return;}
 }
 const first=rdState?.floor?.querySelector('.studio-desk');if(first&&first.isConnected)first.focus();
}

function rdDrawerHead(title,subtitle,extra){
 const head=el('div','studio-drawer-head');
 const heading=el('h2','',title);heading.tabIndex=-1;
 const titleWrap=rdGroup('div','studio-drawer-title',heading);
 const subHost=el('p','studio-drawer-sub',subtitle||'');titleWrap.append(subHost);
 const actions=el('div','studio-drawer-actions');
 if(extra)actions.append(extra);
 head.append(titleWrap,actions);
 return {head,titleWrap,subHost,actions,heading};
}

function rdOpenEmployee(employee,trigger,initialTab){
 if(!rdAlive(rdEpoch))return;
 const id=rdEmployeeId(employee);if(!id)return;
 rdCloseDrawer();
 const name=rdValue(employee.project_name||employee.project_id||'研发员工'),looks=studioLooks(id);
 const derived=studioDerive(employee);
 rdState.selectedTask=null;rdState.taskDetail=null;rdState.timelineEvents=[];rdState.timelineCursor=null;rdState.timelineCanPage=false;
 const waiting=(employee.summary?.waiting_approval||0)+(employee.summary?.waiting_user||0)+(employee.summary?.waiting_info||0);
 rdState.drawerTab=initialTab||(waiting>0?'tasks':'assign');
 const shell=studioDrawer('同事 · '+name,{onClose:()=>{
  if(!rdState)return;
  rdState.drawer=null;rdState.detail=null;rdState.selectedEmployee=null;rdState.selectedTask=null;rdState.taskDetail=null;
  rdMarkFloor();
  rdDrawerFocus(trigger,['.studio-desk[data-employee="'+CSS.escape(id)+'"]']);
 }});
 const reread=button('重新读取',()=>{const current=rdState?.employeeDetail||employee;rdLoadEmployee(current,rdEpoch);},'secondary');
 const {head,titleWrap,subHost,actions,heading}=rdDrawerHead(name,rdEmployeeSummary(employee),reread);
 const bust=el('span','studio-bust');bust.setAttribute('aria-hidden','true');bust.append(studioSceneSvg(looks.style,{bust:true}));
 bust.style.setProperty('--shirt',looks.shirt);bust.style.setProperty('--hair',looks.hair);bust.style.setProperty('--skin',looks.skin);
 const badgeHost=el('span','studio-drawer-badge');badgeHost.append(badge(derived.badge[0],derived.badge[1]));
 head.prepend(bust);titleWrap.append(badgeHost);
 actions.append(iconButton('close','关闭',()=>shell.close()));
 const seq=++rdDrawerSeq;
 const tabBar=el('div','studio-tabs');tabBar.setAttribute('role','tablist');tabBar.setAttribute('aria-label','员工面板');
 const panes={},paneWrap=el('div','studio-panes'),tabIds={};
 for(const [key] of RD_DRAWER_TABS){
  const pane=el('div','studio-pane');pane.setAttribute('role','tabpanel');pane.id='rd-pane-'+key+'-'+seq;
  tabIds[key]='rd-tab-'+key+'-'+seq;pane.setAttribute('aria-labelledby',tabIds[key]);
  panes[key]=pane;paneWrap.append(pane);
 }
 tabBar.onkeydown=event=>{
  const keys=RD_DRAWER_TABS.map(x=>x[0]),index=keys.indexOf(rdState.drawerTab);let next=null;
  if(event.key==='ArrowRight')next=keys[(index+1)%keys.length];
  else if(event.key==='ArrowLeft')next=keys[(index+keys.length-1)%keys.length];
  else if(event.key==='Home')next=keys[0];else if(event.key==='End')next=keys[keys.length-1];
  if(next){event.preventDefault();rdSetTab(next);rdState.drawer?.tabButtons?.[next]?.focus();}
 };
 shell.box.append(head,tabBar,paneWrap);
 document.body.append(shell.scrim,shell.box);
 rdState.drawer={...shell,kind:'employee',employeeId:id,panes,tabBar,tabIds,badgeHost,subHost,tabButtons:{}};
 rdState.detail=paneWrap;rdState.selectedEmployee=id;
 rdMarkFloor();
 rdRenderDrawerTabs();
 rdLoadEmployee(employee,rdEpoch);
 heading.focus();
}

function rdSetTab(key){
 if(!rdState)return;rdState.drawerTab=key;rdRenderDrawerTabs();
}

function rdRenderDrawerTabs(){
 const d=rdState?.drawer;if(!d||d.kind!=='employee')return;
 d.tabBar.replaceChildren();d.tabButtons={};
 const taskCount=(rdState.employeeTasks||[]).length;
 for(const [key,label] of RD_DRAWER_TABS){
  const text=key==='tasks'&&taskCount?'任务（'+taskCount+'）':label;
  const tab=el('button','studio-tab'+(key===rdState.drawerTab?' active':''),text);
  tab.type='button';tab.setAttribute('role','tab');tab.id=d.tabIds[key];
  tab.setAttribute('aria-selected',String(key===rdState.drawerTab));
  tab.setAttribute('aria-controls',d.panes[key].id);
  tab.onclick=()=>rdSetTab(key);
  d.tabBar.append(tab);d.tabButtons[key]=tab;
 }
 for(const [key,pane] of Object.entries(d.panes))pane.hidden=key!==rdState.drawerTab;
}

function rdRenderLoadingEmployee(){
 const d=rdState?.drawer;if(!d||d.kind!=='employee')return;
 for(const pane of Object.values(d.panes))pane.replaceChildren(el('p','empty','正在读取员工详情…'));
}
function rdRenderEmployeeError(message){
 const d=rdState?.drawer;if(!d||d.kind!=='employee')return;
 for(const pane of Object.values(d.panes))pane.replaceChildren();
 d.panes.tasks.append(el('p','error rd-block-error',message));
}

function rdRenderTasksPane(epoch){
 const d=rdState?.drawer;if(!d||d.kind!=='employee')return;
 const pane=d.panes.tasks;pane.replaceChildren();
 if(rdState.taskDetail){
  const back=button('← 返回任务列表',()=>{
   rdState.taskDetail=null;rdState.selectedTask=null;rdState.timelineEvents=[];rdState.timelineCursor=null;rdState.timelineCanPage=false;
   rdRenderTasksPane(rdEpoch);
  },'text-button rd-back');
  pane.append(back,rdTaskDetailPanel(epoch));return;
 }
 const tasks=Array.isArray(rdState.employeeTasks)?rdState.employeeTasks:[];
 if(!tasks.length){pane.append(el('p','empty','该员工还没有任务。'));return;}
 const list=el('div','rd-task-list');
 for(const task of tasks)list.append(rdTaskRow(task,epoch));
 pane.append(list);
}

function rdRenderEmployeeDetail(epoch){
 const d=rdState?.drawer;if(!d||d.kind!=='employee')return;
 const employee=rdState.employeeDetail||{};
 const derived=studioDerive(employee);
 d.badgeHost.replaceChildren(badge(derived.badge[0],derived.badge[1]));
 d.subHost.textContent=rdEmployeeSummary(employee);
 if(employee.project_authorized===false){
  const hire=button('招一位同事接手',()=>rdOpenNewEmployee(hire),'primary');
  d.panes.assign.replaceChildren(el('p','guide','该员工绑定的项目当前已撤销授权，只能查看历史任务与执行记录。'),rdGroup('div','actions',hire));
 }
 else d.panes.assign.replaceChildren(rdTaskForm(employee,epoch));
 d.panes.config.replaceChildren(rdEmployeeForm(employee,epoch));
 rdRenderMemoryPane();
 rdRenderTasksPane(epoch);
 rdRenderDrawerTabs();
}

function rdMemoryBadge(source){
 if(Object.prototype.hasOwnProperty.call(source,'count'))return badge(String(source.count||0));
 return source.configured?badge('已配置'):badge('未配置','warn');
}

function rdMemorySource(source){
 const row=el('div','rd-memory-source'),head=el('div','rd-memory-source-head');
 head.append(el('strong','',rdValue(source.label||source.kind||'记忆来源')),rdMemoryBadge(source));
 row.append(head,el('p','rd-memory-usage',rdValue(source.usage||'已纳入记忆来源投影')));
 if(source.preview)row.append(el('p','rd-memory-preview',source.preview));
 if(source.detail)row.append(el('small','muted',source.detail));
 return row;
}

function rdMemoryLayer(key,memory){
 const layer=memory?.[key]||{},section=el('section','rd-memory-layer');
 const title=el('h4','',rdValue(layer.title||key));
 section.append(title,el('p','rd-memory-purpose',rdValue(layer.purpose||'')));
 const sources=Array.isArray(layer.sources)?layer.sources:[];
 if(!sources.length)section.append(el('p','empty','该层暂无可展示来源。'));
 else{
  const list=el('div','rd-memory-sources');
  for(const source of sources)list.append(rdMemorySource(source));
  section.append(list);
 }
 if(Array.isArray(layer.workflows)&&layer.workflows.length){
  const flow=el('div','rd-memory-workflows');flow.append(el('small','muted','已发布流程'));
  for(const item of layer.workflows)flow.append(el('span','rd-memory-workflow',rdValue(item.title||item.slug||item.id)+(item.version?' v'+item.version:'')));
  section.append(flow);
 }
 if(Array.isArray(layer.recent_tasks)&&layer.recent_tasks.length){
  const recent=el('div','rd-memory-recent');recent.append(el('small','muted','最近 episodic 证据'));
  for(const task of layer.recent_tasks){
   const row=el('div','rd-memory-task');
   row.append(el('span','rd-memory-task-title',rdValue(task.requirements||task.id)),badge(RD_STATUS_LABELS[task.status]||task.status||'未知'));
   recent.append(row);
  }
  section.append(recent);
 }
 return section;
}

function rdMemoryCandidateCard(candidate,epoch){
 const employeeId=rdEmployeeId(rdState.employeeDetail||{});
 const decide=action=>async()=>{
  await api('rd/employees/'+encodeURIComponent(employeeId)+'/memory-candidates/'+encodeURIComponent(candidate.id),{action});
  toast(action==='accept'?'已接受，记忆将在后续任务中注入':'已拒绝该记忆候选');
  await rdLoadEmployee(rdState.employeeDetail,epoch);
 };
 const layer=candidate.layer==='semantic'?'semantic · 稳定事实':'procedural · 做事方法';
 const head=rdGroup('div','rd-memory-candidate-head',el('strong','',layer),badge('待审核','warn'));
 const meta=el('small','muted',timeText(candidate.created)+' · 来源任务 '+(candidate.task_requirements||candidate.task_id||'未记录'));
 const evidence=el('small','muted','证据引用 '+(Array.isArray(candidate.evidence)?candidate.evidence.length:0)+' 条；接受后才会进入长期记忆。');
 return rdGroup('div','rd-memory-candidate',head,el('pre','rd-memory-candidate-text',candidate.text||''),meta,evidence,
  rdGroup('div','actions',button('接受',decide('accept'),'primary'),button('拒绝',decide('reject'),'secondary')));
}

function rdAcceptedMemoryCard(item,epoch){
 const employeeId=rdEmployeeId(rdState.employeeDetail||{});
 const revoke=async()=>{
  await api('rd/employees/'+encodeURIComponent(employeeId)+'/memory-candidates/'+encodeURIComponent(item.id),{action:'revoke'});
  toast('已撤销，后续任务不会再注入该记忆');
  await rdLoadEmployee(rdState.employeeDetail,epoch);
 };
 const layer=item.layer==='semantic'?'semantic · 稳定事实':'procedural · 做事方法';
 return rdGroup('div','rd-memory-candidate accepted',
  rdGroup('div','rd-memory-candidate-head',el('strong','',layer),badge('已接受','board')),
  el('pre','rd-memory-candidate-text',item.text||''),
  el('small','muted','接受于 '+timeText(item.updated)+'；撤销后立即停止注入后续任务。'),
  rdGroup('div','actions',button('撤销',revoke,'secondary')));
}

function rdRenderMemoryPane(){
 const d=rdState?.drawer;if(!d||d.kind!=='employee'||!d.panes.memory)return;
 const pane=d.panes.memory,memory=rdState.employeeMemory;
 pane.replaceChildren();
 if(!memory){pane.append(el('p','empty','该员工暂无可展示的记忆来源。'));return;}
 const banner=el('div','rd-banner info rd-memory-banner');
 banner.append(el('strong','rd-banner-title','记忆只是上下文，不是授权'),el('p','rd-banner-line muted','episodic 记录本次任务，semantic 保存稳定事实，procedural 保存做事方法；长期记忆不会绕过工具、交付或合并门禁。'));
 pane.append(banner);
 const candidates=Array.isArray(memory.candidates)?memory.candidates:[];
 if(candidates.length){
  const review=el('section','rd-memory-review');
  review.append(el('h4','','待审核记忆候选'),el('p','muted','这些候选来自已完成任务的 episodic 证据；接受前不会注入执行。'));
  for(const candidate of candidates)review.append(rdMemoryCandidateCard(candidate,rdEpoch));
  pane.append(review);
 }
 const accepted=Array.isArray(memory.accepted_items)?memory.accepted_items:[];
 if(accepted.length){
  const acceptedBox=el('section','rd-memory-review accepted-memory');
  acceptedBox.append(el('h4','','已接受长期记忆'),el('p','muted','这些条目会注入后续研发执行，但仍只是上下文，不是授权。'));
  for(const item of accepted)acceptedBox.append(rdAcceptedMemoryCard(item,rdEpoch));
  pane.append(acceptedBox);
 }
 pane.append(rdMemoryLayer('episodic',memory),rdMemoryLayer('semantic',memory),rdMemoryLayer('procedural',memory));
 const boundaries=Array.isArray(memory.boundaries)?memory.boundaries:[];
 if(boundaries.length){
  const box=el('section','rd-memory-boundaries'),list=el('ul');
  box.append(el('h4','','当前边界'));
  for(const item of boundaries)list.append(el('li','',item));
  box.append(list);pane.append(box);
 }
}

async function rdLoadEmployee(employee,epoch){
 const id=rdEmployeeId(employee);if(!id)return;
 rdState.selectedEmployee=id;rdMarkFloor();rdRenderLoadingEmployee();
 try{
  const data=await api('rd/employees/'+encodeURIComponent(id));
  if(!rdAlive(epoch)||rdState.selectedEmployee!==id)return;
  rdState.employeeDetail=data.employee||employee;rdState.employeeTasks=Array.isArray(data.tasks)?data.tasks:[];rdState.employeeMemory=data.memory||null;
  rdRenderEmployeeDetail(epoch);
 }catch(err){if(rdAlive(epoch)&&rdState.selectedEmployee===id)rdRenderEmployeeError(err.message||'员工详情读取失败');}
}

function rdOpenNewEmployee(trigger){
 if(!rdAlive(rdEpoch))return;
 rdCloseDrawer();
 const shell=studioDrawer('招一位新同事',{onClose:()=>{
  if(!rdState)return;rdState.drawer=null;
  rdDrawerFocus(trigger,['.studio-desk-empty']);
 }});
 const {head,actions,heading}=rdDrawerHead('招一位新同事','绑定一个已登记的 Git 项目，一位同事负责一个项目。');
 actions.append(iconButton('close','关闭',()=>shell.close()));
 const body=el('div','studio-drawer-body');body.append(rdEmployeeForm({},rdEpoch));
 shell.box.append(head,body);
 document.body.append(shell.scrim,shell.box);
 rdState.drawer={...shell,kind:'new'};
 heading.focus();
}

async function rdOpenRules(trigger,{returnTo}={}){
 if(!rdAlive(rdEpoch))return;
 rdCloseDrawer();
 const shell=studioDrawer('办公室规则',{onClose:()=>{
  if(!rdState)return;rdState.drawer=null;
  if(returnTo==='new'){rdOpenNewEmployee(null);return;}
  if(returnTo){
   const found=(rdState.employees||[]).find(x=>rdEmployeeId(x)===returnTo);
   if(found){rdOpenEmployee(found,null,'config');return;}
  }
  rdDrawerFocus(trigger,['.rd-rules-btn']);
 }});
 const {head,actions,heading}=rdDrawerHead('办公室规则','对所有同事生效的执行范围与运行参数。');
 actions.append(iconButton('close','关闭',()=>shell.close()));
 const body=el('div','studio-drawer-body');body.append(el('p','empty','正在读取平台配置…'));
 shell.box.append(head,body);
 document.body.append(shell.scrim,shell.box);
 rdState.drawer={...shell,kind:'rules'};
 rdState.settingsPanel=body;
 heading.focus();
 await rdLoadSettings(rdEpoch);
}

/* ---------- 任务 ---------- */

const RD_REQUIREMENT_STATUS={SPEC_APPROVED:'规格已确认',PM_ANALYZING:'产品分析中',AWAITING_HUMAN_APPROVAL:'待确认规格',
 DEV_IN_PROGRESS:'研发中',QA_VERIFYING:'独立验收中',AWAITING_DELIVERY_APPROVAL:'待批准推送',READY_FOR_MERGE:'待人工合并',
 ARCHIVED:'已归档',CANCELLING:'正在取消',CANCELED:'已取消',EXPIRED:'已过期',ESCALATED_TO_HUMAN:'待人工处理'};

function rdRequirementCases({optional=false}={}){
 const section=el('fieldset','rd-requirement-cases'),getters=[];
 const add=()=>{
  const row=el('fieldset','rd-requirement-case');row.append(el('legend','','验收断言'));
  const type=rdControl('验收方式','requirement-type','API',{select:true,options:['API','CLI']});
  const publicCondition=rdControl('公开验收条件','requirement-condition','',{required:true});
  const method=rdControl('HTTP 方法','requirement-method','GET',{select:true,options:['GET','POST','PUT','PATCH','DELETE','HEAD']});
  const path=rdControl('私有请求路径','requirement-path','',{required:true});path.control.placeholder='/health';
  const httpCode=rdControl('期望 HTTP 状态','requirement-http','200',{type:'number',min:100,max:599,required:true});
  const body=rdControl('请求 JSON（可选）','requirement-body','',{multiline:true,rows:2});
  const expected=rdControl('期望 JSON（可选）','requirement-json','',{multiline:true,rows:2});
  const args=rdControl('私有 CLI 参数，每行一项','requirement-args','',{multiline:true,rows:2});
  const exit=rdControl('期望 CLI 退出码','requirement-exit','0',{type:'number',min:0,max:255,required:true});
  const output=rdControl('期望输出包含（可选）','requirement-output','');
  const apiFields=rdGroup('div','form-grid',method.wrapper,path.wrapper,httpCode.wrapper,body.wrapper,expected.wrapper);
  const cliFields=rdGroup('div','form-grid',args.wrapper,exit.wrapper,output.wrapper);
  const display=()=>{
   const api=type.control.value==='API';apiFields.hidden=!api;cliFields.hidden=api;
   for(const input of apiFields.querySelectorAll('input,select,textarea'))input.disabled=!api;
   for(const input of cliFields.querySelectorAll('input,select,textarea'))input.disabled=api;
  };
  const read=()=>{
   const shared={type:type.control.value,public_expectation:publicCondition.control.value};
   if(shared.type==='CLI')return {...shared,args:args.control.value.split(/\r?\n/).filter(Boolean),exit_code:Number(exit.control.value),
    ...(output.control.value?{stdout_contains:output.control.value}:{})};
   try{return {...shared,method:method.control.value,path:path.control.value,status:Number(httpCode.control.value),
    ...(body.control.value.trim()?{body:JSON.parse(body.control.value)}:{}),
    ...(expected.control.value.trim()?{json_equals:JSON.parse(expected.control.value)}:{})};}
   catch{throw Error('请求或期望内容需要有效的 JSON');}
  };
  const remove=button('移除断言',()=>{getters.splice(getters.indexOf(read),1);row.remove();},'secondary');remove.type='button';
  type.control.onchange=display;getters.push(read);
  row.append(type.wrapper,publicCondition.wrapper,apiFields,cliFields,remove);section.insertBefore(row,addButton);display();
 };
 const addButton=button('添加验收断言',add,'secondary');addButton.type='button';section.append(addButton);
 if(!optional)add();
 return {section,read:()=>getters.map(read=>read())};
}

function rdRequirementForm(onDone,fields,label,payload,endpoint){
 const form=el('form','rd-form rd-requirement-form');const {actions,save}=rdFormActions(label);
 form.append(...fields,actions);
 form.onsubmit=async event=>{
  event.preventDefault();save.disabled=true;const error=rdFormError(form);
  try{const result=await api(endpoint,payload());await onDone(result);}
  catch(err){error.textContent=err.message||'操作失败，请重新读取';}
  finally{save.disabled=false;}
 };
 return form;
}

async function rdOpenRequirements(trigger,prefill){
 const epoch=rdEpoch;if(!rdAlive(epoch))return;rdCloseDrawer();
 const shell=studioDrawer('需求',{onClose:()=>{if(rdAlive(epoch)){rdState.drawer=null;rdDrawerFocus(trigger);}}});
 const {head,actions,heading}=rdDrawerHead('需求','查看规格确认、研发交付和独立验收。');
 const content=el('div','studio-drawer-body rd-requirements');
 let current=null;
 const reload=async()=>{if(current)await detail(current);else await list();};
 actions.append(button('重新读取',reload,'secondary'),iconButton('close','关闭',()=>shell.close()));
 shell.box.append(head,content);document.body.append(shell.scrim,shell.box);
 rdState.drawer={...shell,kind:'requirements'};heading.focus();
 const active=()=>rdAlive(epoch)&&rdState.drawer?.box===shell.box;
 const fail=err=>{if(active())content.append(el('p','error',err.message||'读取需求失败'));};
 const detail=async id=>{
  try{
   const {requirement:req}=await api('rd/requirements/'+encodeURIComponent(id));if(!active())return;
   current=id;
   const endpoint='rd/requirements/'+encodeURIComponent(id)+'/';
   const run=(action,body={})=>async()=>{try{await api(endpoint+action,body);await detail(id);}catch(err){fail(err);}};
   const back=button('返回需求列表',list,'secondary');
   const title=el('h3','',req.objective);title.tabIndex=-1;
   const parts=[back,title,badge(RD_REQUIREMENT_STATUS[req.status]||req.status,'board'),rdFlowStrip(req)];
   if(req.reason)parts.push(el('p','guide',req.reason));
   if(req.deadline)parts.push(el('p','muted','确认截止 '+new Date(req.deadline*1000).toLocaleString('zh-CN')));
   if(req.spec){const spec=el('details','rd-overrides');spec.append(el('summary','','查看公开规格'),el('pre','rd-requirement-spec',req.spec));parts.push(spec);}
   if(req.orders.length){
    const grid=el('div','rd-requirement-orders');
    for(const order of req.orders){
     grid.append(rdGroup('div','rd-requirement-order',el('strong','',order.kind==='BOOTSTRAP'?'骨架':'功能'),
      el('span','muted','规格 '+order.revision+' · '+(order.status==='VERIFIED'?'验收通过':order.status==='DEV_DELIVERED'?'待验收':order.status==='DEV_RUNNING'?'研发中':order.status==='QUEUED'?'排队中':'待处理')),
      el('small','muted',`可自动返工 ${2-order.retry_count} 次 · 故障可重试 ${2-order.infra_retry_count} 次`),
      order.delivered_sha?el('code','',order.delivered_sha.slice(0,12)):null));
    }parts.push(grid);
   }
   if(req.reports.length){const latest=req.reports.at(-1);parts.push(el('p','muted',`验收共 ${req.reports.length} 次 · 最近${latest.status==='PASSED'?'通过':latest.status==='FAILED'?'失败':'进行中'}`));}
   if(Array.isArray(req.pull_requests)&&req.pull_requests.length){
    const list=el('div','rd-requirement-orders');
    for(const pr of req.pull_requests){
     const link=el('a','text-button',(pr.provider||'PR')+' #'+(pr.number||'未创建'));link.href=pr.url||'#';link.target='_blank';link.rel='noopener noreferrer';
     list.append(rdGroup('div','rd-requirement-order',el('strong','','PR 交付'),link,
      el('span','muted','状态 '+(pr.state==='open'?'待评审':pr.state==='merged'?'已合并':pr.state==='closed'?'已关闭':'创建中')+' · '+pr.head_branch+' → '+pr.base_branch),
      el('small','muted','提交 '+pr.head_sha.slice(0,12)+(pr.last_sync?' · 最近同步 '+new Date(pr.last_sync*1000).toLocaleString('zh-CN'):'')),
      pr.last_error?el('small','muted','同步错误：'+pr.last_error):null));
    }
    parts.push(rdGroup('section','rd-detail-section',el('h3','','PR 自动交付'),list));
   }
   if(req.status==='AWAITING_HUMAN_APPROVAL'){
    const questions=req.questions.map(question=>({question,option:rdControl('选择答案','option','',{select:true,options:[{value:'',label:'填写下面的答案'},
     ...question.options.map(choice=>({value:choice.id,label:choice.label+(choice.id===question.recommended?'（推荐）':'')}))]}),
     text:rdControl('补充答案','free-text','')}));
    const cases=rdRequirementCases({optional:!req.skip_pm});
    const qa=req.skip_pm?cases.section:rdGroup('details','rd-overrides',el('summary','','指定验收断言（可选）'),cases.section);
    parts.push(rdRequirementForm(()=>detail(id),[...questions.map(item=>rdGroup('fieldset','rd-requirement-case',el('legend','',item.question.question),item.option.wrapper,item.text.wrapper)),qa],
     '确认规格',()=>({revision:req.revision,answers:questions.map(item=>({question_id:item.question.id,selected_option_id:item.option.control.value||null,free_text:item.text.control.value})),scenarios:cases.read()}),endpoint+'approve'));
   }
   if(req.delivery_approval){const review=req.delivery_approval.kind==='delivery_review';
    parts.push(button(review?'批准推送 '+req.branch:'重新核对远端分支',run(review?'approve-delivery':'retry-delivery',{approval_id:req.delivery_approval.id}),'primary'));}
   if(req.status==='READY_FOR_MERGE')parts.push(el('p','guide','请在 Git 平台审阅并合并 '+req.branch+'，完成后在这里归档。'),button('确认已合并',run('confirm-merge'),'primary'));
   if(req.status==='ESCALATED_TO_HUMAN'&&req.revision<3)parts.push(button('发起规格修订',run('resume'),'secondary'));
   if(!['ARCHIVED','EXPIRED','CANCELED','CANCELLING'].includes(req.status))parts.push(button('取消需求',()=>{if(globalThis.confirm('取消该需求并停止关联工单？'))return run('cancel')();},'secondary'));
   content.replaceChildren(...parts);title.focus();
  }catch(err){fail(err);}
 };
 const list=async()=>{
  try{
   const data=await api('rd/requirements');if(!active())return;current=null;
   const workspace=rdControl('业务域','workspace','',{required:true});
   const project=rdControl('已登记仓库','project','',{select:true,required:true,options:[{value:'',label:'选择仓库'},...rdState.projects.map(p=>({value:rdProjectId(p),label:rdProjectName(p)}))]});
   const branch=rdControl('默认分支（空仓必填）','branch','');
   const initialize=rdControl('允许向空仓写入首次提交','initialize','',{type:'checkbox'});
   const bind=rdRequirementForm(list,[rdGroup('div','form-grid',workspace.wrapper,project.wrapper,branch.wrapper,initialize.wrapper)],
    '绑定或刷新仓库',()=>({workspace:workspace.control.value,project_id:project.control.value,default_branch:branch.control.value,initialize:initialize.control.checked}),'rd/requirement-repositories');
   const binding=rdGroup('details','rd-overrides',el('summary','','绑定或刷新仓库'),bind);binding.open=!data.repositories.length;
   const entries=rdGroup('div','rd-requirement-list',...data.requirements.map(item=>{
    const control=button(item.objective,()=>detail(item.id),'secondary');
    return rdGroup('div','rd-requirement-list-row',control,badge(RD_REQUIREMENT_STATUS[item.status]||item.status,'gray'));
   }));
   if(!data.requirements.length)entries.append(el('p','muted','还没有需求。绑定仓库后就可以创建。'));
   const parts=[entries,binding];
   if(data.repositories.length){
    const repo=rdControl('业务域与仓库','repo','',{select:true,required:true,options:data.repositories.map(item=>({value:item.id,label:item.workspace+' / '+(rdState.projects.find(p=>rdProjectId(p)===item.project_id)?.name||item.project_id)}))});
    const employee=rdControl('研发员工','employee','',{select:true,required:true});
    const refreshEmployees=()=>{const bound=data.repositories.find(item=>item.id===repo.control.value);
     employee.control.replaceChildren(...rdState.employees.filter(item=>item.project_id===bound?.project_id).map(item=>{
      const option=el('option','',item.name||item.project_name||rdEmployeeId(item));option.value=rdEmployeeId(item);return option;
     }));};
    repo.control.onchange=refreshEmployees;refreshEmployees();
    const objective=rdControl('需求目标','objective','',{required:true,multiline:true,rows:3});
    const paths=rdControl('保护路径，每行一项（可选）','protected-paths','',{multiline:true,rows:2});
    const skip=rdControl('快速通道，直接进入研发','skip','',{type:'checkbox'});
    const cases=rdRequirementCases({optional:true});cases.section.hidden=true;cases.section.disabled=true;
    skip.control.onchange=()=>{cases.section.hidden=!skip.control.checked;cases.section.disabled=!skip.control.checked;};
    let request=null;
    if(prefill){if(prefill.objective)objective.control.value=prefill.objective;
     if(prefill.project_id){const target=data.repositories.find(item=>item.project_id===prefill.project_id);
      if(target){repo.control.value=target.id;refreshEmployees();}}}
    parts.push(rdRequirementForm(result=>detail(result.requirement.id),[rdGroup('div','form-grid',repo.wrapper,employee.wrapper),
     objective.wrapper,paths.wrapper,skip.wrapper,cases.section],'创建需求',()=>{
     const body={repo_id:repo.control.value,employee_id:employee.control.value,objective:objective.control.value,skip_pm:skip.control.checked,
      protected_paths:rdLines(paths.control.value),scenarios:skip.control.checked?cases.read():[]};
     const fingerprint=JSON.stringify(body);if(request?.fingerprint!==fingerprint)request={fingerprint,id:rdRequestId()};
     return {...body,request_id:request.id};},'rd/requirements'));
   }
   content.replaceChildren(...parts);
  }catch(err){fail(err);}
 };
 await list();
}

function rdTaskRow(task,epoch){
 const id=rdTaskId(task),row=button('',()=>rdLoadTask(id,epoch),'rd-task-row'+(id===rdState.selectedTask?' selected':''));row.type='button';row.setAttribute('aria-pressed',String(id===rdState.selectedTask));
 const title=rdValue(task.title||task.requirements||'未命名任务').split('\n')[0].slice(0,120),status=rdValue(task.status);
 const line=status.startsWith('waiting_')?'等你处理'+(task.blocked_reason?' · '+rdConfigReason(task.blocked_reason):''):rdValue(task.current_node?rdNode(task.current_node):task.node?rdNode(task.node):'');
 row.append(el('strong','',title),rdBadge(task.status),el('small','',line));
 if(task.created||task.updated)row.append(el('small','muted',task.updated?timeText(task.updated):timeText(task.created)));return row;
}

/* 任务快照落库：手动读取与后台轮询共用；已翻页的事件折叠区保留已读页。 */
function rdApplyTaskDetail(data,{events=true}={}){
 rdState.taskDetail=data;rdState.taskRaw=JSON.stringify(data);rdState.taskReadAt=new Date();
 if(!events)return;
 rdState.timelineEvents=Array.isArray(data.events)?data.events.slice():[];
 rdState.timelineCursor=data.next_cursor??data.next??null;
 rdState.timelineCanPage=rdState.timelineEvents.length>=50&&rdState.timelineCursor!==null&&rdState.timelineCursor!==undefined;
 rdState.timelinePaged=false;
}

async function rdLoadTask(id,epoch){
 if(!id)return;rdState.selectedTask=id;rdMarkFloor();
 try{
  const data=await api('rd/tasks/'+encodeURIComponent(id));
  if(!rdAlive(epoch)||rdState.selectedTask!==id)return;
  rdApplyTaskDetail(data);
  rdRenderTasksPane(epoch);rdRenderDrawerTabs();
 }catch(err){if(rdAlive(epoch)&&rdState.selectedTask===id)toast(err.message||'任务详情读取失败');}
}

async function rdCancelTask(id,epoch){
 if(!id)return;
 try{
  await api('rd/tasks/'+encodeURIComponent(id)+'/cancel',{});
  if(!rdAlive(epoch)||rdState.selectedTask!==id)return;
  toast('已请求取消任务');
  await rdRefreshFloor(epoch);
  await rdLoadTask(id,epoch);
 }catch(err){if(rdAlive(epoch))toast(err.message||'取消任务失败');}
}

function rdTaskStampText(){
 const status=rdValue(rdState?.taskDetail?.task?.status||rdState?.taskDetail?.status);
 const at=rdState?.taskReadAt?rdState.taskReadAt.toLocaleTimeString('zh-CN',{hour12:false}):'';
 return RD_TERMINAL.includes(status)?'读取于 '+at:'自动刷新 · '+at;
}
function rdUpdateTaskStamp(){const node=rdState?.taskStamp;if(node&&node.isConnected)node.textContent=rdTaskStampText();}

function rdTaskDetailPanel(epoch){
 const data=rdState.taskDetail||{},task=data.task||{};const wrap=el('div','rd-task-detail');
 const taskId=rdTaskId(task)||rdState.selectedTask,status=rdValue(task.status||data.status);
 const title=rdValue(task.title||task.requirements||'任务详情').split('\n')[0];
 const head=el('div','rd-task-detail-head');
 head.append(rdGroup('div','',rdGroup('h3','',title),rdBadge(status),rdLeaseBadge(task.lease||data.lease)));
 const side=el('div','rd-task-head-side');
 const stamp=el('span','muted rd-task-readat',rdTaskStampText());rdState.taskStamp=stamp;side.append(stamp);
 if(!RD_TERMINAL.includes(status)&&status!=='cancelling')side.append(button('取消任务',()=>rdCancelTask(taskId,epoch),'secondary'));
 head.append(side);wrap.append(head);
 wrap.append(rdPipeline(data.nodes,task),rdTaskBanner(data,epoch));
 for(const fold of rdTaskFolds(data,taskId,epoch))wrap.append(fold);
 return wrap;
}

function rdDuration(seconds){
 const s=Math.max(0,Math.round(Number(seconds)||0));if(!s)return '';
 const m=Math.floor(s/60),h=Math.floor(m/60);
 if(h)return h+'小时'+(m%60?m%60+'分':'');
 if(m)return m+'分'+(s%60?s%60+'秒':'');
 return s+'秒';
}

function rdStepState(node,task){
 const status=rdValue(node?.status),taskStatus=rdValue(task?.status),current=rdValue(task?.current_node);
 if(status==='succeeded')return{cls:'done',mark:'✓',text:'已完成'};
 if(status==='running')return{cls:'running',mark:'',text:'运行中'};
 if(status==='failed')return ['queued','running'].includes(taskStatus)?{cls:'retrying',mark:'↻',text:'失败后重试中'}:{cls:'failed',mark:'✕',text:'失败'};
 if(status.startsWith('waiting_')||(taskStatus.startsWith('waiting_')&&rdValue(node?.node)===current))return{cls:'waiting',mark:'!',text:'等待处理'};
 if(status==='skipped'||status==='cancelled')return{cls:'skipped',mark:'—',text:'已跳过'};
 return{cls:'pending',mark:'',text:'未开始'};
}

function rdPipeline(nodes,task){
 const strip=el('div','rd-pipeline'),current=rdValue(task?.current_node);
 for(const node of Array.isArray(nodes)?nodes:[]){
  const status=rdValue(node.status);
  if(node.node==='human'&&(!status||status==='not_started'||status==='skipped'))continue;
  const state=rdStepState(node,task);
  const step=el('span','rd-step '+state.cls+(rdValue(node.node)===current?' current':''));
  step.setAttribute('aria-label',rdNode(node.node)+'：'+state.text);
  const dot=el('span','rd-step-dot',state.mark);dot.setAttribute('aria-hidden','true');
  step.append(dot,el('span','rd-step-label',rdNode(node.node)));
  const seconds=Number(node.duration_seconds)||0;
  if(seconds>0)step.append(el('span','rd-step-time',rdDuration(seconds)));
  strip.append(step);
 }
 return strip;
}

function rdHumanAction(item){
 return item.kind==='sql_feedback'?{value:'sql_executed',label:'提交 SQL 执行反馈'}:
  item.kind==='missing_information'?{value:'provide_info',label:'补充信息并继续'}:
  item.kind==='delivery_review'?{value:'approve',label:'批准隔离交付'}:
  item.kind==='knowledge_governance'?{value:'approve',label:'保留草稿并结束'}:
  item.kind==='tool_approval'?{value:'approve',label:'批准工具并继续'}:{value:'resume',label:'继续执行'};
}
function rdAttemptError(attempt){const text=rdValue(attempt?.error);return text?RD_HUMAN_LABELS[text]||text:'';}
function rdAttemptResult(attempt){
 const result=attempt?.result;
 if(!result||typeof result!=='object')return '';
 return rdValue(result.message||result.reason||'');
}
function rdHumanMessage(item){
 const context=item?.context;
 if(item?.kind==='tool_approval'&&context&&typeof context==='object'){
  const tool=rdValue(context.tool||'未知工具'),reason=rdValue(context.reason||'需要人工确认');
  return '研发 Agent 请求调用「'+tool+'」：'+reason+'。批准后只加入当前任务授权，不会放开整个平台。';
 }
 if(context&&typeof context.message==='string')return context.message;
 return rdReadable(context);
}
function rdRecentFailures(attempts,node){
 let count=0,error='';
 for(const item of [...attempts].reverse()){
  if(item.node!==node)continue;
  if(item.status==='running')continue;
  if(item.status!=='failed')break;
  count++;if(!error)error=rdAttemptError(item);
 }
 return{count,error};
}

function rdBannerActions(item,taskId,epoch){
 const wrap=el('div','rd-banner-actions'),error=el('p','error rd-banner-error');
 const feedback=el('textarea','rd-banner-feedback');feedback.rows=3;feedback.placeholder='处理反馈（可选）';feedback.setAttribute('aria-label','处理反馈');
 const next=rdHumanAction(item);
 const primary=el('button','primary',next.label);primary.type='button';
 const reject=el('button','secondary','拒绝并终止任务');reject.type='button';
 const submit=async decision=>{
  if(decision==='reject'&&!window.confirm('拒绝后任务将终止，确定吗？'))return;
  primary.disabled=reject.disabled=true;error.textContent='';
  try{
   await api('rd/tasks/'+encodeURIComponent(taskId)+'/human/'+encodeURIComponent(item.id)+'/decision',{decision,feedback:feedback.value});
   if(!rdAlive(epoch)||rdState.selectedTask!==taskId)return;
   toast('人工反馈已提交');await rdRefreshFloor(epoch);await rdLoadTask(taskId,epoch);
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'人工反馈提交失败';}
  finally{if(rdAlive(epoch)){primary.disabled=reject.disabled=false;}}
 };
 primary.onclick=()=>submit(next.value);reject.onclick=()=>submit('reject');
 wrap.append(rdGroup('div','rd-banner-buttons',primary,reject));
 if(item.kind==='sql_feedback'||item.kind==='missing_information')wrap.append(feedback);
 else{const extra=el('details','rd-banner-more');extra.append(el('summary','','补充说明（可选）'),feedback);wrap.append(extra);}
 wrap.append(error);
 return wrap;
}

function rdTaskBanner(data,epoch){
 const task=data.task||{},taskId=rdTaskId(task)||rdState.selectedTask;
 const attempts=Array.isArray(data.attempts)?data.attempts:[];
 const status=rdValue(task.status||data.status),current=rdValue(task.current_node);
 const open=(Array.isArray(data.human_tasks)?data.human_tasks:[]).find(item=>item.status==='open');
 const failures=rdRecentFailures(attempts,current);
 const line=(text,cls)=>el('p','rd-banner-line'+(cls?' '+cls:''),text);
 let tone='info',headline='';const lines=[];
 if(open){
  tone='warn';headline='需要你处理：'+(RD_HUMAN_LABELS[open.kind]||open.kind||'人工处理');
  const message=rdHumanMessage(open);if(message)lines.push(line(message));
  if(open.kind==='sql_feedback')lines.push(line('SQL 执行结果由用户提供，平台未验证数据库变更。','muted'));
  if(open.return_node)lines.push(line('处理后回到「'+rdNode(open.return_node)+'」','muted'));
 }else if(status==='failed'){
  tone='bad';
  const lastFailed=[...attempts].reverse().find(item=>item.status==='failed');
  headline='任务失败 · 停在「'+rdNode(current||lastFailed?.node)+'」';
  const error=rdAttemptError([...attempts].reverse().find(item=>rdValue(item.error)));
  if(error)lines.push(line(error));
  if(task.blocked_reason)lines.push(line(rdConfigReason(task.blocked_reason),'muted'));
 }else if(status==='cancelled'||status==='cancelling'){
  headline=status==='cancelling'?'正在取消…':'任务已取消';
 }else if(status==='succeeded'){
  const delivery=task.delivery_status||data.delivery_status,knowledge=task.knowledge_status||data.knowledge_status;
  const receipt=[...attempts].reverse().find(item=>item.node==='delivery'&&item.result);
  const reason=receipt?.result?.reason||receipt?.result?.message;
  if(delivery==='skipped'){tone='warn';headline='任务结束 · 未交付代码变更';}
  else{tone='ok';headline='任务完成';}
  lines.push(line('交付：'+rdPhaseStatus(delivery)+(reason?' · '+rdValue(reason):'')+' · 知识沉淀：'+rdPhaseStatus(knowledge),'muted'));
 }else{
  if(status==='running'){
   headline='正在「'+rdNode(current)+'」';
   const running=[...attempts].reverse().find(item=>item.status==='running'&&item.node===current)||[...attempts].reverse().find(item=>item.status==='running');
   const bits=['第 '+attempts.filter(item=>item.node===current).length+' 次尝试'];
   if(running&&running.started){const elapsed=rdDuration(Date.now()/1000-running.started);if(elapsed)bits.push('已运行 '+elapsed);}
   lines.push(line(bits.join(' · '),'muted'));
  }else if(status.startsWith('waiting_')){
   tone='warn';headline='等待人工处理';
   if(task.blocked_reason)lines.push(line(rdConfigReason(task.blocked_reason),'muted'));
  }else{
   headline='排队中，等待 Worker 领取';
   if(task.blocked_reason)lines.push(line(rdConfigReason(task.blocked_reason),'muted'));
  }
  if(failures.count>=1)lines.push(line('上一次失败：'+(failures.error||'未记录错误'),'warn'));
  if(failures.count>=3){tone='bad';lines.push(line('已连续失败 '+failures.count+' 次，可能在空转。建议取消任务后排查。'));}
 }
 const banner=el('div','rd-banner '+tone);
 banner.append(el('strong','rd-banner-title',headline),...lines);
 if(open)banner.append(rdBannerActions(open,taskId,epoch));
 else{
  const recovery=[];
  if(status==='failed')recovery.push(button('按原需求重新派活',()=>{
   if(!rdState)return;
   rdState.taskPrefill={requirements:rdValue(task.requirements),acceptance:rdValue(task.acceptance)};
   rdSetTab('assign');
   const d=rdState.drawer,employee=rdState.employeeDetail;
   if(d?.panes?.assign&&employee){
    d.panes.assign.replaceChildren(rdTaskForm(employee,epoch));
    d.panes.assign.querySelector('textarea')?.focus();
   }
  },'primary'));
  if(failures.count>=3)recovery.push(button('取消任务',()=>rdCancelTask(taskId,epoch),'secondary'));
  if(rdValue(task.blocked_reason).startsWith('缺少配置'))recovery.push(button('打开平台配置',()=>navigate('rd-settings'),'secondary'));
  if(recovery.length)banner.append(rdGroup('div','rd-banner-buttons',...recovery));
 }
 return banner;
}

function rdFold(key,label,note,body,defaultOpen){
 const fold=el('details','rd-fold');
 const summary=el('summary','',label);if(note)summary.append(el('span','muted',' '+note));
 const inner=el('div','rd-fold-body');inner.append(...body);
 fold.append(summary,inner);
 rdWatchFold(fold,key,defaultOpen);
 return fold;
}

function rdWatchFold(fold,key,defaultOpen){
 fold.open=rdState.openSections&&rdState.openSections.has(key)?true:
  rdState.closedSections&&rdState.closedSections.has(key)?false:!!defaultOpen;
 fold.addEventListener('toggle',()=>{
  if(!rdState.openSections)rdState.openSections=new Set();
  if(!rdState.closedSections)rdState.closedSections=new Set();
  if(fold.open){rdState.openSections.add(key);rdState.closedSections.delete(key);}
  else{rdState.openSections.delete(key);rdState.closedSections.add(key);}
 });
}

const RD_FLOW_DESCS={
 validate:'检查任务信息、员工配置和项目授权是否齐全。',
 repository:'从项目仓库拉取基线分支，为任务建立独立的工作区和任务分支。',
 environment:'构建或复用任务镜像，启动隔离容器。',
 execute:'把下面的提示词交给执行器，由它在隔离容器里修改代码。',
 checks:'在容器里逐条运行固定检查命令，全部通过才能交付。',
 delivery:'经你批准后，把任务分支推送到任务所属项目的仓库。',
 knowledge:'把本次任务中可复用的经验整理成知识草稿。',
 cleanup:'停止容器并清理工作区。'
};

function rdFlowKv(label,value){
 if(value===undefined||value===null||value==='')return null;
 const cell=el('span','rd-flow-val');
 if(value instanceof Node)cell.append(value);else cell.textContent=rdValue(value);
 return rdGroup('div','rd-flow-kv',el('span','rd-flow-key',label),cell);
}

function rdFlowOutput(card,name,label,artifacts,taskId){
 const usable=[...artifacts].reverse().find(item=>rdValue(item.kind)===name&&item.downloadable&&rdValue(item.status)==='available');
 if(usable){
  const url='/api/admin/rd/tasks/'+encodeURIComponent(taskId)+'/artifacts/'+encodeURIComponent(usable.id);
  const outputs=rdState.flowOutputs||(rdState.flowOutputs={});
  const entry=outputs[usable.id]||(outputs[usable.id]={open:false,key:String(usable.id)});
  const view=button(label,()=>rdToggleTranscript(view,url,entry),'text-button');
  card.append(view);
  if(entry.open){const panel=el('pre','rd-transcript',entry.text!==undefined?entry.text:'正在读取…');panel.dataset.output=entry.key;card.append(panel);}
  return;
 }
 const stale=[...artifacts].reverse().find(item=>rdValue(item.kind)===name);
 if(stale&&rdValue(stale.status)==='expired')card.append(el('p','rd-flow-desc','输出已过期清理'));
}

function rdFlowSteps(data,taskId){
 const task=data.task||{},attempts=Array.isArray(data.attempts)?data.attempts:[];
 const artifacts=Array.isArray(data.artifacts)?data.artifacts:[];
 const cards=[];
 for(const node of Array.isArray(data.nodes)?data.nodes:[]){
  const name=rdValue(node.node);
  if(name==='human')continue;
  const state=rdStepState(node,task);
  const mine=attempts.filter(item=>item.node===name);
  const last=mine[mine.length-1];
  const effective=last?.config?.effective||{},result=last?.result||{};
  const card=el('div','rd-flow-step '+state.cls);card._flowNode=name;
  const head=el('div','rd-flow-head');
  const dot=el('span','rd-step-dot',state.mark);dot.setAttribute('aria-hidden','true');
  head.append(dot,el('strong','rd-flow-name',rdNode(name)),el('span','rd-flow-state',state.text));
  const seconds=Number(node.duration_seconds)||0;
  if(seconds>0)head.append(el('span','muted',rdDuration(seconds)));
  if(mine.length>1)head.append(el('span','muted','共 '+mine.length+' 次'));
  card.append(head);
  if(RD_FLOW_DESCS[name])card.append(el('p','rd-flow-desc',RD_FLOW_DESCS[name]));
  if(name==='repository')card.append(...[
   rdFlowKv('基线分支',rdValue(effective.baseline_branch||result.baseline_branch)),
   rdFlowKv('任务分支',rdValue(result.task_branch)),
   rdFlowKv('基线提交',rdValue(result.baseline_sha).slice(0,12))].filter(Boolean));
  else if(name==='execute'){
   card.append(...[rdFlowKv('执行器',[rdValue(effective.executor),rdValue(effective.model)].filter(Boolean).join(' · '))].filter(Boolean));
   const prompted=[...mine].reverse().find(item=>typeof item.prompt==='string'&&item.prompt);
   if(prompted)card.append(rdFlowKv('提示词',el('pre','rd-flow-prompt',prompted.prompt)));
   else if(mine.length)card.append(el('p','rd-flow-desc','这次执行发生在提示词记录功能上线之前，未保存提示词。'));
  }else if(name==='checks'){
   const commands=Array.isArray(effective.check_commands)?effective.check_commands:[];
   if(commands.length){
    const list=el('span','rd-flow-cmds');
    for(const command of commands)list.append(el('code','',rdValue(command)));
    card.append(rdFlowKv('检查命令',list));
   }
  }else if(name==='delivery')card.append(...[
   rdFlowKv('目标仓库',rdValue(result.remote)),
   rdFlowKv('分支',rdValue(result.remote_sha||result.status)?'rd/'+rdValue(taskId):''),
   rdFlowKv('远端提交',rdValue(result.remote_sha).slice(0,12))].filter(Boolean));
  if(last){
   const text=rdAttemptError(last)||rdAttemptResult(last);
   if(text)card.append(el('p','rd-flow-result'+(['failed','paused'].includes(rdValue(last.status))?' warn':''),text));
  }
  if(name==='execute')rdFlowOutput(card,'cli_transcript','查看执行输出',artifacts,taskId);
  if(name==='checks')rdFlowOutput(card,'check_transcript','查看检查输出',artifacts,taskId);
  if(mine.length>1){
   const history=el('details','rd-flow-history');
   history.append(el('summary','','历次记录（'+mine.length+'）'));
   rdWatchFold(history,'flow-history:'+name,false);
   const rows=mine.slice(-30).reverse().map(item=>['#'+rdValue(item.attempt_no??'—'),rdBadge(item.status),
    item.finished!=null&&item.started!=null?rdDuration(item.finished-item.started)||'—':'—',
    rdAttemptError(item)||rdAttemptResult(item)||'—']);
   history.append(rdTable('', ['次数','状态','耗时','结果'],rows,'rd-attempt-table'));
   if(mine.length>30)history.append(el('p','muted','仅显示最近 30 条'));
   card.append(history);
  }
  cards.push(card);
 }
 return cards;
}

function rdArtifactLabel(value){
 const key=rdValue(value);
 return RD_ARTIFACT_LABELS[key]||key||'未命名产物';
}

function rdArtifactStatus(value){
 const key=rdValue(value);
 return RD_ARTIFACT_STATUS_LABELS[key]||key||'状态未知';
}

function rdFormatBytes(value){
 const size=Number(value);
 if(!Number.isFinite(size)||size<0)return '—';
 if(size<1024)return size+' B';
 if(size<1024*1024)return (size/1024).toFixed(size<10240?1:0)+' KB';
 return (size/1024/1024).toFixed(1)+' MB';
}

function rdArtifactLink(item,taskId,label){
 if(!item||!item.downloadable||rdValue(item.status)!=='available')return null;
 const link=el('a','text-button rd-run-evidence',label||'查看证据');
 link.href='/api/admin/rd/tasks/'+encodeURIComponent(taskId)+'/artifacts/'+encodeURIComponent(item.id);
 link.target='_blank';
 link.rel='noopener noreferrer';
 return link;
}

function rdRunMetric(label,value){
 return rdGroup('div','rd-run-metric',el('span','',label),el('strong','',value));
}

function rdRunExplorer(data,taskId,epoch){
 const run=data.run||{},counts=run.counts||{};
 const artifacts=Array.isArray(data.artifacts)?data.artifacts:[];
 const attempts=Number(counts.attempts)||0,failed=Number(counts.failed_attempts)||0;
 const eventsLoaded=(Array.isArray(rdState.timelineEvents)?rdState.timelineEvents:[]).length;
 const eventsTotal=Number(counts.events)||eventsLoaded;
 const wrap=el('section','rd-detail-section rd-run-explorer');
 const head=el('div','rd-run-head');
 head.append(
  rdGroup('div','rd-run-title',el('strong','','运行票根'),rdBadge(run.status)),
  el('span','rd-run-node','当前节点：'+rdNode(run.current_node))
 );
 if(rdState.timelineCanPage)head.append(button('读取更多事件',()=>rdLoadTimeline(epoch),'secondary rd-run-more'));
 wrap.append(head);
 const duration=Number(run.duration_seconds)||0;
 const durationText=duration?rdDuration(duration)||'少于一秒':'—';
 const metrics=el('div','rd-run-metrics');
 metrics.append(
  rdRunMetric('运行时长',durationText),
  rdRunMetric('尝试',attempts+' 次'+(failed?' · '+failed+' 失败':'')),
  rdRunMetric('事件',eventsLoaded+' / '+eventsTotal),
  rdRunMetric('产物',(Number(counts.available_artifacts)||0)+' / '+(Number(counts.artifacts)||0)+' 可用'),
  rdRunMetric('人工介入',(Number(counts.open_human_tasks)||0)+' 待处理 / '+(Number(counts.human_tasks)||0)+' 总数')
 );
 wrap.append(metrics);
 const failure=run.latest_failure;
 if(failure){
  const text=['最近失败：'+rdNode(failure.node),rdValue(failure.error)].filter(Boolean).join(' · ');
  wrap.append(el('p','rd-run-failure',text));
 }
 const artifactById=new Map(artifacts.map(item=>[rdValue(item.id),item]));
 const events=Array.isArray(rdState.timelineEvents)?rdState.timelineEvents:[];
 if(events.length){
  const rows=events.map(event=>{
   const artifactId=rdValue(event?.payload?.artifact_id);
   const artifact=artifactId?artifactById.get(artifactId):null;
   const evidence=rdArtifactLink(artifact,taskId,'证据')||(artifact?rdArtifactLabel(artifact.kind)+' · '+rdArtifactStatus(artifact.status):'—');
   const summary=rdEventSummary(event)||(artifact?rdArtifactLabel(artifact.kind):'—');
   return [event.at?timeText(event.at):'—',rdNode(event.node),rdEventLabel(event.kind),summary,evidence];
  });
  wrap.append(rdTable('运行流水',['时间','节点','事件','摘要','证据'],rows,'rd-run-table'));
 }
 if(artifacts.length){
  const rows=artifacts.slice().reverse().map(item=>{
   const action=rdArtifactLink(item,taskId,'下载')||'—';
   const attempt=item.attempt_id?'#'+rdValue(item.attempt_id).slice(0,8):'—';
   return [
    item.created?timeText(item.created):'—',
    rdNode(item.node||'delivery'),
    rdArtifactLabel(item.kind),
    rdArtifactStatus(item.status),
    rdFormatBytes(item.size),
    attempt,
    action
   ];
  });
  wrap.append(rdTable('产物台账',['时间','节点','类型','状态','大小','尝试','操作'],rows,'rd-artifact-table'));
 }
 return wrap;
}

function rdTaskFolds(data,taskId,epoch){
 const task=data.task||{},folds=[];
 const requirements=rdValue(task.requirements),acceptance=rdValue(task.acceptance);
 if(requirements||acceptance){
  const body=[];
  if(requirements)body.push(rdGroup('div','rd-detail-value',el('small','muted','需求'),el('p','rd-pre',requirements)));
  if(acceptance)body.push(rdGroup('div','rd-detail-value',el('small','muted','验收条件'),el('p','rd-pre',acceptance)));
  folds.push(rdFold('req','任务要求','',body));
 }
 const attempts=Array.isArray(data.attempts)?data.attempts:[];
 const nodes=Array.isArray(data.nodes)?data.nodes:[];
 if(data.run)folds.push(rdFold('run','运行视图','· 事件、产物与尝试统一台账',[rdRunExplorer(data,taskId,epoch)],true));
 if(nodes.length){
  const effective=attempts[attempts.length-1]?.config?.effective||{};
  const note=[effective.executor,effective.model].map(rdValue).filter(Boolean).join(' · ');
  folds.push(rdFold('flow','办公流程',note?'· '+note:'',rdFlowSteps(data,taskId),true));
 }
 const closed=(Array.isArray(data.human_tasks)?data.human_tasks:[]).filter(item=>item.status!=='open');
 if(closed.length){
  const body=[];
  for(const item of closed){
   const box=el('div','rd-human-task');
   box.append(rdGroup('div','rd-human-head',el('strong','',RD_HUMAN_LABELS[item.kind]||'人工处理'),rdHumanBadge(item.status)));
   const message=rdHumanMessage(item);if(message)box.append(el('p','muted',message));
   if(item.feedback)box.append(rdGroup('div','rd-detail-value',el('small','muted','用户反馈'),el('p','',item.feedback)));
   if(item.updated)box.append(el('p','muted',timeText(item.updated)));
   body.push(box);
  }
  folds.push(rdFold('human','处理记录（'+closed.length+'）','',body));
 }
 if((Array.isArray(rdState.timelineEvents)?rdState.timelineEvents:[]).length)
  folds.push(rdFold('events','事件日志','',[rdTimeline(data,epoch)]));
 return folds;
}

async function rdToggleTranscript(anchor,url,entry){
 const next=anchor.nextElementSibling;
 if(next&&next.classList.contains('rd-transcript')){next.remove();entry.open=false;if(entry.failed){delete entry.text;entry.failed=false;}return;}
 if(anchor._loading)return;
 anchor._loading=true;
 const panel=el('pre','rd-transcript',entry.text!==undefined?entry.text:'正在读取…');
 panel.dataset.output=entry.key;
 anchor.after(panel);
 entry.open=true;
 if(entry.text===undefined){
  try{
   const res=await fetch(url,{credentials:'same-origin'});
   if(!res.ok)throw new Error('读取失败（'+res.status+'）');
   entry.text=rdTranscriptSummary(await res.text());
  }catch(err){entry.text=err.message||'读取失败';entry.failed=true;}
  for(const item of document.querySelectorAll('.rd-transcript'))if(item.dataset.output===entry.key)item.textContent=entry.text;
 }
 anchor._loading=false;
}

function rdTranscriptSummary(text){
 const items=[],raw=[];
 for(const entry of String(text).split('\n')){
  if(!entry.trim())continue;
  let record;try{record=JSON.parse(entry);}catch{continue;}
  if(record?.dir!=='in'||typeof record.data!=='string')continue;
  for(const piece of record.data.split('\n')){
   if(!piece.trim())continue;
   let handled=false;
   try{
    const event=JSON.parse(piece),item=event?.item||{};
    if(event?.type==='item.completed'&&(item.type==='error'||item.type==='agent_message')){items.push(rdValue(item.message||item.text));handled=true;}
   }catch{/* 非 JSON 行按原文处理 */}
   if(!handled)raw.push(piece);
  }
 }
 const picked=(items.length?items:raw).filter(Boolean);
 if(!picked.length)return '（没有可显示的输出）';
 return picked.slice(-20).map(text=>text.length>300?text.slice(0,297)+'…':text).join('\n');
}

function rdTimeline(data,epoch){
 const wrap=el('section','rd-detail-section rd-timeline');
 const events=Array.isArray(rdState.timelineEvents)?rdState.timelineEvents:[];
 if(rdState.timelineCanPage){const head=el('div','rd-section-head');head.append(el('span',''),button('读取下一页',()=>rdLoadTimeline(epoch),'secondary'));wrap.append(head);}
 if(events.length)wrap.append(rdTable('', ['时间','节点','事件','摘要'], events.map(event=>[event.at?timeText(event.at):'—',rdNode(event.node||event.node_key),rdEventLabel(event.kind||event.type||'状态'),rdEventSummary(event)]),'rd-event-table'));
 return wrap;
}

async function rdLoadTimeline(epoch){
 if(!rdState.timelineCanPage||rdState.timelineCursor===null||rdState.timelineCursor===undefined)return;const taskId=rdState.selectedTask;if(!taskId)return;
 try{const query='?after='+encodeURIComponent(rdState.timelineCursor)+'&limit=50';const data=await api('rd/tasks/'+encodeURIComponent(taskId)+'/timeline'+query);if(!rdAlive(epoch)||rdState.selectedTask===taskId)return;const page=Array.isArray(data.events)?data.events:[];rdState.timelineEvents=[...(rdState.timelineEvents||[]),...page];const next=data.next_cursor??data.next??null;rdState.timelineCursor=next;rdState.timelineCanPage=page.length>=50&&next!==null&&next!==undefined&&page.length>0;rdState.timelinePaged=true;rdRenderTasksPane(epoch);rdRenderDrawerTabs();}catch(err){if(rdAlive(epoch)&&rdState.selectedTask===taskId)toast(err.message||'事件分页读取失败');}
}

/* ---------- 后台轮询 ---------- */

async function rdPollTask(epoch){
 const id=rdState.selectedTask,before=rdValue(rdState.taskDetail?.task?.status||rdState.taskDetail?.status);
 const data=await api('rd/tasks/'+encodeURIComponent(id));
 if(!rdAlive(epoch)||rdState.selectedTask!==id)return;
 if(JSON.stringify(data)===rdState.taskRaw){rdState.taskReadAt=new Date();rdUpdateTaskStamp();return;}
 const area=rdState.drawer?.panes?.tasks?.querySelector('.rd-banner textarea');
 if(area&&(area===document.activeElement||area.value))return;
 rdApplyTaskDetail(data,{events:!rdState.timelinePaged});
 const pane=rdState.drawer?.panes?.tasks,scroll=pane?pane.scrollTop:0;
 rdRenderTasksPane(epoch);
 if(pane&&pane.isConnected)pane.scrollTop=scroll;
 if(rdValue(rdState.taskDetail?.task?.status||rdState.taskDetail?.status)!==before)await rdRefreshFloor(epoch);
}

async function rdPollTick(epoch){
 if(!rdAlive(epoch)||document.hidden||rdState.polling)return;
 rdState.polling=true;rdState.pollTick=(rdState.pollTick||0)+1;const tick=rdState.pollTick;
 try{
  const d=rdState.drawer;
  if(d?.kind==='employee'&&rdState.taskDetail&&rdState.selectedTask){
   const status=rdValue(rdState.taskDetail.task?.status||rdState.taskDetail.status);
   if(RD_TERMINAL.includes(status))return;
   if(status.startsWith('waiting_')&&tick%5)return;
   await rdPollTask(epoch);
  }else if(d?.kind==='employee'){
   if(!(rdState.employeeTasks||[]).some(item=>['queued','running','cancelling'].includes(rdValue(item.status))))return;
   const data=await api('rd/employees/'+encodeURIComponent(d.employeeId));
   if(!rdAlive(epoch)||rdState.drawer!==d)return;
   rdState.employeeTasks=Array.isArray(data.tasks)?data.tasks:[];rdState.employeeMemory=data.memory||rdState.employeeMemory;
   rdRenderMemoryPane();rdRenderTasksPane(epoch);rdRenderDrawerTabs();
  }else{
   if(tick%4)return;
   if((rdState.employees||[]).some(item=>{const s=item.summary||{};return (s.running||0)>0||(s.queued||0)>0;}))
    await rdRefreshFloor(epoch);
  }
 }catch{/* 轮询失败静默 */}
 finally{if(rdState)rdState.polling=false;}
}

function rdTable(title,headings,rows,className){
 const wrap=el('section','rd-detail-section');if(title)wrap.append(el('h4','',title));if(!rows.length){if(title)wrap.append(el('p','empty rd-subempty','暂无记录。'));return wrap;}
 const outer=el('div','table-wrap');const table=el('table',className||'');const thead=el('thead'),tr=el('tr');for(const heading of headings)tr.append(el('th','',heading));thead.append(tr);table.append(thead);const tbody=el('tbody');
 for(const row of rows){const line=el('tr');for(const cell of row){const td=el('td');td.append(cell instanceof Node?cell:document.createTextNode(rdValue(cell)));line.append(td);}tbody.append(line);}table.append(tbody);outer.append(table);wrap.append(outer);return wrap;
}

/* ---------- 表单 ---------- */

function rdFormError(form){let error=$('.rd-form-error',form);if(!error){error=el('p','error rd-form-error');form.insertBefore(error,form.firstChild);}error.textContent='';return error;}

function rdEmployeeForm(employee,epoch){
 const editing=!!employee?.id,value=editing?employee:{...(rdState.options?.defaults?.employee||{}),...(employee||{})};
 const editingId=rdEmployeeId(value),selectionAtStart=rdState.selectedEmployee;const form=el('form','rd-form rd-employee-form');
 const currentProject=rdValue(value.project_id||value.project?.id||value.project||(!editing&&rdState.projects.length===1?rdProjectId(rdState.projects[0]):''));
 const usedProjects=new Set(rdState.employees.map(x=>rdValue(x.project_id)));
 let projectPick=null;
 const projectGroup=rdFormGroup('负责的项目',editing?'项目绑定后不再变更；要换项目请另招一位同事。':'绑定一个已登记的 Git 项目，一位同事负责一个项目。');
 if(editing){
  const box=el('div','rd-detail-value');box.append(el('small','muted','所属 Git 项目'),el('strong','',rdValue(value.project_name||currentProject)));
  projectGroup.append(box);
  if(value.project_authorized===false)projectGroup.append(el('p','guide','该项目的执行授权已撤销。'));
 }else{
  const options=()=>{const list=[{value:'',label:'选择已登记项目'}];
   for(const project of rdState.projects){const pid=rdProjectId(project);if(!pid)continue;const used=usedProjects.has(pid);
    list.push({value:pid,label:rdProjectName(project),disabled:used,note:used?'已有同事':undefined});}
   if(value.project_authorized===false&&currentProject&&!list.some(item=>item.value===currentProject))
    list.splice(1,0,{value:currentProject,label:rdValue(value.project_name||currentProject)+'（授权已撤销）'});
   return list;};
  projectPick=rdPick('所属 Git 项目','project_id',options(),currentProject,{required:true});
  projectGroup.append(projectPick.wrapper);
 }
 const syncRow=el('div','rd-project-sync'),syncMsg=el('p','guide'),repoPanel=el('div','rd-repo-panel');
 const syncBtn=button('重新拉取项目仓库',async()=>{
  const pid=projectId();
  if(!pid){syncMsg.textContent='请先选择项目';return;}
  syncBtn.disabled=true;syncMsg.textContent='正在重新拉取项目全部分支…';
  try{
   const r=await api('rd/projects/'+encodeURIComponent(pid)+'/refresh',{});
   await rdLoadOptions(epoch);if(!rdAlive(epoch))return;
   updateProject(false);
   const project=r.project||{},count=(project.branches||[]).length;
   syncMsg.textContent=project.error?'拉取失败：'+project.error:'已拉取 '+count+' 个分支'+(project.default_branch?'，默认分支 '+project.default_branch:'');
  }catch(err){if(rdAlive(epoch))syncMsg.textContent=err.message||'重新拉取项目仓库失败';}
  finally{if(rdAlive(epoch))syncBtn.disabled=false;}
 },'text-button');
 syncRow.append(syncBtn,syncMsg);projectGroup.append(syncRow,repoPanel);
 const discoveryNote=el('p','guide','服务器尚未找到该项目的工作目录，暂时无法列出分支；点「重新拉取项目仓库」拉取。');
 const discoveryAction=button('重新拉取项目仓库',()=>syncBtn.click(),'secondary');
 const discoveryBox=rdGroup('div','rd-discovery',discoveryNote,discoveryAction);discoveryBox.hidden=true;
 const branchPick=rdPick('从哪个分支开工','baseline_branch',[],'');
 projectGroup.append(branchPick.wrapper,discoveryBox);
 form.append(projectGroup);
 const workGroup=rdFormGroup('用什么干活','执行器与模型决定在哪个环境里、用哪个引擎完成任务。');
 const execPick=rdPick('默认执行器','executor',rdExecutorOptions(value.executor),value.executor||'');
 const modelPick=rdPick('默认模型','model',[],'');
 workGroup.append(execPick.wrapper,modelPick.wrapper);form.append(workGroup);
 const capabilityGroup=rdFormGroup('允许 Agent 调用什么','只有勾选后的命令工具能自动执行；未授权调用会保存现场并转人工审批。');
 const toolChoices=rdChoices('命令工具','tools',rdAuthorized('allowed_tools',rdState.options?.tools),value.tools||[]);
 capabilityGroup.append(toolChoices.wrapper);form.append(capabilityGroup);
 const checkGroup=rdFormGroup('干完怎么检查','固定检查在交付前运行；失败后按返工次数重做。');
 const checksPick=rdPick('固定检查','check_commands',[],'');
 checkGroup.append(checksPick.wrapper);
 const limits=el('div','rd-stepper-grid');
 const reworkField=rdStepper('默认代码返工次数','rework_limit',value.rework_limit,{min:0,step:1,unit:'次'});
 const concurrencyField=rdStepper('员工并发上限','concurrency_limit',value.concurrency_limit,{min:1,step:1,unit:'个'});
 limits.append(reworkField.wrapper,concurrencyField.wrapper);checkGroup.append(limits);form.append(checkGroup);
 const mindGroup=rdFormGroup('记忆与要求','长期记忆与工作要求会随任务一起下发。');
 const memoryField=rdControl('长期记忆（Memory）','memory',value.memory,{multiline:true,rows:4});
 const promptTools=el('div','rd-prompt-tools');
 const promptField=rdControl('工作要求（Prompt）','prompt',value.prompt,{multiline:true,rows:4});
 for(const phrase of RD_PROMPT_PHRASES){
  const chip=el('button','rd-phrase',phrase);chip.type='button';
  chip.onclick=()=>{const control=promptField.control;if(!control.value.includes(phrase))control.value=control.value?control.value.replace(/\s+$/,'')+'\n'+phrase:phrase;};
  promptTools.append(chip);
 }
 mindGroup.append(memoryField.wrapper,promptTools,promptField.wrapper);form.append(mindGroup);
 function projectId(){return editing?currentProject:(projectPick?projectPick.value():'');}
 let checkProfiles=[];
 function updateProject(initial=false){
  const pid=projectId(),info=rdProjectCatalog(pid),branches=Array.isArray(info.branches)?info.branches:[];
  if(pid)rdRenderRepositoryPanel(repoPanel,info);else repoPanel.replaceChildren();
  discoveryBox.hidden=true;
  if(pid&&info.repository_status==='unmapped'){discoveryNote.textContent='服务器尚未找到该项目的工作目录，暂时无法列出分支；点「重新拉取项目仓库」拉取。';discoveryBox.hidden=false;}
  if(pid&&info.repository_status==='empty'){discoveryNote.textContent='远端仓库当前没有任何分支；先推送首个提交，再重新拉取。';discoveryBox.hidden=false;}
  branchPick.setOptions(branches.map(item=>({value:rdValue(item.id??item),label:rdValue(item.label??item.id??item)})),
   initial&&value.baseline_branch?value.baseline_branch:info.default_branch||'');
  checkProfiles=Array.isArray(info.checks)?[...info.checks]:[];
  const saved=Array.isArray(value.check_commands)?value.check_commands:[];
  if(initial&&saved.length&&!checkProfiles.some(item=>JSON.stringify(item.commands)===JSON.stringify(saved)))
   checkProfiles.push({id:'saved',label:'已保存的检查命令',commands:saved});
  const picked=initial&&saved.length?checkProfiles.find(item=>JSON.stringify(item.commands)===JSON.stringify(saved))?.id:checkProfiles[0]?.id;
  checksPick.setOptions(checkProfiles.map(item=>({value:item.id,label:item.label||item.id,cmds:item.commands})),picked||'');
 }
 const updateModels=(selected)=>modelPick.setOptions(rdModels(execPick.value(),selected),selected||'');
 updateModels(value.model||value.default_model||'');
 execPick.onchange(()=>updateModels(rdModels(execPick.value())[0]?.value||''));
 if(projectPick)projectPick.onchange(()=>updateProject(false));
 updateProject(true);
 const {actions,save}=rdFormActions(value.id?'保存员工配置':'招进来');
 form.onsubmit=async event=>{
  event.preventDefault();if(!rdAlive(epoch))return;save.disabled=true;const error=rdFormError(form);
  try{
   const body={project_id:projectId(),memory:memoryField.control.value,prompt:promptField.control.value,
    tools:toolChoices.values(),skills:[],check_commands:checkProfiles.find(item=>item.id===checksPick.value())?.commands||[]};
   if(branchPick.value().trim())body.baseline_branch=branchPick.value().trim();
   if(execPick.value().trim())body.executor=execPick.value().trim();
   if(modelPick.value().trim())body.model=modelPick.value().trim();
   const rework=rdNumber(reworkField.control.value),concurrency=rdNumber(concurrencyField.control.value);
   if(rework!==undefined)body.rework_limit=rework;if(concurrency!==undefined)body.concurrency_limit=concurrency;
   const result=await api('rd/employees',body);if(!rdAlive(epoch))return;if(editingId?rdState.selectedEmployee!==editingId:rdState.selectedEmployee!==selectionAtStart)return;
   const saved=result.employee||result;toast(value.id?'员工配置已保存':'研发员工已创建');
   const id=rdEmployeeId(saved)||projectId();rdState.selectedEmployee=id;
   const openedNew=rdState.drawer?.kind==='new';
   await rdLoadEmployees(epoch);
   if(openedNew&&rdAlive(epoch)){const hired=rdState.employees.find(x=>rdEmployeeId(x)===id);if(hired)rdOpenEmployee(hired,null);}
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'保存研发员工失败';}finally{if(rdAlive(epoch))save.disabled=false;}
 };
 form.append(actions);return form;
}

function rdTaskForm(employee,epoch){
 const form=el('form','rd-form rd-task-form');const fields=el('div','form-grid');
 let lastRequest=null;
 const prefill=rdState?.taskPrefill||{};if(rdState)rdState.taskPrefill=null;
 const requirements=rdControl('需求','requirements',prefill.requirements||'',{multiline:true,rows:7,required:true});fields.append(requirements.wrapper);
 const acceptance=rdControl('验收条件','acceptance',prefill.acceptance||'',{multiline:true,rows:7,required:true});fields.append(acceptance.wrapper);form.append(fields);
 const details=el('details','rd-overrides');details.append(el('summary','','这次临时换配置（可选）'));
 const overrides=el('div','rd-overrides-body');
 const inherit=[{value:'',label:'沿用员工配置'}];
 const exec=rdPick('执行器','override_executor',[...inherit,...rdExecutorOptions()],'');
 const model=rdPick('模型','override_model',[...inherit,...rdModels(employee.executor)],'');
 exec.onchange(()=>model.setOptions([...inherit,...rdModels(exec.value()||employee.executor)],''));
 overrides.append(exec.wrapper,model.wrapper);
 const rework=rdStepper('返工次数','override_rework_limit','',{min:0,step:1,unit:'次'});overrides.append(rework.wrapper);
 details.append(overrides);form.append(details);
 const {actions,save}=rdFormActions('派给他');form.append(actions);
 form.onsubmit=async event=>{
  event.preventDefault();if(!rdAlive(epoch))return;save.disabled=true;const error=rdFormError(form);
  try{
   const overridesBody={};if(exec.value())overridesBody.executor=exec.value();if(model.value())overridesBody.model=model.value();
   const limit=rdNumber(rework.control.value);if(limit!==undefined)overridesBody.rework_limit=limit;
   const body={requirements:requirements.control.value,acceptance:acceptance.control.value,overrides:overridesBody};
   const fingerprint=JSON.stringify(body);
   if(lastRequest?.fingerprint!==fingerprint)lastRequest={fingerprint,id:rdRequestId()};
   const employeeId=rdEmployeeId(employee);
   const result=await api('rd/employees/'+encodeURIComponent(employeeId)+'/tasks',{...body,request_id:lastRequest.id});
   if(!rdAlive(epoch)||rdState.selectedEmployee!==employeeId)return;
   lastRequest=null;toast('任务已提交，状态以任务详情为准');form.reset();
   const taskId=rdTaskId(result.task);rdState.selectedTask=taskId;rdState.drawerTab='tasks';
   await rdRefreshFloor(epoch);
   await rdLoadEmployee(employee,epoch);
   if(rdAlive(epoch)&&rdState.selectedTask===taskId)await rdLoadTask(taskId,epoch);
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'创建任务失败';}finally{if(rdAlive(epoch))save.disabled=false;}
 };
 return form;
}

function rdRequestId(){
 if(globalThis.crypto?.randomUUID)return crypto.randomUUID();return 'rd-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,10);
}

/* ---------- 平台配置 ---------- */

async function rdLoadSettings(epoch){
 try{const data=await api('rd/settings');if(!rdAlive(epoch))return;rdState.settings=data.settings||data;rdState.delivery=data.delivery||null;rdRenderSettings(epoch);}catch(err){if(rdAlive(epoch))rdRenderSettingsError(err.message||'平台配置尚不可读');}
}

function rdRenderSettingsError(message){
 if(!rdState?.settingsPanel)return;
 const retry=button('重新读取',()=>rdLoadSettings(rdEpoch),'primary');
 rdState.settingsPanel.replaceChildren(rdBlocker({
  title:'平台配置暂时读不到数据',
  reason:(message||'平台配置读取失败')+'。缺少配置时任务会安全阻塞；请确认当前账号具备研发组配置权限，或重新读取。',
  actions:[retry],station:'配置'
 }));
}

function rdSettingsForm(epoch){
 const settings=rdState.settings||{};const form=el('form','rd-form rd-settings-form');const fields=el('div','rd-stepper-grid');
 const scalar=[['global_concurrency','全局并发上限',1,'个'],['idle_timeout_seconds','无进展超时时间',1,'秒'],
  ['retry_limit','故障重试上限',0,'次'],['retention_days','执行输出保留期限',0,'天'],
  ['lease_duration_seconds','Worker 租约期限',1,'秒'],['lease_grace_seconds','失联隔离宽限期',1,'秒']];
 const controls={};
 for(const [name,label,min,unit] of scalar){const field=rdStepper(label,name,settings[name],{min,step:1,unit});controls[name]=field.control;fields.append(field.wrapper);}
 form.append(fields);
 const lists=el('div','form-grid'),catalog=rdState.options||{},allModels=(catalog.executors||[]).flatMap(item=>item.models||[]);
 const choices={};
 for(const [name,label,items] of [['allowed_executors','授权执行器',catalog.executors],['allowed_models','授权模型',allModels],['allowed_tools','授权命令工具',catalog.tools]]){
  const field=rdChoices(label,name,items,settings[name]||[]);choices[name]=field;lists.append(field.wrapper);
 }
 form.append(lists);
 form.append(rdDeliveryBlock());
 const retryFields=el('div','rd-stepper-grid'),retryControls={};
 for(const [node,label] of Object.entries(RD_NODE_LABELS)){
  const field=rdStepper(label,'retry_'+node,settings.node_retry_limits?.[node],{min:0,step:1,unit:'次'});
  retryControls[node]=field.control;retryFields.append(field.wrapper);
 }
 form.append(rdGroup('details','',el('summary','','节点级重试上限'),el('p','guide','留空的节点沿用平台故障重试上限。'),retryFields));
 const {actions,save}=rdFormActions('保存平台配置');form.append(actions);
 form.onsubmit=async event=>{event.preventDefault();save.disabled=true;const error=rdFormError(form);try{const body={node_retry_limits:{}};for(const [name,control] of Object.entries(controls)){const number=rdNumber(control.value.trim());if(number!==undefined)body[name]=number;}
  for(const [name,field] of Object.entries(choices))body[name]=field.values();
  body.allowed_skills=settings.allowed_skills||[];
  for(const [node,control] of Object.entries(retryControls)){const value=rdNumber(control.value);if(value!==undefined)body.node_retry_limits[node]=value;}
  const result=await api('rd/settings',body);if(!rdAlive(epoch))return;rdState.settings=result.settings||result;toast('平台配置已保存');rdRenderSettings(epoch);
 }catch(err){if(rdAlive(epoch))error.textContent=err.message||'平台配置保存失败';}finally{save.disabled=false;}};return form;
}

function rdDeliveryBlock(){
 const delivery=rdState.delivery||{};
 const tip=el('span','rd-tooltip','?');
 const panel=el('span','rd-tooltip-panel');
 panel.append(el('span','rd-tooltip-lead','把这把公钥登记到各平台的账号下（账号级通用，有写权限的仓库都能推）：'));
 for(const [site,path] of [['Gitee','头像 → 设置 → SSH公钥'],['GitHub','Settings → SSH and GPG keys'],['GitLab','头像 → Preferences → SSH Keys']]){
  const row=el('span','rd-tooltip-row');row.append(el('b','',site),el('span','','  '+path));panel.append(row);
 }
 tip.append(panel);
 const head=rdGroup('div','rd-delivery-head',el('span','rd-delivery-label','交付公钥'),tip);
 if(!delivery.configured)return rdGroup('div','rd-delivery',head,el('p','guide','服务器尚未生成交付密钥，任务交付节点会跳过。'));
 const copy=button('复制',async()=>{
  if(navigator.clipboard?.writeText){await navigator.clipboard.writeText(delivery.public_key);}
  else{const area=el('textarea');area.value=delivery.public_key;document.body.append(area);area.select();document.execCommand('copy');area.remove();}
  toast('公钥已复制');
 },'text-button');
 return rdGroup('div','rd-delivery',head,
  rdGroup('div','rd-delivery-row',el('code','rd-delivery-key',delivery.public_key||''),copy),
  el('p','guide',`交付位置：各任务所属项目的仓库（rd/<任务id> 分支） · 指纹 ${delivery.fingerprint||'未知'}`));
}

function rdRenderSettings(epoch){if(!rdState?.settingsPanel)return;rdState.settingsPanel.replaceChildren(rdSettingsForm(epoch));}

/* ---------- 视图入口 ---------- */

async function renderRDOffice(root){
 disposeRD();const epoch=rdEpoch;
 rdState={employees:[],projects:[],options:null,settings:null,selectedEmployee:null,selectedTask:null,
  employeeDetail:null,employeeTasks:[],employeeMemory:null,taskDetail:null,timelineEvents:[],timelineCursor:null,timelineCanPage:false,timelinePaged:false,
  taskRaw:'',taskReadAt:null,taskStamp:null,openSections:new Set(),closedSections:new Set(),flowOutputs:{},pollTimer:null,polling:false,pollTick:0,
  floor:null,readAt:null,readAtNode:null,drawer:null,drawerTab:'assign',settingsPanel:null,detail:null,idleTimer:null,taskPrefill:null,
  requirementsData:null,profilesData:null,changesData:null,routeHost:null,reminderHost:null,loadErrorHost:null,requirementsButton:null,routeAnimated:false,
  profileAutomation:null,profileAutomationNode:null,profileAnalysisAttempts:new Set()};
 root.classList.add('rd-root');
 const readAt=el('span','muted studio-readat','尚未读取');rdState.readAtNode=readAt;
 const refresh=button('重新读取',rdReloadOffice,'secondary');
 const rules=button('办公室规则',()=>rdOpenRules(rules),'secondary rd-rules-btn');
 const requirements=button('需求',()=>rdOpenRequirements(requirements),'secondary');requirements.hidden=true;
 rdState.requirementsButton=requirements;
 root.append(rdGroup('div','rd-toolbar',readAt,rdGroup('div','actions',requirements,rules,refresh)));
 rdState.loadErrorHost=el('div','rd-load-error-host');root.append(rdState.loadErrorHost);
 rdState.routeHost=el('div','rd-route-host');rdState.reminderHost=el('div','rd-reminders');rdState.reminderHost.hidden=true;
 root.append(rdState.routeHost,rdState.reminderHost);
 rdState.group='dev';
 const tabs=el('div','rd-studio-tabs');
 rdState.groupTabs={};
 for(const[id,text]of[['dev','研发组'],['product','产品组'],['qa','QA 组']]){
  const tab=el('button','rd-tab'+(id==='dev'?' active':''),text);tab.type='button';
  tab.onclick=()=>rdStudioGroup(id,epoch);rdState.groupTabs[id]=tab;tabs.append(tab);
 }
 root.append(tabs);
 const floorWrap=el('div','studio-floor-wrap');floorWrap.hidden=true;
 rdState.floorWrap=floorWrap;
 rdState.floor=el('div','studio-floor');
 floorWrap.append(rdState.floor);root.append(floorWrap);
 const groupPanel=el('div','rd-group-panel');groupPanel.hidden=true;
 rdState.groupPanel=groupPanel;root.append(groupPanel);
 try{await rdReloadOfficeData(epoch);}catch(err){if(rdAlive(epoch))rdRenderOfficeError(err.message||'研发组读取失败');}
 if(rdAlive(epoch)&&!studioReduced())rdState.idleTimer=setInterval(()=>{if(rdAlive(epoch)&&rdState.floor)studioIdleTick(rdState.floor);},1000);
 if(rdAlive(epoch))rdState.pollTimer=setInterval(()=>{rdPollTick(epoch);},3000);
}

/* ---------- 访客只读演示 ---------- */

async function renderGuestRD(root){
 const head=el('div','rd-toolbar');
 head.append(el('span','muted','研发演示快照 · 真实任务的节点时间线、执行链路与交付 diff'));
 root.append(head);
 const listCard=el('section','card'),detailCard=el('section','card');
 const listInner=el('div');listInner.append(el('p','empty','正在读取演示任务…'));
 listCard.append(el('h2','','演示任务'),listInner);
 const detailInner=el('div');detailInner.append(el('p','muted','选择左侧演示任务，查看完整执行链路。'));
 detailCard.append(el('h2','','执行链路'),detailInner);
 const layout=el('div','library-layout');layout.append(listCard,detailCard);root.append(layout);
 const disabledRow=el('div','actions');
 for(const label of ['新建任务','执行任务','调整配置']){const b=el('button','secondary','访客只读');b.type='button';b.disabled=true;b.title=label+'（访客模式不可操作）';disabledRow.append(b);}
 root.append(disabledRow,el('p','guide','访客模式为只读演示：不能创建、执行或配置研发任务。'));
 function nodeBadge(status){return badge({succeeded:'已完成',failed:'失败',cancelled:'已取消',running:'进行中',queued:'排队中'}.hasOwnProperty(status)?{succeeded:'已完成',failed:'失败',cancelled:'已取消',running:'进行中',queued:'排队中'}[status]:status,status==='succeeded'?'':status==='failed'?'warn':'gray');}
 async function open(id){
  detailInner.replaceChildren(el('p','empty','正在读取…'));
  try{
   const data=await api('rd/demo-archives/'+id),a=data.archive;
   detailInner.replaceChildren();
   detailInner.append(el('h3','note-heading',a.title||id),el('p','muted',a.summary||''));
   const meta=el('div','detail-row');meta.append(el('span','','项目'),el('span','',(a.project||'')+' · '+(a.employee_name||'')));
   detailInner.append(meta);
   const req=el('p','',a.requirements||'');detailInner.append(el('h3','','需求'),req,el('h3','','验收'),el('p','',a.acceptance||''));
   const timeline=el('div','rd-guest-timeline');
   for(const node of a.nodes||[]){
    const row=el('div','rd-guest-node');
    row.append(nodeBadge(node.status),el('span','rd-guest-node-name',node.node),el('span','muted',Math.round(node.duration_seconds||0)+'s'));
    timeline.append(row);
   }
   detailInner.append(el('h3','','节点时间线'),timeline);
   const stops=(a.events||[]).filter(e=>['stop_and_confirm','checkpoint','execution_review','delivery_review'].includes(e.kind));
   if(stops.length){const evList=el('div');for(const e of stops){const row=el('div','detail-row');row.append(el('span','',e.kind),el('span','',(e.payload&&(e.payload.message||e.payload.decision))||''));evList.append(row);}detailInner.append(el('h3','','检查点与人工确认'),evList);}
   const tap=el('pre','result rd-guest-pre');
   tap.textContent=(a.wiretap||[]).slice(0,60).map(r=>JSON.stringify(r)).join('\n')||'（无链路记录）';
   detailInner.append(el('h3','','执行链路（WireTap JSONL 摘录）'),tap);
   const diff=el('pre','result rd-guest-pre');diff.textContent=a.diff||'（无 diff）';
   detailInner.append(el('h3','','交付 diff'),diff);
  }catch(err){detailInner.replaceChildren(el('p','error',err.message));}
 }
 try{
  const data=await api('rd/demo-archives');
  listInner.replaceChildren();
  for(const item of data.archives||[]){
   const row=button('',()=>open(item.id),'file-item');
   row.append(el('strong','',item.title||item.id),el('small','',(item.project||'')+' · '+(item.summary||'')));
   listInner.append(row);
  }
  if(!listInner.children.length)listInner.append(el('p','empty','暂无演示任务。'));
 }catch(err){listInner.replaceChildren(el('p','error',err.message));}
}

async function renderDigitalStudio(root){
 if(session?.user?.role==='guest')return renderGuestRD(root);
 if(allowedViews().includes('rd'))await renderRDOffice(root);
 else root.append(rdBlocker({
  title:'研发组只在个人研发空间开放',
  reason:'当前账号属于「'+rdValue(session?.user?.company||currentCompany||'未绑定公司')+'」。研发组开放给「'+rdValue(session?.rd_company||'personal')+'」的负责人，公司绑定不能切换，请换用该空间的负责人账号登录。',
  actions:[{label:'换个账号登录',onClick:()=>$('#logout').click()}]
 }));
}

async function renderRD(root){
 await renderRDOffice(root);
}

async function renderRDSettings(root){
 disposeRD();const epoch=rdEpoch;rdState={settings:null,options:{},drawer:null,idleTimer:null};
 root.classList.add('rd-root');
 const actions=rdGroup('div','actions',button('返回数字工作室',()=>navigate('employees'),'secondary'),button('进入研发组',()=>navigate('rd'),'secondary'));
 root.append(rdGroup('div','rd-toolbar',el('span','muted','配置研发组可用能力'),actions));
 const panel=rdPanel('平台配置');const inner=el('div');inner.append(el('p','empty','正在读取平台配置…'));
 rdState.settingsPanel=inner;panel.append(inner);root.append(panel);
 try{await rdLoadOptions(epoch);await rdLoadSettings(epoch);}catch(err){if(rdAlive(epoch))rdRenderSettingsError(err.message||'平台配置读取失败');}
}

/* ---------- 产品组与 QA 组 ---------- */

const RD_INTAKE_KINDS={FEATURE:'新功能',CHANGE:'功能调整',BUG:'缺陷修复',QUESTION:'咨询',NEW_PROJECT:'需要新立项'};
const RD_RUN_CATEGORY={CODE_DEFECT:'代码缺陷',SPEC_GAP:'规格缺口',FLAKY:'验收不稳定',INFRA_ERROR:'基础设施'};
const RD_PROFILE_KEYS=[['positioning','定位'],['capabilities','能做什么'],['boundaries','不做什么'],['relations','项目衔接']];

function rdProfilePreviewField(label,value){
 const item=rdGroup('div','rd-profile-preview-field',el('h4','',label));
 const text=rdValue(value);
 item.append(text.trim()?el('pre','rd-profile-preview-text',text):el('p','faint','暂无内容'));
 return item;
}

function rdProfileAutomationText(){
 const auto=rdState?.profileAutomation;
 if(!auto)return '';
 if(auto.running)return 'AI 正在自动分析 '+(auto.current||1)+'/'+auto.total+'：'+(auto.name||'项目');
 const parts=[];
 if(auto.saved)parts.push('已起草 '+auto.saved+' 个画像');
 if(auto.thin)parts.push(auto.thin+' 个仓库资料不足');
 if(auto.failed)parts.push(auto.failed+' 个分析失败');
 return parts.length?'AI 自动分析完成：'+parts.join('，'):'';
}

function rdUpdateProfileAutomation(){
 const node=rdState?.profileAutomationNode;
 if(node)node.textContent=rdProfileAutomationText();
}

function rdRememberProfile(profile){
 const list=Array.isArray(rdState?.profilesData?.profiles)?rdState.profilesData.profiles:[];
 const index=list.findIndex(item=>item.project_id===profile.project_id);
 if(index>=0)list[index]=profile;
 else list.push(profile);
 if(rdState?.profilesData)rdState.profilesData.profiles=list;
 rdRenderJourney();
}

function rdReplaceProfileCard(profile,reload){
 rdRememberProfile(profile);
 const host=rdState?.groupPanel;
 const current=host?Array.from(host.querySelectorAll('.rd-profile-card[data-project-id]')).find(item=>item.dataset.projectId===profile.project_id):null;
 if(current)current.replaceWith(rdProfileCard(profile,reload));
}

function rdStartProfileAutomation(items,epoch,reload){
 if(!rdState||rdState.profileAutomation?.running)return;
 const queue=(items||[]).map(item=>({id:rdProjectId(item),name:rdProjectName(item)||rdProjectId(item)}))
  .filter(item=>item.id&&!rdState.profileAnalysisAttempts.has(item.id));
 if(!queue.length)return;
 rdState.profileAutomation={running:true,total:queue.length,current:0,saved:0,thin:0,failed:0,name:''};
 const run=async()=>{
  for(const [index,item] of queue.entries()){
   if(!rdAlive(epoch)||!rdState.profileAutomation)return;
   const auto=rdState.profileAutomation;
   auto.current=index+1;auto.name=item.name;rdUpdateProfileAutomation();
   try{
    const data=await api('rd/profiles/'+encodeURIComponent(item.id)+'/draft',{});
    const generated=data.draft||{};
    if(!RD_PROFILE_KEYS.some(([key])=>rdValue(generated[key]).trim())){
     auto.thin+=1;rdState.profileAnalysisAttempts.add(item.id);rdUpdateProfileAutomation();continue;
    }
    const saved=await api('rd/profiles/'+encodeURIComponent(item.id),{
     version:0,confirm:false,
     positioning:generated.positioning||'',capabilities:generated.capabilities||'',
     boundaries:generated.boundaries||'',relations:generated.relations||''
    });
    auto.saved+=1;rdState.profileAnalysisAttempts.add(item.id);
    if(saved.profile)rdReplaceProfileCard(saved.profile,reload);
   }catch(err){
    auto.failed+=1;rdState.profileAnalysisAttempts.add(item.id);
   }
   rdUpdateProfileAutomation();
  }
  if(!rdAlive(epoch)||!rdState.profileAutomation)return;
  const auto=rdState.profileAutomation;
  auto.running=false;auto.name='';rdUpdateProfileAutomation();rdRenderJourney();
  const parts=[];
  if(auto.saved)parts.push('已起草 '+auto.saved+' 个，请核对确认');
  if(auto.thin)parts.push(auto.thin+' 个仓库资料不足');
  if(auto.failed)parts.push(auto.failed+' 个分析失败');
  toast('AI 自动分析完成'+(parts.length?'：'+parts.join('，'):''));
 };
 run().catch(()=>{
  if(!rdAlive(epoch)||!rdState.profileAutomation)return;
  rdState.profileAutomation.running=false;rdUpdateProfileAutomation();rdRenderJourney();
 });
}

function rdQueueMissingProfileAnalysis(epoch){
 if(!rdState||!rdRequirementInfo().enabled)return;
 const profiles=Array.isArray(rdState.profilesData?.profiles)?rdState.profilesData.profiles:[];
 const profiled=new Set(profiles.map(item=>item.project_id));
 const missing=(rdState.projects||[]).filter(item=>rdProjectId(item)&&!profiled.has(rdProjectId(item)));
 const analyzable=missing.filter(item=>rdProjectRepositoryBound(rdProjectId(item)));
 rdStartProfileAutomation(analyzable,epoch,()=>rdStudioGroup('product',epoch));
}


async function rdStudioGroup(group,epoch){
 if(!rdAlive(epoch))return;rdState.group=group;
 for(const[id,tab]of Object.entries(rdState.groupTabs||{}))tab.classList.toggle('active',id===group);
 const dev=group==='dev';
 if(rdState.floorWrap)rdState.floorWrap.hidden=!dev;
 const panel=rdState.groupPanel;if(!panel)return;
 panel.hidden=dev;
 if(dev)return;
 panel.replaceChildren(el('p','empty','正在读取…'));
 try{
  if(group==='product')await rdRenderProduct(panel,epoch);
  else if(group==='qa')await rdRenderQA(panel,epoch);
 }catch(err){if(rdAlive(epoch))panel.replaceChildren(el('p','error',err.message||'读取失败'));}
}

function rdProfileCard(profile,reload){
 const stale=profile.stale,confirmed=profile.status==='confirmed',missing=profile.missing===true;
 const needsRepository=missing&&!rdProjectRepositoryBound(profile.project_id);
 const keys=RD_PROFILE_KEYS;
 const head=rdGroup('div','rd-profile-head',el('strong','',profile.project_name||profile.project_id),
  missing?badge('未建立','warn'):badge(confirmed?'已确认':'草稿',confirmed?'board':'gray'),!missing&&stale?badge('已过期','warn'):null);
 const card=rdGroup('div','rd-profile-card',head);
 card.dataset.projectId=profile.project_id;
 const fields={};
 for(const[key,label]of keys)fields[key]=rdControl(label,'profile-'+key,profile[key]||'',{multiline:true,rows:key==='positioning'?2:4});
 const fillFields=(values={})=>{for(const[key]of keys)fields[key].control.value=rdValue(values[key]);};
 const hint=el('p','muted',missing?'草稿保存后仍需核对确认，确认后归属判断才会启用。':'画像对应提交 '+(profile.based_on_sha||'').slice(0,12)+' · 版本 '+profile.version+(stale?' · 仓库已有新提交':''));
 const saveBody=(values,confirm)=>{
  const body={version:profile.version,confirm};
  for(const[key]of keys)body[key]=rdValue(values[key]);
  return body;
 };
 const save=confirm=>async()=>{
  const values={};for(const[key]of keys)values[key]=fields[key].control.value;
  await api('rd/profiles/'+encodeURIComponent(profile.project_id),saveBody(values,confirm));
  toast(confirm?'画像已确认':'草稿已保存');await reload();
 };
 const saveGenerated=(values,confirm)=>async()=>{
  await api('rd/profiles/'+encodeURIComponent(profile.project_id),saveBody(values,confirm));
  toast(confirm?'画像已确认':'草稿已保存');await reload();
 };
 const draft=async()=>{
  const data=await api('rd/profiles/'+encodeURIComponent(profile.project_id)+'/draft',{});
  fillFields(data.draft||{});
  toast('AI 分析完成，请核对后确认');
 };
 const draftAction=needsRepository?button('先绑定仓库',()=>rdOpenRequirements(draftAction),'primary'):button('AI 重新分析',draft,'secondary');
 const actions=needsRepository?rdGroup('div','actions',button('保存草稿',save(false),'secondary'),button('确认画像',save(true),'primary')):rdGroup('div','actions',button('保存草稿',save(false),'secondary'),button('确认画像',save(true),'primary'),draftAction);
 const gate=needsRepository?rdGroup('div','rd-profile-gate',el('p','guide','生成草稿需要先绑定仓库。'),draftAction):null;
 const form=rdGroup('div','rd-profile-edit',gate,fields.positioning.wrapper,fields.capabilities.wrapper,fields.boundaries.wrapper,fields.relations.wrapper,hint,actions);
 form.hidden=true;

 if(missing){
  if(needsRepository){
   form.hidden=false;
   card.append(el('p','rd-profile-positioning','尚未建立画像。先绑定仓库，之后 AI 会自动起草；你只需核对确认。'),form);
   return card;
  }
  const aiPanel=el('div','rd-profile-ai');
  const automationActive=rdState?.profileAutomation?.running===true;
  const attempted=rdState?.profileAnalysisAttempts?.has(profile.project_id)===true;
  const introText=automationActive?'AI 正在自动阅读仓库的 README、依赖清单和文档，起草项目定位与能力；完成后你只需要核对确认。':
   attempted?'自动分析没有形成可确认的画像。可以补充 README 后重新分析，或手动调整。':
   'AI 会自动阅读仓库的 README、依赖清单和文档，起草项目定位与能力；你只需要核对确认。';
  const intro=el('p','rd-profile-positioning',introText);
  const showForm=(values={})=>{fillFields(values);form.hidden=false;form.scrollIntoView({block:'nearest',behavior:studioReduced()?'auto':'smooth'});};
  const runAnalyze=async()=>{
   const busy=el('button','primary','AI 正在阅读仓库…');busy.type='button';busy.disabled=true;
   intro.textContent=introText;
   aiPanel.replaceChildren(busy,el('p','muted rd-profile-ai-note','通常需要十几秒到一分钟'));
   try{
    const data=await api('rd/profiles/'+encodeURIComponent(profile.project_id)+'/draft',{});
    const values={};for(const[key]of keys)values[key]=rdValue(data.draft?.[key]);
    if(keys.every(([key])=>!values[key].trim())){
     aiPanel.replaceChildren(rdBlocker({
      title:'仓库里能读到的资料太少',
      reason:'AI 没法下结论。在仓库根目录补一份 README 后重新分析，或者直接手动填写。',
      actions:[
       {label:'重新分析',onClick:()=>runAnalyze()},
       {label:'手动填写',onClick:()=>showForm()}
      ]
     }));
     return;
    }
    intro.textContent='AI 已根据仓库资料起草如下内容，核对无误后确认即可。';
    const preview=rdGroup('div','rd-profile-preview',...keys.map(([key,label])=>rdProfilePreviewField(label,values[key])));
    const confirmDraft=button('确认画像',saveGenerated(values,true),'primary');
    const editDraft=button('修改后确认',()=>showForm(values),'secondary');
    const again=button('重新分析',()=>runAnalyze(),'text-button');
    aiPanel.replaceChildren(preview,rdGroup('div','actions',confirmDraft,editDraft,again));
   }catch(err){
    aiPanel.replaceChildren(el('p','error',err.message||'AI 分析失败'),button('重新分析',()=>runAnalyze(),'secondary'));
   }
  };
  const start=button(automationActive?'AI 自动分析中…':(attempted?'AI 重新分析':'AI 分析项目'),()=>runAnalyze(),'primary');
  start.disabled=automationActive;
  aiPanel.append(start);
  card.append(intro,aiPanel,form);
  return card;
 }

 const preview=rdGroup('div','rd-profile-preview',...keys.map(([key,label])=>rdProfilePreviewField(label,profile[key])));
 card.append(preview);
 const topActions=rdGroup('div','rd-profile-top-actions');
 const toggle=button('编辑画像',()=>{form.hidden=!form.hidden;},'secondary');
 topActions.append(toggle);
 if(!confirmed&&(profile.positioning||profile.capabilities||profile.boundaries||profile.relations)){
  topActions.append(button('确认画像',saveGenerated({
   positioning:profile.positioning,capabilities:profile.capabilities,boundaries:profile.boundaries,relations:profile.relations
  },true),'primary'));
 }
 if(stale)topActions.append(button('AI 重新分析',async()=>{form.hidden=false;await draft();},'secondary'));
 card.append(topActions,form);
 return card;
}


function rdFlowStrip(req){
 const stages=[['规格'],['研发'],['验收'],['推送'],['合并'],['归档']];
 const at={DRAFT:0,PM_ANALYZING:0,AWAITING_HUMAN_APPROVAL:0,SPEC_APPROVED:0,DEV_IN_PROGRESS:1,QA_VERIFYING:2,AWAITING_DELIVERY_APPROVAL:3,READY_FOR_MERGE:4,ARCHIVED:5}[req.status];
 const strip=el('ol','rd-flow');
 stages.forEach(([label],index)=>{
  const step=el('li','rd-flow-step'+(at===undefined?'':index<at?' done':index===at?' current':''),label);
  strip.append(step);
 });
 if(at===undefined)strip.append(el('li','rd-flow-step','已终止'));
 return strip;
}

function rdIntakePanel(epoch,reload){
 const input=rdControl('用一句话描述需求或问题','intake-text','',{multiline:true,rows:3});
 const result=el('div','rd-intake-result');
 const submit=async()=>{
  result.replaceChildren(el('p','muted','正在判断归属…'));
  try{
   const data=await api('rd/requirements/intake',{text:input.control.value});
   if(!rdAlive(epoch))return;
   if(!data.intake){
    const autoActive=rdState?.profileAutomation?.running===true;
    const build=button(autoActive?'查看分析进度':'查看项目地图',()=>rdGoProjectMap(epoch),'primary');
    const message=autoActive?'AI 正在自动建立项目画像，完成后只需核对确认。':'AI 会自动起草项目画像；打开项目地图核对确认后，归属判断就会启用。';
    result.replaceChildren(el('p','guide',message),rdGroup('div','actions',build));return;
   }
   const intake=data.intake;
   const rows=[rdGroup('div','rd-intake-verdict',badge(RD_INTAKE_KINDS[intake.kind]||intake.kind,'board'),
    el('strong','',intake.project_name||(intake.project_id?'未命名项目':'未确定项目')),
    intake.cross_project?badge('跨项目','warn'):null)];
   if(intake.reason)rows.push(el('p','guide','判断依据：'+intake.reason));
   if(intake.alternative_project_id)rows.push(el('p','muted','备选：'+(intake.alternative_project_name||intake.alternative_project_id)));
   if(intake.project_id){
    rows.push(button('以此项目创建需求',()=>rdOpenRequirements(null,{objective:input.control.value,project_id:intake.project_id}),'primary'));
   }else rows.push(el('p','muted','未找到能承接的已登记项目，可以手动选择项目创建，或先新立项。'));
   rows.push(button('手动选择项目创建',()=>rdOpenRequirements(null,{objective:input.control.value}),'secondary'));
   result.replaceChildren(...rows);
  }catch(err){result.replaceChildren(el('p','error',err.message),button('手动创建需求',()=>rdOpenRequirements(null,{objective:input.control.value}),'secondary'));}
 };
 const panel=rdGroup('div','rd-intake',input.wrapper,rdGroup('div','actions',button('判断归属',submit,'primary')),result);
 return panel;
}

function rdChangeField(label,text,preformatted=false){
 const row=el('div','rd-change-field');
 row.append(el('strong','',label+'：'));
 if(preformatted)row.append(el('pre','rd-profile-capabilities',text));
 else row.append(document.createTextNode(text));
 return row;
}

function rdChangeRow(change,reload){
 const proposed=change.proposed||{};
 const bits=rdGroup('div','rd-change-proposed',
  proposed.positioning?rdChangeField('定位',proposed.positioning):null,
  proposed.capabilities?rdChangeField('能做什么',proposed.capabilities,true):null,
  proposed.boundaries?rdChangeField('不做什么',proposed.boundaries):null,
  proposed.relations?rdChangeField('项目衔接',proposed.relations):null);
 const decide=action=>async()=>{await api('rd/profile-changes/'+encodeURIComponent(change.id),{action});toast(action==='accept'?'已接受，画像已更新':'已拒绝');await reload();};
 const head=rdGroup('div','rd-profile-head',el('strong','',change.project_name||change.project_id),
  badge(change.source==='requirement'?'需求交付':'直接修复','gray'),
  change.merge_verified?badge('合并已核对','board'):badge('合并未核对','warn'));
 const empty=!Object.keys(proposed).length;
 return rdGroup('div','rd-change-row',head,
  el('small','muted',timeText(change.created)+' · 提交 '+(change.sha||'').slice(0,12)),
  empty?el('p','muted','画像建议正在生成，稍后重新读取。'):bits,
  rdGroup('div','actions',button('接受',decide('accept'),'primary'),button('拒绝',decide('reject'),'secondary')));
}

async function rdRenderProduct(panel,epoch){
 const[profilesData,changesData,requirementsData]=await Promise.all([api('rd/profiles'),api('rd/profile-changes'),api('rd/requirements').catch(()=>null)]);
 if(!rdAlive(epoch)||rdState.group!=='product')return;
 rdState.profilesData=profilesData;rdState.changesData=changesData;
 if(requirementsData)rdState.requirementsData=requirementsData;
 if(rdState.requirementsButton)rdState.requirementsButton.hidden=!rdRequirementInfo().enabled;
 const reload=()=>rdStudioGroup('product',epoch);
 const parts=[];
 const intakeTitle=el('h3','','提需求');
 parts.push(intakeTitle,rdIntakePanel(epoch,reload));
 const pending=(changesData.changes||[]).filter(item=>item.status==='pending');
 if(pending.length){
  parts.push(el('h3','','待确认的画像变更 ('+pending.length+')'));
  parts.push(rdGroup('div','rd-change-list',...pending.map(item=>rdChangeRow(item,reload))));
 }
 const profiles=profilesData.profiles||[];
 const profiled=new Set(profiles.map(item=>item.project_id));
 const missing=(rdState.projects||[]).filter(item=>rdProjectId(item)&&!profiled.has(rdProjectId(item)));
 const mapTitle=el('h3','','项目地图');
 const mapHead=rdGroup('div','rd-profile-map-head',mapTitle);
 rdQueueMissingProfileAnalysis(epoch);
 const automationText=rdProfileAutomationText();
 if(automationText){
  const progress=el('span','muted rd-profile-bulk-progress',automationText);
  rdState.profileAutomationNode=progress;
  mapHead.append(rdGroup('div','rd-profile-map-actions',progress));
 }else rdState.profileAutomationNode=null;
 parts.push(mapHead);
 if(!profiles.length&&!missing.length)parts.push(el('p','empty','还没有项目画像。登记并绑定仓库后，AI 会自动起草；你只需核对确认。'));
 else{
  const cards=profiles.map(item=>rdProfileCard(item,reload));
  for(const item of missing){
   cards.push(rdProfileCard({project_id:rdProjectId(item),project_name:rdProjectName(item),version:0,status:'draft',missing:true},reload));
  }
  parts.push(rdGroup('div','rd-profile-grid',...cards));
 }
 panel.replaceChildren(...parts);
 rdRenderJourney();
}

async function rdRenderQA(panel,epoch){
 const data=await api('rd/verification-runs');
 if(!rdAlive(epoch)||rdState.group!=='qa')return;
 const rows=(data.runs||[]).map(run=>{
  const total=run.scenarios.length,passed=run.scenarios.filter(item=>item.passed).length;
  const status=run.status==='PASSED'?'通过':run.status==='FAILED'?'失败':run.status==='RUNNING'?'进行中':run.status;
  return[
   timeText(run.created),
   run.objective||run.req_id,
   run.project_name||run.project_id,
   el('code','',(run.sha||'').slice(0,12)),
   badge(status,run.status==='PASSED'?'board':run.status==='FAILED'?'warn':'gray'),
   RD_RUN_CATEGORY[run.category]||run.category||'—',
   total?passed+' / '+total+' 通过':'—',
  ];
 });
 const head=[el('h3','','验收记录'),
  el('p','muted','独立 QA 对固定提交的验收结果，只读。隐藏场景的输入与断言不会离开验收环境。')];
 if(!rows.length){
  panel.replaceChildren(...head,rdBlocker({
   station:'验收',title:'还没有验收记录',
   reason:'需求交付后，独立 QA 的验收结果会出现在这里。',
   actions:[{label:'去提需求',onClick:()=>rdStudioGroup('product',epoch)}]
  }));
  return;
 }
 panel.replaceChildren(...head,table(['时间','需求','项目','提交','结果','失败归类','场景'],rows));
}
