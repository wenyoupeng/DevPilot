'use strict';

/*
 * 研发组页面只读取请求时快照。页面没有后台轮询，所有刷新、翻页、恢复和取消
 * 都由用户触发，避免把协议测试误显示成实时执行结果。
 */
let rdEpoch=0,rdState=null;

const RD_STATUS_LABELS={
 not_started:'未开始',queued:'排队',running:'运行',waiting_approval:'等待审批',
 waiting_user:'等待用户执行',waiting_info:'等待补信息',succeeded:'成功',failed:'失败',
 cancelling:'取消中',cancelled:'已取消',skipped:'跳过'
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
 'platform.retry_limit':'故障重试上限','platform.retention_days':'产物保留期限',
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
 dispatch_blocked_missing_config:'缺少执行配置',retry_queued:'故障重试已排队',rework_queued:'代码返工已排队'
};
const RD_HUMAN_LABELS={sql_feedback:'等待用户执行 SQL',missing_information:'补充任务信息',
 timeout:'无进展超时',cleanup_failed:'清理失败',rework_exhausted:'返工次数已用尽',retry_exhausted:'故障重试已用尽',
 execution_unavailable:'执行环境待配置',authorization_revoked:'执行授权已撤销',reconcile_required:'等待核对外部操作结果',
 execution_review:'继续执行确认',delivery_review:'隔离交付确认',delivery_reconcile:'交付结果待核对',knowledge_governance:'知识草稿确认'};
const RD_NODE_LABELS={
 validate:'校验任务',repository:'准备仓库',environment:'准备执行环境',execute:'执行任务',
 checks:'固定检查',human:'人工处理',delivery:'交付结果',knowledge:'知识沉淀',cleanup:'清理环境'
};
const RD_STATUS_BADGES={succeeded:'',running:'board',queued:'gray',not_started:'gray',waiting_approval:'warn',waiting_user:'warn',waiting_info:'warn',failed:'bad',cancelling:'warn',cancelled:'gray',skipped:'gray'};

function disposeRD(){
 rdEpoch++;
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
 return rdReadable(event?.message||event?.summary||event?.error||payload.message||payload.summary||payload.error||payload||'');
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

async function rdLoadEmployees(epoch){
 const data=await api('rd/employees');if(!rdAlive(epoch))return;
 const normalized=rdNormalizeEmployees(data);rdState.employees=normalized.employees;rdState.projects=normalized.projects;
 rdRenderEmployeeList();
 if(rdState.selectedEmployee){const found=rdState.employees.find(x=>rdEmployeeId(x)===rdState.selectedEmployee);if(found)await rdLoadEmployee(found,epoch);else{rdState.selectedEmployee=null;rdState.selectedTask=null;rdState.taskDetail=null;rdState.timelineEvents=[];rdState.timelineCursor=null;rdState.timelineCanPage=false;rdRenderEmptyEmployee();}}
 else rdRenderEmptyEmployee();
}

function rdEmployeeListNode(employee){
 const id=rdEmployeeId(employee),row=button('',()=>rdSelectEmployee(id),'rd-employee-row'+(id===rdState.selectedEmployee?' selected':''));
 row.type='button';row.setAttribute('aria-pressed',String(id===rdState.selectedEmployee));row.dataset.employee=id;
 const title=rdValue(employee.name||employee.title||employee.project_name||employee.project_id||'研发员工'),project=rdValue(employee.project_name||employee.project||employee.project_id||'未绑定项目');
 const status=employee.status||employee.state;const projectBadge=status?rdBadge(status):badge(employee.project_authorized===false?'授权已撤销':'已配置',employee.project_authorized===false?'warn':'board');
 row.append(el('strong','',title),projectBadge,el('small','',project),el('span','rd-employee-summary',rdEmployeeSummary(employee)));
 return row;
}

function rdRenderEmployeeList(){
 const list=rdState.employeeList;if(!list)return;list.replaceChildren();
 if(!rdState.employees.length){list.append(el('p','empty','还没有研发员工，请先绑定一个已登记项目。'));return;}
 for(const employee of rdState.employees)list.append(rdEmployeeListNode(employee));
}

function rdRenderEmptyEmployee(){
 if(!rdState.detail)return;
 if(!rdState.employees.length){rdState.detail.replaceChildren(rdNewEmployeePanel(rdEpoch));return;}
 const empty=el('div','rd-empty-state');empty.append(el('h2','','选择一名员工'),el('p','muted','查看配置、创建任务，或从左侧新建研发员工。'));rdState.detail.replaceChildren(empty);
}

function rdProjectOptions(projects,current){
 const options=[{value:'',label:'选择已登记项目'}];
 for(const project of projects){const value=rdProjectId(project);if(!value)continue;options.push({value,label:rdProjectName(project)});}
 const selected=options.some(x=>x.value===current)?current:'';return {options,selected};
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

function rdSelectOptions(control,items,selected,empty='请选择'){
 const previous=rdValue(selected),options=rdOptionItems(items,previous?[previous]:[]);
 control.replaceChildren();
 const blank=el('option','',options.length?empty:'暂无可用选项');blank.value='';control.append(blank);
 for(const item of options){const option=el('option','',item.label);option.value=item.value;control.append(option);}
 control.value=previous||'';
}

function rdChoices(label,name,items,selected=[]){
 const wrapper=el('fieldset','rd-choice-field'),legend=el('legend','',label),choices=el('div','rd-choice-list');
 wrapper.append(legend,choices);
 const options=rdOptionItems(items,selected),chosen=new Set(selected||[]);
 if(!options.length)choices.append(el('p','muted rd-choice-empty','暂无可选项'));
 for(const option of options){
  const row=el('label','rd-choice'),input=el('input');input.type='checkbox';input.name=name;input.value=option.value;input.checked=chosen.has(option.value);
  row.append(input,el('span','',option.label));choices.append(row);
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
async function rdLoadOptions(epoch){
 const data=await api('rd/options');if(!rdAlive(epoch))return;
 rdState.options=data;
}

function rdEmployeeForm(employee,epoch){
 const editing=!!employee?.id,value=editing?employee:{...(rdState.options?.defaults?.employee||{}),...(employee||{})};
 const editingId=rdEmployeeId(value),selectionAtStart=rdState.selectedEmployee;const form=el('form','rd-form rd-employee-form');const fields=el('div','form-grid');
 const currentProject=rdValue(value.project_id||value.project?.id||value.project||(!editing&&rdState.projects.length===1?rdProjectId(rdState.projects[0]):''));const project=rdProjectOptions(rdState.projects,currentProject);
 if(value.project_authorized===false&&currentProject&&!project.options.some(item=>item.value===currentProject)){project.options.splice(1,0,{value:currentProject,label:rdValue(value.project_name||currentProject)+'（授权已撤销）'});project.selected=currentProject;}
 const projectField=rdControl('所属 Git 项目','project_id',project.selected,{select:true,options:project.options,required:true});fields.append(projectField.wrapper);
 const memoryField=rdControl('Memory','memory',value.memory,{multiline:true,rows:5});fields.append(memoryField.wrapper);
 const promptField=rdControl('Prompt','prompt',value.prompt,{multiline:true,rows:5});fields.append(promptField.wrapper);
 const branchField=rdControl('基线分支','baseline_branch','',{select:true});fields.append(branchField.wrapper);
 const execField=rdControl('默认执行器','executor','',{select:true});fields.append(execField.wrapper);
 const modelField=rdControl('默认模型','model','',{select:true});fields.append(modelField.wrapper);
 form.append(fields);
 const toolsField=rdChoices('允许工具','tools',rdAuthorized('allowed_tools',rdState.options?.tools),value.tools||[]);
 const skillsField=rdChoices('允许 Skills','skills',rdAuthorized('allowed_skills',rdState.options?.skills),value.skills||[]);
 const checksField=rdControl('固定检查','check_commands','',{select:true});
 const discoveryNote=el('p','guide');
 form.append(toolsField.wrapper,skillsField.wrapper,checksField.wrapper,discoveryNote);
 if((rdState.options?.tools||[]).length||(rdState.options?.skills||[]).length){
  form.append(rdGroup('div','guide',button('在平台配置中授权工具与 Skills',()=>navigate('rd-settings'),'text-button')));
 }
 let checkProfiles=[];
 function updateProject(initial=false){
  const info=rdProjectCatalog(projectField.control.value),branches=info.branches||[];
  discoveryNote.textContent=projectField.control.value&&info.repository_status!=='available'
   ?'服务器尚未找到该项目的工作目录，暂时无法列出分支。':'';
  rdSelectOptions(branchField.control,branches,initial&&value.baseline_branch?value.baseline_branch:info.default_branch||'','选择分支');
  checkProfiles=Array.isArray(info.checks)?[...info.checks]:[];
  const saved=Array.isArray(value.check_commands)?value.check_commands:[];
  if(initial&&saved.length&&!checkProfiles.some(item=>JSON.stringify(item.commands)===JSON.stringify(saved)))
   checkProfiles.push({id:'saved',label:'已保存的检查命令',commands:saved});
  const picked=initial&&saved.length?checkProfiles.find(item=>JSON.stringify(item.commands)===JSON.stringify(saved))?.id:checkProfiles[0]?.id;
  rdSelectOptions(checksField.control,checkProfiles,picked||'','选择检查方式');
 }
 rdSelectOptions(execField.control,rdExecutorOptions(value.executor),value.executor||'','选择执行器');
 const updateModels=(selected)=>rdSelectOptions(modelField.control,rdModels(execField.control.value,selected),selected||'','选择模型');
 updateModels(value.model||value.default_model||'');
 execField.control.onchange=()=>updateModels(rdModels(execField.control.value)[0]?.value||'');
 projectField.control.onchange=()=>updateProject(false);
 updateProject(true);
 const limits=el('div','form-grid');
 const reworkField=rdControl('默认代码返工次数','rework_limit',value.rework_limit,{type:'number',min:0,step:1});limits.append(reworkField.wrapper);
 const concurrencyField=rdControl('员工并发上限','concurrency_limit',value.concurrency_limit,{type:'number',min:1,step:1});limits.append(concurrencyField.wrapper);form.append(limits);
 const {actions,save}=rdFormActions(value.id?'保存员工配置':'创建研发员工');
 form.onsubmit=async event=>{
  event.preventDefault();if(!rdAlive(epoch))return;save.disabled=true;const error=rdFormError(form);
  try{
   const body={project_id:projectField.control.value,memory:memoryField.control.value,prompt:promptField.control.value,
    tools:toolsField.values(),skills:skillsField.values(),check_commands:checkProfiles.find(item=>item.id===checksField.control.value)?.commands||[]};
   if(branchField.control.value.trim())body.baseline_branch=branchField.control.value.trim();
   if(execField.control.value.trim())body.executor=execField.control.value.trim();
   if(modelField.control.value.trim())body.model=modelField.control.value.trim();
   const rework=rdNumber(reworkField.control.value),concurrency=rdNumber(concurrencyField.control.value);
   if(rework!==undefined)body.rework_limit=rework;if(concurrency!==undefined)body.concurrency_limit=concurrency;
   const result=await api('rd/employees',body);if(!rdAlive(epoch))return;if(editingId?rdState.selectedEmployee!==editingId:rdState.selectedEmployee!==selectionAtStart)return;
   const saved=result.employee||result;toast(value.id?'员工配置已保存':'研发员工已创建');
   const id=rdEmployeeId(saved)||projectField.control.value;rdState.selectedEmployee=id;await rdLoadEmployees(epoch);
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'保存研发员工失败';}finally{if(rdAlive(epoch))save.disabled=false;}
 };
 form.append(actions);return form;
}

function rdFormError(form){let error=$('.rd-form-error',form);if(!error){error=el('p','error rd-form-error');form.insertBefore(error,form.firstChild);}error.textContent='';return error;}

function rdTaskForm(employee,epoch){
 const form=el('form','rd-form rd-task-form');const fields=el('div','form-grid');
 let lastRequest=null;
 const requirements=rdControl('需求','requirements','',{multiline:true,rows:7,required:true});fields.append(requirements.wrapper);
 const acceptance=rdControl('验收条件','acceptance','',{multiline:true,rows:7,required:true});fields.append(acceptance.wrapper);form.append(fields);
 const overridesTitle=el('h3','rd-subheading','本次任务覆盖配置（可选）');form.append(overridesTitle);
 const overrides=el('div','form-grid');
 const exec=rdControl('执行器','override_executor','',{select:true});rdSelectOptions(exec.control,rdExecutorOptions(),'','沿用员工配置');overrides.append(exec.wrapper);
 const model=rdControl('模型','override_model','',{select:true});rdSelectOptions(model.control,rdModels(employee.executor),'','沿用员工配置');overrides.append(model.wrapper);
 exec.control.onchange=()=>rdSelectOptions(model.control,rdModels(exec.control.value||employee.executor),'','沿用员工配置');
 const tools=rdChoices('工具','override_tools',rdAuthorized('allowed_tools',rdState.options?.tools),[]);overrides.append(tools.wrapper);
 const skills=rdChoices('Skills','override_skills',rdAuthorized('allowed_skills',rdState.options?.skills),[]);overrides.append(skills.wrapper);
 const rework=rdControl('返工次数','override_rework_limit','',{type:'number',min:0,step:1});overrides.append(rework.wrapper);form.append(overrides);
 const {actions,save}=rdFormActions('创建任务');form.append(actions);
 form.onsubmit=async event=>{
  event.preventDefault();if(!rdAlive(epoch))return;save.disabled=true;const error=rdFormError(form);
  try{
   const overridesBody={};if(exec.control.value)overridesBody.executor=exec.control.value;if(model.control.value)overridesBody.model=model.control.value;
   if(tools.values().length)overridesBody.tools=tools.values();if(skills.values().length)overridesBody.skills=skills.values();
   const limit=rdNumber(rework.control.value);if(limit!==undefined)overridesBody.rework_limit=limit;
   const body={requirements:requirements.control.value,acceptance:acceptance.control.value,overrides:overridesBody};
   const fingerprint=JSON.stringify(body);
   if(lastRequest?.fingerprint!==fingerprint)lastRequest={fingerprint,id:rdRequestId()};
   const employeeId=rdEmployeeId(employee);
   const result=await api('rd/employees/'+encodeURIComponent(employeeId)+'/tasks',{...body,request_id:lastRequest.id});
   if(!rdAlive(epoch)||rdState.selectedEmployee!==employeeId)return;
   lastRequest=null;toast('任务已提交，状态以任务详情为准');form.reset();
   const taskId=rdTaskId(result.task);rdState.selectedTask=taskId;await rdLoadEmployee(employee,epoch);
   if(rdAlive(epoch)&&rdState.selectedTask===taskId)await rdLoadTask(taskId,epoch);
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'创建任务失败';}finally{if(rdAlive(epoch))save.disabled=false;}
 };
 return form;
}

function rdRequestId(){
 if(globalThis.crypto?.randomUUID)return crypto.randomUUID();return 'rd-'+Date.now().toString(36)+'-'+Math.random().toString(36).slice(2,10);
}

async function rdLoadEmployee(employee,epoch){
 const id=rdEmployeeId(employee);if(!id)return;rdState.selectedEmployee=id;rdRenderEmployeeList();rdRenderLoadingEmployee();
 try{const data=await api('rd/employees/'+encodeURIComponent(id));if(!rdAlive(epoch)||rdState.selectedEmployee!==id)return;rdState.employeeDetail=data.employee||employee;rdState.employeeTasks=Array.isArray(data.tasks)?data.tasks:[];rdRenderEmployeeDetail(epoch);}
 catch(err){if(rdAlive(epoch)&&rdState.selectedEmployee===id)rdRenderEmployeeError(err.message||'员工详情读取失败');}
}

function rdSelectEmployee(id){
 const employee=rdState?.employees?.find(x=>rdEmployeeId(x)===id);if(!employee)return;
 rdState.selectedTask=null;rdState.taskDetail=null;rdState.timelineEvents=[];rdState.timelineCursor=null;rdState.timelineCanPage=false;
 rdLoadEmployee(employee,rdEpoch);
}

function rdRenderLoadingEmployee(){if(rdState.detail)rdState.detail.replaceChildren(el('p','empty','正在读取员工详情…'));}
function rdRenderEmployeeError(message){if(rdState.detail)rdState.detail.replaceChildren(el('p','error rd-block-error',message));}

function rdRenderEmployeeDetail(epoch){
 const employee=rdState.employeeDetail||{};const detail=rdState.detail;detail.replaceChildren();
 const name=rdValue(employee.name||employee.title||employee.project_name||employee.project_id||'研发员工'),project=rdValue(employee.project_name||employee.project||employee.project_id||'未绑定项目');
 const titleActions=el('div','actions');titleActions.append(button('重新读取',()=>rdLoadEmployee(employee,epoch),'secondary'));
 const head=rdPanel(name,el('p','muted','项目 · '+project),titleActions);head.classList.add('rd-detail-head');detail.append(head);
 const config=rdPanel('员工配置',rdEmployeeForm(employee,epoch));detail.append(config);
 if(employee.project_authorized===false){
  const blocked=rdPanel('创建任务',el('p','guide','该员工绑定的项目当前已撤销授权，只能查看历史任务与执行记录。'));detail.append(blocked);
 }else detail.append(rdPanel('创建任务',rdTaskForm(employee,epoch)));
 const tasks=Array.isArray(rdState.employeeTasks)?rdState.employeeTasks:[];const taskList=el('div','rd-task-list');
 if(!tasks.length)taskList.append(el('p','empty','该员工还没有任务。'));
 for(const task of tasks)taskList.append(rdTaskRow(task,epoch));
 const taskCard2=rdPanel('任务记录',taskList);detail.append(taskCard2);
 if(rdState.taskDetail)detail.append(rdTaskDetailPanel(epoch));
}

function rdTaskRow(task,epoch){
 const id=rdTaskId(task),row=button('',()=>rdLoadTask(id,epoch),'rd-task-row'+(id===rdState.selectedTask?' selected':''));row.type='button';row.setAttribute('aria-pressed',String(id===rdState.selectedTask));
 const title=rdValue(task.title||task.requirements||'未命名任务').split('\n')[0].slice(0,120);row.append(el('strong','',title),rdBadge(task.status),el('small','',rdValue(task.current_node?rdNode(task.current_node):task.node?rdNode(task.node):'')));
 if(task.created||task.updated)row.append(el('small','muted',task.updated?timeText(task.updated):timeText(task.created)));return row;
}

async function rdLoadTask(id,epoch){
 if(!id)return;rdState.selectedTask=id;rdRenderEmployeeList();
 try{const data=await api('rd/tasks/'+encodeURIComponent(id));if(!rdAlive(epoch)||rdState.selectedTask!==id)return;rdState.taskDetail=data;rdState.timelineEvents=Array.isArray(data.events)?data.events.slice():[];rdState.timelineCursor=data.next_cursor??data.next??null;rdState.timelineCanPage=rdState.timelineEvents.length>=50&&rdState.timelineCursor!==null&&rdState.timelineCursor!==undefined;rdRenderEmployeeDetail(epoch);}
 catch(err){if(rdAlive(epoch)&&rdState.selectedTask===id)toast(err.message||'任务详情读取失败');}
}

async function rdCancelTask(id,epoch){
 if(!id)return;
 try{
  await api('rd/tasks/'+encodeURIComponent(id)+'/cancel',{});
  if(!rdAlive(epoch)||rdState.selectedTask!==id)return;
  toast('已请求取消任务');
  await rdLoadTask(id,epoch);
 }catch(err){if(rdAlive(epoch))toast(err.message||'取消任务失败');}
}

function rdTaskDetailPanel(epoch){
 const data=rdState.taskDetail||{},task=data.task||{};const wrap=el('div','rd-task-detail');
 const taskId=rdTaskId(task)||rdState.selectedTask,status=rdValue(task.status||data.status);
 const head=el('div','rd-task-detail-head');head.append(rdGroup('div','',rdGroup('h3','',rdValue(task.title||task.requirements||'任务详情')),rdBadge(status)),button('重新读取任务',()=>rdLoadTask(taskId,epoch),'secondary'));
 const terminal=['succeeded','failed','cancelled','cancelling','skipped'];
 if(!terminal.includes(status))head.append(button('取消任务',()=>rdCancelTask(taskId,epoch),'secondary'));
 wrap.append(head);
 if(task.acceptance)wrap.append(rdGroup('div','rd-detail-value',el('small','muted','验收条件'),el('p','',task.acceptance)));
 if(task.message||task.blocked_reason||data.message||data.blocked_reason)wrap.append(el('p','guide',rdConfigReason(task.message||task.blocked_reason||data.message||data.blocked_reason)));
 const delivery=task.delivery_status||data.delivery_status,knowledge=task.knowledge_status||data.knowledge_status;
 if(delivery||knowledge){const states=el('div','rd-detail-grid');if(delivery)states.append(rdGroup('div','rd-detail-value',el('small','muted','交付状态'),el('strong','',rdPhaseStatus(delivery))));if(knowledge)states.append(rdGroup('div','rd-detail-value',el('small','muted','知识入库状态'),el('strong','',rdPhaseStatus(knowledge))));wrap.append(states);}
 wrap.append(rdNodeTable(data.nodes),rdAttemptsTable(data.attempts),rdHumanTasks(data.human_tasks,epoch),rdArtifacts(taskId,data.artifacts),rdTimeline(data,epoch));
 return rdPanel('任务详情',wrap);
}

function rdNodeTable(nodes){
 const list=Array.isArray(nodes)?nodes:[],rows=list.map(node=>[rdNode(node.node),rdBadge(node.status),node.latest_attempt_id?`${node.duration_seconds} 秒`:'—',node.latest_config_version?`版本 ${node.latest_config_version}`:'—']);
 const section=rdTable('节点状态',['节点','状态','耗时','配置快照'],rows,'rd-node-table');
 section.classList.add('rd-node-section');
 return section;
}

function rdAttemptsTable(attempts){
 const list=Array.isArray(attempts)?attempts:[];if(!list.length)return el('p','empty rd-subempty','暂无 Attempt 记录。');
 const rows=list.map(item=>[rdNode(item.node),rdBadge(item.status),rdValue(item.trigger||'—'),rdValue(item.config_version_id??'—'),
  rdValue(item.config?.effective?.model||'—'),rdValue(item.code_sha||'—'),rdValue(item.image_digest||'—'),rdValue(item.error||'')]);
 return rdTable('执行尝试',['节点','状态','触发原因','配置快照','模型','代码 SHA','镜像 digest','结果'],rows,'rd-attempt-table');
}

function rdHumanTasks(items,epoch){
 const wrap=el('section','rd-detail-section');wrap.append(el('h4','','人工处理'));
 const list=Array.isArray(items)?items:[];if(!list.length){wrap.append(el('p','empty rd-subempty','暂无待处理人工单。'));return wrap;}
 for(const item of list){
  const box=el('div','rd-human-task');wrap.append(box);
  const isSql=item.kind==='sql_feedback';
  box.append(rdGroup('div','rd-human-head',el('strong','',RD_HUMAN_LABELS[item.kind]||'人工处理'),rdHumanBadge(item.status)));
  if(item.return_node)box.append(el('p','muted',`继续后返回 ${rdNode(item.return_node)}`));
  if(item.context)box.append(el('p','muted',rdReadable(item.context)));
  if(item.feedback)box.append(rdGroup('div','rd-detail-value',el('small','muted','用户反馈'),el('p','',item.feedback)));
  if(isSql)box.append(el('p','guide','SQL 执行结果由用户提供，平台未验证数据库变更。'));
  if(item.status!=='open')continue;
  const next=isSql?{value:'sql_executed',label:'提交 SQL 执行反馈'}:
   item.kind==='missing_information'?{value:'provide_info',label:'补充信息并继续'}:
   item.kind==='delivery_review'?{value:'approve',label:'批准隔离交付'}:
   item.kind==='knowledge_governance'?{value:'approve',label:'保留草稿并结束'}:{value:'resume',label:'继续执行'};
  const form=el('form','rd-human-form');
  const decision=rdControl('处理决定','decision','',{select:true,options:[{value:'',label:'选择决定'},next,{value:'reject',label:'拒绝'}],required:true});
  const feedback=rdControl('反馈','feedback','',{multiline:true,rows:3});form.append(decision.wrapper,feedback.wrapper);
  const {actions,save}=rdFormActions('提交反馈');form.append(actions);
  form.onsubmit=async event=>{
   event.preventDefault();save.disabled=true;const taskId=item.task_id;
   try{
    await api('rd/tasks/'+encodeURIComponent(taskId)+'/human/'+encodeURIComponent(item.id)+'/decision',
     {decision:decision.control.value,feedback:feedback.control.value});
    if(!rdAlive(epoch)||rdState.selectedTask!==taskId)return;
    toast('人工反馈已提交');await rdLoadTask(taskId,epoch);
   }catch(err){if(rdAlive(epoch))rdFormError(form).textContent=err.message||'人工反馈提交失败';}
   finally{save.disabled=false;}
  };
  box.append(form);
 }
 return wrap;
}

function rdArtifacts(taskId,items){
 const wrap=el('section','rd-detail-section');wrap.append(el('h4','','产物'));const list=Array.isArray(items)?items:[];
 if(!list.length){wrap.append(el('p','empty rd-subempty','暂无产物索引。'));return wrap;}
 for(const item of list){
  const row=el('div','rd-artifact-row');
  const labels={available:'可用',expired:'产物已过期清理',deleting:'清理中',delete_failed:'清理失败'};
  row.append(el('strong','',item.kind),el('span','',labels[item.status]||item.status),el('small','muted',item.sha256));
  if(item.downloadable){
   const link=el('a','text-button','下载');
   link.href='/api/admin/rd/tasks/'+encodeURIComponent(taskId)+'/artifacts/'+encodeURIComponent(item.id);
   link.download='';row.append(link);
  }
  wrap.append(row);
 }
 return wrap;
}

function rdTimeline(data,epoch){
 const wrap=el('section','rd-detail-section rd-timeline');const head=el('div','rd-section-head');head.append(el('h4','','事件与日志'));
 const events=Array.isArray(rdState.timelineEvents)?rdState.timelineEvents:[];if(rdState.timelineCanPage)head.append(button('读取下一页',()=>rdLoadTimeline(epoch),'secondary'));wrap.append(head);
 if(!events.length)wrap.append(el('p','empty rd-subempty','暂无事件记录。'));else wrap.append(rdTable('', ['时间','节点','事件','摘要'], events.map(event=>[event.at?timeText(event.at):'—',rdNode(event.node||event.node_key),rdEventLabel(event.kind||event.type||'状态'),rdEventSummary(event)]),'rd-event-table'));
 return wrap;
}

async function rdLoadTimeline(epoch){
 if(!rdState.timelineCanPage||rdState.timelineCursor===null||rdState.timelineCursor===undefined)return;const taskId=rdState.selectedTask;if(!taskId)return;
 try{const query='?after='+encodeURIComponent(rdState.timelineCursor)+'&limit=50';const data=await api('rd/tasks/'+encodeURIComponent(taskId)+'/timeline'+query);if(!rdAlive(epoch)||rdState.selectedTask!==taskId)return;const page=Array.isArray(data.events)?data.events:[];rdState.timelineEvents=[...(rdState.timelineEvents||[]),...page];const next=data.next_cursor??data.next??null;rdState.timelineCursor=next;rdState.timelineCanPage=page.length>=50&&next!==null&&next!==undefined&&page.length>0;rdRenderEmployeeDetail(epoch);}catch(err){if(rdAlive(epoch)&&rdState.selectedTask===taskId)toast(err.message||'事件分页读取失败');}
}

function rdTable(title,headings,rows,className){
 const wrap=el('section','rd-detail-section');if(title)wrap.append(el('h4','',title));if(!rows.length){if(title)wrap.append(el('p','empty rd-subempty','暂无记录。'));return wrap;}
 const outer=el('div','table-wrap');const table=el('table',className||'');const thead=el('thead'),tr=el('tr');for(const heading of headings)tr.append(el('th','',heading));thead.append(tr);table.append(thead);const tbody=el('tbody');
 for(const row of rows){const line=el('tr');for(const cell of row){const td=el('td');td.append(cell instanceof Node?cell:document.createTextNode(rdValue(cell)));line.append(td);}tbody.append(line);}table.append(tbody);outer.append(table);wrap.append(outer);return wrap;
}

async function rdLoadSettings(epoch){
 try{const data=await api('rd/settings');if(!rdAlive(epoch))return;rdState.settings=data.settings||data;rdRenderSettings(epoch);}catch(err){if(rdAlive(epoch))rdRenderSettingsError(err.message||'平台配置尚不可读');}
}

function rdRenderSettingsError(message){if(rdState.settingsPanel)rdState.settingsPanel.replaceChildren(el('h2','', '平台配置'),el('p','error',message),el('p','guide','缺少配置时任务会安全阻塞。请确认当前账号具备研发组配置权限。'));}

function rdSettingsForm(epoch){
 const settings=rdState.settings||{};const form=el('form','rd-form rd-settings-form');const fields=el('div','form-grid');
 const scalar=[['global_concurrency','全局并发上限',1],['idle_timeout_seconds','无进展超时时间（秒）',1],
  ['retry_limit','故障重试上限',0],['retention_days','产物保留期限（天）',0],
  ['lease_duration_seconds','Worker 租约期限（秒）',1],['lease_grace_seconds','失联隔离宽限期（秒）',1]];
 const controls={};
 for(const [name,label,min] of scalar){const field=rdControl(label,name,settings[name],{type:'number',min,step:1});controls[name]=field.control;fields.append(field.wrapper);}
 form.append(fields);
 const lists=el('div','form-grid'),catalog=rdState.options||{},allModels=(catalog.executors||[]).flatMap(item=>item.models||[]);
 const choices={};
 for(const [name,label,items] of [['allowed_executors','授权执行器',catalog.executors],['allowed_models','授权模型',allModels],['allowed_tools','授权工具',catalog.tools],['allowed_skills','授权 Skills',catalog.skills]]){
  const field=rdChoices(label,name,items,settings[name]||[]);choices[name]=field;lists.append(field.wrapper);
 }
 form.append(lists);
 const retryFields=el('div','form-grid'),retryControls={};
 for(const [node,label] of Object.entries(RD_NODE_LABELS)){
  const field=rdControl(label,'retry_'+node,settings.node_retry_limits?.[node],{type:'number',min:0,step:1});
  retryControls[node]=field.control;retryFields.append(field.wrapper);
 }
 form.append(rdGroup('details','',el('summary','','节点级重试上限'),el('p','guide','留空的节点沿用平台故障重试上限。'),retryFields));
 const {actions,save}=rdFormActions('保存平台配置');form.append(actions);
 form.onsubmit=async event=>{event.preventDefault();save.disabled=true;const error=rdFormError(form);try{const body={node_retry_limits:{}};for(const [name,control] of Object.entries(controls)){const number=rdNumber(control.value.trim());if(number!==undefined)body[name]=number;}
   for(const [name,field] of Object.entries(choices))body[name]=field.values();
   for(const [node,control] of Object.entries(retryControls)){const value=rdNumber(control.value);if(value!==undefined)body.node_retry_limits[node]=value;}
   const result=await api('rd/settings',body);if(!rdAlive(epoch))return;rdState.settings=result.settings||result;toast('平台配置已保存');rdRenderSettings(epoch);
  }catch(err){if(rdAlive(epoch))error.textContent=err.message||'平台配置保存失败';}finally{save.disabled=false;}};return form;
}

function rdRenderSettings(epoch){if(!rdState.settingsPanel)return;rdState.settingsPanel.replaceChildren();rdState.settingsPanel.append(el('h2','','平台配置'),rdSettingsForm(epoch));}

function rdNewEmployeePanel(epoch){
 return rdPanel('新建研发员工',rdEmployeeForm({},epoch));
}

function rdMountStudioEntry(root){
 const existing=$('.rd-studio-entry',root);if(existing)return;
 const body=el('div','rd-studio-entry-body');
 const actions=rdGroup('div','actions',button('进入研发组',()=>navigate('rd'),'primary'),button('平台配置',()=>navigate('rd-settings'),'secondary'));
 body.append(el('p','muted','管理 Git 项目员工、研发任务和交付结果。'),actions);
 const panel=rdPanel('研发组',body);panel.classList.add('rd-studio-entry');root.append(panel);
}

async function renderDigitalStudio(root){
 if(allowedViews().includes('rd'))rdMountStudioEntry(root);
 else root.append(el('p','empty','研发组目前对个人项目负责人开放。'));
}

async function renderRD(root){
 disposeRD();const epoch=rdEpoch;rdState={employees:[],projects:[],selectedEmployee:null,selectedTask:null,employeeTasks:[],settings:null,taskDetail:null,timelineEvents:[],timelineCursor:null,timelineCanPage:false};root.classList.add('rd-root');
 const refresh=button('重新读取',async()=>{await rdLoadOptions(epoch);await rdLoadEmployees(epoch);},'secondary');const actions=rdGroup('div','actions',button('返回数字工作室',()=>navigate('employees'),'secondary'),button('平台配置',()=>navigate('rd-settings'),'secondary'),refresh);const head=rdGroup('div','rd-toolbar',el('span','muted','按项目管理员工与任务'),actions);root.append(head);
 const layout=el('div','rd-layout');const side=el('div','rd-sidebar');const listCard=rdPanel('研发员工',null,button('新建员工',()=>{rdState.detail.replaceChildren(rdNewEmployeePanel(epoch));},'secondary'));rdState.employeeList=el('div','rd-employee-list');listCard.append(rdState.employeeList);side.append(listCard);layout.append(side);
 rdState.detail=el('div','rd-main');layout.append(rdState.detail);root.append(layout);
 try{await rdLoadOptions(epoch);await rdLoadEmployees(epoch);}catch(err){if(rdAlive(epoch))root.append(el('p','error',err.message||'研发组读取失败'));}
}

async function renderRDSettings(root){
 disposeRD();const epoch=rdEpoch;rdState={settings:null,options:{}};
 root.classList.add('rd-root');
 const actions=rdGroup('div','actions',button('返回数字工作室',()=>navigate('employees'),'secondary'),button('进入研发组',()=>navigate('rd'),'secondary'));
 root.append(rdGroup('div','rd-toolbar',el('span','muted','配置研发组可用能力'),actions));
 rdState.settingsPanel=rdPanel('平台配置',el('p','empty','正在读取平台配置…'));root.append(rdState.settingsPanel);
 try{await rdLoadOptions(epoch);await rdLoadSettings(epoch);}catch(err){if(rdAlive(epoch))rdRenderSettingsError(err.message||'平台配置读取失败');}
}
