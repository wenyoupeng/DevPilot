"""Verify real TLS and MCP using a private credentials file. Never prints a token."""
import json
import os
from pathlib import Path
import ssl
import sys
import urllib.error
import urllib.request

base = 'https://39.105.127.172/mcp'
authorization = os.environ.get('WEN_KB_MCP_AUTH')
if not authorization and os.name == 'nt':
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
        authorization = winreg.QueryValueEx(key, 'WEN_KB_MCP_AUTH')[0]
if not authorization or not authorization.startswith('Bearer kbm_'):
    raise SystemExit('Install the Key client first; no credential printed.')
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                   urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def request(method, params=None, authorized=True):
    payload = {'jsonrpc': '2.0', 'id': 1, 'method': method}
    if params is not None:
        payload['params'] = params
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
               'MCP-Protocol-Version': '2025-11-25'}
    if authorized:
        headers['Authorization'] = authorization
    req = urllib.request.Request(base, data=json.dumps(payload).encode(), headers=headers)
    with opener.open(req, timeout=20) as response:
        assert response.status == 200
        return json.load(response)


try:
    request('tools/list', authorized=False)
    raise RuntimeError('Unauthenticated request unexpectedly accepted')
except urllib.error.HTTPError as error:
    assert error.code == 401
    print('Unauthenticated request: 401 OK')

listed = request('tools/list')
names = sorted(tool['name'] for tool in listed['result']['tools'])
assert set(names)=={'kb_list','kb_resolve_project','kb_search','kb_read','kb_preview_save','kb_confirm_save','kb_save','kb_propose_update','kb_sync_status'}
print('Trusted HTTPS + authenticated MCP tool listing: OK')
print('Available tools:', ', '.join(names))
result = request('tools/call', {'name': 'kb_list', 'arguments': {'limit': 2, 'knowledge_path': '中国旅游集团'}})
assert not result['result'].get('isError')
print('Knowledge read tool call: OK')
