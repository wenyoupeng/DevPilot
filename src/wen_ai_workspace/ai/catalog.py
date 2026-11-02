"""Read-only model discovery while the inference worker is idle; no prompt turns."""
import json
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import subprocess
import tempfile
import time
import httpx
from wen_ai_workspace.ai.providers import RPC


def bounded_cli(command, env, folder, timeout=25, limit=2*1024*1024):
    proc=subprocess.Popen(command,env=env,cwd=folder,stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    deadline=time.monotonic()+timeout;output=bytearray();total=0
    try:
        with selectors.DefaultSelector() as selector:
            for stream in (proc.stdout,proc.stderr):selector.register(stream,selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic()>deadline:raise ValueError('目录读取超时')
                for key,_ in selector.select(min(0.2,max(0,deadline-time.monotonic()))):
                    chunk=os.read(key.fileobj.fileno(),65536)
                    if not chunk:selector.unregister(key.fileobj);continue
                    total+=len(chunk)
                    if total>limit:raise ValueError('目录体积超限')
                    if key.fileobj is proc.stdout:output.extend(chunk)
        if proc.wait(timeout=max(0.01,deadline-time.monotonic())):raise ValueError('目录获取失败')
        return bytes(output)
    finally:
        try:os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        proc.wait(timeout=5);proc.stdout.close();proc.stderr.close()


def devin_models(root):
    executable=os.environ.get('KB_DEVIN_BINARY','/home/agentops/.local/share/devin/cli/_versions/3000.11.92/bin/devin')
    with tempfile.TemporaryDirectory(prefix='catalog-devin-',dir=root) as folder:
        data=Path(folder)/'data';home=data/'devin';home.mkdir(mode=0o700,parents=True)
        credential=Path(os.environ['HOME'])/'.local/share/devin/credentials.toml'
        if credential.is_file():
            target=home/'credentials.toml';shutil.copyfile(credential,target);target.chmod(0o600)
        env={'HOME':folder,'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','TMPDIR':folder,
             'XDG_DATA_HOME':str(data),'HTTPS_PROXY':'http://127.0.0.1:17890',
             'HTTP_PROXY':'http://127.0.0.1:17890','NO_PROXY':'localhost,127.0.0.1'}
        for name in ('CONFIG','CACHE','STATE'):env['XDG_'+name+'_HOME']=str(Path(folder)/name.lower())
        value=json.loads(bounded_cli([executable,'models','list','--format','json'],env,folder))
        return model_rows([v for f in value.get('families',[]) for v in f.get('variants',[])],'model_uid','label')


def model_rows(items, id_key='id', label_key='name', pattern='[a-z0-9][a-z0-9._-]{0,79}'):
    result={}
    for row in items:
        if not isinstance(row,dict):continue
        ident=row.get(id_key)
        if isinstance(ident,str) and re.fullmatch(pattern,ident):
            result[ident]={'id':ident,'name':str(row.get(label_key) or ident)[:120]}
        if len(result)>=1000:break
    return list(result.values())


def codex_models(root, binary):
    with tempfile.TemporaryDirectory(prefix='catalog-',dir=root) as folder:
        home=Path(folder)/'codex';home.mkdir(mode=0o700)
        source=Path(os.environ.get('CODEX_HOME',os.environ['HOME']+'/.codex'))/'auth.json'
        original=None
        if source.is_file():
            original=source.read_bytes();(home/'auth.json').write_bytes(original);(home/'auth.json').chmod(0o600)
        env={'HOME':os.environ['HOME'],'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','CODEX_HOME':str(home),
             'HTTPS_PROXY':'http://127.0.0.1:17890','HTTP_PROXY':'http://127.0.0.1:17890','NO_PROXY':'localhost,127.0.0.1'}
        rpc=RPC([binary,'app-server'],env,folder,lambda:False,time.monotonic()+25)
        try:
            rpc.request('initialize',{'clientInfo':{'name':'wen-model-catalog','version':'0.2.0'},'capabilities':{}})
            rpc.send({'jsonrpc':'2.0','method':'initialized','params':{}})
            rows=[];cursor=None
            for _ in range(5):
                response=rpc.request('model/list',{'limit':100,'cursor':cursor})
                if not isinstance(response,dict):raise ValueError('无效模型目录')
                rows.extend(response.get('data') or [])
                cursor=response.get('nextCursor')
                if not cursor:break
            return model_rows(rows,'id','displayName')
        finally:
            rpc.close()
            refreshed=home/'auth.json'
            if original is not None and refreshed.is_file() and not refreshed.is_symlink() and refreshed.stat().st_size<65536 and source.read_bytes()==original:
                value=refreshed.read_bytes()
                if value!=original and isinstance(json.loads(value),dict):
                    fd,dest=tempfile.mkstemp(prefix='.catalog-auth-',dir=source.parent)
                    with os.fdopen(fd,'wb') as stream:stream.write(value)
                    os.chmod(dest,0o600);os.replace(dest,source)


def refresh_models(jobs, root, binary,company='中国旅游集团'):
    for provider in ('codex','devin','deepseek','zhipu'):
        try:
            source='official_cli'
            if provider=='codex':
                models=codex_models(root,binary)
            elif provider=='devin':
                models=devin_models(root)
            elif provider=='zhipu':
                from wen_ai_workspace.ai.zhipu import documented_models
                models=documented_models();source='official_docs'
            else:
                source='official_api'
                config=jobs.settings(company=company)
                if not config['deepseek_key_configured']:
                    jobs.save_models(provider,{'models':[],'error':'请先保存 API Key，再刷新模型目录'},company);continue
                key=jobs.api_key(config['deepseek_credential_revision'],company)
                deadline=time.monotonic()+25
                with httpx.Client(trust_env=False,follow_redirects=False,timeout=10) as client:
                    with client.stream('GET','https://api.deepseek.com/models',headers={'Authorization':'Bearer '+key}) as response:
                        if response.status_code!=200:raise ValueError('目录获取失败')
                        raw=b''
                        for chunk in response.iter_bytes():
                            if time.monotonic()>deadline:raise ValueError('目录读取超时')
                            raw+=chunk
                            if len(raw)>1024*1024:raise ValueError('目录体积超限')
                models=model_rows(json.loads(raw).get('data',[]))
            if not models:raise ValueError('目录为空')
            jobs.save_models(provider,{'models':models,'error':None,'source':source},company)
        except (ValueError,OSError,KeyError,TypeError,AttributeError,subprocess.TimeoutExpired,httpx.HTTPError):
            old=jobs.models(company).get(provider,{})
            jobs.save_models(provider,{'models':old.get('models',[]),'error':'模型目录刷新失败；已保留上次目录，可填写模型标识后重试','source':old.get('source')},company)
