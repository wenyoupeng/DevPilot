'use strict';
async function renderModels(root){
 const epoch=navigationEpoch,live=()=>root.isConnected&&epoch===navigationEpoch&&currentView==='models';
 const config=await api('ai/settings');let catalog=await api('ai/models');if(!live())return;
 const names={magpie:'Magpie 网关',deepseek:'DeepSeek API',zhipu:'智谱 API（GLM）',custom:'自定义 API'};
 const values=Object.fromEntries(Object.keys(names).map(id=>[id,config[id+'_model']||'']));
 const draftKeys={magpie:'',deepseek:'',zhipu:'',custom:'',bailian:''},cleared={magpie:false,deepseek:false,zhipu:false,custom:false,bailian:false};let generation=0;
 const form=el('form','model-console'),head=el('div','model-console-head');
 head.append(el('div','model-console-mark','AI'),el('div','model-console-heading'));
 head.lastChild.append(el('h2','','模型配置'),el('p','muted','选择当前公司使用的引擎和模型，新任务会使用保存后的配置。'));
 const shell=el('section','model-console-panel'),grid=el('div','model-console-grid');
 const provider=el('select');provider.name='provider';Object.entries(names).forEach(([id,name])=>{const o=el('option','',name);o.value=id;provider.append(o);});provider.value=config.provider;
 const engineLabel=el('label','model-console-field','引擎');engineLabel.append(provider);
 const modelLabel=el('label','model-console-field','模型'),model=el('select');model.name='model';modelLabel.append(model);
 const modelHint=el('p','model-console-help');modelLabel.append(modelHint);grid.append(engineLabel,modelLabel);
 const customWrap=el('label','model-console-field model-custom','自定义模型标识'),custom=el('input');custom.maxLength=80;custom.placeholder='例如 glm-4.7-flash 或 devin/swe-2';customWrap.append(custom);customWrap.hidden=true;
 const magpieWrap=el('div','model-console-grid'),magpieAddressWrap=el('label','model-console-field','Magpie 网关地址'),magpieAddress=el('input');magpieAddress.type='url';magpieAddress.maxLength=256;magpieAddress.placeholder='http://127.0.0.1:3425';magpieAddress.value=config.magpie_base_url||'http://127.0.0.1:3425';magpieAddressWrap.append(magpieAddress,el('span','model-console-help','仅允许本机回环地址（127.0.0.1、::1 或 localhost），与 worker 同机部署的 magpie 网关。'));
 const styleWrap=el('label','model-console-field','接口风格'),style=el('select');style.name='api_style';[['openai','OpenAI 兼容'],['anthropic','Anthropic 兼容']].forEach(([id,name])=>{const o=el('option','',name);o.value=id;style.append(o);});style.value=config.magpie_api_style||'openai';styleWrap.append(style);
 magpieWrap.append(magpieAddressWrap,styleWrap);magpieWrap.hidden=true;
 const addressWrap=el('label','model-console-field model-custom','API 地址'),address=el('input');address.type='url';address.maxLength=256;address.placeholder='https://example.com/v1';address.value=config.custom_base_url||'';addressWrap.append(address,el('span','model-console-help','填写服务的 API 根地址，通常以 /v1 结尾。'));addressWrap.hidden=true;
 const credential=el('div','model-console-credential'),keyLabel=el('label','model-console-field','API Key'),key=el('input');key.type='password';key.autocomplete='new-password';key.maxLength=512;key.placeholder='输入新 Key，留空使用已保存的 Key';keyLabel.append(key);
 const keyStatus=el('p','model-console-help'),clear=el('input');clear.type='checkbox';const clearLabel=el('label','model-console-check');clearLabel.append(clear,document.createTextNode('保存时清除已保存的 Key'));credential.append(keyLabel,keyStatus,clearLabel);
 const result=el('p','model-console-result');result.setAttribute('role','status');
 function invalidate(){generation++;result.textContent='';result.className='model-console-result';}
 function selectedModel(){return model.value==='__custom__'?custom.value.trim():model.value;}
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
    if(!live()||version!==generation)return;if(!data.ok)throw Error(data.message);catalog[id]={models:data.models,source:'official_api'};fillModels(id);result.textContent=`已读取 ${data.models.length} 个模型，请在下拉框中选择。`;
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
 const tools=el('div','model-console-tools');tools.append(discover,test);shell.append(grid,customWrap,magpieWrap,addressWrap,credential,tools,result);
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
 advancedBody.append(retryLabel);advanced.append(summary,advancedBody);
 const save=el('button','primary','保存配置');save.type='submit';const footer=el('div','model-console-footer'),saveStatus=el('p','model-console-save-status');saveStatus.setAttribute('role','status');footer.append(save,saveStatus);form.append(head,shell,advanced,footer);root.append(form);
 function visibility(){const id=provider.value,isApi=Object.hasOwn(draftKeys,id);credential.hidden=!isApi;addressWrap.hidden=id!=='custom';address.required=id==='custom';address.disabled=id!=='custom';magpieWrap.hidden=id!=='magpie';test.hidden=!isApi;discover.textContent=id==='zhipu'?'刷新候选模型':'读取模型';if(isApi){key.value=draftKeys[id];clear.checked=cleared[id];keyStatus.textContent=(clear.checked?'保存后将清除 Key。':(config[id+'_key_configured']?'已保存 Key '+(config[id+'_key_hint']||'')+'；留空继续使用。':'尚未保存 Key。'))+(id==='magpie'?' 网关默认 Key 为 magpie。':'')+(id==='zhipu'?' 请选择智谱标准 API Key，Coding Plan Key 不适用。':'');}fillModels(id);}
 provider.onchange=()=>{invalidate();visibility();};
 model.onchange=()=>{invalidate();if(model.value==='__custom__'){custom.value=values[provider.value];customWrap.hidden=false;custom.disabled=false;custom.focus();}else{values[provider.value]=model.value;customWrap.hidden=true;custom.disabled=true;}};
 custom.oninput=()=>{values[provider.value]=custom.value.trim();invalidate();};
 address.oninput=()=>{delete catalog.custom;invalidate();};
 magpieAddress.oninput=()=>{delete catalog.magpie;invalidate();};
 style.onchange=invalidate;
 key.oninput=()=>{const id=provider.value;draftKeys[id]=key.value;if(key.value){cleared[id]=false;clear.checked=false;}invalidate();};
 clear.onchange=()=>{const id=provider.value;cleared[id]=clear.checked;if(clear.checked){draftKeys[id]='';key.value='';}keyStatus.textContent=clear.checked?'保存后将清除 Key。':(config[id+'_key_configured']?'已保存 Key '+(config[id+'_key_hint']||'')+'；留空继续使用。':'尚未保存 Key。')+(id==='zhipu'?' 请选择智谱标准 API Key，Coding Plan Key 不适用。':'');invalidate();};
 visibility();
 form.onsubmit=async event=>{event.preventDefault();const id=provider.value,chosen=selectedModel(),pattern=(id==='custom'||id==='magpie')?/^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$/:/^[a-z0-9][a-z0-9._-]{0,79}$/;if(!pattern.test(chosen)){saveStatus.className='error';saveStatus.textContent='请选择或输入有效模型标识。';return;}values[id]=chosen;save.disabled=true;saveStatus.className='model-console-save-status';saveStatus.textContent='正在保存…';try{const body={provider:id,retries:Number(retries.value),fallback_enabled:false,expected_config_revision:config.config_revision,custom_base_url:address.value.trim(),magpie_base_url:magpieAddress.value.trim(),magpie_api_style:style.value};Object.entries(values).forEach(([name,value])=>body[name+'_model']=value);Object.keys(draftKeys).forEach(name=>{if(draftKeys[name])body[name+'_api_key']=draftKeys[name];if(cleared[name])body['clear_'+name+'_key']=true;});const updated=await api('ai/settings',body);if(!live())return;Object.assign(config,updated);Object.keys(draftKeys).forEach(name=>{draftKeys[name]='';cleared[name]=false;});visibility();invalidate();saveStatus.textContent='已保存，新任务将使用 '+names[id]+' / '+chosen+'。';toast('模型配置已保存');}catch(e){if(live()){saveStatus.className='error';saveStatus.textContent=e.message;}}finally{save.disabled=false;}};
}
