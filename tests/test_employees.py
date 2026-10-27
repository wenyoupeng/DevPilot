import asyncio
import json
import sys
import os
from pathlib import Path

import httpx
import pytest

posix = pytest.mark.skipif(os.name != 'posix', reason='server runtime requires POSIX filesystem APIs')

from test_admin import accounts, ORIGIN, login
from test_http import service
from wen_ai_workspace.employees.boss import EndpointPolicy, SitePolicy, Boss, Verification
from wen_ai_workspace.employees.report import build, clean_row, matches, salary
from wen_ai_workspace.employees.store import Tasks, parameters
from wen_ai_workspace.employees.worker import run


def params(**kwargs):return parameters(dict(keyword='AI Agent开发',**kwargs))


def test_params_and_salary():
    assert params()['limit']==20 and params()['city']=='101010100'
    for invalid in ({'limit':True},{'limit':51},{'city':'http://localhost'},{'salary_min':30,'salary_max':10},{'degree':'<script>'}):
        with pytest.raises(ValueError):params(**invalid)
    assert salary('15-25K·14薪')==(15,25)
    assert salary('200-300元/天') is None and salary('30-50万/年') is None
    row={'jobDegree':'大专','jobExperience':'1-3年','salaryDesc':'15-25K'}
    assert matches(row,params(degree='大专',salary_min=15,salary_max=30))
    assert not matches(row,params(degree='本科'))


def test_salary_floor_rule():
    # 规则：薪资下限 >= 配置的 salary_min（单位 K），0 表示不限
    def job(desc):return {'jobDegree':'本科','jobExperience':'3-5年','salaryDesc':desc}
    rule=params(salary_min=17)
    assert matches(job('17-25K'),rule)          # 下限正好 17：匹配
    assert matches(job('20-30K·14薪'),rule)     # 下限 20：匹配
    assert not matches(job('15-25K'),rule)      # 下限 15 < 17：不匹配（旧逻辑会放行）
    assert not matches(job('12-18K'),rule)      # 上限过 17 但下限不够：不匹配（旧逻辑会放行）
    assert not matches(job('面议'),rule)         # 解析不出数字：不匹配
    assert matches(job('12-18K'),params(salary_min=0))  # 0 = 不限


def test_report_whitelist_dedup_identity_and_diff():
    row={'jobName':'AI Agent开发','brandName':'Synthetic','salaryDesc':'15-25K','jobDegree':'大专','jobExperience':'1-3年','skills':['Python'],
        'securityId':'temporary-search-secret','lid':'temporary-id','recruiter':'private-person'}
    clean=clean_row(row,'分析需求。开发接口。完成验证。',1)
    report=build([clean],params(),[])
    assert report['daily_diff']['new_ids']==[clean['case_id']]
    assert 'temporary-search-secret' not in json.dumps(report) and 'recruiter' not in clean
    assert '分析需求' in report['report'] and '15-25K' in report['report']
    assert not build([clean],params(),[clean])['daily_diff']['new_ids']
    assert not build([clean],params())['daily_diff']['baseline_available']




def test_task_idempotency_cancel_and_ownership(tmp_path):
    t=Tasks(tmp_path/'queue');body={'keyword':'test','request_id':'synthetic-1234'}
    a=t.submit('个人项目','alice',body)
    assert t.submit('个人项目','alice',body)['id']==a['id']
    with pytest.raises(ValueError):t.submit('个人项目','alice',dict(body,keyword='changed'))
    with pytest.raises(ValueError):t.row(a['id'],'个人项目','bob')
    with pytest.raises(ValueError):t.submit('中国旅游集团','alice',body)
    assert not t.listing('个人项目','bob')['tasks']
    t.take();t.action(a['id'],'个人项目','alice','cancel')
    t.update(a['id'],'completed','must not overwrite cancellation')
    assert t.row(a['id'])['status']=='cancelled'


def test_cancel_race_never_overwrites_completed_result(tmp_path,monkeypatch):
    tasks=Tasks(tmp_path/'queue');r=tasks.submit('个人项目','alice',{'keyword':'test','request_id':'synthetic-1234'});tasks.take()
    original=tasks.row;interleaved=False
    def read_then_complete(*args,**kwargs):
        nonlocal interleaved
        row=original(*args,**kwargs)
        if not interleaved:
            interleaved=True;tasks.update(r['id'],'completed','done',result={'jobs':[]})
        return row
    monkeypatch.setattr(tasks,'row',read_then_complete)
    assert tasks.action(r['id'],'个人项目','alice','cancel')['status']=='completed'
    assert original(r['id'])['result'] is not None




@pytest.mark.asyncio
async def test_challenge_never_retried_or_reported_success(tmp_path):
    from types import SimpleNamespace
    t=Tasks(tmp_path/'queue');r=t.submit('个人项目','alice',{'keyword':'test','request_id':'synthetic-1234'});row=t.take()
    class Response:
        status=200
        async def body(self):return b'{}'
        async def json(self):return {'code':37,'zpData':{'seed':'not-for-output'}}
    class Request:
        count=0
        async def fetch(self,*args,**kwargs):self.count+=1;return Response()
    request=Request();boss=Boss(SimpleNamespace(request=request),t,row,EndpointPolicy())
    async def immediate(_):pass
    boss.wait=immediate
    with pytest.raises(Verification):await boss.logged_in()
    assert request.count<=4  # code 37 只允许有限的凭证刷新（最多3次），绝不无限重试


@pytest.mark.asyncio
async def test_complete_collection_uses_fresh_list_credentials_and_deduplicates(tmp_path):
    from types import SimpleNamespace
    from wen_ai_workspace.employees.boss import LIST,DETAIL
    tasks=Tasks(tmp_path/'queue');tasks.submit('个人项目','alice',{'keyword':'Agent','request_id':'synthetic-1234','limit':2});row=tasks.take()
    job={'jobName':'Agent开发','brandName':'Synthetic','salaryDesc':'10-20K','securityId':'fresh-search-only','lid':'fresh-lid'}
    second=dict(job,jobName='Agent测试',securityId='fresh-second')
    requests=[]
    class Response:
        status=200
        def __init__(self,payload):self.payload=payload
        async def body(self):return b'{}'
        async def json(self):return self.payload
    class Request:
        async def fetch(self,url,**kwargs):
            requests.append((kwargs['method'],url))
            if url==LIST:return Response({'code':0,'zpData':{'jobList':[job,job,second],'hasMore':False}})
            assert url.startswith(DETAIL+'?') and 'fresh' in url
            return Response({'code':0,'zpData':{'jobInfo':{'postDescription':'开发。测试。验证。'}}})
    boss=Boss(SimpleNamespace(request=Request()),tasks,row,EndpointPolicy())
    async def immediate(*args):pass
    boss.login=immediate;boss.pace=immediate
    rows=[];assert await boss.collect(rows)
    assert len(rows)==2 and len(requests)==3 and requests[0]==('POST',LIST)
    assert all('securityId' not in r and 'lid' not in r for r in rows)


@posix
@pytest.mark.asyncio
async def test_employee_api_company_role_owner_and_csrf(accounts,tmp_path,monkeypatch):
    s,a,b=accounts;monkeypatch.setenv('KB_EMPLOYEE_QUEUE',str(tmp_path/'employees'))
    s.store.configure_company('qa_platform','个人项目',{})
    s.store.create_user('qa_personal','Synthetic-QA-password-2026','owner','个人项目',s.store.identity(1))
    from urllib.parse import quote
    company={'X-Knowledge-Path':quote('个人项目')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
        assert (await c.get('/api/admin/employees/catalog',headers=company)).status_code==401
        response=await login(c,'qa_personal');csrf={'Origin':ORIGIN,'X-CSRF-Token':response.json()['csrf'],**company}
        assert (await c.get('/api/admin/employees/catalog',headers={'X-Knowledge-Path':quote('中国旅游集团')})).status_code==403
        assert len((await c.get('/api/admin/employees/catalog',headers=company)).json()['employees'])==1
        body={'keyword':'test','request_id':'synthetic-1234'}
        assert (await c.post('/api/admin/employees/tasks',headers=company,json=body)).status_code==403
        response=await c.post('/api/admin/employees/tasks',headers=csrf,json=body);assert response.status_code==200,response.text
        ident=response.json()['id']
        tasks=Tasks(tmp_path/'employees');row=tasks.row(ident)
        tasks.take();tasks.update(ident,'completed','done',result=build([clean_row({'jobName':'<script>','brandName':'test'},'原文',1)],params()))
        result=await c.get('/api/admin/employees/tasks/'+ident+'/markdown',headers=company)
        assert result.status_code==200 and 'attachment;' in result.headers['content-disposition'] and '<script>' not in result.text
        detail=(await c.get('/api/admin/employees/tasks/'+ident,headers=company)).json()
        unchanged=(await c.get('/api/admin/employees/tasks/'+ident+'?after='+str(detail['updated']),headers=company)).json()
        assert detail['result'] and unchanged['result'] is None and unchanged['has_result']
        s.store.create_user('qa_other','Synthetic-QA-password-2026','owner','个人项目',s.store.identity(1))
        await login(c,'qa_other')
        assert not (await c.get('/api/admin/employees/catalog',headers=company)).json()['tasks']
        assert (await c.get('/api/admin/employees/tasks/'+ident,headers=company)).status_code==400
        await login(c,'qa_viewer')
        assert (await c.get('/api/admin/employees/catalog',headers=company)).status_code in (400,403)


def test_recovery_does_not_leave_active_qr(tmp_path):
    t=Tasks(tmp_path/'queue');r=t.submit('个人项目','alice',{'keyword':'test','request_id':'synthetic-1234'});t.take()
    t.update(r['id'],'needs_login','scan',qr=b'\x89PNG\r\n\x1a\nsynthetic')
    t.recover();row=t.row(r['id']);assert row['status']=='failed' and row['qr'] is None




def test_clean_release_includes_verified_employee_installation(tmp_path):
    import importlib.util,hashlib
    file=Path(__file__).resolve().parents[1]/'scripts/build_release.py'
    spec=importlib.util.spec_from_file_location('employee_release',file);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    module.OUT=tmp_path/'release';module.build(employees=True)
    manifest=json.loads((module.OUT/'manifest.json').read_text())
    for name in ('kb-employee.service','install-boss-employee.sh','wen_ai_workspace/employees/worker.py','wen_ai_workspace/web/employees.js'):
        assert manifest[name]==hashlib.sha256((module.OUT/name).read_bytes()).hexdigest()
    loader=(module.OUT/'upgrade-verified.py').read_text()
    assert "if True:subprocess.run(['/bin/bash',str(snapshot/'install-boss-employee.sh'),'enable']" in loader
    assert 'Release hash mismatch' in loader


def test_detail_query_allowed_but_active_endpoints_rejected():
    from wen_ai_workspace.employees.boss import USER,LIST,DETAIL
    rules=EndpointPolicy()
    rules.require(DETAIL+'?securityId=fresh&lid=fresh','GET')
    rules.require(USER,'GET');rules.require(LIST,'POST')
    for method,url in [('GET','http://127.0.0.1/'),('POST',USER),('GET',LIST),('POST','https://www.zhipin.com/wapi/zpchat/send.json')]:
        with pytest.raises(SitePolicy):rules.require(url,method)


@pytest.mark.asyncio
async def test_worker_runs_collection_without_robots_gate(tmp_path,monkeypatch):
    import sys,types
    from types import SimpleNamespace
    from contextlib import asynccontextmanager
    import wen_ai_workspace.employees.worker as worker
    monkeypatch.setenv('KB_EMPLOYEE_RUN',str(tmp_path/'browser'))
    t=Tasks(tmp_path/'queue');r=t.submit('个人项目','alice',{'keyword':'actual-user-query','request_id':'synthetic-1234'});row=t.take()
    calls=[]
    class Context:
        async def add_init_script(self,*args):pass
        async def route(self,*args):pass
        async def close(self):calls.append('closed')
    class Chromium:
        async def launch_persistent_context(self,*args,**kwargs):
            assert kwargs['chromium_sandbox'] and kwargs['viewport']=={'width':1400,'height':850}
            return Context()
    @asynccontextmanager
    async def playwright():yield SimpleNamespace(chromium=Chromium())
    monkeypatch.setitem(sys.modules,'playwright',types.ModuleType('playwright'))
    monkeypatch.setitem(sys.modules,'playwright.async_api',SimpleNamespace(async_playwright=playwright))
    class Adapter:
        def __init__(self,context,tasks,row,rules):assert isinstance(rules,EndpointPolicy)
        async def collect(self,rows):
            calls.append('collect');rows.append(clean_row({'jobName':'Synthetic','brandName':'Fixture','salaryDesc':'10-20K'},'原文',1));return True
    monkeypatch.setattr(worker,'Boss',Adapter)
    await run(t,row)
    assert calls==['collect','closed'] and t.row(r['id'])['status']=='completed'


@pytest.mark.asyncio
async def test_anonymous_401_can_reach_normal_login(tmp_path):
    from types import SimpleNamespace
    t=Tasks(tmp_path/'queue');t.submit('个人项目','alice',{'keyword':'test','request_id':'synthetic-1234'});row=t.take()
    class Request:
        async def fetch(self,*args,**kwargs):return SimpleNamespace(status=401)
    boss=Boss(SimpleNamespace(request=Request()),t,row,EndpointPolicy())
    async def immediate():pass
    boss.pace=immediate
    assert not await boss.logged_in()


def test_employee_config_defaults_save_and_due(tmp_path):
    from wen_ai_workspace.employees.store import configuration, DEFAULT_KEYWORDS
    t=Tasks(tmp_path/'queue')
    cfg=t.config('个人项目','alice','boss_jobs')
    assert cfg['keywords']==DEFAULT_KEYWORDS and cfg['time']=='17:00' and cfg['enabled']
    saved=t.save_config('个人项目','alice',{'employee':'boss_jobs','time':'09:30','keywords':['.NET','.NET','AI Agent'],'enabled':False})
    assert saved['time']=='09:30' and saved['keywords']==['.NET','AI Agent'] and not saved['enabled']
    assert not t.due_configs('17:00','2026-10-24')
    t.save_config('个人项目','alice',{'employee':'boss_jobs','time':'17:00','keywords':['AI Agent'],'enabled':True})
    assert not t.due_configs('16:59','2026-10-24')
    due=t.due_configs('17:30','2026-10-24')
    assert len(due)==1 and due[0][0]=='个人项目' and due[0][1]=='alice'
    t.set_state('个人项目','alice','boss_jobs',last_run='2026-10-24',login_state='valid',login_checked=7)
    assert not t.due_configs('18:00','2026-10-24')
    merged=t.config('个人项目','alice','boss_jobs')
    assert merged['login_state']=='valid' and merged['login_checked']==7 and merged['time']=='17:00'
    for invalid in ({'employee':'ghost','keywords':['x']},{'employee':'boss_jobs','keywords':[]},{'employee':'boss_jobs','time':'25:00'},{'employee':'boss_jobs','keywords':['x'*41]}):
        with pytest.raises(ValueError):t.save_config('个人项目','alice',invalid)
    with pytest.raises(ValueError):t.save_config('中国旅游集团','alice',{'employee':'boss_jobs','keywords':['x']})


def test_schedule_enqueues_each_keyword_once_per_day(tmp_path):
    import datetime as dt
    import wen_ai_workspace.employees.worker as worker
    t=Tasks(tmp_path/'queue');t.save_config('个人项目','alice',{'employee':'boss_jobs','keywords':['AI Agent','.NET'],'time':'17:00'})
    now=dt.datetime(2026,10,24,17,0,tzinfo=worker.ZONE)
    worker.schedule(t,now)
    rows=t.listing('个人项目','alice')['tasks']
    assert len(rows)==2 and {r['parameters']['keyword'] for r in rows}=={'AI Agent','.NET'}
    assert all(r['parameters']['employee']=='boss_jobs' for r in rows)
    worker.schedule(t,now)
    assert len(t.listing('个人项目','alice')['tasks'])==2


@posix
@pytest.mark.asyncio
async def test_employee_config_and_manual_run_api(accounts,tmp_path,monkeypatch):
    s,a,b=accounts;monkeypatch.setenv('KB_EMPLOYEE_QUEUE',str(tmp_path/'employees'))
    s.store.configure_company('qa_platform','个人项目',{})
    s.store.create_user('qa_personal','Synthetic-QA-password-2026','owner','个人项目',s.store.identity(1))
    from urllib.parse import quote
    company={'X-Knowledge-Path':quote('个人项目')}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app),base_url=ORIGIN) as c:
        response=await login(c,'qa_personal');csrf={'Origin':ORIGIN,'X-CSRF-Token':response.json()['csrf'],**company}
        saved=await c.post('/api/admin/employees/config',headers=csrf,json={'employee':'boss_jobs','keywords':['A','B'],'time':'18:00','enabled':True})
        assert saved.status_code==200,saved.text
        assert saved.json()['config']['keywords']==['A','B'] and saved.json()['config']['time']=='18:00'
        catalog=(await c.get('/api/admin/employees/catalog',headers=company)).json()
        assert catalog['employees'][0]['config']['time']=='18:00' and catalog['employees'][0]['config']['enabled']
        bad=await c.post('/api/admin/employees/config',headers=csrf,json={'employee':'boss_jobs','keywords':[]})
        assert bad.status_code in (400,403,422)
        run=await c.post('/api/admin/employees/run',headers=csrf,json={'employee':'boss_jobs'})
        assert run.status_code==200,run.text
        assert len(run.json()['submitted'])==2 and not run.json()['skipped']
        again=await c.post('/api/admin/employees/run',headers=csrf,json={'employee':'boss_jobs'})
        assert len(again.json()['submitted'])==2 and {r['id'] for r in again.json()['submitted']}=={r['id'] for r in run.json()['submitted']}
        assert (await c.post('/api/admin/employees/run',headers=csrf,json={'employee':'ghost'})).status_code in (400,403)


@pytest.mark.asyncio
async def test_token_expiry_refreshes_but_human_verification_pauses(tmp_path):
    from types import SimpleNamespace
    from wen_ai_workspace.employees.boss import LIST,DETAIL
    tasks=Tasks(tmp_path/'queue');tasks.submit('个人项目','alice',{'keyword':'Agent','request_id':'synthetic-1234','limit':1});row=tasks.take()
    job={'jobName':'Agent开发','brandName':'Synthetic','salaryDesc':'10-20K','securityId':'fresh','lid':'lid'}
    calls=[]
    class Response:
        status=200
        def __init__(self,payload):self.payload=payload
        async def body(self):return b'{}'
        async def json(self):return self.payload
    class Request:
        def __init__(self):self.expired=True
        async def fetch(self,url,**kwargs):
            calls.append(url)
            if url==LIST:return Response({'code':0,'zpData':{'jobList':[job],'hasMore':False}})
            if self.expired:self.expired=False;return Response({'code':37,'zpData':{}})
            return Response({'code':0,'zpData':{'jobInfo':{'postDescription':'开发。测试。'}}})
    request=Request()
    class Context:
        async def new_page(self):return SimpleNamespace(is_closed=lambda:False,goto=lambda *a,**k:asyncio.sleep(0))
    context=Context();context.request=request
    boss=Boss(context,tasks,row,EndpointPolicy())
    async def immediate(*args):pass
    boss.login=immediate;boss.pace=immediate;boss.wait=immediate
    rows=[];assert await boss.collect(rows) and len(rows)==1


@pytest.mark.asyncio
async def test_human_verification_codes_still_pause_without_refresh(tmp_path):
    from types import SimpleNamespace
    from wen_ai_workspace.employees.boss import LIST,DETAIL
    tasks=Tasks(tmp_path/'queue');tasks.submit('个人项目','alice',{'keyword':'Agent','request_id':'synthetic-1234','limit':1});row=tasks.take()
    job={'jobName':'Agent开发','brandName':'Synthetic','salaryDesc':'10-20K','securityId':'fresh','lid':'lid'}
    class Response:
        status=200
        def __init__(self,payload):self.payload=payload
        async def body(self):return b'{}'
        async def json(self):return self.payload
    class Request:
        count=0
        async def fetch(self,url,**kwargs):
            self.count+=1
            if url==LIST:return Response({'code':0,'zpData':{'jobList':[job],'hasMore':False}})
            return Response({'code':36,'zpData':{}})
    request=Request();boss=Boss(SimpleNamespace(request=request),tasks,row,EndpointPolicy())
    async def immediate(*args):pass
    boss.login=immediate;boss.pace=immediate;boss.refresh_session=immediate
    rows=[]
    with pytest.raises(Verification):await boss.collect(rows)
    assert request.count==2


def test_logged_in_refreshes_expired_token():
    # code 37 是可恢复的凭证过期：logged_in 应刷新一次重试，而不是直接判人工验证
    from wen_ai_workspace.employees.boss import Boss, EndpointPolicy, Verification
    boss=Boss(None,None,None,EndpointPolicy())
    calls=[]
    async def fake_request(method,url,**kwargs):
        calls.append(url)
        if len(calls)==1:
            fault=Verification('expired');fault.code=37;raise fault
        return {'code':0,'zpData':{'userInfo':{'name':'温'}}}
    async def fake_wait(_):pass
    boss.request=fake_request;boss.wait=fake_wait
    async def fake_refresh():calls.append('refresh')
    boss.refresh_session=fake_refresh
    import asyncio as _asyncio
    assert _asyncio.run(boss.logged_in()) is True
    assert calls[0].endswith('getUserInfo.json') and calls[1]=='refresh' and calls[2]==calls[0]


def test_apply_session_imports_cookies_once(tmp_path,monkeypatch):
    import asyncio as _asyncio,json as _json
    from pathlib import Path
    from wen_ai_workspace.employees import worker
    queue=tmp_path/'queue';folder=queue/'session-import';folder.mkdir(parents=True)
    profile=tmp_path/'abc123';profile.mkdir()
    (folder/'abc123.json').write_text(_json.dumps({'cookies':[{'name':'sid','value':'x','domain':'.zhipin.com','path':'/'}]}))
    monkeypatch.setenv('KB_EMPLOYEE_QUEUE',str(queue))
    class Ctx:
        added=[]
        async def add_cookies(self,c):self.added.append(c)
    ctx=Ctx()
    _asyncio.run(worker.apply_session(ctx,profile))
    assert ctx.added==[[{'name':'sid','value':'x','domain':'.zhipin.com','path':'/'}]]
    assert (folder/'abc123.applied').exists() and not (folder/'abc123.json').exists()
    _asyncio.run(worker.apply_session(ctx,profile))  # 已归档，不再重复应用
    assert len(ctx.added)==1
