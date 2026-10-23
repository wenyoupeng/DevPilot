"""Same-origin, password-authenticated administration; no remote command execution."""
import asyncio
import inspect
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.concurrency import run_in_threadpool


class AdminWeb:
    def __init__(self, wrapped, store, tools, role, origin, status, jobs, principal, tenants=None):
        self.wrapped, self.store, self.tools, self.role = wrapped, store, tools, role
        self.origin, self.status = origin.rstrip('/'), status
        self.jobs, self.principal, self.tenants = jobs, principal, tenants
        parsed = urlsplit(self.origin)
        self.secure = parsed.scheme == 'https'
        if not self.secure and parsed.hostname not in {'127.0.0.1', 'localhost'}:
            raise ValueError('Administration requires HTTPS')
        self.cookie = '__Host-kb_admin' if self.secure else 'kb_admin_preview'
        self.password_slots = asyncio.Semaphore(2)
        self.attempts = {}
        self.streams = {}
        from wen_ai_workspace.evaluation import EvalStore
        self.evaluations = EvalStore()
        self.static = Path(__file__).resolve().parents[1] / 'web'
        self.web = Starlette(routes=[Route('/', self.home), Route('/admin', self.home),
            Route('/admin/', self.page), Route('/admin/{asset}', self.asset),
            Route('/api/admin/{action:path}', self.api, methods=['GET', 'POST'])])

    @property
    def request_windows(self):
        return self.wrapped.request_windows

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or not (scope['path'] in {'/', '/admin'} or
                scope['path'].startswith(('/admin/', '/api/admin/'))):
            return await self.wrapped(scope, receive, send)
        # No trust in a caller-supplied Host, forwarded origin or cross-origin requests.
        headers = dict(scope.get('headers', []))
        if headers.get(b'host', b'').decode('latin1') != urlsplit(self.origin).netloc:
            return await JSONResponse({'error': 'Invalid host'}, 421)(scope, receive, send)
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg['type'] == 'http.disconnect':
                return
            size += len(msg.get('body', b''))
            if size > 768 * 1024:
                return await JSONResponse({'error': 'Request too large'}, 413)(scope, receive, send)
            chunks.append(msg)
            if not msg.get('more_body'):
                break
        async def replay():
            return chunks.pop(0) if chunks else await receive()
        async def secured(message):
            if message['type'] == 'http.response.start':
                message['headers'] += [(b'cache-control', b'no-store'),
                    (b'x-content-type-options', b'nosniff'), (b'referrer-policy', b'no-referrer'),
                    (b'content-security-policy', b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
            await send(message)
        await self.web(scope, replay, secured)

    async def home(self, request):
        return RedirectResponse('/admin/')

    async def page(self, request):
        return FileResponse(self.static / 'index.html')

    async def asset(self, request):
        name = request.path_params['asset']
        if name not in {'app.js', 'ai.js', 'ui.js', 'connection.js', 'eval.js', 'models.js', 'accounts.js', 'employees.js', 'style.css'}:
            return JSONResponse({'error': 'Not found'}, 404)
        return FileResponse(self.static / name)

    def catalog(self):
        result = []
        for name, fn in self.tools.items():
            params = []
            for p in inspect.signature(fn).parameters.values():
                params.append({'name': p.name, 'type': 'integer' if p.annotation is int else 'string',
                               'required': p.default is inspect.Parameter.empty,
                               'default': None if p.default is inspect.Parameter.empty else p.default})
            result.append({'name': name, 'description': inspect.getdoc(fn).split('\n\n')[0],
                           'write': name in {'kb_save', 'kb_propose_update'}, 'parameters': params})
        return result

    async def api(self, request: Request):
        action, post = request.path_params['action'], request.method == 'POST'
        request_actor=request_role=None
        try:
            if post:
                if request.headers.get('origin') != self.origin:
                    return JSONResponse({'error': '来源验证失败'}, 403)
                if request.headers.get('content-type', '').split(';')[0] != 'application/json':
                    return JSONResponse({'error': '需要 JSON 请求'}, 415)
                body = await request.json()
                if not isinstance(body, dict):
                    raise ValueError('无效请求')
            else:
                body = {}
            raw = request.cookies.get(self.cookie)
            session = await run_in_threadpool(self.store.session, raw)
            if action == 'session' and not post:
                return JSONResponse({'configured': self.store.configured(), 'user':
                    {'id':session['user_id'],'username': session['username'], 'role': session['role']} if session else None,
                    'csrf': session['csrf'] if session else None})
            if action == 'login' and post:
                ip, now = request.client.host if request.client else 'unknown', time.monotonic()
                self.attempts = {k: v for k, v in self.attempts.items() if v[-1] > now - 600}
                if len(self.attempts) >= 1000 and ip not in self.attempts:
                    return JSONResponse({'error': '请求过多，请稍后再试'}, 429)
                window = [t for t in self.attempts.get(ip, []) if t > now - 600]
                if len(window) >= 30 or self.password_slots.locked():
                    return JSONResponse({'error': '登录尝试过多，请稍后再试'}, 429)
                self.attempts[ip] = window + [now]
                async with self.password_slots:
                    logged = await run_in_threadpool(self.store.login, body.get('username'), body.get('password'), ip)
                if not logged:
                    return JSONResponse({'error': '账号或密码不正确'}, 401)
                response = JSONResponse({'user': logged['user'], 'csrf': logged['csrf']})
                response.set_cookie(self.cookie, logged['token'], max_age=8 * 3600, path='/',
                                    secure=self.secure, httponly=True, samesite='strict')
                return response
            if not session:
                return JSONResponse({'error': '请先登录'}, 401)
            if post and not __import__('hmac').compare_digest(request.headers.get('x-csrf-token', ''), session['csrf']):
                return JSONResponse({'error': '会话验证失败，请刷新页面'}, 403)
            if action == 'logout' and post:
                self.store.logout(raw)
                response = JSONResponse({'ok': True})
                response.delete_cookie(self.cookie, path='/', secure=self.secure, httponly=True, samesite='strict')
                return response
            user = {'id': session['user_id'], 'username': session['username'], 'role': session['role']}
            admin = user['role'] == 'admin'
            request_actor=self.principal.set(user['username'])
            request_role=self.role.set('write')
            company=__import__('urllib.parse',fromlist=['unquote']).unquote(request.headers.get('x-knowledge-path','')) or body.get('knowledge_path') or request.query_params.get('knowledge_path','')
            if action=='companies' and not post:
                return JSONResponse({'companies':[self.store.company(user['username'],c['name']) for c in self.store.companies(user['username'])], 'all_companies':self.store.companies() if admin else [], 'version':__import__('wen_ai_workspace.clients.catalog',fromlist=['VERSION']).VERSION})
            if action=='companies' and post and admin:
                self.store.configure_company(user['username'],body.get('name'),body.get('projects'))
                self.tenants.publish();return JSONResponse({'ok':True,'status':'provisioning; refresh within 60 seconds'})
            if action=='companies/membership' and post and admin:
                self.store.company_membership(body.get('username'),body.get('company'),body.get('enabled'))
                return JSONResponse({'ok':True})
            if not company:
                choices=self.store.companies(user['username'])
                if len(choices)!=1:raise ValueError('请明确选择公司')
                company=choices[0]['name']
            company_info=self.store.company(user['username'],company)
            access=self.store.access_scope(user['username'],company)
            if action.startswith('employees/'):
                from wen_ai_workspace.employees.store import Tasks, COMPANY, EMPLOYEES
                if company!=COMPANY:
                    if action=='employees/catalog' and not post:return JSONResponse({'employees':[]})
                    return JSONResponse({'error':'当前公司未启用这位员工'},403)
                if not admin:
                    return JSONResponse({'error':'该员工仅对当前公司有完整授权的管理员开放'},403)
                tasks=Tasks();owner=user['username']
                if action=='employees/catalog' and not post:
                    descriptions={'boss_jobs':'按关键词筛选、去重并汇总职位；遇到访问限制或安全验证时暂停。'}
                    employees=[{'id':ident,'name':name,'read_only':True,'description':descriptions.get(ident,''),
                        'config':tasks.config(company,owner,ident)} for ident,name in EMPLOYEES.items()]
                    return JSONResponse({'employees':employees,**tasks.listing(company,owner)})
                if action=='employees/config' and post:
                    saved=tasks.save_config(company,owner,body);self.store.audit(owner,'employee_configured',True)
                    return JSONResponse({'config':saved})
                if action=='employees/run' and post:
                    cfg=tasks.config(company,owner,body.get('employee','boss_jobs'))
                    import hashlib,datetime as dt
                    stamp=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime('%Y%m%d%H')
                    submitted=[];skipped=[]
                    for word in cfg['keywords']:
                        digest=hashlib.sha256((cfg['employee']+':'+word).encode()).hexdigest()[:8]
                        item={'keyword':word,'employee':cfg['employee'],'request_id':f'manual-{stamp}-{digest}','city':cfg['city'],
                            'degree':cfg['degree'],'experience':cfg['experience'],'limit':cfg['limit'],
                            'salary_min':cfg['salary_min'],'salary_max':cfg['salary_max']}
                        try:submitted.append(tasks.submit(company,owner,item))
                        except ValueError as exc:skipped.append({'keyword':word,'error':str(exc)})
                    if submitted:self.store.audit(owner,'employee_submitted',True)
                    return JSONResponse({'submitted':submitted,'skipped':skipped})
                if action=='employees/tasks' and post:
                    result=tasks.submit(company,owner,body);self.store.audit(owner,'employee_submitted',True)
                    return JSONResponse(result)
                parts=action.split('/')
                if len(parts)>=3 and parts[1]=='tasks':
                    row=tasks.row(parts[2],company,owner)
                    if len(parts)==3 and not post:
                        changed=request.query_params.get('after')!=str(row['updated'])
                        return JSONResponse({**tasks.public(row),'result':json.loads(row['result']) if row['result'] and changed else None})
                    if len(parts)==4 and parts[3] in ('check','cancel') and post:
                        return JSONResponse(tasks.action(parts[2],company,owner,parts[3]))
                    if len(parts)==4 and parts[3]=='qr' and not post:
                        if not row['qr'] or row['status']!='needs_login':return JSONResponse({'error':'二维码未就绪或已失效'},404)
                        return Response(row['qr'],media_type='image/png')
                    if len(parts)==4 and parts[3] in ('json','markdown') and not post:
                        if not row['result']:return JSONResponse({'error':'尚无可下载结果'},404)
                        data=json.loads(row['result']);is_json=parts[3]=='json'
                        import datetime as dt
                        date=dt.datetime.fromtimestamp(row['created'],dt.timezone(dt.timedelta(hours=8))).strftime('%Y-%m-%d')
                        filename='jobs-'+date+('.json' if is_json else '.md')
                        content=json.dumps({k:v for k,v in data.items() if k!='report'},ensure_ascii=False,indent=2) if is_json else data['report']
                        return Response(content,media_type='application/json' if is_json else 'text/markdown',headers={'Content-Disposition':'attachment; filename="'+filename+'"'})
                return JSONResponse({'error':'员工接口不存在'},404)
            def authorized_job(ident='',conversation=''):
                self.jobs().authorize_scope(user['username'],company,self.store.access_scope(user['username'],company),ident,conversation)
                return True
            def visible_job(row,conversation=False):
                try:return authorized_job(conversation=row['id']) if conversation else authorized_job(row['job_id'])
                except ValueError:return False
            if action.startswith('eval/'):
                if not admin:
                    return JSONResponse({'error': '仅管理员可查看评测'}, 403)
                if post:
                    return JSONResponse({'error': '评测接口只支持读取'}, 405)
                from wen_ai_workspace.evaluation import pagination
                parts = action.split('/')
                query = request.query_params
                try:
                    if action == 'eval/runs':
                        return JSONResponse(await run_in_threadpool(self.evaluations.listing, company, query))
                    if action == 'eval/compare':
                        return JSONResponse(await run_in_threadpool(self.evaluations.compare, query.get('before', ''), query.get('after', ''), company))
                    if len(parts) >= 3 and parts[1] == 'runs':
                        row = await run_in_threadpool(self.evaluations.get, parts[2], company)
                        if len(parts) == 3:
                            return JSONResponse({**self.evaluations.overview(row), 'summary': row['summary']})
                        if parts[3] == 'cases' and len(parts) == 4:
                            page, size = pagination(query)
                            cases = row['cases']
                            if query.get('outcome') == 'failed':
                                cases = [c for c in cases if not c['passed']]
                            return JSONResponse({'cases': [{k:v for k,v in c.items() if k not in {'answer', 'citations', 'sources', 'hits', 'assertions', 'expected_sources', 'expected_checkpoints'}} for c in cases[(page-1)*size:page*size]],
                                'total': len(cases), 'page': page, 'page_size': size, 'details_available': row['details_available']})
                        if parts[3] == 'cases' and len(parts) == 5:
                            for case in row['cases']:
                                if case['case_id'] == parts[4]:
                                    return JSONResponse(case)
                    return JSONResponse({'error': '评测记录不存在'}, 404)
                except FileNotFoundError:
                    return JSONResponse({'error': '评测记录不存在或无权访问'}, 404)
                except (OSError, ValueError, TypeError, KeyError):
                    return JSONResponse({'error': '评测归档或查询参数无效，请检查同步与完整性校验'}, 400)
            if action=='connection' and not post:
                from wen_ai_workspace.clients.catalog import catalog
                data=catalog(self.origin,company,company_info['projects'])
                if admin:data['management_projects']=next(c['projects'] for c in self.store.companies() if c['name']==company)
                return JSONResponse(data)
            if action=='connection/installer' and not post:
                return FileResponse(Path(__file__).resolve().parents[1]/'clients'/'install.py',media_type='text/x-python',filename='wen-kb-client.py')
            if action == 'overview' and not post:
                return JSONResponse({'endpoint': self.origin + '/mcp/'+self.store.company_id(company), 'status': self.tools['kb_sync_status'](knowledge_path=company),
                    'tools': self.catalog(), 'events': self.store.events(username=None if admin else user['username']),
                    'statistics': self.store.statistics(None if admin else user['username'])})
            if action == 'ai/jobs' and not post:
                jobs = self.jobs()
                return JSONResponse({'jobs': [r for r in jobs.listing(user['username'], admin, company) if visible_job(r)], 'worker': jobs.worker_status()})
            if action == 'ai/jobs' and post:
                if body.get('source', 'chat') == 'eval' and not admin:
                    return JSONResponse({'error': '仅管理员可提交评测任务'}, 403)
                result = self.jobs().submit(user['username'], body.get('kind'), body.get('question', ''),
                    body.get('start_date', ''), body.get('end_date', ''), body.get('work_notes', ''),
                    body.get('conversation_id',''),body.get('request_id',''),company,body.get('source','chat'),body.get('expected_config_revision',''),access)
                self.store.audit(user['username'], 'ai_submitted', True)
                return JSONResponse(result)
            if action == 'ai/result' and not post:
                authorized_job(request.query_params.get('id',''))
                return JSONResponse(self.jobs().result(user['username'], request.query_params.get('id'), admin, company))
            if action == 'ai/conversations' and not post:
                return JSONResponse({'conversations':[r for r in self.jobs().conversations(user['username'],company) if visible_job(r,True)]})
            if action == 'ai/history' and not post:
                authorized_job(conversation=request.query_params.get('id',''))
                return JSONResponse(self.jobs().history(user['username'],request.query_params.get('id',''),company))
            if action == 'ai/conversations/title' and post:
                return JSONResponse(self.jobs().rename(user['username'],body.get('id',''),body.get('title'),company))
            if action == 'ai/conversations/delete' and post:
                return JSONResponse(self.jobs().delete_conversation(user['username'],body.get('id',''),company))
            if action == 'ai/cancel' and post:
                return JSONResponse(self.jobs().cancel(user['username'],body.get('id'),company))
            if action == 'ai/settings' and admin:
                result=self.jobs().settings(body if post else None,company)
                if post: self.store.audit(user['username'],'ai_settings_updated',True)
                return JSONResponse(result)
            if action == 'ai/models' and admin:
                return JSONResponse(self.jobs().request_models(company) if post else self.jobs().models(company))
            if action == 'ai/events' and not post:
                from wen_ai_workspace.api.stream import response
                owner=user['username']; ident=request.query_params.get('id','')
                authorized_job(ident)
                jobs=self.jobs(); jobs.result(owner,ident,company=company)
                cursor=int(request.headers.get('last-event-id') or request.query_params.get('after','0'))
                if not 0<=cursor<2**63: raise ValueError('无效事件编号')
                if self.streams.get(owner,0)>=2 or sum(self.streams.values())>=16:
                    return JSONResponse({'error':'流式连接已达上限，请关闭其他窗口'},429)
                self.streams[owner]=self.streams.get(owner,0)+1
                def release():
                    remaining=self.streams.get(owner,1)-1
                    if remaining: self.streams[owner]=remaining
                    else: self.streams.pop(owner,None)
                def still_authorized():
                    try:return self.store.session(raw) and authorized_job(ident)
                    except ValueError:return False
                return response(jobs,owner,ident,cursor,still_authorized,release)
            if action == 'password' and post:
                if self.password_slots.locked():
                    return JSONResponse({'error': '请稍后再试'}, 429)
                async with self.password_slots:
                    # Reuse the persistent password failure limiter for current-password checks.
                    checked = await run_in_threadpool(self.store.verify_password, user['username'],
                        body.get('current'), request.client.host if request.client else 'unknown')
                    if not checked:
                        return JSONResponse({'error': '当前密码不正确'}, 403)
                    await run_in_threadpool(self.store.change_password, user['id'], body.get('current'), body.get('password'))
                return JSONResponse({'ok': True, 'reauthenticate': True})
            if action == 'users' and admin and not post:
                return JSONResponse({'users': [dict(u,companies=[c['name'] for c in self.store.companies(u['username'])]) for u in self.store.users()], 'companies':self.store.companies()})
            if action=='keys' and not post:
                target=body.get('user_id') or request.query_params.get('user_id')
                if target and (not admin and str(user['id'])!=str(target)):raise ValueError('无权管理其他账号Key')
                return JSONResponse({'keys':self.store.keys(int(target) if target else user['id'],company=company)})
            if action=='keys' and post:
                target=body.get('user_id',user['id'])
                if type(target) is not int or (target!=user['id'] and not admin):raise ValueError('无权管理其他账号Key')
                account=next((u for u in self.store.users() if u['id']==target and u['enabled']),None)
                if not account:raise ValueError('账号不存在或已停用')
                return JSONResponse(self.store.create_key(account,body.get('name',''),company))
            if action=='keys/revoke' and post:
                self.store.revoke_key(user,body.get('id',''))
                return JSONResponse({'ok':True})
            if action == 'users' and admin and post:
                if self.password_slots.locked():
                    return JSONResponse({'error': '请稍后再试'}, 429)
                async with self.password_slots:
                    uid = await run_in_threadpool(self.store.create_user, body.get('username'), body.get('password'), body.get('role', 'viewer'))
                self.store.audit(user['username'], 'user_created', True)
                return JSONResponse({'id': uid})
            if action == 'users/enabled' and admin and post:
                if type(body.get('enabled')) is not bool or type(body.get('id')) is not int:
                    raise ValueError('无效账号状态')
                self.store.set_user_enabled(user, body['id'], body['enabled'])
                return JSONResponse({'ok': True})
            if action == 'users/role' and admin and post:
                self.store.set_user_role(user, body.get('id'), body.get('role'))
                return JSONResponse({'ok': True})
            if action == 'users/password' and admin and post:
                if self.password_slots.locked():
                    return JSONResponse({'error': '请稍后再试'}, 429)
                async with self.password_slots:
                    await run_in_threadpool(self.store.reset_password, user, body.get('id'), body.get('password'))
                return JSONResponse({'ok': True})
            if action == 'tool' and post:
                name, args = body.get('name'), body.get('arguments', {})
                if name not in self.tools or not isinstance(args, dict):
                    raise ValueError('工具或参数无效')
                write = name in {'kb_save', 'kb_propose_update'}
                if write and body.get('confirmed') is not True:
                    return JSONResponse({'error': '写入需要明确确认'}, 403)
                args.setdefault('knowledge_path',company)
                fn = self.tools[name]
                inspect.signature(fn).bind(**args)
                for key, value in args.items():
                    annotation = inspect.signature(fn).parameters[key].annotation
                    if type(value) is not annotation:
                        raise ValueError('参数类型错误：' + key)
                started, token = time.monotonic(), self.role.set('write')
                actor_token = self.principal.set(user['username'])
                try:
                    result = await run_in_threadpool(fn, **args)
                except (ValueError, OSError, TypeError):
                    self.store.audit(user['username'], name, False, int((time.monotonic() - started) * 1000))
                    raise
                finally:
                    self.role.reset(token)
                    self.principal.reset(actor_token)
                self.store.audit(user['username'], name, True, int((time.monotonic() - started) * 1000))
                return JSONResponse({'result': result})
            return JSONResponse({'error': '无权操作或接口不存在'}, 403)
        except (ValueError, TypeError, KeyError, OSError) as error:
            # Filesystem exceptions can contain internal paths; never return those.
            message = '文档不存在或无法访问' if isinstance(error, OSError) else str(error)[:200]
            return JSONResponse({'error': message or '请求无效'}, 400)

        finally:
            if request_actor is not None:self.principal.reset(request_actor)
            if request_role is not None:self.role.reset(request_role)
