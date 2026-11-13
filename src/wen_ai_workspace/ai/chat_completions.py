"""Official DeepSeek / Zhipu / custom / magpie Chat Completions, bounded SSE, no tool execution or redirects."""
import json
import re
import time
import httpx
from jsonschema import validate, ValidationError
from wen_ai_workspace.ai.providers import InferenceError, markdown_prefix, redact

ENDPOINTS={
    'deepseek':('https://api.deepseek.com/chat/completions','DeepSeek'),
    'zhipu':('https://open.bigmodel.cn/api/paas/v4/chat/completions','智谱'),
    'custom':('', '自定义 API'),
    'magpie':('', 'Magpie 网关'),
}

ANTHROPIC_CODES={'authentication_error':'auth_failed','permission_error':'auth_failed',
                 'rate_limit_error':'rate_limited','overloaded_error':'network',
                 'not_found_error':'model_unavailable','invalid_request_error':'invalid_result',
                 'request_too_large':'invalid_result','billing_error':'quota_exhausted'}


def response_error(provider,status,raw,api_key,retry_after=''):
    """Keep official business codes, but never trust an upstream error as secret-free."""
    message='';business=''
    try:
        error=json.loads(raw).get('error',{})
        if isinstance(error,dict):
            if isinstance(error.get('message'),str):message=redact(error['message'].replace(api_key,'[Key已隐藏]'))
            code=error.get('code')
            if isinstance(code,(str,int)) and str(code).isalnum() and len(str(code))<=40:
                business=str(code)
    except (ValueError,AttributeError):pass
    label=ENDPOINTS[provider][1]
    summary=label+' HTTP '+str(status)
    if status==402 or (provider=='zhipu' and business in {'1113','1308','1309','1310','1314','1316','1317','1318','1319','1320','1321'}):
        summary+=' quota exhausted'
    elif provider=='zhipu' and business=='1211':summary+=' model_not_found'
    elif provider=='zhipu' and business in {'1220','1311','1315'}:summary+=' unsupported model or product permission'
    if retry_after.isdigit():summary+=' retry_after='+str(min(30,int(retry_after)))
    result=InferenceError(summary+(': '+message if message else ''),provider)
    # Business codes also arrive inside HTTP 200 SSE frames. Classification must
    # not depend on the outer status or translated free-form error text.
    if provider=='zhipu':
        if business in {'1000','1001','1003','1005'}:result.code='auth_failed';result.retryable=False
        elif business in {'1302','1305'}:result.code='rate_limited';result.retryable=True
        elif business=='1313':result.code='fair_usage_restricted';result.retryable=False
    result.provider_code=business or None
    return result


def anthropic_error(provider,status,raw,api_key):
    """Anthropic-style {"error":{"type","message"}} bodies and SSE error frames."""
    message='';kind=''
    try:
        error=json.loads(raw).get('error',{})
        if isinstance(error,dict):
            if isinstance(error.get('message'),str):message=redact(error['message'].replace(api_key,'[Key已隐藏]'))
            typed=error.get('type')
            if isinstance(typed,str) and re.fullmatch(r'[a-z_]{1,40}',typed):kind=typed
    except (ValueError,AttributeError):pass
    label=ENDPOINTS[provider][1]
    result=InferenceError(label+' HTTP '+str(status)+(': '+message if message else ''),provider)
    if kind in ANTHROPIC_CODES:
        result.code=ANTHROPIC_CODES[kind];result.retryable=result.code in {'rate_limited','network','timeout'}
    result.provider_code=kind or None
    return result


def emit_delta(text, emitted, emit):
    prefix=markdown_prefix(text)
    if prefix.startswith(emitted) and len(prefix)>len(emitted):
        emit('delta',{'text':prefix[len(emitted):]});return prefix
    return emitted


def invoke_api(provider, model, prompt, schema, cancelled, emit,
                    timeout=180, api_key=None, transport=None, base_url=None, api_style='openai'):
    if provider not in ENDPOINTS:raise ValueError('无效 API 引擎')
    url,label=ENDPOINTS[provider]
    if not api_key:
        raise InferenceError('API Key 未配置', provider)
    extra_headers={}; extensions={}
    if provider=='custom':
        from wen_ai_workspace.ai.custom_endpoint import pinned_endpoint
        try:
            url,host,sni=pinned_endpoint(base_url,'chat/completions')
        except ValueError as error:
            raise InferenceError(str(error),provider) from None
        extra_headers={'Host':host};extensions={'sni_hostname':sni}
    if provider=='magpie':
        from wen_ai_workspace.ai.magpie import normalize_base
        try:
            base=normalize_base(base_url)
        except ValueError as error:
            raise InferenceError(str(error),provider) from None
        if api_style=='anthropic':
            return invoke_anthropic(provider,model,prompt,schema,cancelled,emit,
                                    timeout=timeout,api_key=api_key,transport=transport,base_url=base)
        url=base+'/v1/chat/completions'
    deadline=time.monotonic()+timeout
    payload={'model':model, 'messages':[{'role':'user','content':prompt+'\n只输出 JSON，遵循以下 JSON Schema：\n'+json.dumps(schema,ensure_ascii=False)}],
             'response_format':{'type':'json_object'}, 'thinking':{'type':'disabled'},
             'max_tokens':8192, 'stream':True}
    if provider=='custom':
        payload.pop('thinking');payload.pop('response_format')
    if provider=='magpie':
        payload.pop('thinking')

    def request(body):
        text=emitted='';buffer=b'';total=0;completed=False;reason=None
        try:
            with httpx.Client(trust_env=False, follow_redirects=False, transport=transport,
                              timeout=httpx.Timeout(min(10,timeout),connect=min(10,timeout))) as client:
                with client.stream('POST', url, headers={'Authorization':'Bearer '+api_key,**extra_headers}, json=body, extensions=extensions) as response:
                    if response.status_code != 200:
                        # Only a bounded, scrubbed error message; never raw bodies or headers.
                        raw=b''
                        for chunk in response.iter_bytes():
                            if cancelled():raise InferenceError('任务已取消',provider)
                            if time.monotonic()>deadline:raise InferenceError(label+' 响应超时',provider)
                            raw+=chunk[:max(0,8192-len(raw))]
                            if len(raw)>=8192:break
                        raise response_error(provider,response.status_code,raw,api_key,response.headers.get('retry-after',''))
                    for chunk in response.iter_bytes():
                        if cancelled(): raise InferenceError('任务已取消',provider)
                        if time.monotonic()>deadline: raise InferenceError(label+' 响应超时',provider)
                        total+=len(chunk);buffer+=chunk
                        if total>2*1024*1024: raise InferenceError(label+' SSE output limit exceeded',provider)
                        while b'\n' in buffer:
                            line,buffer=buffer.split(b'\n',1);line=line.strip()
                            if len(line)>65536:raise InferenceError(label+' SSE line limit exceeded',provider)
                            if not line.startswith(b'data:'):continue
                            data=line[5:].strip()
                            if data==b'[DONE]':completed=True;break
                            value=json.loads(data)
                            if not isinstance(value,dict):raise ValueError('Invalid SSE frame')
                            if value.get('error'):raise response_error(provider,200,data,api_key)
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
                            if len(text.encode())>180000:raise InferenceError(label+' JSON output limit exceeded',provider)
                            emitted=emit_delta(text,emitted,emit)
                        if completed:break
                        if len(buffer)>65536:raise InferenceError(label+' SSE line limit exceeded',provider)
            if not completed or reason!='stop':raise InferenceError(label+' response incomplete: '+str(reason).replace(api_key,'[Key已隐藏]'),provider)
            result=json.loads(text);validate(result,schema);return result
        except (httpx.TimeoutException,):
            raise InferenceError(label+' request timeout',provider) from None
        except httpx.HTTPError:
            raise InferenceError(label+' network error',provider) from None
        except (ValueError,KeyError,TypeError,UnicodeError,ValidationError) as error:
            if isinstance(error,InferenceError):raise
            raise InferenceError(label+' JSON Schema 校验失败',provider) from None

    try:
        return request(payload)
    except InferenceError as error:
        # Some gateways/upstreams reject response_format; retry once without it. The
        # Schema stays embedded in the prompt and the local validation is unchanged.
        if provider=='magpie' and 'response_format' in payload and 'response_format' in error.message.lower():
            degraded=dict(payload);degraded.pop('response_format')
            return request(degraded)
        raise


def invoke_anthropic(provider, model, prompt, schema, cancelled, emit,
                     timeout=180, api_key=None, transport=None, base_url=None):
    """Anthropic-compatible POST {base}/v1/messages via the magpie gateway."""
    label=ENDPOINTS[provider][1]
    url=base_url+'/v1/messages'
    deadline=time.monotonic()+timeout
    payload={'model':model,'max_tokens':8192,'stream':True,
             'messages':[{'role':'user','content':prompt+'\n只输出 JSON，遵循以下 JSON Schema：\n'+json.dumps(schema,ensure_ascii=False)}]}
    headers={'x-api-key':api_key,'anthropic-version':'2023-06-01','content-type':'application/json'}
    text=emitted='';buffer=b'';total=0;completed=False;reason=None
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, transport=transport,
                          timeout=httpx.Timeout(min(10,timeout),connect=min(10,timeout))) as client:
            with client.stream('POST', url, headers=headers, json=payload) as response:
                if response.status_code != 200:
                    raw=b''
                    for chunk in response.iter_bytes():
                        if cancelled():raise InferenceError('任务已取消',provider)
                        if time.monotonic()>deadline:raise InferenceError(label+' 响应超时',provider)
                        raw+=chunk[:max(0,8192-len(raw))]
                        if len(raw)>=8192:break
                    raise anthropic_error(provider,response.status_code,raw,api_key)
                for chunk in response.iter_bytes():
                    if cancelled(): raise InferenceError('任务已取消',provider)
                    if time.monotonic()>deadline: raise InferenceError(label+' 响应超时',provider)
                    total+=len(chunk);buffer+=chunk
                    if total>2*1024*1024: raise InferenceError(label+' SSE output limit exceeded',provider)
                    while b'\n' in buffer:
                        line,buffer=buffer.split(b'\n',1);line=line.strip()
                        if len(line)>65536:raise InferenceError(label+' SSE line limit exceeded',provider)
                        if not line.startswith(b'data:'):continue
                        value=json.loads(line[5:].strip())
                        if not isinstance(value,dict):raise ValueError('Invalid SSE frame')
                        kind=value.get('type')
                        if kind=='error':raise anthropic_error(provider,200,line[5:].strip(),api_key)
                        if kind=='content_block_delta':
                            delta=value.get('delta') or {}
                            if not isinstance(delta,dict):raise ValueError('Invalid delta')
                            piece=delta.get('text') if delta.get('type')=='text_delta' else ''
                            if not isinstance(piece,str):raise ValueError('Invalid content')
                            text+=piece
                            if len(text.encode())>180000:raise InferenceError(label+' JSON output limit exceeded',provider)
                            emitted=emit_delta(text,emitted,emit)
                        elif kind=='message_delta':
                            stop=(value.get('delta') or {}).get('stop_reason')
                            if stop:reason=stop
                        elif kind=='message_stop':
                            completed=True;break
                        elif kind in ('message_start','content_block_start','content_block_stop','ping'):pass
                    if completed:break
                    if len(buffer)>65536:raise InferenceError(label+' SSE line limit exceeded',provider)
        if not completed or reason!='end_turn':raise InferenceError(label+' response incomplete: '+str(reason).replace(api_key,'[Key已隐藏]'),provider)
        result=json.loads(text);validate(result,schema);return result
    except (httpx.TimeoutException,):
        raise InferenceError(label+' request timeout',provider) from None
    except httpx.HTTPError:
        raise InferenceError(label+' network error',provider) from None
    except (ValueError,KeyError,TypeError,UnicodeError,ValidationError) as error:
        if isinstance(error,InferenceError):raise
        raise InferenceError(label+' JSON Schema 校验失败',provider) from None
