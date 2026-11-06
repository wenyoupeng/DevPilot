'use strict';
async function renderVideos(root){
 const valid=contentGuard(root);let selected=null,state='pending',data;
 const toolbar=el('div','video-toolbar'),body=el('div');root.append(toolbar,body);
 async function load(){data=await api('videos/list');if(valid())draw();}
 function draw(){
  toolbar.replaceChildren();body.replaceChildren();
  if(selected===null){
   toolbar.append(button('新建账号或平台',()=>edit(), 'primary'));
   const grid=el('div','video-grid');
   for(const f of [{id:'',name:'未分类'},...data.folders]){
    const box=el('section','video-folder'),open=button('',()=>{selected=f.id;draw();},'video-folder-open');
    const count=data.videos.filter(v=>v.folder===f.id);
    open.append(el('span','video-folder-icon','▶'),el('strong','',f.name),el('small','muted',`${count.filter(v=>v.status==='pending').length} 待发布 · ${count.filter(v=>v.status==='published').length} 已发布`));box.append(open);
    if(f.id)box.append(button('重命名',()=>edit(f),'text-button'));grid.append(box);
   }body.append(grid);return;
  }
  const folder=data.folders.find(f=>f.id===selected),title=folder?.name||'未分类';
  toolbar.append(button('返回卡片',()=>{selected=null;draw();}),el('h2','',title));
  const file=el('input');file.type='file';file.accept='.mp4,.mov,.webm,.mkv,.m4v,.avi,video/*';file.hidden=true;
  file.onchange=async()=>{const f=file.files[0];if(!f)return;try{toast('正在上传，请保持页面打开');const res=await fetch('/api/admin/videos/upload?'+new URLSearchParams({folder:selected,name:f.name}),{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':session.csrf,'Content-Type':'application/octet-stream'},body:f});const result=await res.json();if(!res.ok)throw Error(result.error||'上传失败');await load();toast('视频已保存');}catch(e){toast(e.message);}finally{file.value='';}};
  toolbar.append(file,button('上传原视频',()=>file.click(),'primary'));
  const tabs=el('div','video-tabs');for(const [key,label] of [['pending','待发布'],['published','已发布']]){const b=button(label,()=>{state=key;draw();},state===key?'primary':'secondary');tabs.append(b);}body.append(tabs);
  const list=data.videos.filter(v=>v.folder===selected&&v.status===state),grid=el('div','video-items');
  if(!list.length)body.append(el('p','empty','这里还没有视频，上传后会保留原文件。'));
  for(const v of list){const item=el('section','video-item'),preview=el('video');preview.controls=true;preview.preload='metadata';preview.src='/api/admin/videos/file?'+new URLSearchParams({id:v.id,preview:'1'});item.append(preview,el('strong','video-name',v.name),el('small','muted',(v.size/1048576).toFixed(1)+' MB · '+timeText(v.created)));
   const actions=el('div','video-actions'),link=el('a','secondary','下载原文件');link.href='/api/admin/videos/file?'+new URLSearchParams({id:v.id});link.download=v.name;actions.append(link,button(state==='pending'?'标记已发布':'移回待发布',async()=>{await api('videos/update',{id:v.id,folder:v.folder,status:state==='pending'?'published':'pending'});await load();}));
   const move=el('select');move.setAttribute('aria-label','移动到卡片');for(const f of [{id:'',name:'未分类'},...data.folders]){const o=el('option','',f.name);o.value=f.id;move.append(o);}move.value=v.folder;move.onchange=async()=>{try{await api('videos/update',{id:v.id,folder:move.value,status:v.status});await load();}catch(e){toast(e.message);}};actions.append(move);item.append(actions);grid.append(item);
  }body.append(grid);
 }
 function edit(f){contentEditor(f?'重命名卡片':'新建账号或平台',form=>{const input=contentField(form,'卡片名称','name',f?.name||'');input.required=true;input.maxLength=80;return()=>({id:f?.id,name:input.value});},async value=>{await api('videos/folder',value);await load();});}
 await load();
}
