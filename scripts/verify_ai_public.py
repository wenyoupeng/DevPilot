"""Real public MCP AI smoke test. Reads the local credential without printing it."""
from datetime import datetime,timedelta,timezone
import json
import time
import urllib.request
import winreg

with winreg.OpenKey(winreg.HKEY_CURRENT_USER,'Environment') as key:
    authorization=winreg.QueryValueEx(key,'WEN_KB_MCP_AUTH')[0]
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))

def call(name,args):
    body={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':args}}
    request=urllib.request.Request('https://39.105.127.172/mcp',data=json.dumps(body).encode(),
        headers={'Authorization':authorization,'Content-Type':'application/json',
                 'Accept':'application/json, text/event-stream','MCP-Protocol-Version':'2025-11-25'})
    with opener.open(request,timeout=25) as response:
        result=json.load(response)['result']
    if result.get('isError'):raise RuntimeError('MCP rejected '+name)
    if result.get('structuredContent') is not None:return result['structuredContent']
    return json.loads(result['content'][0]['text'])

def wait(job):
    until=time.monotonic()+920
    while time.monotonic()<until:
        result=call('kb_ai_result',{'job_id':job['job_id']})
        if result['status']=='failed':raise RuntimeError('AI worker reported task failure')
        if result['status']=='done':return result['result']
        time.sleep(5)
    raise RuntimeError('AI task did not complete within verification window')

query=wait(call('kb_ai_ask',{'question':'知识库里有哪些接口或数据异常的排查经验？请概括三种有原文依据的排查方法，并标明文档来源。'}))
assert query.get('provider') in {'codex','devin'} and query['markdown'] and query['citations']
print('Public password-authenticated MCP -> private primary/fallback AI: OK',flush=True)
print(json.dumps({'catalog_notes':query['catalog_notes'],'read_sources':len(query['sources']),
                  'verified_citations':len(query['citations']),'saved':query['saved']},ensure_ascii=False),flush=True)
today=datetime.now(timezone(timedelta(hours=8))).date()
monday=today-timedelta(days=today.weekday())
report=wait(call('kb_ai_report',{'report_type':'weekly','start_date':monday.isoformat(),'end_date':today.isoformat(),
    'work_notes':today.isoformat()+'：验证用途的部署记录：完成知识库 HTTPS 后台账号权限配置；梳理知识库查询流程；验证 AI 问答的原文引用。未提供其他日期的工作记录。请明确这是待审核的功能验证草稿。'}))
assert report.get('provider') in {'codex','devin'} and report['draft'] and report['saved'] is False and report['markdown']
print('Public MCP weekly draft generation: OK; no knowledge file saved or Git push triggered.',flush=True)
