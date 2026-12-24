const $=id=>document.getElementById(id);
const state={company:'',csrf:'',generation:0,detailEpoch:0};
const labels={pending_review:'待审核',pending_publication:'审核决定待入队',queued:'审核决定已入队',applied:'已发布到知识库',rejected:'已退回',version_conflict:'原文已变化，未覆盖',review_failed:'审核校验失败，未发布'};
function el(tag,text){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;return node;}
function nel(tag,cls,text){const node=el(tag,text);if(cls)node.className=cls;return node;}
// 与后台 markdown() 同一渲染规则的精简版：只用文本节点构造，不接受 HTML 注入。
function markdown(text){
 const root=nel('div','markdown');
 function inline(parent,value){
  const regex=/(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g;let offset=0;
  for(const m of value.matchAll(regex)){
   parent.append(document.createTextNode(value.slice(offset,m.index)));const token=m[0];
   if(token[0]==='`')parent.append(el('code',token.slice(1,-1)));
   else if(token.startsWith('**'))parent.append(el('strong',token.slice(2,-2)));
   else{const parts=/^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);const a=el('a',parts[1]);a.href=parts[2];a.target='_blank';a.rel='noopener noreferrer';parent.append(a);}
   offset=m.index+token.length;
  }parent.append(document.createTextNode(value.slice(offset)));
 }
 const lines=String(text||'').split('\n');let i=0;
 while(i<lines.length){
  const line=lines[i];if(!line.trim()){i++;continue;}
  if(/^```/.test(line)){
   const language=line.slice(3).trim(),block=nel('div','code-block'),pre=el('pre'),code=el('code'),items=[];i++;
   while(i<lines.length&&!/^```/.test(lines[i]))items.push(lines[i++]);i++;
   code.textContent=items.join('\n');pre.append(code);if(language)block.append(nel('span','code-lang',language));block.append(pre);root.append(block);continue;
  }
  if(/^#{1,6}\s/.test(line)){const n=line.match(/^#+/)[0].length;const h=nel('h'+Math.min(6,n+1));inline(h,line.replace(/^#+\s+/,''));root.append(h);i++;continue;}
  if(/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)){root.append(el('hr'));i++;continue;}
  if(/^\s*>\s?/.test(line)){const q=el('blockquote');while(i<lines.length&&/^\s*>/.test(lines[i])){const p=el('p');inline(p,lines[i++].replace(/^\s*>\s?/,''));q.append(p);}root.append(q);continue;}
  if(/^\s*(?:[-*+]\s|\d+[.)]\s)/.test(line)){
   const ordered=/^\s*\d/.test(line),list=el(ordered?'ol':'ul');
   while(i<lines.length&&/^\s*(?:[-*+]\s|\d+[.)]\s)/.test(lines[i])){const li=el('li');inline(li,lines[i++].replace(/^\s*(?:[-*+]\s|\d+[.)]\s)/,''));list.append(li);}root.append(list);continue;
  }
  if(line.includes('|')&&i+1<lines.length&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1])){
   const cells=value=>value.trim().replace(/^\|/,'').replace(/\|$/,'').split('|');const wrap=nel('div','table-wrap'),table=el('table'),head=el('thead'),row=el('tr');
   cells(line).forEach(x=>{const th=el('th');inline(th,x.trim());row.append(th);});head.append(row);table.append(head);i+=2;const body=el('tbody');
   while(i<lines.length&&lines[i].includes('|')&&lines[i].trim()){const tr=el('tr');cells(lines[i++]).forEach(x=>{const td=el('td');inline(td,x.trim());tr.append(td);});body.append(tr);}table.append(body);wrap.append(table);root.append(wrap);continue;
  }
  const p=el('p');inline(p,line);root.append(p);i++;
 }return root;
}
function message(text,error=false){$('message').textContent=text;$('message').className=error?'error':'';}
async function request(path,company,body,extra={}){
  const query=new URLSearchParams({knowledge_path:company,...extra});
  const response=await fetch('/api/admin/knowledge-reviews'+path+(body?'':'?'+query),{
    credentials:'same-origin',method:body?'POST':'GET',
    headers:body?{'Content-Type':'application/json','X-CSRF-Token':state.csrf}:{},
    body:body?JSON.stringify(body):undefined});
  const data=await response.json();
  if(!response.ok)throw new Error(data.error||'请求失败');
  return data;
}
async function refresh(keepMessage=false){
  const generation=++state.generation,company=state.company;
  state.detailEpoch++;
  $('list').replaceChildren();$('detail').replaceChildren(el('p','选择一份知识候选查看内容。'));
  try{
    const data=await request('',company);
    if(generation!==state.generation)return;
    state.csrf=data.csrf;
    $('company').replaceChildren(new Option('请选择公司',''),...data.companies.map(name=>new Option(name,name)));
    $('company').value=company;
    if(!company){message('请选择公司。');return;}
    if(!keepMessage)message(data.truncated?'当前显示前 200 份建议；更多记录请联系管理员。':'');
    if(!data.entries.length)$('list').append(el('p','当前公司暂无待审核的知识候选。'));
    for(const item of data.entries){
      const button=el('button',(item.mode==='create'?'新建 · ':'修改 · ')+item.original_path+' · '+(labels[item.status]||item.status));
      button.onclick=()=>open(item.id,generation,company);$('list').append(button);
    }
  }catch(error){if(generation===state.generation)message(error.message+(error.message.includes('登录')?'，请先点击“返回后台”登录。':''),true);}
}
async function open(id,generation,company){
  const epoch=++state.detailEpoch;
  const current=()=>generation===state.generation&&epoch===state.detailEpoch;
  $('detail').replaceChildren(el('p','正在读取知识候选…'));
  try{
    const data=await request('/detail',company,null,{id});
    if(!current())return;
    const box=$('detail');box.replaceChildren(el('h2',data.original_path));
    box.append(el('p',(data.mode==='create'?'新建知识':'修改知识')+(data.submitter?' · 提交人：'+data.submitter:'')));
    if(data.review)box.append(el('p',labels[data.review.status]||data.review.status));
    else if(data.stale)box.append(el('p','原文已变化，请重新生成建议；平台管理的编辑与同步会校验版本。人工维护服务器源文件须先取得仓库锁。'));
    if(data.review?.notice)box.append(el('p',data.review.notice));
    function poll(attempt=0){
      if(!current())return;
      if(attempt>=25){message('审核决定已入收件箱，尚未完成处理，请稍后刷新；这不表示已发布。');return;}
      setTimeout(async()=>{
        if(!current())return;
        try{
          const latest=await request('/detail',company,null,{id});
          if(!current())return;
          if(latest.review){message((labels[latest.review.status]||latest.review.status)+'；Git 推送状态请在同步页核对。');await refresh(true);}
          else poll(attempt+1);
        }catch(error){if(current())message(error.message,true);}
      },3000);
    }
    if(!data.review){
      if(data.decision?.status==='queued'){
        box.append(el('p','审核决定已提交，正在等待入库与镜像。'));poll();
      }else{
        if(data.decision)box.append(el('p','审核决定已持久化；可重试同一决定，系统不会生成第二份决定。'));
        const actions=el('div');actions.className='actions';
        const buttons=[];
        for(const [decision,title] of [['approve','通过并发布到知识库'],['reject','退回建议']]){
          const button=el('button',data.decision?.decision===decision?'重试'+title:title);
          if(decision==='approve')button.className='primary';
          const disabled=Boolean((data.decision&&data.decision.decision!==decision)||(!data.decision&&decision==='approve'&&data.stale));
          button.disabled=disabled;buttons.push({button,disabled});
          button.onclick=async()=>{
            if(!current())return;
            buttons.forEach(item=>item.button.disabled=true);
            try{
              const result=await request('/decision',company,{knowledge_path:company,id,decision,proposal_sha256:data.proposal_sha256,original_sha256:data.original_sha256});
              if(!current())return;
              message(result.notice);
              if(['applied','rejected','version_conflict','review_failed'].includes(result.status))await refresh(true);
              else poll();
            }catch(error){if(current()){message(error.message,true);buttons.forEach(item=>item.button.disabled=item.disabled);}}
          };
          actions.append(button);
        }
        box.append(actions);
      }
    }
    box.append(el('h3',data.mode==='create'?'新增内容':'新旧差异'),el('pre',data.diff||'内容无差异'),el('h3','建议发布的完整内容'),markdown(data.content));
    if(data.assessment){box.append(el('h3','相关知识'),el('p',data.assessment.notice));for(const item of data.assessment.related_notes){const meta=[];if(item.published_at)meta.push('发布 '+new Date(item.published_at*1000).toLocaleDateString());if(item.deprecated)meta.push('⚠ 已废止'+(item.superseded_by?' → '+item.superseded_by:''));if(item.applies_to)meta.push('适用 '+item.applies_to);if(item.valid_until)meta.push('有效至 '+item.valid_until);if(meta.length){const note=nel('p',item.deprecated?'deprecated-note':'',item.path+' · '+meta.join(' · '));box.append(note);}else box.append(el('p',item.path));box.append(el('pre','第 '+item.line+' 行\n'+item.excerpt));}if(data.assessment.search_incomplete)box.append(el('p','相关知识搜索范围不完整，请进一步核对。'));}
  }catch(error){if(current())message(error.message,true);}
}
$('company').onchange=()=>{state.company=$('company').value;refresh();};
$('refresh').onclick=()=>refresh();
state.company=new URLSearchParams(location.search).get('knowledge_path')||'';
if(state.company)$('company').append(new Option(state.company,state.company,true,true));
refresh();
