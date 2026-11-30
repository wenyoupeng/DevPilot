'use strict';
function storageGet(storage,key){
 let value=storage.getItem(key);
 if(value===null&&key.startsWith('devpilot-')){
  const legacy='wen-'+key.slice('devpilot-'.length);
  value=storage.getItem(legacy);
  if(value!==null){try{storage.setItem(key,value);storage.removeItem(legacy);}catch(e){}}
 }
 return value;
}
function storageSet(storage,key,value){try{storage.setItem(key,value);if(key.startsWith('devpilot-'))storage.removeItem('wen-'+key.slice('devpilot-'.length));}catch(e){}}
function storageRemove(storage,key){storage.removeItem(key);if(key.startsWith('devpilot-'))storage.removeItem('wen-'+key.slice('devpilot-'.length));}

// Static SVG geometry only. All document and model content uses text nodes.
function icon(name,size=20){
 const paths={
  grid:['M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z'],
  chat:['M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7a8.4 8.4 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.4 8.4 0 0 1 3.8-.9h.5a8.5 8.5 0 0 1 8 8z'],
  book:['M4 3h12a3 3 0 0 1 3 3v15H7a3 3 0 0 1-3-3V3zM4 17h15M8 7h7M8 11h5'],
  tools:['m14.7 6.3 3 3M4 20l5-5m-5 5 1-5L16 4a3 3 0 0 1 4 4L9 19l-5 1z'],
  clock:['M12 8v5l3 2','M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0'],
  users:['M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M16 3a4 4 0 0 1 0 8M22 21v-2a4 4 0 0 0-3-3.9','M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0'],
  link:['M10 13a5 5 0 0 0 7 .5l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.5l-3 3a5 5 0 0 0 7 7l2-2'],
  settings:['M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8','m9 3-1 3-3 1-2 3 2 2v3l2 2h3l2 2 3-1 1-3 3-1 1-3-2-2V6l-3-1-1-2z'],
  trash:['M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7'],
  plus:['M12 5v14M5 12h14'],search:['M21 21l-5-5','M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 0 1 15 0'],
  edit:['m16 3 5 5M4 20l4-1L21 6l-4-4L4 15v5z'],send:['M12 19V5m-6 6 6-6 6 6'],
  down:['M12 5v14m-6-6 6 6 6-6'],close:['m6 6 12 12M6 18 18 6'],menu:['M4 6h16M4 12h16M4 18h16'],
  refresh:['M20 7V3l-3 3a8 8 0 1 0 3 7M20 3h-5'],logout:['M9 3H4v18h5M10 12h11m-4-4 4 4-4 4'],
  copy:['M9 9h12v12H9zM15 5V3H3v12h2'],check:['m5 12 4 4L19 6'],stop:['M6 6h12v12H6z'],
  shield:['m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3zM8 12l3 3 5-6'],file:['M14 2H5v20h14V7l-5-5zM14 2v6h5M8 13h8M8 17h6'],
 star:['M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8-5.2-2.8-5.2 2.8 1-5.8-4.3-4.1 5.9-.8z'],left:['M14.5 6l-6 6 6 6'],right:['M9.5 6l6 6-6 6'],panel:['M4 5h16v14H4z','M10 5v14']
 };
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 for(const [key,value] of Object.entries({viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor','stroke-width':'1.6','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',focusable:'false'}))svg.setAttribute(key,value);
 for(const d of paths[name]||paths.file){const p=document.createElementNS(svg.namespaceURI,'path');p.setAttribute('d',d);svg.append(p);}return svg;
}
function iconButton(name,label,action){const b=button('',action,'icon-button');b.setAttribute('aria-label',label);b.title=label;b.append(icon(name));return b;}

function markdown(text){
 const root=el('div','markdown');
 function inline(parent,value){
  const regex=/(`[^`\n]+`|\*\*[^*\n]+\*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g;let offset=0;
  for(const m of value.matchAll(regex)){
   parent.append(document.createTextNode(value.slice(offset,m.index)));const token=m[0];
   if(token[0]==='`')parent.append(el('code','',token.slice(1,-1)));
   else if(token.startsWith('**'))parent.append(el('strong','',token.slice(2,-2)));
   else{const parts=/^\[([^\]]+)\]\(([^)]+)\)$/.exec(token);const a=el('a','',parts[1]);a.href=parts[2];a.target='_blank';a.rel='noopener noreferrer';parent.append(a);}
   offset=m.index+token.length;
  }parent.append(document.createTextNode(value.slice(offset)));
 }
 const lines=String(text||'').split('\n');let i=0;
 while(i<lines.length){
  const line=lines[i];if(!line.trim()){i++;continue;}
  if(/^```/.test(line)){
   const language=line.slice(3).trim(),block=el('div','code-block'),pre=el('pre'),code=el('code'),items=[];i++;
   while(i<lines.length&&!/^```/.test(lines[i]))items.push(lines[i++]);i++;
   code.textContent=items.join('\n');pre.append(code);const top=el('div','code-toolbar');top.append(el('span','',language||'代码'),iconButton('copy','复制代码',async()=>{await navigator.clipboard.writeText(code.textContent);toast('代码已复制');}));block.append(top,pre);root.append(block);continue;
  }
  if(/^#{1,6}\s/.test(line)){const n=line.match(/^#+/)[0].length;const h=el('h'+Math.min(6,n+1));inline(h,line.replace(/^#+\s+/,''));root.append(h);i++;continue;}
  if(/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)){root.append(el('hr'));i++;continue;}
  if(/^\s*>\s?/.test(line)){const q=el('blockquote');while(i<lines.length&&/^\s*>/.test(lines[i])){const p=el('p');inline(p,lines[i++].replace(/^\s*>\s?/,''));q.append(p);}root.append(q);continue;}
  if(/^\s*(?:[-*+]\s|\d+[.)]\s)/.test(line)){
   const ordered=/^\s*\d/.test(line),list=el(ordered?'ol':'ul');
   while(i<lines.length&&/^\s*(?:[-*+]\s|\d+[.)]\s)/.test(lines[i])){const li=el('li');inline(li,lines[i++].replace(/^\s*(?:[-*+]\s|\d+[.)]\s)/,''));list.append(li);}root.append(list);continue;
  }
  if(line.includes('|')&&i+1<lines.length&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1])){
   const cells=value=>value.trim().replace(/^\|/,'').replace(/\|$/,'').split('|');const wrap=el('div','table-wrap'),table=el('table'),head=el('thead'),row=el('tr');
   cells(line).forEach(x=>{const th=el('th');inline(th,x.trim());row.append(th);});head.append(row);table.append(head);i+=2;const body=el('tbody');
   while(i<lines.length&&lines[i].includes('|')&&lines[i].trim()){const tr=el('tr');cells(lines[i++]).forEach(x=>{const td=el('td');inline(td,x.trim());tr.append(td);});body.append(tr);}table.append(body);wrap.append(table);root.append(wrap);continue;
  }
  const p=el('p');inline(p,line);root.append(p);i++;
 }return root;
}
