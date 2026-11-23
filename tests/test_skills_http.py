import base64
import contextvars
import io
import json
import os
from pathlib import Path

import httpx
import pytest
from starlette.responses import JSONResponse

from wen_ai_workspace.api.admin import AdminWeb
from wen_ai_workspace.auth.store import AuthStore
from wen_ai_workspace.ai.jobs import Jobs
from wen_ai_workspace.skills import packages
from wen_ai_workspace.skills.sync import process_one
from wen_ai_workspace.skills.traffic import SkillTraffic
from test_skills import content, publisher, approve

ORIGIN = 'https://39.105.127.172'
PASSWORD = 'Synthetic-Skills-Password-2026'


class Wrapped:
    request_windows = {}
    async def __call__(self, scope, receive, send):
        await JSONResponse({'error': 'not found'}, 404)(scope, receive, send)


@pytest.fixture
def skills_app(tmp_path, monkeypatch):
    if os.name == 'nt':
        # Only bypass the existing queue's Linux ownership/chmod branch in this
        # temporary Windows fixture. Real ACL and Key tests also run on Linux.
        monkeypatch.setattr(os, 'geteuid', lambda: -1, raising=False)
    monkeypatch.setenv('KB_STATE', str(tmp_path / 'state'))
    monkeypatch.setenv('KB_SKILLS_OUTBOX', str(tmp_path / 'outbox'))
    monkeypatch.delenv('KB_AI_REQUIRE_PINNED', raising=False)
    monkeypatch.delenv('KB_SKILLS_REQUIRE_PINNED', raising=False)
    auth = AuthStore(tmp_path / 'state', tmp_path / 'none.json')
    platform = auth.create_user('skill_platform', PASSWORD, 'admin')
    actor = auth.identity(platform)
    auth.configure_company('skill_platform', '其他公司', {})
    admin = auth.create_user('skill_admin', PASSWORD, 'owner', '中国旅游集团', actor)
    alice = auth.create_user('alice', PASSWORD, 'viewer', '中国旅游集团', actor)
    auth.create_user('bob', PASSWORD, 'viewer', '中国旅游集团', actor)
    jobs = Jobs(tmp_path / 'queue')
    jobs.settings({'provider': 'magpie', 'magpie_api_key': 'test'})
    web = AdminWeb(Wrapped(), auth, {}, contextvars.ContextVar('role', default='none'), ORIGIN,
                   lambda: {}, lambda: jobs, contextvars.ContextVar('principal', default=''), None)
    return SkillTraffic(web), auth, jobs


async def login(client, username):
    response = await client.post('/api/admin/login', headers={'Origin': ORIGIN},
                                 json={'username': username, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    return {'Origin': ORIGIN, 'X-CSRF-Token': response.json()['csrf'], 'X-Knowledge-Path': '%E4%B8%AD%E5%9B%BD%E6%97%85%E6%B8%B8%E9%9B%86%E5%9B%A2'}


@pytest.mark.asyncio
async def test_web_drafts_review_csrf_and_version_download(skills_app, tmp_path):
    web, auth, jobs = skills_app
    transport = httpx.ASGITransport(app=web)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as alice, \
            httpx.AsyncClient(transport=transport, base_url=ORIGIN) as admin, \
            httpx.AsyncClient(transport=transport, base_url=ORIGIN) as bob:
        ah, mh, bh = await login(alice, 'alice'), await login(admin, 'skill_admin'), await login(bob, 'bob')
        response = await alice.post('/api/admin/skills/create', headers=ah, json=content())
        assert response.status_code == 200, response.text
        draft = response.json()
        assert (await bob.get('/api/admin/skills/draft?id=' + draft['id'], headers=bh)).status_code == 400
        assert (await admin.get('/api/admin/skills/draft?id=' + draft['id'], headers=mh)).status_code == 400
        assert (await alice.post('/api/admin/skills/save', headers={'Origin': ORIGIN}, json=draft)).status_code == 403
        response = await alice.post('/api/admin/skills/submit', headers=ah, json={'id': draft['id'], 'revision': 1})
        rid = response.json()['review_id']
        review = (await admin.get('/api/admin/skills/review?id=' + rid, headers=mh)).json()
        assert (await alice.get('/api/admin/skills/review?id=' + rid, headers=ah)).status_code == 400
        assert (await alice.post('/api/admin/skills/decide', headers=ah, json={'id': rid, 'sha256': review['sha256'], 'decision': 'approve'})).status_code == 400
        decision = await admin.post('/api/admin/skills/decide', headers=mh, json={'id': rid, 'sha256': review['sha256'], 'decision': 'approve'})
        assert decision.status_code == 200, decision.text
        assert (await bob.get('/api/admin/skills/published?id=' + draft['id'], headers=bh)).status_code == 400
        assert process_one(web.skills.outbox, publisher(tmp_path))
        response = await bob.get('/api/admin/skills/published?id=' + draft['id'] + '&version=1', headers=bh)
        assert response.status_code == 200 and response.json()['git_commit']
        response = await bob.get('/api/admin/skills/download?id=' + draft['id'] + '&version=1', headers=bh)
        assert response.status_code == 200 and response.content == packages.download(web.skills.published('中国旅游集团', draft['id'], 1)['snapshot'])
        foreign = dict(mh, **{'X-Knowledge-Path': '%E5%85%B6%E4%BB%96%E5%85%AC%E5%8F%B8'})
        assert (await admin.get('/api/admin/skills/published?id=' + draft['id'], headers=foreign)).status_code == 403


@pytest.mark.asyncio
async def test_skill_factory_endpoints_removed(skills_app):
    web, _, jobs = skills_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url=ORIGIN) as client:
        headers = await login(client, 'alice')
        draft = (await client.post('/api/admin/skills/create', headers=headers, json=content())).json()
        for path, payload in [
            ('/api/admin/skill-factory/generate', {'id': draft['id'], 'revision': 1, 'question': '增加使用示例', 'request_id': 'synthetic-request-1'}),
            ('/api/admin/skill-factory/apply', {'job_id': 'a' * 32}),
            ('/api/admin/skill-factory/cancel', {'job_id': 'a' * 32}),
        ]:
            response = await client.post(path, headers=headers, json=payload)
            assert response.status_code == 403, (path, response.status_code, response.text)
        response = await client.get('/api/admin/skill-factory/job?id=' + 'a' * 32, headers=headers)
        assert response.status_code == 403, response.text
    with pytest.raises(ValueError):
        jobs.submit('alice', 'skill_factory', question='x', source='chat')
    with pytest.raises(ValueError):
        jobs.submit('alice', 'ask', question='x', source='skill_factory')
    assert jobs.claim() is None


@pytest.mark.asyncio
async def test_import_above_old_http_limit_and_safe_assets(skills_app):
    web, auth, jobs = skills_app
    from test_skills import make_zip
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url=ORIGIN) as client:
        headers = await login(client, 'alice')
        raw = make_zip([('sample-skill/SKILL.md', content()['files'][0]['text']), ('sample-skill/assets/blob.bin', os.urandom(800000))])
        value = dict(content(), format='zip', data=base64.b64encode(raw).decode())
        response = await client.post('/api/admin/skills/import', headers=headers, json=value)
        assert response.status_code == 200, response.text
        assert any(f['path'] == 'assets/blob.bin' and f.get('preserve') for f in response.json()['files'])
        for name in ['skills.js', 'skills.css']:
            assert (await client.get('/admin/' + name)).status_code == 200


@pytest.mark.asyncio
async def test_large_upload_rejected_before_receiving_unauthenticated_body(skills_app):
    web,_,_=skills_app
    messages=[]
    async def receive():raise AssertionError('Unauthenticated body must not be buffered')
    async def send(value):messages.append(value)
    scope={'type':'http','method':'POST','path':'/api/admin/skills/import','headers':[(b'host',b'39.105.127.172'),(b'origin',ORIGIN.encode())],
           'query_string':b'','http_version':'1.1','scheme':'https','server':('39.105.127.172',443),'client':('127.0.0.1',12345)}
    await web(scope,receive,send)
    assert messages[0]['status']==401
    scope['path']='/api/admin/skills/submit'
    messages.clear()
    await web(scope,receive,send)
    assert messages[0]['status']==401


@pytest.mark.asyncio
async def test_invalid_draft_delete_does_not_require_validation(skills_app,monkeypatch):
    web,_,_=skills_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web),base_url=ORIGIN) as client:
        h=await login(client,'alice')
        value=content();value['files'][0]['text']=value['files'][0]['text'].replace('name: sample-skill','name: Invalid Name')
        draft=(await client.post('/api/admin/skills/create',headers=h,json=value)).json()
        assert not draft['validation']['valid']
        response=await client.post('/api/admin/skills/repair-name',headers=h,json={'id':draft['id'],'revision':1})
        assert response.status_code==200 and response.json()['validation']['valid']
        monkeypatch.setattr(packages,'validate',lambda _:(_ for _ in ()).throw(ValueError('validation unavailable')))
        response=await client.post('/api/admin/skills/delete',headers=h,json={'id':draft['id']})
        assert response.status_code==200 and response.json()['deleted']


@pytest.mark.asyncio
async def test_skill_traffic_holds_memory_slot_until_response_finishes():
    import asyncio
    started,release=asyncio.Event(),asyncio.Event()
    messages=[]
    async def wrapped(scope,receive,send):
        started.set()
        await release.wait()
        await JSONResponse({'ok':True})(scope,receive,send)
    gate=SkillTraffic(wrapped)
    scope={'type':'http','method':'GET','path':'/client/skills','headers':[]}
    async def receive():return {'type':'http.request','body':b''}
    async def send(value):messages.append(value)
    first=asyncio.create_task(gate(scope,receive,send))
    await started.wait()
    await gate(scope,receive,send)
    assert messages[0]['status']==429
    release.set();await first
    assert next(m for m in messages[2:] if m['type']=='http.response.start')['status']==200


@pytest.mark.skipif(os.name != 'posix', reason='Full MCP service requires the Linux safe filesystem runtime')
@pytest.mark.asyncio
async def test_key_reading_rechecks_company_membership_and_revocation(tmp_path, monkeypatch):
    import importlib
    import sys
    from urllib.parse import quote
    root = tmp_path / 'notes'; root.mkdir()
    inbox = tmp_path / 'inbox'; inbox.mkdir()
    monkeypatch.setenv('KB_ROOT', str(root))
    monkeypatch.setenv('KB_INBOX', str(inbox))
    monkeypatch.setenv('KB_STATE', str(tmp_path / 'state'))
    monkeypatch.setenv('KB_AI_QUEUE', str(tmp_path / 'queue'))
    monkeypatch.setenv('KB_AUTH_FILE', str(tmp_path / 'legacy.json'))
    monkeypatch.setenv('KB_SKILLS_OUTBOX', str(tmp_path / 'outbox'))
    monkeypatch.setenv('KB_LEGACY_BEARER', '0')
    monkeypatch.delenv('KB_AI_REQUIRE_PINNED', raising=False)
    monkeypatch.delenv('KB_SKILLS_REQUIRE_PINNED', raising=False)
    sys.modules.pop('wen_ai_workspace.api.server', None)
    s = importlib.import_module('wen_ai_workspace.api.server')
    pid = s.store.create_user('skill_platform', PASSWORD, 'admin')
    actor = s.store.identity(pid)
    s.store.configure_company('skill_platform', '个人项目', {})
    aid = s.store.create_user('skill_admin', PASSWORD, 'owner', '个人项目', actor)
    account = {'id': aid, 'username': 'skill_admin', 'role': 'admin'}
    key = s.store.create_key(account, 'skill-test', '个人项目')
    store = s.app.skills
    draft = store.create('个人项目', 'skill_admin', content())
    approve(store, draft, '个人项目', 'skill_admin')
    process_one(store.outbox, publisher(tmp_path))
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as client:
            h = {'Authorization': 'Bearer ' + key['token']}
            endpoint = '/client/skills/' + draft['id'] + '/versions/1'
            manifest = await client.get(endpoint + '/manifest', headers=h)
            assert manifest.status_code == 200, manifest.text
            response = await client.get(endpoint + '/files/SKILL.md', headers=h)
            assert response.status_code == 200 and 'nosniff' in response.headers.values()
            assert (await client.get(endpoint + '/download', headers=h)).status_code == 200
            assert (await client.get('/client/skills?knowledge_path=' + quote('中国旅游集团'), headers=h)).status_code == 403
            s.store.revoke_key(account, key['id'])
            assert (await client.get(endpoint + '/manifest', headers=h)).status_code == 401
