'use strict';
async function renderRetrieval(root){
 const epoch=navigationEpoch,live=()=>root.isConnected&&epoch===navigationEpoch&&currentView==='retrieval';
 const data=await api('retrieval/settings');if(!live())return;
 const config=data.retrieval,fields=[
  ['mode','检索模式(mode)','select',[['lexical','关键词检索（FTS5/BM25）'],['hybrid','混合检索（稠密+稀疏融合）'],['hybrid_rerank','混合检索+精排']],'混合检索异常时自动降级为关键词检索；精排依赖百炼 rerank 权限。'],
  ['lexical_candidates','关键词候选数(lexical_candidates)','number',[50,1000,50],'进入打分的候选文档数，增大可提高召回但变慢。'],
  ['top_k','默认返回条数(top_k)','number',[1,30,1],'MCP kb_search 未指定 limit 时的返回条数。'],
  ['coverage_floor','覆盖度拒答门槛(coverage_floor)','number',[0,1,0.05],'命中的有效词占比低于该值的结果被过滤，0 表示不过滤。'],
  ['title_bonus','标题命中加分(title_bonus)','number',[0,20,0.5],'问题整体出现在标题或路径中时的加分。'],
  ['identifier_bonus','标识符路径加分(identifier_bonus)','number',[0,10,0.5],'问题中的 API/表名等标识符命中路径时，每个标识符的加分（最多计 3 个）。'],
  ['resolved_bonus','已解决文档加分(resolved_bonus)','number',[0,5,0.1],'status 为已解决的文档的小幅加权。'],
  ['dense_candidates','稠密路候选数(dense_candidates)','number',[10,200,10],'向量召回的块数。'],
  ['bm25_candidates','稀疏路候选数(bm25_candidates)','number',[10,300,10],'Jieba BM25 与标识符两路各自的召回块数。'],
  ['rrf_k','融合常数(rrf_k)','number',[1,200,1],'RRF 平滑常数，越大各路排名贡献越平缓。'],
  ['dense_min_similarity','稠密独召下限(dense_min_similarity)','number',[0,1,0.05],'仅由向量路召回且余弦相似度低于该值的块被丢弃。'],
  ['rerank_enabled','开放精排(rerank_enabled)','checkbox',[],'开启后 hybrid 模式也追加百炼精排；hybrid_rerank 模式恒开。按候选全文计费，建议先不开。'],
  ['rerank_candidates','精排候选数(rerank_candidates)','number',[5,100,5],'hybrid_rerank 模式下送入精排的块数。'],
  ['rerank_min_score','精排拒答分(rerank_min_score)','number',[0,1,0.05],'精排得分低于该值的候选被过滤；负例拒答依赖此阈值。'],
  ['embedding_timeout_s','嵌入超时·秒(embedding_timeout_s)','number',[1,10,0.5],'百炼 embedding 单次请求超时。'],
  ['rerank_timeout_s','精排超时·秒(rerank_timeout_s)','number',[1,10,0.5],'百炼 rerank 请求超时，超时按融合顺序返回。']];
 const form=el('form','model-console'),head=el('div','model-console-head');
 head.append(el('div','model-console-mark','检索'),el('div','model-console-heading'));
 head.lastChild.append(el('h2','','检索配置'),el('p','muted','当前公司：'+currentCompany+'。保存后对 MCP kb_search、知识文档搜索与审核页相似推荐同时生效。'));
 const shell=el('section','model-console-panel'),grid=el('div','model-console-grid'),inputs={};
 for(const [key,label,kind,extra,help] of fields){
  const wrap=el('label','model-console-field',label);let input;
  if(kind==='select'){input=el('select');for(const [v,text] of extra){const o=el('option','',text);o.value=v;input.append(o);}input.value=config[key];}
  else if(kind==='checkbox'){input=el('input');input.type='checkbox';input.checked=!!config[key];}
  else{input=el('input');input.type='number';input.min=extra[0];input.max=extra[1];input.step=extra[2];input.required=true;input.value=config[key];}
  inputs[key]=input;wrap.append(input,el('span','model-console-help',help));grid.append(wrap);
 }
 const result=el('p','model-console-result');result.setAttribute('role','status');shell.append(grid,result);
 const note=el('p','muted','每次检索的模式与候选数记录在「调用记录 → 检索明细」的 retrieval 字段中，可用于核对配置是否生效。');
 const formula=el('p','model-console-formula muted');
 const n=k=>k in inputs?inputs[k].value:config[k];
 function updateFormula(){
  const m=inputs['mode'].value,rr=m==='hybrid_rerank'||inputs['rerank_enabled'].checked;
  const name={lexical:'关键词检索',hybrid:'混合检索','hybrid_rerank':'混合检索+精排'}[m];
  let text;
  if(m==='lexical'){
   text=`当前：${name} — 得分(score) = −BM25[标题列×${n('bm25_title_weight')}/正文列×${n('bm25_body_weight')}] + 标题命中加分(title_bonus=${n('title_bonus')}) + 已解决加分(resolved_bonus=${n('resolved_bonus')}) + 覆盖度×覆盖度权重(coverage_weight=${n('coverage_weight')}) + 标识符加分(identifier_bonus=${n('identifier_bonus')})×min(命中数,3)；覆盖度低于门槛(coverage_floor=${n('coverage_floor')})拒答，返回前 top_k=${n('top_k')} 条。`;
  }else{
   text=`当前：${name} — 得分(score) = RRF(rrf_k=${n('rrf_k')}) + 名次单位×加分[覆盖度(coverage_weight=${n('coverage_weight')})+标识符(identifier_bonus=${n('identifier_bonus')})+标题(title_bonus=${n('title_bonus')})+已解决(resolved_bonus=${n('resolved_bonus')})]；仅稠密召回且相似度低于门槛(dense_min_similarity=${n('dense_min_similarity')})丢弃`+
    (rr?`，前 rerank_candidates=${n('rerank_candidates')} 块送精排，精排分低于门槛(rerank_min_score=${n('rerank_min_score')})拒答`:'')+
    `；返回前 top_k=${n('top_k')} 条。`;
  }
  formula.textContent=text;
 }
 const save=el('button','primary','保存配置');save.type='submit';
 const reset=el('button','ghost','恢复默认');reset.type='button';
 reset.onclick=()=>{for(const [key,,kind] of fields){if(key in (data.defaults||{})){if(kind==='checkbox')inputs[key].checked=!!data.defaults[key];else inputs[key].value=data.defaults[key];}}
  status.className='model-console-save-status';status.textContent='已填入默认值，点击保存生效。';};
 const footer=el('div','model-console-footer'),status=el('p','model-console-save-status');status.setAttribute('role','status');
 footer.append(save,reset,status);form.append(head,shell,note,formula,footer);root.append(form);
 Object.values(inputs).forEach(input=>input.oninput=()=>{result.textContent='';status.textContent='';updateFormula();});
 updateFormula();
 form.onsubmit=async event=>{event.preventDefault();save.disabled=true;status.className='model-console-save-status';status.textContent='正在保存…';
  try{
   const body={retrieval:{},expected_revision:data.revision};
   for(const [key,,kind] of fields){const raw=inputs[key].value;body.retrieval[key]=kind==='number'?Number(raw):kind==='checkbox'?inputs[key].checked:raw;
    if(kind==='number'&&!Number.isFinite(body.retrieval[key]))throw Error('请填写有效的数字参数');}
   const updated=await api('retrieval/settings',body);if(!live())return;
   Object.assign(config,updated.retrieval);data.revision=updated.revision;
   status.textContent='已保存，新检索立即生效。';toast('检索配置已保存');
  }catch(e){if(live()){status.className='error';status.textContent=e.message;}}finally{save.disabled=false;}};
}
