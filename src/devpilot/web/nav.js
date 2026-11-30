'use strict';
// 双层智能导航：分类轨道 + 功能面板 + 全局搜索 + 收藏/最近。
// 菜单注册表（NAV_CATEGORIES / NAV_ITEMS）定义在 app.js，权限过滤沿用 allowedViews() 与角色规则。
const NAV_FAVORITE_LIMIT=5,NAV_RECENT_LIMIT=8;
let navStore=null,navRailCat='',navPopQuery=window.matchMedia('(max-width:1100px)');

function navScope(){const u=session?.user;if(!u)return '';return 'devpilot-nav-v1:'+u.username+':'+(u.role==='admin'?'_platform':(u.company||currentCompany||'platform'));}
function navLoad(){navStore=null;if(!session)return;try{const raw=JSON.parse(storageGet(localStorage,navScope())||'null');if(raw&&typeof raw==='object')navStore=raw;}catch(e){}navStore=navStore||{};navStore.favorites=Array.isArray(navStore.favorites)?navStore.favorites.filter(x=>typeof x==='string'):[];navStore.recents=Array.isArray(navStore.recents)?navStore.recents.filter(x=>typeof x==='string'):[];navStore.collapsed=!!navStore.collapsed;navStore.cat=typeof navStore.cat==='string'?navStore.cat:'';}
function navSave(){if(!navStore||!navScope())return;try{storageSet(localStorage,navScope(),JSON.stringify(navStore));}catch(e){}}
function navItems(){const allowed=allowedViews();return NAV_ITEMS.filter(i=>i.view?allowed.includes(i.view):(i.roles||[]).includes(session.user.role));}
function navCatOf(view){if(view==='rd'||view==='rd-settings')return 'create';const item=navItems().find(i=>i.view===view);return item?item.cat:'';}
function navCatLabel(id){return NAV_CATEGORIES.find(c=>c.id===id)?.label||'';}
function navItemUrl(item){return item.view?'':item.href(currentCompany);}
function navGo(item){if(item.view)navigate(item.view);else location.assign(navItemUrl(item));}

function navReset(){navStore=null;navRailCat='';document.body.classList.remove('nav-pop','nav-collapsed');for(const id of['#nav-rail','#nav-list','#nav-quick','#rail-bottom']){const n=$(id);if(n)n.replaceChildren();}}

function navActiveCat(){
 const items=navItems();
 const cur=navCatOf(currentView);
 if(cur)return cur;
 if(navStore?.cat&&items.some(i=>i.cat===navStore.cat))return navStore.cat;
 return NAV_CATEGORIES.find(c=>items.some(i=>i.cat===c.id))?.id||'';
}

function navBuild(){
 if(!session)return;
 navLoad();
 const rail=$('#nav-rail');if(!rail)return;
 rail.replaceChildren();
 for(const cat of NAV_CATEGORIES){
  if(!navItems().some(i=>i.cat===cat.id))continue;
  const b=el('button','rail-item');
  b.type='button';b.dataset.cat=cat.id;b.title=cat.label;b.setAttribute('aria-label',cat.label);
  b.append(icon(cat.icon,20),el('span','rail-label',cat.short));
  b.onclick=()=>navCatClick(cat.id);
  rail.append(b);
 }
 const rb=$('#rail-bottom');rb.replaceChildren();
 const user=el('button','rail-user');user.type='button';user.dataset.view='settings';
 user.title='账号设置 · '+session.user.username;user.setAttribute('aria-label','账号设置');
 user.append(el('span','rail-avatar',session.user.username.slice(0,1).toUpperCase()));
 user.onclick=()=>navigate('settings');
 rb.append(user);
 const collapse=el('button','rail-collapse');collapse.type='button';
 collapse.setAttribute('aria-label','收起或展开功能面板');collapse.title='收起或展开功能面板';
 collapse.append(icon('panel',18));collapse.onclick=navTogglePanel;
 rb.append(collapse);
 const kbd=$('#nav-search kbd');if(kbd)kbd.textContent=/Mac|iPhone|iPad/.test(navigator.platform||'')?'⌘ K':'Ctrl K';
 navRailCat='';
 navApplyCollapsed();navRenderPanel();navSyncRail();
}

function navCatClick(cat){
 if(navPopQuery.matches){
  if(document.body.classList.contains('nav-pop')&&navRailCat===cat){document.body.classList.remove('nav-pop');return;}
  document.body.classList.add('nav-pop');navSetCat(cat);return;
 }
 if(navStore?.collapsed){navStore.collapsed=false;navSave();navApplyCollapsed();}
 navSetCat(cat);
}
function navSetCat(cat){navRailCat=cat;if(navStore){navStore.cat=cat;navSave();}navRenderPanel();navSyncRail();}

function navTogglePanel(){
 if(navPopQuery.matches){document.body.classList.toggle('nav-pop');return;}
 if(!navStore)return;
 navStore.collapsed=!navStore.collapsed;navSave();navApplyCollapsed();
}
function navApplyCollapsed(){document.body.classList.toggle('nav-collapsed',!!navStore?.collapsed);}
function navSyncRail(){const rail=$('#nav-rail');if(!rail)return;rail.querySelectorAll('.rail-item').forEach(b=>{b.classList.toggle('active',b.dataset.cat===navRailCat);if(b.dataset.cat===navRailCat)b.setAttribute('aria-current','true');else b.removeAttribute('aria-current');});}

function navRenderPanel(){
 if(!session)return;
 const cat=navRailCat||navActiveCat();navRailCat=cat;
 const title=$('#nav-panel-title');if(title)title.textContent=navCatLabel(cat)||'工作空间';
 const list=$('#nav-list');if(!list)return;
 list.replaceChildren();
 for(const item of navItems().filter(i=>i.cat===cat)){
  const row=el('div','nav-item');
  if(item.view)row.dataset.view=item.view;
  const main=item.view?el('button','nav-item-main'):el('a','nav-item-main');
  main.title=item.label;
  if(item.view){main.type='button';main.onclick=()=>navGo(item);}else main.href=navItemUrl(item);
  main.append(icon(item.icon||'file',18),el('span','nav-item-label',item.label));
  if(!item.view)main.append(badge('页面','gray'));
  row.append(main);
  if(item.fav!==false){
   const fav=el('button','fav-btn');fav.type='button';
   const on=navStore?.favorites.includes(item.id);
   fav.classList.toggle('fav-on',!!on);
   fav.title=on?'取消收藏':'加入常用';fav.setAttribute('aria-label',(on?'取消收藏 ':'收藏 ')+item.label);
   fav.append(icon('star',14));
   fav.onclick=e=>{e.stopPropagation();navToggleFav(item.id);};
   row.append(fav);
  }
  list.append(row);
 }
 if(!list.children.length)list.append(el('p','empty','此分类暂无可用功能。'));
 navRenderQuick();
}

function navRenderQuick(){
 const quick=$('#nav-quick');if(!quick)return;
 quick.replaceChildren();
 if(!navStore)return;
 const allowed=navItems();
 const pick=id=>{const item=NAV_ITEMS.find(i=>i.id===id);return item&&allowed.includes(item)?item:null;};
 const favs=navStore.favorites.map(pick).filter(Boolean);
 const recents=navStore.recents.map(pick).filter(Boolean);
 if(!favs.length&&!recents.length){quick.hidden=true;return;}
 quick.hidden=false;
 if(favs.length){quick.append(el('div','nav-quick-label','常用'));const row=el('div','nav-quick-row');favs.forEach(i=>row.append(navChip(i,'star')));quick.append(row);}
 if(recents.length){quick.append(el('div','nav-quick-label','最近'));const row=el('div','nav-quick-row');recents.forEach(i=>row.append(navChip(i,'clock')));quick.append(row);}
}
function navChip(item,sym){const b=el('button','nav-chip');b.type='button';b.title=item.label;b.append(icon(sym,13),el('span','',item.label));b.onclick=()=>navGo(item);return b;}

function navToggleFav(id){
 if(!navStore)return;
 const item=NAV_ITEMS.find(i=>i.id===id);
 if(!item||!navItems().includes(item))return;
 if(navStore.favorites.includes(id)){navStore.favorites=navStore.favorites.filter(x=>x!==id);}
 else{
  if(navStore.favorites.length>=NAV_FAVORITE_LIMIT){toast('最多收藏 '+NAV_FAVORITE_LIMIT+' 个常用功能');return;}
  navStore.favorites=[...navStore.favorites,id];
 }
 navSave();navRenderPanel();
}

function navOnNavigate(view){
 if(!navStore)return;
 const cat=navCatOf(view);
 if(cat&&cat!==navRailCat){navRailCat=cat;navStore.cat=cat;navSave();navRenderPanel();}
 navSyncRail();
 navStore.recents=[view,...navStore.recents.filter(v=>v!==view&&NAV_VIEWS.has(v))].slice(0,NAV_RECENT_LIMIT);
 navSave();navRenderQuick();
 document.body.classList.remove('nav-pop');
}
function navOnCompanyChange(){navRenderPanel();navSyncRail();}

/* ---------- 全局命令搜索（Ctrl+K） ---------- */
let palIdx=0,palItems=[],palOpener=null;
function navPaletteOpen(){
 if(!session)return;
 palOpener=document.activeElement;
 const input=$('#palette-input');input.value='';
 navPalRender('');
 $('#nav-palette').showModal();
 input.focus();
}
function navPalRender(q){
 const needle=q.trim().toLowerCase();
 palItems=navItems().filter(i=>{
  const hay=[i.label,navCatLabel(i.cat),...(i.kw||[])].join(' ').toLowerCase();
  return !needle||hay.includes(needle);
 });
 palIdx=0;
 const list=$('#palette-list');list.replaceChildren();
 if(!palItems.length){list.append(el('div','palette-empty','没有匹配的功能，换个关键词试试'));return;}
 palItems.forEach((item,idx)=>{
  const row=el('button','palette-item');row.type='button';row.setAttribute('role','option');
  row.append(icon(item.icon||'file',17),el('span','palette-label',item.label));
  row.append(el('span','palette-cat',item.view?(navCatLabel(item.cat)||'账号'):'独立页面'));
  row.onmouseenter=()=>{palIdx=idx;navPalPaint();};
  row.onclick=()=>{navPalClose();navGo(item);};
  list.append(row);
 });
 navPalPaint();
}
function navPalPaint(){
 const list=$('#palette-list');
 [...list.children].forEach((n,i)=>{n.classList.toggle('active',i===palIdx);if(i===palIdx)n.setAttribute('aria-selected','true');else n.removeAttribute('aria-selected');});
 list.children[palIdx]?.scrollIntoView({block:'nearest'});
}
function navPalClose(){const d=$('#nav-palette');if(d.open)d.close();}

/* ---------- 绑定与全局监听 ---------- */
(function(){
 const search=$('#nav-search');if(search)search.onclick=navPaletteOpen;
 const collapse=$('#nav-collapse');if(collapse)collapse.onclick=navTogglePanel;
 const input=$('#palette-input');
 input.addEventListener('input',e=>navPalRender(e.target.value));
 input.addEventListener('keydown',e=>{
  if(e.isComposing||e.keyCode===229)return;
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();palIdx=Math.max(0,Math.min(palItems.length-1,palIdx+(e.key==='ArrowDown'?1:-1)));navPalPaint();}
  else if(e.key==='Enter'){e.preventDefault();const item=palItems[palIdx];if(item){navPalClose();navGo(item);}}
 });
 $('#nav-palette').addEventListener('close',()=>{(palOpener&&palOpener.isConnected?palOpener:$('#nav-search'))?.focus();palOpener=null;});
 const backdrop=$('#nav-backdrop');
 if(backdrop)backdrop.addEventListener('click',()=>document.body.classList.remove('nav-pop'));
 document.addEventListener('keydown',e=>{
  if((e.ctrlKey||e.metaKey)&&!e.isComposing&&e.key.toLowerCase()==='k'){
   if(!session||document.querySelector('dialog[open]'))return;
   e.preventDefault();navPaletteOpen();
   return;
  }
  if(e.key==='Escape'&&document.body.classList.contains('nav-pop'))document.body.classList.remove('nav-pop');
 });
 window.addEventListener('popstate',()=>{
  if(!session)return;
  const v=new URLSearchParams(location.search).get('view');
  if(!v){return;}
  if(!allowedViews().includes(v)){navigate(currentView,{mode:'replace'});return;}
  if(!skillMayLeave()){history.pushState(null,'',navLastUrl);return;}
  navigate(v,{mode:'pop'});
 });
 navPopQuery.addEventListener('change',()=>document.body.classList.remove('nav-pop'));
})();
