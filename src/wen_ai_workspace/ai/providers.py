"""Bounded stdio clients. Prompts are stdin data; no shell or agent tools."""
import json
import os
from pathlib import Path
import queue
import re
import signal
import shutil
import select
import subprocess
import tempfile
import threading
import time

from jsonschema import validate, ValidationError

DEFAULTS = {'provider': 'codex', 'codex_model': 'gpt-6-luna', 'devin_model': 'swe-2-high',
            'deepseek_model': 'deepseek-flash', 'zhipu_model': 'glm-4.7-flash', 'custom_model': 'glm-5.3',
            'custom_base_url': '', 'retries': 2, 'fallback_enabled': False}


def settings(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('无效 AI 设置')
    result = dict(DEFAULTS, **value)
    if 'provider' not in value and 'fallback_enabled' not in value:
        result['fallback_enabled']=True  # Preserve historical queued/configured takeover policy.
    if result['provider'] not in ('codex', 'devin', 'deepseek', 'zhipu', 'custom') or type(result['fallback_enabled']) is not bool:
        raise ValueError('无效引擎或备用引擎设置')
    for key in ('codex_model', 'devin_model', 'deepseek_model', 'zhipu_model'):
        if not isinstance(result[key], str) or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,79}', result[key]):
            raise ValueError('模型名称只能包含小写字母、数字、点、下划线和短横线')
    if not isinstance(result['custom_model'],str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}',result['custom_model']):
        raise ValueError('自定义模型标识格式无效')
    if not isinstance(result['custom_base_url'],str):
        raise ValueError('API 地址格式无效')
    if result['custom_base_url']:
        from wen_ai_workspace.ai.custom_endpoint import normalize_base
        result['custom_base_url']=normalize_base(result['custom_base_url'])
    elif result['provider']=='custom':
        raise ValueError('请输入自定义 API 地址')
    if type(result['retries']) is not int or not 0 <= result['retries'] <= 2:
        raise ValueError('重试次数限 0–2')
    return result


def redact(message):
    text = str(message)
    text = re.sub(r'https?://[^\s"<>]+', '[链接已隐藏]', text)
    text = re.sub(r'(?i)(bearer|basic)\s+[\w+/=._-]+', r'\1 [已隐藏]', text)
    text = re.sub(r'(?i)((?:api[_-]?key|token|password|secret|authorization|code_challenge|code)\s*[=:]\s*["\']?)[^\s,"\'}]+', r'\1[已隐藏]', text)
    text = re.sub(r'''(?i)(["']?(?:access_token|refresh_token|id_token|api_?key|authorization|password|secret)["']?\s*[:=]\s*["']?)[^\s,"'}]+''',r'\1[已隐藏]',text)
    text = re.sub(r'\b(?:sk-|ghp_|gsk_)[A-Za-z0-9_-]+', '[已隐藏]', text)
    text = re.sub(r'\b[a-fA-F0-9]{32}\.[A-Za-z0-9_-]{16,}\b', '[已隐藏]', text)
    text = re.sub(r'-----BEGIN [\s\S]*?-----END [^-]+-----', '[私钥已隐藏]', text)
    return text[:1600]


class InferenceError(ValueError):
    def __init__(self, message, provider='unknown', exit_code=None):
        raw = str(message).lower()
        rules = [('quota_exhausted', ('usage_limit', 'usagelimit', 'quota', 'insufficient_quota', 'usage limit', '额度')),
                 ('auth_failed', ('unauthorized', 'not logged', 'authentication', '401')),
                 ('model_unavailable', ('model_not_found', 'model not found', 'unsupported model')),
                 ('rate_limited', ('rate_limit', 'rate limit', '429')),
                 ('timeout', ('timeout', 'timed out', '超时')),
                 ('network', ('connection', 'network', '502', '503', '504', 'connect')),
                 ('invalid_result', ('schema', 'json', '引用', '格式'))]
        self.code = next((code for code, terms in rules if any(t in raw for t in terms)), 'unknown')
        self.provider, self.exit_code = provider, exit_code
        self.provider_code = None
        try:
            detail=json.loads(str(message))
            if isinstance(detail,dict):
                code=detail.get('codexErrorInfo') or detail.get('code')
                if isinstance(code,(str,int)): self.provider_code=redact(str(code))[:80]
        except ValueError: pass
        delay=re.search(r'(?i)(?:retry_after|retry-after|retry after)["\s:=]+(\d+)',str(message))
        self.retry_after=min(30,int(delay[1])) if delay else None
        self.retryable = self.code in {'rate_limited', 'timeout', 'network'}
        self.message = redact(message)
        super().__init__(self.message)

    def public(self):
        return {'code': self.code, 'provider': self.provider, 'exit_code': self.exit_code,
                'provider_code':self.provider_code,'retry_after':self.retry_after,
                'retryable': self.retryable, 'message': self.message}


def markdown_prefix(text):
    """Decode only a JSON string's available prefix, including split escape sequences."""
    match = re.search(r'"markdown"\s*:\s*"', text)
    if not match:
        return ''
    result, i = [], match.end()
    escapes = {'n': '\n', 'r': '\r', 't': '\t', 'b': '\b', 'f': '\f', '"': '"', '\\': '\\', '/': '/'}
    while i < len(text):
        char = text[i]
        if char == '"': break
        if char != '\\':
            result.append(char); i += 1; continue
        if i + 1 >= len(text): break
        esc = text[i+1]
        if esc == 'u':
            if i + 6 > len(text): break
            try:
                point = int(text[i+2:i+6], 16)
                if 0xD800 <= point <= 0xDBFF:
                    if i+12 > len(text): break
                    point2 = int(text[i+8:i+12],16)
                    if text[i+6:i+8] != '\\u' or not 0xDC00 <= point2 <= 0xDFFF: break
                    result.append(chr(0x10000 + (point-0xD800)*1024 + point2-0xDC00)); i += 12; continue
                if 0xDC00 <= point <= 0xDFFF: break
                result.append(chr(point)); i += 6; continue
            except ValueError: break
        if esc not in escapes: break
        result.append(escapes[esc]); i += 2
    return ''.join(result)


class RPC:
    def __init__(self, command, env, cwd, cancelled, deadline):
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env, cwd=cwd, start_new_session=True)
        self.messages = queue.Queue(maxsize=128)
        self.stderr = bytearray()
        self.cancelled, self.deadline = cancelled, deadline
        self.counter = 0
        self.overflow = False
        os.set_blocking(self.proc.stdin.fileno(),False)
        def read():
            try:
                for line in iter(lambda:self.proc.stdout.readline(1048577), b''):
                    if len(line) > 1048576: self.overflow = True; break
                    try: self.messages.put(json.loads(line), timeout=2)
                    except (ValueError, queue.Full): self.overflow = True; break
            finally:
                try: self.messages.put(None, timeout=1)
                except queue.Full: pass
        def errors():
            while data := self.proc.stderr.read(1024):
                self.stderr.extend(data)
                if len(self.stderr) > 8192: del self.stderr[:-8192]
        threading.Thread(target=read, daemon=True).start()
        threading.Thread(target=errors, daemon=True).start()

    def send(self, payload):
        try:
            data=memoryview((json.dumps(payload)+'\n').encode())
            while data:
                if self.cancelled(): raise InferenceError('任务已取消')
                if time.monotonic()>self.deadline: raise InferenceError('CLI stdin timeout')
                if select.select([], [self.proc.stdin], [], .25)[1]:
                    try: data=data[os.write(self.proc.stdin.fileno(),data[:16384]):]
                    except BlockingIOError: pass
        except (BrokenPipeError, OSError):
            raise InferenceError(self.stderr.decode(errors='replace') or 'CLI connection closed') from None

    def request(self, method, params, event=lambda _:None):
        self.counter += 1; ident = self.counter
        self.send({'jsonrpc':'2.0','id':ident,'method':method,'params':params})
        while True:
            value = self.next()
            if value.get('id') == ident and 'method' not in value:
                if 'error' in value: raise InferenceError(json.dumps(value['error'],ensure_ascii=False))
                return value.get('result', {})
            self.dispatch(value, event)

    def next(self):
        while True:
            if self.cancelled(): raise InferenceError('任务已取消')
            if time.monotonic() > self.deadline: raise InferenceError('模型响应超时')
            if self.overflow: raise InferenceError('CLI protocol output limit exceeded')
            try: value = self.messages.get(timeout=.25)
            except queue.Empty: continue
            if value is None:
                raise InferenceError(self.stderr.decode(errors='replace') or 'CLI connection closed', exit_code=self.proc.poll())
            if not isinstance(value, dict): raise InferenceError('Invalid JSON RPC message')
            return value

    def dispatch(self, value, event):
        if 'id' in value and 'method' in value:
            # This integration never grants a file/terminal/tool approval.
            self.send({'jsonrpc':'2.0','id':value['id'],'error':{'code':-32601,'message':'Tools are disabled'}})
        else: event(value)

    def close(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=5)
        for stream in (self.proc.stdin,self.proc.stdout,self.proc.stderr): stream.close()


def invoke(provider, model, prompt, schema, run_root, binary, cancelled, emit, timeout=180):
    with tempfile.TemporaryDirectory(prefix='inference-', dir=run_root) as folder:
        env = {'HOME': os.environ['HOME'], 'PATH':'/usr/bin:/bin', 'LANG':'C.UTF-8', 'TMPDIR':str(run_root),
               'CODEX_HOME':os.environ.get('CODEX_HOME',os.environ['HOME']+'/.codex'),
               'HTTPS_PROXY':'http://127.0.0.1:17890','HTTP_PROXY':'http://127.0.0.1:17890',
               'NO_PROXY':'localhost,127.0.0.1,::1'}
        original_auth=None
        if provider == 'codex':
            # App Server has no --ignore-user-config flag in the pinned CLI.
            # A private ephemeral CODEX_HOME carries auth only, never user MCP/tools.
            auth_home=Path(folder)/'codex-home'; auth_home.mkdir(mode=0o700)
            auth_source=Path(env['CODEX_HOME'])/'auth.json'
            if auth_source.is_file():
                target=auth_home/'auth.json'; shutil.copyfile(auth_source,target); target.chmod(0o600)
                original_auth=auth_source.read_bytes()
            env['CODEX_HOME']=str(auth_home)
            command = [binary, 'app-server']
            for feature in ['shell_tool','unified_exec','apps','plugins','multi_agent','browser_use','computer_use',
                            'image_generation','view_image','artifact','in_app_browser','skill_search']:
                command += ['--disable',feature]
            command += ['-c','web_search="disabled"','-c','model_reasoning_effort="low"']
        else:
            # Devin may write sessions/logs as well as summaries. Isolate all of
            # that state instead of opening additional home-directory mounts.
            data_home=Path(folder)/'data'; devin_home=data_home/'devin'; devin_home.mkdir(mode=0o700,parents=True)
            credential=Path(os.environ['HOME'])/'.local/share/devin/credentials.toml'
            if credential.is_file():
                target=devin_home/'credentials.toml';shutil.copyfile(credential,target);target.chmod(0o600)
            env['XDG_DATA_HOME']=str(data_home)
            env['XDG_CONFIG_HOME']=str(Path(folder)/'config')
            env['XDG_CACHE_HOME']=str(Path(folder)/'cache')
            env['XDG_STATE_HOME']=str(Path(folder)/'state')
            env['HOME']=folder
            env['TMPDIR']=folder
            env.pop('CODEX_HOME',None)
            command = [os.environ.get('KB_DEVIN_BINARY','/home/agentops/.local/share/devin/cli/_versions/3000.11.92/bin/devin'),
                       'acp','--model',model]
        rpc = RPC(command,env,folder,cancelled,time.monotonic()+timeout)
        text = ''; emitted = ''
        def delta(piece):
            nonlocal text, emitted
            text += piece
            if len(text.encode()) > 180000: raise InferenceError('JSON result limit exceeded',provider)
            prefix = markdown_prefix(text)
            if prefix.startswith(emitted) and len(prefix) > len(emitted):
                emit('delta',{'text':prefix[len(emitted):]}); emitted = prefix
        try:
            if provider == 'codex':
                rpc.request('initialize',{'clientInfo':{'name':'wen_kb','version':'0.2.0'},'capabilities':{}})
                rpc.send({'jsonrpc':'2.0','method':'initialized','params':{}})
                thread = rpc.request('thread/start',{'model':model,'cwd':folder,'approvalPolicy':'never',
                    'sandbox':'read-only','ephemeral':True})['thread']['id']
                completed=None
                def event(value):
                    nonlocal completed
                    method, params = value.get('method'),value.get('params',{})
                    if method == 'item/agentMessage/delta': delta(params.get('delta',''))
                    if method == 'error': raise InferenceError(json.dumps(params.get('error',params),ensure_ascii=False),provider)
                    if method == 'turn/completed':completed=params['turn']
                rpc.request('turn/start',{'threadId':thread,'input':[{'type':'text','text':prompt}],
                    'outputSchema':schema,'model':model},event)
                while completed is None:
                    value = rpc.next(); rpc.dispatch(value,event)
                if completed.get('error'): raise InferenceError(json.dumps(completed['error'],ensure_ascii=False),provider)
                if completed.get('status') != 'completed': raise InferenceError('Turn did not complete',provider)
            else:
                rpc.request('initialize',{'protocolVersion':1,'clientCapabilities':{},
                    'clientInfo':{'name':'wen-kb','version':'0.2.0'}})
                session = rpc.request('session/new',{'cwd':folder,'mcpServers':[]})['sessionId']
                # Ask mode answers without code changes; summarizer cannot emit schema JSON.
                rpc.request('session/set_mode',{'sessionId':session,'modeId':'ask'})
                def event(value):
                    if value.get('method') != 'session/update': return
                    update = value.get('params',{}).get('update',{})
                    kind = update.get('sessionUpdate')
                    # Read tools stay enabled in ask mode. Abort before a tool result can
                    # feed the model rather than trusting prompt-level restrictions.
                    if kind in {'tool_call', 'tool_call_update'}:
                        raise InferenceError('Provider attempted tool use',provider)
                    if kind == 'agent_message_chunk':
                        content = update.get('content',{})
                        if content.get('type') == 'text': delta(content.get('text',''))
                result = rpc.request('session/prompt',{'sessionId':session,'prompt':[{'type':'text',
                    'text':prompt+'\n仅输出 JSON，不加代码围栏。JSON Schema:\n'+json.dumps(schema,ensure_ascii=False)}]},event)
                if result.get('stopReason') not in {'end_turn',None}: raise InferenceError('Devin response incomplete',provider)
            cleaned = text.strip()
            if cleaned.startswith('```'): cleaned = re.sub(r'^```(?:json)?\s*|\s*```$','',cleaned)
            data = json.loads(cleaned)
            validate(data,schema)
            return data
        except (json.JSONDecodeError,ValidationError) as error:
            raise InferenceError('JSON Schema 格式校验失败：'+type(error).__name__,provider) from None
        except InferenceError as error:
            error.provider = provider
            raise
        finally:
            rpc.close()
            # Keep official token refreshes without copying any project configuration.
            if original_auth is not None and auth_source.read_bytes()==original_auth:
                updated=auth_home/'auth.json'
                if updated.is_file() and not updated.is_symlink() and updated.stat().st_size<65536:
                    payload=updated.read_bytes()
                    try: valid=isinstance(json.loads(payload),dict)
                    except ValueError: valid=False
                    if valid and payload!=original_auth:
                        fd,path=tempfile.mkstemp(prefix='.auth-refresh-',dir=auth_source.parent)
                        with os.fdopen(fd,'wb') as stream:stream.write(payload)
                        os.chmod(path,0o600);os.replace(path,auth_source)


class Router:
    """One-way takeover. Diagnostics are data, never executable repair instructions."""
    def __init__(self, jobs, job, run_root, binary, policy, call=invoke, sleep=time.sleep):
        self.jobs,self.job,self.root,self.binary,self.policy,self.call,self.sleep = jobs,job,run_root,binary,policy,call,sleep
        if not isinstance(job.get('config','{}'),str) or len(job.get('config','{}'))>2048:
            raise ValueError('无效模型配置快照')
        snapshot=json.loads(job.get('config') or '{}')
        self.credential_revision=snapshot.pop('credential_revision', '')
        snapshot.pop('config_revision', None)
        self.config = settings(snapshot)
        # Internal inference requests snapshot configuration when claimed, rather than
        # entering the public jobs queue. Bind their API credential at the same point.
        if not self.credential_revision and job.get('id','').startswith('inbox-') and self.config['provider'] in ('deepseek','zhipu','custom'):
            self.credential_revision=jobs.settings(company=job['company'])[self.config['provider']+'_credential_revision']
        self.provider = self.config['provider']
        if self.provider == 'codex' and self.config['fallback_enabled'] and jobs.circuit_open(): self.provider='devin'
        self.attempts=[]; self.started=time.monotonic(); self.last_error=None

    def cancelled(self):
        return self.jobs.cancelled(self.job['id'])

    def emit(self, kind, payload):
        self.jobs.event(self.job['id'], kind, payload)

    def __call__(self, prompt, schema, *_):
        stage = 'select' if {'files','query'} & schema.get('properties',{}).keys() else 'answer'
        while True:
            provider=self.provider; model=self.config[provider+'_model']
            allowed=self.config['retries'] if provider==self.config['provider'] else 1
            for attempt in range(1, allowed+2):
                if self.cancelled(): raise ValueError('任务已取消')
                remaining=900-(time.monotonic()-self.started)
                if remaining<=0: raise InferenceError('任务总处理超时',provider)
                self.emit('stage',{'stage':stage,'provider':provider,'model':model,'attempt':attempt})
                stamp=time.time()
                diagnostic = ('\n前一引擎失败，请先分析错误类型再接管本阶段；不可执行命令或更改系统。诊断资料：'+
                              json.dumps(self.last_error,ensure_ascii=False)) if self.last_error and provider=='devin' else ''
                try:
                    kwargs={'timeout':min(180,remaining)}
                    call=self.call
                    if provider in ('deepseek','zhipu','custom'):
                        from wen_ai_workspace.ai.chat_completions import invoke_api
                        # Injected calls remain available for isolated provider routing tests.
                        if call is invoke: call=invoke_api
                        kwargs['api_key']=self.jobs.api_key(self.credential_revision,self.job.get('company','中国旅游集团'),provider=provider)
                        if provider=='custom': kwargs['base_url']=self.config['custom_base_url']
                    result=call(provider,model,self.policy+'\n'+prompt+diagnostic,schema,self.root,self.binary,
                        self.cancelled, self.emit if stage=='answer' else lambda *_:None, **kwargs)
                    self.attempts.append({'provider':provider,'model':model,'stage':stage,'attempt':attempt,'at':stamp,'status':'done'})
                    self.emit('attempt',self.attempts[-1])
                    return result
                except (InferenceError,OSError) as caught:
                    if self.cancelled(): raise ValueError('任务已取消') from None
                    error=caught if isinstance(caught,InferenceError) else InferenceError(type(caught).__name__+': CLI process unavailable',provider)
                    self.last_error=error.public()
                    self.attempts.append(dict(self.last_error,model=model,stage=stage,attempt=attempt,at=stamp,status='failed'))
                    self.emit('attempt',self.attempts[-1])
                    self.emit('reset',{'reason':'本次生成未完成，正在处理失败'})
                    if provider=='codex' and error.code=='quota_exhausted': self.jobs.open_circuit(900)
                    if not error.retryable or attempt>allowed: break
                    wait=error.retry_after if error.retry_after is not None else (2 if attempt==1 else 8)
                    self.emit('retry',{'provider':provider,'wait_seconds':wait})
                    for _ in range(wait*4):
                        if self.cancelled(): raise ValueError('任务已取消')
                        self.sleep(.25)
            if provider!='codex' or not self.config['fallback_enabled']:
                failure=InferenceError(json.dumps(self.last_error,ensure_ascii=False),provider)
                failure.code=self.last_error['code'];failure.retryable=self.last_error['retryable']
                failure.provider_code=self.last_error.get('provider_code');failure.retry_after=self.last_error.get('retry_after')
                raise failure
            self.provider='devin'
            self.emit('fallback',{'from':'codex','to':'devin','model':self.config['devin_model'],'error':self.last_error})
