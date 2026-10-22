import hashlib
import json

import httpx
import pytest
from test_admin import accounts,login,ORIGIN,basic
from test_http import service,headers,call
from test_workflow import case
from wen_ai_workspace.auth.store import AuthStore
from wen_ai_workspace.ai.jobs import Jobs
from wen_ai_workspace.ai.worker import catalog as ai_catalog
from wen_ai_workspace.clients.catalog import catalog,VERSION


def grant(s,user,projects,shared=False,all_projects=''):
    s.store.set_project_permissions({'role':'admin','username':'qa_admin'},user,'中国旅游集团',projects,shared,all_projects)


def notes(s):
    for path,body in [('项目/finance/故障案例/a.md',case()),('项目/Docking/故障案例/b.md','private docking needle'),('共享知识/common.md','shared needle')]:
        p=s.kb.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(body,encoding='utf-8')


def test_project_acl_read_list_search_ai_and_revoke(accounts):
    s,a,b=accounts;notes(s);grant(s,'qa_viewer',{'finance':'read'})
    company,info,kb=s.tenants.scope('qa_viewer','中国旅游集团')
    assert set(info['projects'].values())=={'finance'}
    assert [r['path'] for r in kb.listing('项目')['entries']]==['项目/finance']
    assert not kb.search('needle')['matches']
    assert all('/finance/' in r['path'] for r in ai_catalog(kb)[0])
    for path in ('项目/Docking/故障案例/b.md','共享知识/common.md','test.md'):
        with pytest.raises(ValueError):kb.raw(path)
    grant(s,'qa_viewer',{'Docking':'read'},True)
    _,_,kb=s.tenants.scope('qa_viewer',company)
    assert kb.search('needle')['matches'] and all('/finance/' not in x['path'] for x in kb.search('Fixture')['matches'])
    restarted=AuthStore(s.store.path.parent,s.store.legacy_file)
    assert set(restarted.company('qa_viewer',company)['permissions'])=={'Docking'}
    grant(s,'qa_viewer',{},False,'read')
    _,_,kb=s.tenants.scope('qa_viewer',company)
    with pytest.raises(ValueError):kb.raw('共享知识/common.md')


@pytest.mark.asyncio
async def test_mcp_key_project_write_intersection_and_revocation(accounts):
    s,a,b=accounts;notes(s);grant(s,'qa_viewer',{'finance':'write','Docking':'read'})
    account={'id':b,'username':'qa_viewer','role':'viewer'}
    key=s.store.create_key(account,'local','write');readonly=s.store.create_key(account,'read','read')
    assert key['token'].encode() not in s.store.path.read_bytes()
    path='项目/finance/故障案例/new.md';body=case().replace('Fixture case','Unique key permission case')
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
            assert (await c.post('/mcp',headers=dict(headers(),Authorization=basic()),json={})).status_code==401
            result=await call(c,'kb_preview_save',{'path':path,'content':body,'knowledge_path':'中国旅游集团'},key['token'])
            receipt=json.loads(result['result']['content'][0]['text'])['preview_id']
            args={'path':path,'content':body,'preview_id':receipt,'knowledge_path':'中国旅游集团'}
            assert (await call(c,'kb_save',args,readonly['token']))['result']['isError']
            grant(s,'qa_viewer',{'finance':'read'})
            assert (await call(c,'kb_save',args,key['token']))['result']['isError']
            grant(s,'qa_viewer',{'finance':'write'})
            assert not (await call(c,'kb_save',args,key['token']))['result'].get('isError')
            s.store.revoke_key(account,key['id'])
            assert (await c.get('/client/connection?knowledge_path=中国旅游集团',headers=headers(key['token']))).status_code==401


@pytest.mark.asyncio
async def test_account_api_permissions_keys_and_filtered_catalog(accounts):
    s,a,b=accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
        r=await login(c);h={'Origin':ORIGIN,'X-CSRF-Token':r.json()['csrf']}
        assert (await c.post('/api/admin/users/projects',headers=h,json={'username':'qa_viewer','company':'中国旅游集团','projects':{'finance':'write'}})).status_code==200
        r=await c.post('/api/admin/keys',headers=h,json={'user_id':b,'name':'client','role':'write'});assert r.status_code==200
        key=r.json();listing=(await c.get('/api/admin/keys?user_id='+str(b))).json()
        assert key['token'] not in json.dumps(listing) and listing['keys'][0]['username']=='qa_viewer'
        await login(c,'qa_viewer');r=await login(c,'qa_viewer');h['X-CSRF-Token']=r.json()['csrf']
        assert (await c.post('/api/admin/users/projects',headers=h,json={})).status_code==403
        assert (await c.get('/api/admin/keys?user_id='+str(a))).status_code==400
        r=await c.get('/client/connection?knowledge_path=中国旅游集团',headers=headers(key['token']))
        assert r.status_code==200 and set(r.json()['projects'].values())=={'finance'}
        assert VERSION in r.json()['workflow'] and '一次明确确认' in r.json()['workflow']
        assert (await c.get('/client/eval/settings',headers=dict(headers(key['token']),**{'X-Knowledge-Path':'%E4%B8%AD%E5%9B%BD%E6%97%85%E6%B8%B8%E9%9B%86%E5%9B%A2'}))).status_code==403


@pytest.mark.asyncio
async def test_key_eval_adapter_cannot_manage_settings_or_create_sessions(accounts):
    from urllib.parse import quote
    s,a,b=accounts
    key=s.store.create_key({'id':a,'username':'qa_admin','role':'admin'},'eval','write')
    h=dict(headers(key['token']),**{'X-Knowledge-Path':quote('中国旅游集团')})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
        r=await c.get('/client/eval/settings',headers=h);assert r.status_code==200 and not r.headers.get('set-cookie')
        config=r.json()
        assert (await c.post('/client/eval/settings',headers=h,json={'provider':'devin'})).status_code==403
        r=await c.post('/client/eval/jobs',headers=h,json={'kind':'ask','question':'isolated eval','expected_config_revision':config['config_revision']})
        assert r.status_code==200,r.text
        assert s.ai_jobs().result('qa_admin',r.json()['job_id'])['source']=='eval'
        task_id=r.json()['job_id']
        assert (await c.get('/client/eval/result?id='+task_id,headers=h)).status_code==200
        ordinary=s.ai_jobs().submit('qa_admin','ask','ordinary chat',access_scope=s.store.access_scope('qa_admin','中国旅游集团'))
        assert (await c.get('/client/eval/result?id='+ordinary['job_id'],headers=h)).status_code==403
        assert (await c.get('/api/admin/session')).json()['user'] is None
        grant(s,'qa_admin',{'finance':'read'})
        assert (await c.get('/client/eval/result?id='+task_id,headers=h)).status_code==403
        grant(s,'qa_admin',{},True,'write')
        with s.ai_jobs().db() as db:db.execute('UPDATE jobs SET access_scope=? WHERE id=?',(json.dumps({'projects':['finance'],'shared_read':False,'unrestricted':False},sort_keys=True,ensure_ascii=False),task_id))
        assert (await c.get('/client/eval/result?id='+task_id,headers=h)).status_code==400
        s.ai_jobs().cancel('qa_admin',ordinary['job_id'])
        s.ai_jobs().delete_conversation('qa_admin',ordinary['conversation_id'])
        assert not s.ai_jobs().conversations('qa_admin')
        assert (await c.get('/api/admin/users',headers=h)).status_code==401
        assert (await c.get('/client/connection?knowledge_path='+quote('中国旅游集团'),headers=dict(h,Host='attacker.example'))).status_code==421
        assert (await c.get('/client/connection?knowledge_path='+quote('中国旅游集团'),headers=dict(h,Origin='https://attacker.example'))).status_code==403


@pytest.mark.asyncio
async def test_disabled_user_still_manageable(accounts):
    s,a,b=accounts;s.store.set_user_enabled({'id':a,'role':'admin','username':'qa_admin'},b,False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
        await login(c)
        assert (await c.get('/api/admin/session')).json()['user']['id']==a
        r=await c.get('/api/admin/users');assert r.status_code==200 and len(r.json()['users'])==2


def test_new_accounts_no_projects_migration_preserves_existing(accounts):
    s,a,b=accounts;uid=s.store.create_user('new_user','Synthetic-password-only-2026','viewer')
    assert not s.store.company('new_user','中国旅游集团')['projects']
    assert s.store.company('qa_admin','中国旅游集团')['all_projects']=='write'
    grant(s,'qa_viewer',{'finance':'read'})
    with s.store.db() as db:db.execute('DELETE FROM company_migrations WHERE id=2')
    migrated=AuthStore(s.store.path.parent,s.store.legacy_file)
    assert migrated.company('qa_viewer','中国旅游集团')['all_projects']=='read'


def test_shared_acl_marker_reserved_and_mapping_edit_preserves_grants(accounts):
    s,a,b=accounts
    for mapping in ({'alias':'@shared'},{'@shared':'finance'}):
        with pytest.raises(ValueError,match='保留'):s.store.configure_company('qa_admin','中国旅游集团',mapping)
    grant(s,'qa_admin',{'finance':'read'})
    mapping=s.store.companies()[0]['projects'];s.store.configure_company('qa_admin','中国旅游集团',mapping)
    assert s.store.company('qa_admin','中国旅游集团')['restricted']


def test_ai_history_hidden_after_project_change(accounts,tmp_path):
    s,_,_=accounts;jobs=Jobs(tmp_path/'queue');grant(s,'qa_viewer',{'finance':'read'})
    old=s.store.access_scope('qa_viewer','中国旅游集团')
    task=jobs.submit('qa_viewer','ask','test',access_scope=old)
    jobs.authorize_scope('qa_viewer','中国旅游集团',old,task['job_id'])
    grant(s,'qa_viewer',{'Docking':'read'})
    new=s.store.access_scope('qa_viewer','中国旅游集团')
    with pytest.raises(ValueError):jobs.authorize_scope('qa_viewer','中国旅游集团',new,task['job_id'])
    with pytest.raises(ValueError):jobs.submit('qa_viewer','ask','next',conversation_id=task['conversation_id'],access_scope=new)


def test_full_permission_account_can_continue_legacy_chat(accounts,tmp_path):
    s,_,_=accounts;jobs=Jobs(tmp_path/'queue')
    task=jobs.submit('qa_admin','ask','legacy question')
    claimed=jobs.claim();jobs.finish(claimed['id'],result={'markdown':'legacy answer'},claim_token=claimed['claim_token'])
    scope=s.store.access_scope('qa_admin','中国旅游集团')
    jobs.authorize_scope('qa_admin','中国旅游集团',scope,task['job_id'])
    next_task=jobs.submit('qa_admin','ask','continue',conversation_id=task['conversation_id'],access_scope=scope)
    row=jobs.claim();assert row['id']==next_task['job_id'] and 'legacy answer' in row['context']


def test_installer_rejects_basic_and_keeps_personal_rules():
    from wen_ai_workspace.clients.install import key_auth,managed
    with pytest.raises(ValueError):key_auth(basic())
    data=catalog(ORIGIN,'中国旅游集团',{'finance':'finance'})
    original='个人偏好：回答简洁。\n'
    assert managed(original,data['workflow']).startswith(original)
    assert 'Bearer Key' in data['workflow'] and all('先检索，再排查' in r for r in data['rules'].values())
