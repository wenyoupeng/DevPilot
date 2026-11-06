import os
import httpx

import pytest
from test_admin import accounts, login, ORIGIN
from test_http import service

@pytest.fixture(autouse=True)
def windows_test_flag(monkeypatch):
    if not hasattr(os, 'O_NOFOLLOW'):
        monkeypatch.setattr(os, 'O_NOFOLLOW', 0, raising=False)

@pytest.mark.asyncio
async def test_video_library_preserves_bytes_and_is_private(accounts):
    service, _, _ = accounts
    transport = httpx.ASGITransport(app=service.app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as a, httpx.AsyncClient(transport=transport, base_url=ORIGIN) as b:
        assert (await a.get('/api/admin/videos/list')).status_code == 401
        login_a = await login(a)
        h = {'Origin': ORIGIN, 'X-CSRF-Token': login_a.json()['csrf']}
        assert (await a.post('/api/admin/videos/folder', headers=h, json={'name': '账号 A'})).status_code == 200
        folder = (await a.get('/api/admin/videos/list')).json()['folders'][0]['id']
        payload = bytes(range(256)) * 4097
        assert (await a.post('/api/admin/videos/upload', params={'name':'clip.mp4','folder':folder}, headers=h, content=payload)).status_code == 200
        video = (await a.get('/api/admin/videos/list')).json()['videos'][0]
        assert (await a.get('/api/admin/videos/file', params={'id':video['id']})).content == payload
        assert (await a.post('/api/admin/videos/update', headers=h, json={'id':video['id'],'folder':'','status':'published'})).status_code == 200
        await login(b, 'qa_viewer')
        assert (await b.get('/api/admin/videos/list')).json()['videos'] == []
        assert (await b.get('/api/admin/videos/file', params={'id':video['id']})).status_code == 404
        assert (await a.post('/api/admin/videos/upload', params={'name':'bad.mp4'}, content=b'x')).status_code == 403



