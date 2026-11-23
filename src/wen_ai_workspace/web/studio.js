'use strict';

/*
 * 数字工作室：办公室场景、小人 SVG、状态推导、待机动作轮换、抽屉外壳与选择式控件。
 * 小人的状态只是「上次读取快照」的可视化，页面没有后台轮询；
 * 外观颜色通过 CSS 变量（--shirt/--hair/--skin）写到工位节点，不依赖内联样式。
 */

const STUDIO_SHIRTS=['#3B6FE0','#2E8B6E','#B5791F','#3E8E8E','#8A6FA8','#A85C32','#6E5AA8','#C93A31'];
const STUDIO_HAIRS=['#20242C','#5A3E2B','#8B5E34','#3A3F4B'];
const STUDIO_SKINS=['#F3D2B3','#E8B994','#C98F68','#FBE0C8'];
const STUDIO_IDLE_ACTIONS=['sip','nap','phone','spin','stretch'];
const STUDIO_IDLE_BUBBLES={sip:'摸鱼中，先喝一口',nap:'Zzz…',phone:'就看五分钟',spin:'转一圈',stretch:'活动一下'};

function studioReduced(){return globalThis.matchMedia?matchMedia('(prefers-reduced-motion: reduce)').matches:false;}
function studioValue(value){return value===undefined||value===null?'':String(value);}

function studioHash(id){
 const s=studioValue(id);let h=2166136261;
 for(let i=0;i<s.length;i++){h^=s.charCodeAt(i);h=Math.imul(h,16777619)>>>0;}
 return h;
}

function studioLooks(id){
 const h=studioHash(id);
 return {shirt:STUDIO_SHIRTS[h%STUDIO_SHIRTS.length],hair:STUDIO_HAIRS[(h>>>3)%STUDIO_HAIRS.length],
  skin:STUDIO_SKINS[(h>>>6)%STUDIO_SKINS.length],style:(h>>>9)%3,delay:(h%2000)/1000};
}

/*
 * 小人状态由任务快照推导（优先级从高到低）：
 * away 授权撤销 / asking 等待人工 / working 运行中 / queued 排队 / idle 空闲待机。
 */
function studioDerive(employee){
 const summary=employee?.summary||{};
 const waiting=(summary.waiting_approval||0)+(summary.waiting_user||0)+(summary.waiting_info||0);
 const running=summary.running||0,queued=summary.queued||0;
 if(employee?.project_authorized===false)return {state:'away',badge:['授权已撤销','bad'],bubble:'授权已撤销'};
 if(waiting>0)return {state:'asking',n:waiting,badge:['等你处理','warn'],bubble:'有 '+waiting+' 件事等你处理'};
 if(running>0)return {state:'working',n:running,queued,badge:['运行中','board'],
  bubble:queued>0?'正在干活 · '+running+' 个任务，排队 '+queued:'正在干活 · '+running+' 个任务'};
 if(queued>0)return {state:'queued',n:queued,badge:['排队','gray'],bubble:'排队中 · '+queued+' 个任务'};
 return {state:'idle',n:0,badge:['空闲','gray'],bubble:''};
}

const STUDIO_HAIR_PATHS=[
 'M63 39 C62 27 69 20 80 20 C91 20 98 27 97 39 C95 32 92 29 87 28 C83 26 76 26 72 28 C67 30 65 33 63 39 Z',
 'M63 40 C62 26 70 19 80 19 C90 19 98 26 97 40 C94 34 90 32 86 33 C83 29 77 29 74 33 C70 32 66 34 63 40 Z',
 'M64 36 C63 26 70 21 80 21 C90 21 97 26 96 36 C93 30 88 28 80 28 C72 28 67 30 64 36 Z M80 14 m-7 0 a7 7 0 1 0 14 0 a7 7 0 1 0 -14 0'
];

function studioSceneSvg(hairStyle=0,{bust=false}={}){
 const hair=STUDIO_HAIR_PATHS[hairStyle%STUDIO_HAIR_PATHS.length];
 const markup=
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="'+(bust?'52 8 56 62':'0 0 160 120')+'" class="studio-svg" aria-hidden="true" focusable="false">'+
  '<g class="p-monitor">'+
   '<rect x="10" y="52" width="40" height="28" rx="3" fill="#1E3A2F"/>'+
   '<rect x="27" y="80" width="6" height="8" fill="#1E3A2F"/>'+
   '<g class="p-code">'+
    '<rect class="p-line" x="15" y="58" width="22" height="2.5" rx="1.2" fill="#F5F2EA" opacity=".75"/>'+
    '<rect class="p-line" x="15" y="63" width="30" height="2.5" rx="1.2" fill="#F5F2EA" opacity=".75"/>'+
    '<rect class="p-line" x="15" y="68" width="17" height="2.5" rx="1.2" fill="#F5F2EA" opacity=".75"/>'+
    '<rect class="p-line" x="15" y="73" width="26" height="2.5" rx="1.2" fill="#F5F2EA" opacity=".75"/>'+
   '</g></g>'+
  '<g class="p-plant"><rect x="52" y="82" width="7" height="6" rx="1" fill="#A85C32"/>'+
   '<path d="M55.5 82 C52 78 53 74 55.5 75 C58 74 59 78 55.5 82 Z" fill="#2E8B6E"/></g>'+
  '<g class="p-person">'+
   '<rect x="56" y="40" width="48" height="50" rx="10" fill="#2A4A3C"/>'+
   '<rect x="75" y="50" width="10" height="10" class="c-skin"/>'+
   '<rect x="58" y="58" width="44" height="42" rx="14" class="c-shirt"/>'+
   '<g class="p-head">'+
    '<circle cx="80" cy="38" r="17" class="c-skin"/>'+
    '<path d="'+hair+'" class="c-hair"/>'+
    '<g class="p-eyes"><circle cx="74" cy="39" r="1.8" fill="#20242C"/><circle cx="86" cy="39" r="1.8" fill="#20242C"/></g>'+
    '<g class="p-eyes-closed"><path d="M70.5 39 Q74 41.5 77.5 39" fill="none" stroke="#20242C" stroke-width="1.6" stroke-linecap="round"/>'+
    '<path d="M82.5 39 Q86 41.5 89.5 39" fill="none" stroke="#20242C" stroke-width="1.6" stroke-linecap="round"/></g>'+
    '<path class="p-mouth" d="M76 47 Q80 49.5 84 47" fill="none" stroke="#20242C" stroke-width="1.4" stroke-linecap="round"/>'+
   '</g>'+
  '</g>'+
  '<g class="p-desk">'+
   '<rect class="p-away-chair" x="56" y="40" width="48" height="50" rx="10" fill="#2A4A3C"/>'+
   '<rect x="6" y="88" width="148" height="12" rx="3" fill="#D9C7A0"/>'+
   '<rect x="12" y="100" width="136" height="18" rx="2" fill="#C4AE82"/>'+
   '<rect x="64" y="90" width="32" height="6" rx="2" fill="#20242C"/>'+
   '<g class="p-cup"><rect x="122" y="77" width="10" height="11" rx="2" fill="#F5F2EA"/>'+
    '<path d="M132 80 c3 0 3 6 0 6" fill="none" stroke="#F5F2EA" stroke-width="1.6"/></g>'+
   '<rect x="140" y="74" width="3" height="14" fill="#8B8574"/>'+
   '<circle class="p-lamp" cx="141.5" cy="71" r="4.5" fill="#B4AC8E"/>'+
   '<g class="p-sign"><rect x="78" y="86" width="4" height="8" fill="#8B8574"/>'+
    '<rect x="70" y="70" width="20" height="18" rx="2" fill="#F5F2EA"/>'+
    '<rect x="74" y="75" width="12" height="2" rx="1" fill="#DED8C4"/>'+
    '<rect x="74" y="80" width="8" height="2" rx="1" fill="#DED8C4"/></g>'+
  '</g>'+
  '<g class="p-person p-arms">'+
   '<g class="p-arm-l"><path d="M62 72 Q60 86 70 90" fill="none" class="c-shirt-stroke" stroke-width="9" stroke-linecap="round"/>'+
   '<circle cx="71" cy="89" r="4.5" class="c-skin"/></g>'+
   '<g class="p-arm-r"><path d="M98 72 Q100 86 90 90" fill="none" class="c-shirt-stroke" stroke-width="9" stroke-linecap="round"/>'+
   '<circle cx="89" cy="89" r="4.5" class="c-skin"/>'+
   '<g class="p-hand-cup"><rect x="85" y="78" width="9" height="10" rx="2" fill="#F5F2EA"/>'+
   '<path d="M94 81 c2.6 0 2.6 5.4 0 5.4" fill="none" stroke="#F5F2EA" stroke-width="1.5"/>'+
   '<g class="p-steam"><path d="M87.5 76 c-1.5 -2.2 1.5 -3.2 0 -5.4" fill="none" stroke="#B4AC8E" stroke-width="1.3" stroke-linecap="round"/>'+
   '<path d="M91.5 76 c-1.5 -2.2 1.5 -3.2 0 -5.4" fill="none" stroke="#B4AC8E" stroke-width="1.3" stroke-linecap="round"/></g></g></g>'+
   '<g class="p-arm-l-up"><path d="M62 70 Q50 62 52 44" fill="none" class="c-shirt-stroke" stroke-width="9" stroke-linecap="round"/>'+
   '<circle cx="52" cy="41" r="4.8" class="c-skin"/></g>'+
   '<g class="p-arm-r-up"><path d="M98 70 Q110 62 108 44" fill="none" class="c-shirt-stroke" stroke-width="9" stroke-linecap="round"/>'+
   '<circle cx="108" cy="41" r="4.8" class="c-skin"/></g>'+
   '<rect class="p-phone" x="71" y="70" width="18" height="11" rx="2.5" fill="#20242C"/>'+
  '</g>'+
  '<g class="p-bang"><circle cx="122" cy="30" r="8.5" fill="#B5791F"/>'+
   '<rect x="120.5" y="25" width="3" height="6.5" rx="1.5" fill="#F5F2EA"/><circle cx="122" cy="34.8" r="1.6" fill="#F5F2EA"/></g>'+
  '<g class="p-zzz" fill="#8B8574">'+
   '<text x="102" y="34" font-size="9">Z</text><text x="110" y="26" font-size="7">Z</text><text x="116" y="19" font-size="5.5">Z</text></g>'+
  '</svg>';
 return new DOMParser().parseFromString(markup,'image/svg+xml').documentElement;
}

function studioEmptySvg(){
 const markup=
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 120" class="studio-svg" aria-hidden="true" focusable="false">'+
  '<g class="p-monitor" opacity=".55"><rect x="10" y="52" width="40" height="28" rx="3" fill="#1E3A2F"/>'+
   '<rect x="27" y="80" width="6" height="8" fill="#1E3A2F"/></g>'+
  '<rect x="56" y="40" width="48" height="50" rx="10" fill="#2A4A3C" opacity=".4"/>'+
  '<rect x="60" y="34" width="40" height="58" rx="12" fill="none" stroke="#B4AC8E" stroke-width="1.6" stroke-dasharray="5 4"/>'+
  '<rect x="77" y="52" width="6" height="22" rx="2" fill="#B4AC8E"/><rect x="69" y="60" width="22" height="6" rx="2" fill="#B4AC8E"/>'+
  '<rect x="6" y="88" width="148" height="12" rx="3" fill="#D9C7A0"/>'+
  '<rect x="12" y="100" width="136" height="18" rx="2" fill="#C4AE82"/>'+
  '<rect x="140" y="74" width="3" height="14" fill="#8B8574"/><circle cx="141.5" cy="71" r="4.5" fill="#B4AC8E"/>'+
  '</svg>';
 return new DOMParser().parseFromString(markup,'image/svg+xml').documentElement;
}

/* 工位按钮：气泡 + 场景 SVG + 名牌 + 状态徽标。 */
function studioDesk(employee,onOpen){
 const id=studioValue(employee?.id||employee?.employee_id||employee?.project_id);
 const name=studioValue(employee?.project_name||employee?.project_id||'研发员工');
 const derived=studioDerive(employee),looks=studioLooks(id);
 const desk=el('button','studio-desk');desk.type='button';
 desk.dataset.state=derived.state;desk.dataset.employee=id;
 if(derived.state==='idle')desk.dataset.idle=studioReduced()?'sip':STUDIO_IDLE_ACTIONS[looks.delay*997%STUDIO_IDLE_ACTIONS.length|0]||'sip';
 desk.setAttribute('aria-label',name+'，'+(derived.bubble||derived.badge[0]));
 desk.style.setProperty('--shirt',looks.shirt);desk.style.setProperty('--hair',looks.hair);
 desk.style.setProperty('--skin',looks.skin);desk.style.setProperty('--delay',looks.delay+'s');
 desk.style.setProperty('--blink-delay',(looks.delay*2.3%4)+'s');
 const bubble=el('span','studio-bubble',derived.state==='idle'?STUDIO_IDLE_BUBBLES[desk.dataset.idle]:derived.bubble);
 const plate=el('span','studio-name',name);
 desk.append(bubble,studioSceneSvg(looks.style),plate,badge(derived.badge[0],derived.badge[1]));
 desk.onclick=()=>{
  desk.classList.add('poked');setTimeout(()=>desk.classList.remove('poked'),520);
  onOpen(employee,desk);
 };
 return desk;
}

/* 空工位：招一位新同事。 */
function studioEmptyDesk(onOpen){
 const desk=el('button','studio-desk studio-desk-empty');desk.type='button';
 desk.setAttribute('aria-label','空工位，招一位新同事');
 desk.append(el('span','studio-bubble','工位空着'),studioEmptySvg(),el('span','studio-name','招一位新同事'),badge('虚位以待','gray'));
 desk.onclick=()=>onOpen(desk);
 return desk;
}

/* 待机动作轮换：共享一个 tick，把空闲工位随机切到下一个动作并同步气泡。 */
function studioIdleTick(floor){
 if(!floor||studioReduced())return;
 const now=Date.now();
 for(const desk of floor.querySelectorAll('.studio-desk[data-state="idle"]')){
  if(!desk._idleNext)desk._idleNext=now+12000+Math.random()*8000;
  if(now<desk._idleNext)continue;
  const choices=STUDIO_IDLE_ACTIONS.filter(x=>x!==desk.dataset.idle);
  const next=choices[Math.random()*choices.length|0];
  desk.dataset.idle=next;
  const bubble=desk.querySelector('.studio-bubble');if(bubble)bubble.textContent=STUDIO_IDLE_BUBBLES[next];
  desk._idleNext=now+12000+Math.random()*8000;
 }
}

/*
 * 抽屉外壳：不用 dialog.showModal（#toast 在 top layer 之上会被盖住）。
 * aside[role=dialog] + 半透明遮罩按钮；Esc 与点遮罩关闭。
 */
function studioDrawer(label,{onClose}={}){
 const scrim=el('button','studio-scrim');scrim.type='button';scrim.setAttribute('aria-label','关闭面板');
 const box=el('aside','studio-drawer');box.setAttribute('role','dialog');box.setAttribute('aria-modal','false');box.setAttribute('aria-label',label);
 const keyHandler=event=>{if(event.key==='Escape'){event.stopPropagation();close();}};
 function close(){document.removeEventListener('keydown',keyHandler,true);scrim.remove();box.remove();if(onClose)onClose();}
 scrim.onclick=close;
 document.addEventListener('keydown',keyHandler,true);
 return {box,scrim,close};
}

/*
 * rdPick：≤6 个选项渲染成单选方块，>6 回退 <select>。
 * options:[{value,label,disabled,note,cmds}]；返回 {wrapper,value(),setOptions,onchange}。
 */
let rdPickSeq=0;
function rdPick(label,name,options=[],selected='',opts={}){
 const uid='rdpick-'+name+'-'+(++rdPickSeq);
 const normalize=list=>(list||[]).map(o=>(o!==null&&typeof o==='object')?o:{value:o,label:o});
 let current=normalize(options),sel=selected;const fns=[];
 const wrapper=el('fieldset','rd-field rd-pick');wrapper.append(el('legend','',label));
 const host=el('div','rd-pick-host');wrapper.append(host);
 function value(){const checked=host.querySelector('input:checked');if(checked)return checked.value;const select=host.querySelector('select');return select?select.value:'';}
 function build(){
  host.replaceChildren();
  if(!current.length){host.append(el('p','muted rd-pick-empty','暂无可用选项'));return;}
  if(current.length<=6){
   const list=el('div','rd-pick-list');host.append(list);
   for(const o of current){
    const tile=el('label','rd-pick-tile'+(o.disabled?' disabled':''));
    const input=el('input');input.type='radio';input.name=uid;input.value=studioValue(o.value);
    input.disabled=!!o.disabled;if(opts.required)input.required=true;
    if(studioValue(o.value)===studioValue(sel))input.checked=true;
    input.onchange=()=>fns.forEach(fn=>fn(value()));
    const check=el('span','rd-pick-check');check.setAttribute('aria-hidden','true');check.append(icon('check',11));
    const text=el('span','rd-pick-text');text.append(el('span','rd-pick-label',studioValue(o.label??o.value)));
    if(o.note)text.append(el('small','rd-pick-note',studioValue(o.note)));
    if(Array.isArray(o.cmds)&&o.cmds.length)text.append(el('small','rd-pick-cmd',o.cmds.join('\n')));
    tile.append(input,check,text);list.append(tile);
   }
  }else{
   const select=el('select');select.name=name;if(opts.required)select.required=true;select.setAttribute('aria-label',label);
   for(const o of current){const text=studioValue(o.label??o.value)+(o.disabled&&o.note?'（'+o.note+'）':'');const option=el('option','',text);option.value=studioValue(o.value);option.disabled=!!o.disabled;select.append(option);}
   select.value=studioValue(sel);
   select.onchange=()=>fns.forEach(fn=>fn(value()));
   host.append(select);
  }
 }
 build();
 return {wrapper,value,setOptions(next,nextSelected){current=normalize(next);sel=nextSelected;build();},onchange(fn){if(fn)fns.push(fn);}};
}

/* rdStepper：[−] [number] [+] 单位；control 仍是可手输的 number input。 */
function rdStepper(label,name,value,{min,max,step=1,unit}={}){
 const wrapper=el('div','rd-field rd-stepper-field');
 const caption=el('span','rd-stepper-label',label);caption.id='rd-stepper-label-'+(++rdPickSeq);
 wrapper.append(caption);
 const row=el('span','rd-stepper');
 const input=el('input');input.type='number';input.name=name;input.value=studioValue(value);
 input.setAttribute('aria-labelledby',caption.id);
 if(min!==undefined)input.min=String(min);if(max!==undefined)input.max=String(max);input.step=String(step);
 const nudge=direction=>{
  const base=input.value===''||!Number.isFinite(Number(input.value))?(min!==undefined?min:0):Number(input.value);
  let next=base+direction*step;if(min!==undefined)next=Math.max(min,next);if(max!==undefined)next=Math.min(max,next);
  input.value=String(next);input.dispatchEvent(new Event('change',{bubbles:true}));
 };
 const minus=el('button','rd-step-btn','−');minus.type='button';minus.setAttribute('aria-label',label+' 减少');minus.onclick=()=>nudge(-1);
 const plus=el('button','rd-step-btn','＋');plus.type='button';plus.setAttribute('aria-label',label+' 增加');plus.onclick=()=>nudge(1);
 row.append(minus,input,plus);if(unit)row.append(el('span','rd-step-unit',unit));
 wrapper.append(row);
 return {wrapper,control:input};
}
