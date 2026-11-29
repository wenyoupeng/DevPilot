import argparse
import json
from pathlib import Path

import httpx
import pytest
from test_admin import accounts as accounts,ORIGIN,login
from test_http import service as service,headers
from wen_ai_workspace.ai.jobs import Jobs
from wen_ai_workspace.clients.catalog import catalog


def personal(s):
    s.store.configure_company('qa_platform','个人项目',{})
    root=s.kb.root.parent/'个人项目';root.mkdir();(root/'00-知识库首页.md').write_text('personal only')
    (s.inbox.root/'个人项目').mkdir()
    return root


@pytest.mark.asyncio
async def test_company_endpoint_key_and_parameter_binding(accounts):
    s,a,b=accounts;personal(s)
    owner={'id':a,'username':'qa_admin','role':'admin'}
    old=s.store.create_key(owner,'original');pid=s.store.create_user('personal_owner','Synthetic-QA-password-2026','owner','个人项目',s.store.identity(1));new=s.store.create_key(s.store.identity(pid),'personal','个人项目')
    ident=s.store.company_id('个人项目');endpoint='/mcp/'+ident
    request={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'kb_read','arguments':{'path':'00-知识库首页.md'}}}
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
            r=await c.post(endpoint,headers=headers(new['token']),json=request)
            assert r.status_code==200 and not r.json()['result'].get('isError'),r.text
            assert (await c.post(endpoint,headers=headers(old['token']),json=request)).status_code==403
            common=await c.post('/mcp',headers=headers(new['token']),json=request)
            assert common.status_code==200 and not common.json()['result'].get('isError')
            assert 'personal only' in common.text
            request['params']['arguments']['knowledge_path']='示例组织'
            r=await c.post(endpoint,headers=headers(new['token']),json=request);assert r.json()['result']['isError']
            r=await c.get('/client/connection?knowledge_path=示例组织',headers=headers(new['token']));assert r.status_code==403
            await login(c,'qa_viewer')
            assert [r['name'] for r in (await c.get('/api/admin/companies')).json()['companies']]==['示例组织']
            assert (await c.get('/api/admin/overview',headers={'X-Knowledge-Path':'%E4%B8%AA%E4%BA%BA%E9%A1%B9%E7%9B%AE'})).status_code==403


def test_company_models_secrets_and_revision_independent(tmp_path,monkeypatch):
    from cryptography.fernet import Fernet
    master=tmp_path/'master';master.write_bytes(Fernet.generate_key());master.chmod(0o600);monkeypatch.setenv('KB_AI_KEY_FILE',str(master))
    q=Jobs(tmp_path/'queue');company='个人项目'
    original=q.settings({'provider':'deepseek','deepseek_api_key':'synthetic-company-one-key'})
    assert not q.settings(company=company)['configured'] and not q.settings(company=company)['deepseek_key_configured']
    with pytest.raises(ValueError,match='配置当前公司'):q.submit('alice','ask','test',company=company)
    other=q.settings({'provider':'magpie','magpie_model':'personal-model','magpie_api_key':'k'},company)
    assert other['config_revision']!=original['config_revision']
    with pytest.raises(ValueError):q.api_key(original['credential_revision'],company)
    assert q.api_key(original['credential_revision'])=='synthetic-company-one-key'
    q.settings({'provider':'deepseek','deepseek_api_key':'synthetic-company-two-key'},company)
    q.settings({'provider':'magpie','magpie_api_key':'k','clear_deepseek_key':True},company)
    restarted=Jobs(tmp_path/'queue')
    assert not restarted.settings(company=company)['deepseek_key_configured']
    assert restarted.settings()['deepseek_key_configured']
    q.save_models('deepseek',{'models':[{'id':'original'}]})
    assert not q.models(company)
    q.request_models(company);assert q.take_model_request()==company and not q.take_model_request()


def test_two_client_profiles_coexist(tmp_path,monkeypatch,win_registry):
    import tomllib
    from wen_ai_workspace.clients import install
    home=tmp_path/'home';home.mkdir();app=tmp_path/'app';app.mkdir()
    monkeypatch.setattr(Path,'home',staticmethod(lambda:home));monkeypatch.setenv('APPDATA',str(app))
    for name in ('CODEX_HOME','WEN_KB_CLIENT'):monkeypatch.delenv(name,raising=False)
    monkeypatch.setattr(install.shutil,'which',lambda _:None)
    for company in ('示例组织','个人项目'):
        install.configure(argparse.Namespace(repo=None,company=company,replace_legacy=False),catalog(ORIGIN,company,{}))
    data=json.loads((app/'WenKnowledge/client.json').read_text(encoding='utf-8'))
    assert set(data['profiles'])=={'示例组织','个人项目'}
    assert len({r['credential_env'] for r in data['profiles'].values()})==2
    cfg=tomllib.loads((home/'.codex/config.toml').read_text());assert len(cfg['mcp_servers'])==2
    assert len(json.loads((home/'.cursor/mcp.json').read_text())['mcpServers'])==2


def test_root_storage_registry_does_not_fall_back_other_company(tmp_path,monkeypatch):
    from wen_ai_workspace.knowledge.storage import repositories
    path=tmp_path/'storage.json';data={'示例组织':{'repo':'/opt/agent-kb/wen-knowledge-base'},'个人项目':{'repo':'/opt/agent-kb/personal-knowledge-base'}};path.write_text(json.dumps(data));path.chmod(0o644)
    monkeypatch.setenv('KB_STORAGE_FILE',str(path));assert set(repositories())=={'示例组织','个人项目'}
    for invalid in ('/tmp/arbitrary','/opt/agent-kb/other-private-repo'):
        data['个人项目']['repo']=invalid;path.write_text(json.dumps(data))
        with pytest.raises(ValueError):repositories()
    path.write_text(json.dumps({'个人项目':{'repo':'/opt/agent-kb/personal-knowledge-base'}}))
    with pytest.raises(ValueError):repositories()


def test_personal_sync_rejects_foreign_namespace(tmp_path):
    import subprocess
    from wen_ai_workspace.sync.engine import check_namespace,SyncError
    subprocess.run(['git','init',str(tmp_path)],check=True,capture_output=True)
    (tmp_path/'个人项目').mkdir();(tmp_path/'个人项目/a.md').write_text('personal')
    check_namespace(tmp_path,'个人项目')
    (tmp_path/'示例组织').mkdir();(tmp_path/'示例组织/a.md').write_text('work')
    with pytest.raises(SyncError):check_namespace(tmp_path,'个人项目')


def test_legacy_key_migrates_only_to_original_company(accounts):
    from wen_ai_workspace.auth.store import AuthStore
    s,a,b=accounts;key=s.store.create_key({'id':a,'username':'qa_admin','role':'admin'},'legacy')
    with s.store.db() as db:db.execute('ALTER TABLE api_keys DROP COLUMN company')
    restarted=AuthStore(s.store.path.parent,s.store.legacy_file)
    assert restarted.bearer(key['token'])['company']=='示例组织'


def test_personal_repository_first_push_and_repeat(tmp_path,monkeypatch):
    import subprocess
    from wen_ai_workspace.sync import engine
    remote=tmp_path/'remote.git';repo=tmp_path/'personal';state=tmp_path/'state';state.mkdir()
    def command(*args):
        return subprocess.run(['git',*map(str,args)],check=True,capture_output=True).stdout.decode().strip()
    command('init','--bare','--initial-branch=main',remote)
    command('init','--initial-branch=main',repo)
    command('-C',repo,'config','user.name','Synthetic QA')
    command('-C',repo,'config','user.email','qa@example.invalid')
    command('-C',repo,'remote','add','origin',remote)
    (repo/'个人项目').mkdir();(repo/'个人项目/00-知识库首页.md').write_text('# 个人项目',encoding='utf-8')
    real=engine.git
    def routed(path,*args,**kwargs):
        if args[:2]==('remote','get-url'):
            return subprocess.CompletedProcess(args,0,b'git@gitee-wen-kb:example/personal-knowledge-base.git\n',b'')
        return real(path,*args,**kwargs)
    monkeypatch.setattr(engine,'git',routed)
    head=engine.synchronize(repo.resolve(),'main',state,'personal',expected_repository='personal-knowledge-base',namespace='个人项目')
    assert command('--git-dir',remote,'rev-parse','main')==head
    assert engine.synchronize(repo.resolve(),'main',state,'personal',expected_repository='personal-knowledge-base',namespace='个人项目')==head
    assert not (repo/'示例组织').exists()
