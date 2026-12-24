'use strict';
async function renderModels(root){
 const epoch=navigationEpoch,live=()=>root.isConnected&&epoch===navigationEpoch&&currentView==='models';
 const config=await api('ai/settings');let catalog=await api('ai/models');if(!live())return;
 const names={magpie:'Magpie 网关',deepseek:'DeepSeek API',zhipu:'智谱 API（GLM）',custom:'自定义 API'};
 const values=Object.fromEntries(Object.keys(names).map(id=>[id,config[id+'_model']||'']));
 const draftKeys={magpie:'',deepseek:'',zhipu:'',custom:'',bailian:''},cleared={magpie:false,deepseek:false,zhipu:false,custom:false,bailian:false};let generation=0;
 window.modelsDirty=false;const markDirty=()=>{window.modelsDirty=true;};
 let whitelist=[...(config.magpie_models||[])],defaultModel=config.magpie_model||'';
 const form=el('form','model-console'),head=el('div','model-console-head');
 head.append(el('div','model-console-mark','AI'),el('div','model-console-heading'));
 head.lastChild.append(el('h2','','LLM 网关配置'),el('p','muted','网关连接所有公司共用，公司只需勾选可用模型，新任务会使用保存后的配置。'));
 // 迁移显式化:仍用直连引擎的公司,保存即切到网关——必须一眼看到,静默迁移是事故
 if(config.provider&&config.provider!=='magpie'){const notice=el('p','model-console-help');notice.setAttribute('role','alert');notice.style.color='var(--bad,#b3261e)';notice.textContent='当前公司使用 '+(names[config.provider]||config.provider)+' 直连引擎；在此页保存后将切换为 LLM 网关（直连引擎已不再可选择）。';head.append(notice);}
 const shell=el('section','model-console-panel'),grid=el('div','model-console-grid');
 // 网关时代引擎固定为网关:厂商差异由 new-api 控制面吸收,业务侧不再暴露引擎概念
 const provider=el('select');provider.name='provider';const magpieOnly=el('option','','LLM 网关');magpieOnly.value='magpie';provider.append(magpieOnly);provider.value='magpie';provider.hidden=true;
 const modelLabel=el('label','model-console-field','模型'),model=el('select');model.name='model';modelLabel.append(model);
 const modelHint=el('p','model-console-help');modelLabel.append(modelHint);
 const customWrap=el('label','model-console-field model-custom','自定义模型标识'),custom=el('input');custom.maxLength=80;custom.placeholder='例如 glm-4.7-flash 或 devin/swe-2';customWrap.append(custom);customWrap.hidden=true;
 const whitelistPanel=el('div','whitelist-panel'),whitelistHead=el('div','whitelist-head');whitelistHead.append(el('span','','启用模型'),badge('当前公司','gray'),el('span','muted',currentCompany));
 const whitelistHint=el('p','model-console-help','勾选后，公司成员在问答页只能从这些模型中选择；标记“默认”的是未手动选择时使用的模型。');
 const whitelistSearch=el('input','whitelist-search');whitelistSearch.type='search';whitelistSearch.placeholder='搜索模型标识';whitelistSearch.setAttribute('aria-label','搜索模型');whitelistSearch.oninput=()=>renderWhitelist();
 const whitelistList=el('div','whitelist-list');whitelistList.setAttribute('role','group');whitelistList.setAttribute('aria-label','启用模型列表');
 const whitelistError=el('p','model-console-help');whitelistError.setAttribute('role','alert');
 whitelistPanel.append(whitelistHead,whitelistHint,whitelistSearch,whitelistList,whitelistError);whitelistPanel.hidden=true;
 const magpieWrap=el('div','model-console-grid'),magpieAddressWrap=el('label','model-console-field','LLM 网关地址'),magpieAddress=el('input');magpieAddress.type='url';magpieAddress.maxLength=256;magpieAddress.placeholder='http://llm-gateway:3000';magpieAddress.value=config.magpie_base_url||'http://llm-gateway:3000';magpieAddressWrap.append(magpieAddress,el('span','model-console-help','仅允许本机回环地址（127.0.0.1、::1 或 localhost）或容器内网服务名（如 llm-gateway）。'));
 const styleWrap=el('label','model-console-field','接口风格'),style=el('select');style.name='api_style';[['openai','OpenAI 兼容'],['anthropic','Anthropic 兼容']].forEach(([id,name])=>{const o=el('option','',name);o.value=id;style.append(o);});style.value=config.magpie_api_style||'openai';styleWrap.append(style);
 magpieWrap.prepend(el('div','model-console-scope','LLM 网关连接与 Key · 所有公司共用'));magpieWrap.append(magpieAddressWrap);magpieWrap.hidden=true;
 const addressWrap=el('label','model-console-field model-custom','API 地址'),address=el('input');address.type='url';address.maxLength=256;address.placeholder='https://example.com/v1';address.value=config.custom_base_url||'';addressWrap.append(address,el('span','model-console-help','填写服务的 API 根地址，通常以 /v1 结尾。'));addressWrap.hidden=true;
 const credential=el('div','model-console-credential'),keyLabel=el('label','model-console-field','API Key'),key=el('input');key.type='password';key.autocomplete='new-password';key.maxLength=512;key.placeholder='输入新 Key，留空使用已保存的 Key';keyLabel.append(key);
 const keyStatus=el('p','model-console-help'),clear=el('input');clear.type='checkbox';const clearLabel=el('label','model-console-check');clearLabel.append(clear,document.createTextNode('保存时清除已保存的 Key'));credential.append(keyLabel,keyStatus,clearLabel);
 const result=el('p','model-console-result');result.setAttribute('role','status');
 function invalidate(){generation++;markDirty();result.textContent='';result.className='model-console-result';}
 function selectedModel(){return provider.value==='magpie'?defaultModel:(model.value==='__custom__'?custom.value.trim():model.value);}
 function renderWhitelist(){
  const entry=catalog.magpie||{},rows=entry.models||[],checked=!!rows.length&&!entry.error;
  const ids=new Set(rows.map(r=>r.id)),term=whitelistSearch.value.trim().toLowerCase();
  const all=[...rows.map(r=>({id:r.id,name:r.name!==r.id?r.name:'',present:true})),
             ...whitelist.filter(id=>!ids.has(id)).map(id=>({id,present:!checked}))];
  whitelistList.replaceChildren();const seen=new Set();let shown=0;
  const groups=new Map();
  for(const row of all){
   if(seen.has(row.id))continue;seen.add(row.id);
   if(term&&!(row.id.toLowerCase().includes(term)||row.name.toLowerCase().includes(term)))continue;
   const group=row.id.includes('/')?row.id.split('/')[0]:'其他';
   if(!groups.has(group))groups.set(group,[]);groups.get(group).push(row);shown++;
  }
  if(!all.length){whitelistList.append(el('p','empty',entry.error?('模型目录不可用：'+entry.error+'，请检查 LLM 网关后刷新。'):'尚未读取模型目录，请点击“刷新模型列表”。'));return;}
  if(!shown){whitelistList.append(el('p','empty','没有匹配的模型，换个关键词试试。'));return;}
  for(const [group,items] of groups){
   whitelistList.append(el('div','whitelist-group',group));
   for(const row of items){
    const enabled=whitelist.includes(row.id),missing=enabled&&checked&&!row.present;
    const line=el('div','whitelist-row'+(missing?' is-missing':'')),pick=el('label','whitelist-pick');
    const box=el('input');box.type='checkbox';box.checked=enabled;box.setAttribute('aria-label','启用 '+row.id);
    box.onchange=()=>{if(box.checked){whitelist.push(row.id);if(!defaultModel)defaultModel=row.id;}else{whitelist=whitelist.filter(x=>x!==row.id);if(defaultModel===row.id)defaultModel=whitelist[0]||'';}markDirty();renderWhitelist();};
    const ident=el('span','whitelist-id',row.name?row.name+'（'+row.id+'）':row.id);ident.title=row.id;
    const defaultWrap=el('label','whitelist-default'),radio=el('input');radio.type='radio';radio.name='whitelist-default';radio.checked=defaultModel===row.id;radio.disabled=!enabled;radio.setAttribute('aria-label','设为默认模型 '+row.id);
    radio.onchange=()=>{defaultModel=row.id;markDirty();renderWhitelist();};
    defaultWrap.append(radio,document.createTextNode('默认'));
    const status=enabled?(missing?badge('已失联','bad'):(checked?badge('可用'):badge('未核对','gray'))):null;
    pick.append(box,ident);line.append(pick,status||'',defaultWrap);whitelistList.append(line);
   }
  }
 }
 function fillModels(id){
  const current=values[id];model.replaceChildren();const rows=catalog[id]?.models||[];let found=false;
  for(const row of rows){const o=el('option','',row.name&&row.name!==row.id?row.name+'（'+row.id+'）':row.id);o.value=row.id;model.append(o);if(row.id===current)found=true;}
  if(current&&!found){const o=el('option','',current+'（当前配置）');o.value=current;model.prepend(o);}
  const other=el('option','','输入其他模型…');other.value='__custom__';model.append(other);
  model.value=current||'__custom__';custom.value=current;customWrap.hidden=model.value!=='__custom__';custom.disabled=customWrap.hidden;
  modelHint.textContent=rows.length?(catalog[id]?.source==='official_docs'?'文档候选，是否可用以测试结果为准。':`已读取 ${rows.length} 个候选模型。`):'暂无模型目录，可读取模型或输入其他模型。';
 }
 const discover=button('读取模型',async()=>{
  const id=provider.value,version=generation;result.textContent='正在读取模型…';
  try{
   if(id==='deepseek'||id==='custom'||id==='magpie'){
    if(clear.checked)throw Error('请取消清除 Key，或输入新 Key 后读取。');
    const data=await api('ai/connection',{provider:id,operation:'models',api_key:key.value,
      ...(id==='custom'?{base_url:address.value.trim()}:{}),...(id==='magpie'?{base_url:magpieAddress.value.trim(),api_style:style.value}:{})});
    if(!live()||version!==generation)return;if(!data.ok)throw Error(data.message);
    if(id==='magpie'){catalog=await api('ai/models');if(!live()||version!==generation)return;renderWhitelist();result.textContent=`已读取 ${data.models.length} 个模型，勾选后公司成员即可选用。`;}
    else{catalog[id]={models:data.models,source:'official_api'};fillModels(id);result.textContent=`已读取 ${data.models.length} 个模型，请在下拉框中选择。`;}
   }else{
    await api('ai/models',{});const before=catalog[id]?.updated||0;
    for(let i=0;i<20&&live()&&version===generation;i++){await new Promise(r=>setTimeout(r,3000));const data=await api('ai/models');if(!live()||version!==generation)return;catalog=data;if((data[id]?.updated||0)!==before){fillModels(id);result.textContent=data[id]?.error||'模型目录已更新。';return;}}
    if(live()&&version===generation)result.textContent='读取仍在进行，可稍后重试。';
   }
  }catch(e){if(live()&&version===generation){result.className='model-console-result is-error';result.textContent=e.message;}}
 },'secondary');
 const test=button('测试连接',async()=>{
  const id=provider.value,version=generation;if(clear.checked){result.className='model-console-result is-error';result.textContent='请取消清除 Key，或输入新 Key 后测试。';return;}
  result.textContent='正在测试 Key 和模型…';try{const data=await api('ai/connection',{provider:id,operation:'test',model:selectedModel(),api_key:key.value,
    ...(id==='custom'?{base_url:address.value.trim()}:{}),...(id==='magpie'?{base_url:magpieAddress.value.trim(),api_style:style.value}:{})});if(live()&&version===generation){result.className='model-console-result '+(data.ok?'is-success':'is-error');result.textContent=data.message;}}catch(e){if(live()&&version===generation){result.className='model-console-result is-error';result.textContent=e.message;}}
 },'secondary');
 const tools=el('div','model-console-tools');tools.append(discover,test);shell.append(grid,customWrap,whitelistPanel,magpieWrap,addressWrap,credential,tools,result);
 const bailianBlock=el('div','model-console-credential'),bailianLabel=el('label','model-console-field','百炼 API Key（向量检索）'),bailianKey=el('input');
 bailianKey.type='password';bailianKey.autocomplete='new-password';bailianKey.maxLength=512;bailianKey.placeholder='DashScope Key，仅用于 embedding/rerank';bailianLabel.append(bailianKey);
 const bailianStatus=el('p','model-console-help'),bailianClear=el('input');bailianClear.type='checkbox';const bailianClearLabel=el('label','model-console-check');
 bailianClearLabel.append(bailianClear,document.createTextNode('保存时清除已保存的百炼 Key'));bailianBlock.append(bailianLabel,bailianStatus,bailianClearLabel);shell.append(bailianBlock);
 function bailianState(){bailianStatus.textContent=bailianClear.checked?'保存后将清除百炼 Key，混合检索会降级为关键词检索。':(config.bailian_key_configured?'已保存 Key '+(config.bailian_key_hint||'')+'；留空继续使用。':'尚未保存 Key，混合检索不可用。');}
 bailianKey.oninput=()=>{draftKeys.bailian=bailianKey.value;if(bailianKey.value){cleared.bailian=false;bailianClear.checked=false;}bailianState();invalidate();};
 bailianClear.onchange=()=>{cleared.bailian=bailianClear.checked;if(bailianClear.checked){draftKeys.bailian='';bailianKey.value='';}bailianState();invalidate();};
 bailianState();
 const chatBlock=el('div','model-console-credential'),chatLabel=el('label','model-console-field','对话测试'),chatInput=el('textarea');
 chatInput.rows=2;chatInput.maxLength=500;chatInput.placeholder='给当前保存的引擎发一句话，验证链路是否可用';
 chatLabel.append(chatInput,el('span','model-console-help','走已保存的引擎配置，测的是生产同一条推理链路。'));
 const chatStatus=el('p','model-console-help');
 const chatSend=button('发送测试',async()=>{
  const version=generation,msg=chatInput.value.trim();
  if(!msg){chatStatus.className='model-console-help is-error';chatStatus.textContent='请输入测试消息';return;}
  chatSend.disabled=true;chatStatus.className='model-console-help';chatStatus.textContent='已提交，等待引擎响应（最长约两分钟）…';
  try{
   const sub=await api('ai/chat-test',{message:msg});if(!live()||version!==generation)return;
   for(let i=0;i<40&&live()&&version===generation;i++){
    await new Promise(r=>setTimeout(r,3000));
    const row=await api('ai/chat-test?ref='+encodeURIComponent(sub.ref));
    if(!live()||version!==generation)return;
    if(row.status==='done'){chatStatus.className='model-console-help is-success';chatStatus.textContent='引擎回复：'+(row.result&&row.result.answer||JSON.stringify(row.result));return;}
    if(row.status==='failed'){chatStatus.className='model-console-help is-error';chatStatus.textContent='测试失败：'+(row.error||'未知错误');return;}
   }
   if(live()&&version===generation){chatStatus.className='model-console-help is-error';chatStatus.textContent='超时未返回，引擎可能不可用或正在排队';}
  }catch(e){if(live()&&version===generation){chatStatus.className='model-console-help is-error';chatStatus.textContent=e.message;}}
  finally{chatSend.disabled=false;}
 },'secondary');
 chatBlock.append(chatLabel,chatSend,chatStatus);shell.append(chatBlock);
 const advanced=el('details','model-advanced'),summary=el('summary','','高级设置'),advancedBody=el('div','model-advanced-body');
 const retries=el('select');[0,1,2].forEach(n=>{const o=el('option','',n+' 次');o.value=String(n);retries.append(o);});retries.value=String(config.retries);const retryLabel=el('label','model-console-field','临时错误重试');retryLabel.append(retries);
 const fallbackLabel=el('label','model-console-check'),fallback=el('input');fallback.type='checkbox';fallback.checked=!!config.fallback_enabled;fallback.onchange=markDirty;
 fallbackLabel.append(fallback,document.createTextNode('所选模型不存在时，自动回退到默认模型'));
 advancedBody.append(styleWrap,retryLabel,fallbackLabel);advanced.append(summary,advancedBody);
 const save=el('button','primary','保存配置');save.type='submit';const footer=el('div','model-console-footer'),saveStatus=el('p','model-console-save-status');saveStatus.setAttribute('role','status');footer.append(save,saveStatus);form.append(head,shell,advanced,footer);root.append(form);
 function visibility(){const id=provider.value,isApi=Object.hasOwn(draftKeys,id),isMagpie=id==='magpie';credential.hidden=!isApi;addressWrap.hidden=id!=='custom';address.required=id==='custom';address.disabled=id!=='custom';magpieWrap.hidden=!isMagpie;modelLabel.hidden=isMagpie;customWrap.hidden=isMagpie||customWrap.hidden;whitelistPanel.hidden=!isMagpie;test.hidden=!isApi;discover.textContent=isMagpie?'刷新模型列表':(id==='zhipu'?'刷新候选模型':'读取模型');if(isApi){key.value=draftKeys[id];clear.checked=cleared[id];keyStatus.textContent=(clear.checked?'保存后将清除 Key。':(config[id+'_key_configured']?'已保存 Key '+(config[id+'_key_hint']||'')+'；留空继续使用。':'尚未保存 Key。'))+(isMagpie?' 网关 Key 与网关地址所有公司共用。':'')+(id==='zhipu'?' 请选择智谱标准 API Key，Coding Plan Key 不适用。':'');}if(isMagpie){renderWhitelist();whitelistError.textContent='';whitelistError.className='model-console-help';}else{fillModels(id);}}
 provider.onchange=()=>{invalidate();visibility();};
 model.onchange=()=>{invalidate();if(model.value==='__custom__'){custom.value=values[provider.value];customWrap.hidden=false;custom.disabled=false;custom.focus();}else{values[provider.value]=model.value;customWrap.hidden=true;custom.disabled=true;}};
 custom.oninput=()=>{values[provider.value]=custom.value.trim();invalidate();};
 address.oninput=()=>{delete catalog.custom;invalidate();};
 magpieAddress.oninput=()=>{delete catalog.magpie;invalidate();};
 style.onchange=invalidate;
 key.oninput=()=>{const id=provider.value;draftKeys[id]=key.value;if(key.value){cleared[id]=false;clear.checked=false;}invalidate();};
 clear.onchange=()=>{const id=provider.value;cleared[id]=clear.checked;if(clear.checked){draftKeys[id]='';key.value='';}keyStatus.textContent=clear.checked?'保存后将清除 Key。':(config[id+'_key_configured']?'已保存 Key '+(config[id+'_key_hint']||'')+'；留空继续使用。':'尚未保存 Key。')+(id==='zhipu'?' 请选择智谱标准 API Key，Coding Plan Key 不适用。':'');invalidate();};
 visibility();
 form.onsubmit=async event=>{event.preventDefault();const id=provider.value,chosen=selectedModel(),pattern=(id==='custom'||id==='magpie')?/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$/:/^[a-z0-9][a-z0-9._-]{0,79}$/;
 if(id==='magpie'){
  if(!whitelist.length){whitelistError.className='model-console-help is-error';whitelistError.textContent='请至少启用一个模型。';return;}
  if(!whitelist.includes(defaultModel)){whitelistError.className='model-console-help is-error';whitelistError.textContent='默认模型必须在启用列表中。';return;}
 }else if(!pattern.test(chosen)){saveStatus.className='error';saveStatus.textContent='请选择或输入有效模型标识。';return;}
 whitelistError.textContent='';whitelistError.className='model-console-help';values[id]=chosen;save.disabled=true;saveStatus.className='model-console-save-status';saveStatus.textContent='正在保存…';
 try{const body={provider:id,retries:Number(retries.value),fallback_enabled:fallback.checked,expected_config_revision:config.config_revision,custom_base_url:address.value.trim(),magpie_base_url:magpieAddress.value.trim(),magpie_api_style:style.value};Object.entries(values).forEach(([name,value])=>body[name+'_model']=value);if(id==='magpie')body.magpie_models=[...whitelist];Object.keys(draftKeys).forEach(name=>{if(draftKeys[name])body[name+'_api_key']=draftKeys[name];if(cleared[name])body['clear_'+name+'_key']=true;});const updated=await api('ai/settings',body);if(!live())return;Object.assign(config,updated);whitelist=[...(updated.magpie_models||whitelist)];defaultModel=updated.magpie_model||defaultModel;Object.keys(draftKeys).forEach(name=>{draftKeys[name]='';cleared[name]=false;});window.modelsDirty=false;visibility();invalidate();window.modelsDirty=false;saveStatus.textContent='已保存，新任务将使用 LLM 网关 / '+chosen+'。';toast('模型配置已保存');}catch(e){if(live()){saveStatus.className='error';saveStatus.textContent=e.message;}}finally{save.disabled=false;}};
}
