"""Official DeepSeek Chat Completions, bounded SSE, no tool execution or redirects."""
import json
import time
import httpx
from jsonschema import validate, ValidationError
from wen_ai_workspace.ai.providers import InferenceError, markdown_prefix, redact

URL='https://api.deepseek.com/chat/completions'


def invoke_deepseek(provider, model, prompt, schema, run_root, binary, cancelled, emit,
                    timeout=180, api_key=None, transport=None):
    if not api_key:
        raise InferenceError('API Key 未配置', 'deepseek')
    deadline=time.monotonic()+timeout
    payload={'model':model, 'messages':[{'role':'user','content':prompt+'\n只输出 JSON，遵循以下 JSON Schema：\n'+json.dumps(schema,ensure_ascii=False)}],
             'response_format':{'type':'json_object'}, 'thinking':{'type':'disabled'},
             'max_tokens':8192, 'stream':True}
    text=emitted='';buffer=b'';total=0;completed=False;reason=None
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, transport=transport,
                          timeout=httpx.Timeout(min(10,timeout),connect=min(10,timeout))) as client:
            with client.stream('POST', URL, headers={'Authorization':'Bearer '+api_key}, json=payload) as response:
                if response.status_code != 200:
                    # Only a bounded, scrubbed error message; never raw bodies or headers.
                    raw=b'';message=''
                    for chunk in response.iter_bytes():
                        if cancelled():raise InferenceError('任务已取消','deepseek')
                        if time.monotonic()>deadline:raise InferenceError('DeepSeek 响应超时','deepseek')
                        raw+=chunk[:max(0,8192-len(raw))]
                        if len(raw)>=8192:break
                    try:
                        error=json.loads(raw).get('error',{})
                        if isinstance(error,dict) and isinstance(error.get('message'),str):
                            message=redact(error['message'].replace(api_key,'[Key已隐藏]'))
                    except (ValueError,AttributeError):pass
                    code='DeepSeek HTTP '+str(response.status_code)+(' quota exhausted' if response.status_code==402 else '')
                    delay=response.headers.get('retry-after','')
                    if delay.isdigit():code+=' retry_after='+str(min(30,int(delay)))
                    raise InferenceError(code+(': '+message if message else ''),'deepseek')
                for chunk in response.iter_bytes():
                    if cancelled(): raise InferenceError('任务已取消','deepseek')
                    if time.monotonic()>deadline: raise InferenceError('DeepSeek 响应超时','deepseek')
                    total+=len(chunk);buffer+=chunk
                    if total>2*1024*1024: raise InferenceError('DeepSeek SSE output limit exceeded','deepseek')
                    while b'\n' in buffer:
                        line,buffer=buffer.split(b'\n',1);line=line.strip()
                        if len(line)>65536:raise InferenceError('DeepSeek SSE line limit exceeded','deepseek')
                        if not line.startswith(b'data:'):continue
                        data=line[5:].strip()
                        if data==b'[DONE]':completed=True;break
                        value=json.loads(data)
                        if not isinstance(value,dict):raise ValueError('Invalid SSE frame')
                        if value.get('error'):raise InferenceError('DeepSeek response error','deepseek')
                        choices=value.get('choices') or []
                        if not choices:continue
                        if not isinstance(choices,list) or not isinstance(choices[0],dict):raise ValueError('Invalid choices')
                        choice=choices[0]
                        reason=choice.get('finish_reason') or reason
                        delta=choice.get('delta') or {}
                        if not isinstance(delta,dict):raise ValueError('Invalid delta')
                        piece=delta.get('content') or ''
                        if not isinstance(piece,str):raise ValueError('Invalid content')
                        text+=piece
                        if len(text.encode())>180000:raise InferenceError('DeepSeek JSON output limit exceeded','deepseek')
                        prefix=markdown_prefix(text)
                        if prefix.startswith(emitted) and len(prefix)>len(emitted):
                            emit('delta',{'text':prefix[len(emitted):]});emitted=prefix
                    if completed:break
                    if len(buffer)>65536:raise InferenceError('DeepSeek SSE line limit exceeded','deepseek')
        if not completed or reason!='stop':raise InferenceError('DeepSeek response incomplete: '+str(reason),'deepseek')
        result=json.loads(text);validate(result,schema);return result
    except (httpx.TimeoutException,):
        raise InferenceError('DeepSeek request timeout','deepseek') from None
    except httpx.HTTPError:
        raise InferenceError('DeepSeek network error','deepseek') from None
    except (ValueError,KeyError,TypeError,UnicodeError,ValidationError) as error:
        if isinstance(error,InferenceError):raise
        raise InferenceError('DeepSeek JSON Schema 校验失败','deepseek') from None
