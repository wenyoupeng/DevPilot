import hashlib
import importlib
import json
import sys

import httpx
import pytest


@pytest.fixture
def service(tmp_path, monkeypatch):
    root = tmp_path / 'notes'
    root.mkdir()
    inbox = tmp_path / 'inbox'
    inbox.mkdir()
    (root / 'test.md').write_text('knowledge example')
    auth = tmp_path / 'auth.json'
    auth.write_text(json.dumps({'credentials': [
        {'sha256': hashlib.sha256(b'read-token').hexdigest(), 'role': 'read'},
        {'sha256': hashlib.sha256(b'write-token').hexdigest(), 'role': 'write'}]}))
    monkeypatch.setenv('KB_ROOT', str(root))
    monkeypatch.setenv('KB_INBOX', str(inbox))
    monkeypatch.setenv('KB_STATE', str(tmp_path / 'state'))
    monkeypatch.setenv('KB_AI_QUEUE', str(tmp_path / 'queue'))
    monkeypatch.setenv('KB_AUTH_FILE', str(auth))
    monkeypatch.setenv('KB_LEGACY_BEARER', '1')
    sys.modules.pop('wen_ai_workspace.api.server', None)
    return importlib.import_module('wen_ai_workspace.api.server')


def headers(token='read-token'):
    return {'Authorization': 'Bearer ' + token,
            'Accept': 'application/json, text/event-stream',
            'MCP-Protocol-Version': '2025-11-25'}


async def call(client, name, args=None, token='read-token'):
    r = await client.post('/mcp', headers=headers(token), json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
        'params': {'name': name, 'arguments': args or {}}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_auth_and_protocol(service):
    async with service.mcp.session_manager.run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),
                                     base_url='http://127.0.0.1:18765') as c:
            assert (await c.get('/healthz')).status_code == 200
            assert (await c.post('/mcp', json={})).status_code == 401
            assert (await c.post('/mcp', headers=headers('wrong'), json={})).status_code == 401
            listed = await c.post('/mcp', headers=headers(), json={
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
            assert listed.status_code == 200, listed.text
            names = {t['name'] for t in listed.json()['result']['tools']}
            assert names == {'kb_list', 'kb_search', 'kb_read', 'kb_preview_save', 'kb_save', 'kb_sync_status', 'kb_propose_update',
                             'kb_ai_ask', 'kb_ai_report', 'kb_ai_result'}
            data = await call(c, 'kb_read', {'path': 'test.md'})
            assert not data['result'].get('isError')
            denied = await call(c, 'kb_save', {'path': 'new.md', 'content': 'x'})
            assert denied['result']['isError']
            saved = await call(c, 'kb_save', {'path': 'new.md', 'content': 'created'}, 'write-token')
            assert not saved['result'].get('isError')
            assert (service.inbox.root / 'new.md').read_text() == 'created'
            assert not (service.kb.root / 'new.md').exists()
            before = service.kb.raw('test.md')
            denied_overwrite = await call(c, 'kb_save', {'path': 'test.md', 'content': 'no'}, 'write-token')
            assert denied_overwrite['result']['isError']
            proposal = await call(c, 'kb_propose_update', {'path': 'test.md', 'content': 'proposed',
                                  'expected_sha256': hashlib.sha256(before).hexdigest()}, 'write-token')
            assert not proposal['result'].get('isError')
            assert service.kb.raw('test.md') == before
            denied_path = await call(c, 'kb_read', {'path': '../outside.md'})
            assert denied_path['result']['isError']
            hostile = headers()
            hostile['Host'] = 'attacker.example'
            r = await c.post('/mcp', headers=hostile, json={})
            assert r.status_code == 421
            hostile = headers()
            hostile['Origin'] = 'https://attacker.example'
            r = await c.post('/mcp', headers=hostile, json={})
            assert r.status_code == 403
            assert (await c.post('/mcp', headers=headers(), content=b'x' * (768 * 1024 + 1))).status_code == 413


@pytest.mark.asyncio
async def test_unauthenticated_traffic_does_not_exhaust_valid_quota(service):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service.app),
                                 base_url='http://127.0.0.1:18765') as c:
        for _ in range(125):
            assert (await c.post('/mcp', json={})).status_code == 401
        assert not service.app.request_windows


def test_bounded_and_validated_status(service, tmp_path, monkeypatch):
    path = tmp_path / 'sync.json'
    monkeypatch.setattr(service, 'STATUS', str(path))
    for text in ['null', '[]', '{"observed_at": "oops"}', '{"observed_at": null}', 'x' * 65537]:
        path.write_text(text)
        assert service.kb_sync_status()['snapshot_stale']
    path.unlink()
    other = tmp_path / 'outside.json'
    other.write_text('{"observed_at": 1}')
    path.symlink_to(other)
    assert service.kb_sync_status()['snapshot_stale']
