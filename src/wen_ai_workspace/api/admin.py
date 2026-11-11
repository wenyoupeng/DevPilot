"""Same-origin, password-authenticated administration; no remote command execution."""
import asyncio
import inspect
import json
import os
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
        self.skill_upload_slots = asyncio.Semaphore(1)
        self.attempts = {}
        self.streams = {}
        from wen_ai_workspace.evaluation import EvalStore
        self.evaluations = EvalStore()
        from wen_ai_workspace.skills.store import Skills, Outbox
        self.skills = Skills(self.store.path.parent, Outbox(os.environ.get('KB_SKILLS_OUTBOX', str(self.store.path.parent / 'skills-outbox'))))
        self.skills.recover_outbox()
        from wen_ai_workspace.platform_content import Content
        self.content = Content(self.store.path.parent)
        from wen_ai_workspace.video_library import VideoLibrary
        self.videos = VideoLibrary(self.store.path.parent)
        self.video_upload_slots = asyncio.Semaphore(2)
        self.static = Path(__file__).resolve().parents[1] / 'web'
        self.web = Starlette(routes=[Route('/', self.home), Route('/admin', self.home),
            Route('/admin/', self.page), Route('/admin/{asset}', self.asset),
            Route('/api/admin/{action:path}', self.api, methods=['GET', 'POST'])])

    @property
    def request_windows(self):
        return self.wrapped.request_windows

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http' and scope['path'].startswith(('/api/admin/personas/', '/api/personas/', '/personas/')):
            return await JSONResponse({'error': 'Not found'}, 404)(scope, receive, send)
        if scope['type'] == 'http' and scope['path'].startswith('/api/admin/videos/'):
            return await self.video_request(scope, receive, send)
        large = scope['type'] == 'http' and scope['path'] in {'/api/admin/skills/import', '/api/admin/skills/save', '/api/admin/skills/create'}
        if not large:
            return await self._serve(scope, receive, send)
        request = Request(scope)
        if request.headers.get('host') != urlsplit(self.origin).netloc:
            return await JSONResponse({'error':'Invalid host'},421)(scope,receive,send)
        if scope['method'] != 'POST' or request.headers.get('origin') != self.origin:
            return await JSONResponse({'error':'来源或请求方法无效'},403)(scope,receive,send)
        session = await run_in_threadpool(self.store.session, request.cookies.get(self.cookie))
        if not session:
            return await JSONResponse({'error':'请先登录'},401)(scope,receive,send)
        if not __import__('hmac').compare_digest(request.headers.get('x-csrf-token',''),session['csrf']):
            return await JSONResponse({'error':'会话验证失败'},403)(scope,receive,send)
        length = request.headers.get('content-length','0')
        if not length.isascii() or not length.isdigit() or int(length) > 42*1024*1024:
            return await JSONResponse({'error':'Request too large'},413)(scope,receive,send)
        if self.skill_upload_slots.locked():
            return await JSONResponse({'error':'另一个技能上传正在处理，请稍后重试'},429)(scope,receive,send)
        async with self.skill_upload_slots:
            return await self._serve(scope, receive, send)

    async def video_request(self, scope, receive, send):
        request = Request(scope, receive=receive)
        if request.headers.get('host') != urlsplit(self.origin).netloc:
            response = JSONResponse({'error':'Invalid host'}, 421)
        else:
            session = await run_in_threadpool(self.store.session, request.cookies.get(self.cookie))
            if not session:
                response = JSONResponse({'error':'请先登录'}, 401)
            elif request.method not in ('GET', 'POST'):
                response = JSONResponse({'error':'请求方法无效'}, 405)
            elif request.method == 'POST' and (request.headers.get('origin') != self.origin or not __import__('hmac').compare_digest(request.headers.get('x-csrf-token', ''), session['csrf'])):
                response = JSONResponse({'error':'会话验证失败'}, 403)
            else:
                action = scope['path'].removeprefix('/api/admin/videos/')
                length = request.headers.get('content-length', '')
                if request.method == 'POST' and action != 'upload' and (not length.isdigit() or int(length) > 65536):
                    response = JSONResponse({'error':'请求过大'}, 413)
                else:
                    user = await run_in_threadpool(self.store.identity, session['user_id'])
                    if action == 'upload':
                        async with self.video_upload_slots:
                            response = await self.videos.handle(request, user, action)
                    else:
                        response = await self.videos.handle(request, user, action)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        await response(scope, receive, send)

    async def _serve(self, scope, receive, send):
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
            large_skill_request = scope['path'] in {'/api/admin/skills/import', '/api/admin/skills/save', '/api/admin/skills/create'}
            if size > (42 * 1024 * 1024 if large_skill_request else 768 * 1024):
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
        if name not in {'app.js', 'ai.js', 'ui.js', 'nav.js', 'connection.js', 'eval.js', 'models.js', 'retrieval.js', 'glossary.js', 'proxy.js', 'accounts.js', 'employees.js', 'skills.js', 'skills.css', 'style.css', 'content.js', 'content.css', 'videos.js', 'videos.css'}:
            return JSONResponse({'error': 'Not found'}, 404)
        return FileResponse(self.static / name, media_type='text/javascript' if name.endswith('.js') else 'text/css')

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
                    self.store.identity(session['user_id']) if session else None,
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
            user = self.store.identity(session['user_id'])
            platform_admin = user['role'] == 'admin'
            admin = user['role'] == 'owner'
            request_actor=self.principal.set(user['username'])
            request_role=self.role.set('write')
            company=__import__('urllib.parse',fromlist=['unquote']).unquote(request.headers.get('x-knowledge-path','')) or body.get('knowledge_path') or request.query_params.get('knowledge_path','')
            if not platform_admin:
                requested = [__import__('urllib.parse',fromlist=['unquote']).unquote(request.headers.get('x-knowledge-path','')),
                             body.get('knowledge_path'), request.query_params.get('knowledge_path')]
                if any(value and value != user['company'] for value in requested):
                    return JSONResponse({'error':'只能访问账号绑定公司'},403)
            if action=='companies' and not post:
                return JSONResponse({'companies':[self.store.company(user['username'],c['name']) for c in self.store.companies(user['username'])], 'all_companies':self.store.companies() if platform_admin else [], 'version':__import__('wen_ai_workspace.clients.catalog',fromlist=['VERSION']).VERSION})
            if action=='companies' and post and (platform_admin or admin):
                if not platform_admin and body.get('name')!=user['company']:
                    return JSONResponse({'error':'只能维护本公司的项目配置'},403)
                if 'git_aliases' in body:self.store.configure_company_with_git(user['username'],body.get('name'),body.get('projects'),body['git_aliases'])
                else:self.store.configure_company(user['username'],body.get('name'),body.get('projects'))
                self.tenants.publish();return JSONResponse({'ok':True,'status':'provisioning; refresh within 60 seconds'})
            if action=='git-projects' and (platform_admin or admin):
                selected=body.get('name') if post else request.query_params.get('name','')
                if not platform_admin and selected!=user['company']:
                    return JSONResponse({'error':'只能维护本公司的 Git 地址'},403)
                if post:
                    self.store.configure_git_aliases(user['username'],selected,body.get('aliases'))
                    return JSONResponse({'ok':True})
                return JSONResponse({'aliases':self.store.git_project_aliases(selected)})
            if action=='companies/membership':
                return JSONResponse({'error':'公司绑定不可直接修改，请创建独立公司账号'},403)
            if action=='retrieval/settings':
                if not platform_admin:return JSONResponse({'error':'检索配置仅对平台管理员开放'},403)
                selected=company or body.get('company') or request.query_params.get('company','')
                if selected not in {row['name'] for row in self.store.companies()}:raise ValueError('未知公司')
                from wen_ai_workspace.knowledge.retrieval import RETRIEVAL_DEFAULTS, load_config, save_config
                if post:
                    saved=save_config(selected,body.get('retrieval'),body.get('expected_revision',''))
                    self.store.audit(user['username'],'retrieval_configured',True)
                    return JSONResponse(saved)
                return JSONResponse({**load_config(selected),'defaults':dict(RETRIEVAL_DEFAULTS)})
            if action=='retrieval/index':
                if not platform_admin:return JSONResponse({'error':'索引管理仅对平台管理员开放'},403)
                selected=company or body.get('company') or request.query_params.get('company','')
                if selected not in {row['name'] for row in self.store.companies()}:raise ValueError('未知公司')
                from wen_ai_workspace.knowledge import vectors
                if not post:return JSONResponse(vectors.build_status(selected))
                from wen_ai_workspace.knowledge.core import Knowledge
                from wen_ai_workspace.knowledge.retrieval import company_config
                library=Path(os.environ.get('KB_LIBRARY','/var/lib/kb-mcp-library'))/selected
                kb=Knowledge(library,vectors._state_dir(),enforce_quota=False)
                cfg=company_config(selected)['retrieval'];rebuild=body.get('operation')=='rebuild'
                try:stats=await run_in_threadpool(vectors.build_index,kb,selected,cfg,rebuild)
                except Exception as exc:return JSONResponse({'error':str(exc)[:200]},400)
                self.store.audit(user['username'],'retrieval_index_rebuilt' if rebuild else 'retrieval_index_built',True)
                return JSONResponse({'ok':True,'stats':stats})
            if action in ('prompts', 'todos') or action.startswith(('prompts/', 'todos/')):
                from wen_ai_workspace.platform_content import content_api
                return await run_in_threadpool(content_api, self, request, user, action, body, post)
            from wen_ai_workspace.api.accounts import account_api, ADMIN_COMPANY_ACTIONS
            account_response = await account_api(self, request, user, action, body, post)
            if account_response is not None:
                return account_response
            if action.startswith('proxy/'):
                return JSONResponse({'error':'代理设置仅对平台管理员开放'},403)
            if action in ('ai/settings', 'ai/models', 'ai/connection'):
                return JSONResponse({'error':'模型配置仅对平台管理员开放'},403)
            if not company:
                choices=self.store.companies(user['username'])
                if len(choices)!=1:raise ValueError('请明确选择公司')
                company=choices[0]['name']
            if platform_admin:
                if action not in ADMIN_COMPANY_ACTIONS:
                    return JSONResponse({'error':'平台管理员不能访问公司业务，请使用公司账号'},403)
                company_info=next((c for c in self.store.companies() if c['name']==company),None)
                if not company_info:raise ValueError('请选择已登记的目标公司')
                access={'projects':sorted(set(company_info['projects'].values())),'shared_read':True,'unrestricted':True}
            else:
                company_info=self.store.company(user['username'],company)
                access=self.store.access_scope(user['username'],company)
            if action.startswith(('skills/', 'skill-factory/')):
                from wen_ai_workspace.skills.http import web_api
                return await run_in_threadpool(web_api,self,request,company,user,action,body,post)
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
                if action=='employees/session' and post:
                    # 用户在自己浏览器里登录后导出的登录态。只接收 zhipin 域 cookies，
                    # 交给员工进程应用一次；登录是否有效仍由站点接口确认，不盲信文件。
                    cookies=body.get('cookies') if isinstance(body,dict) else body
                    if not isinstance(cookies,list) or not cookies or len(cookies)>200:
                        return JSONResponse({'error':'登录态文件格式不正确，需要 Playwright 导出的 cookies'},400)
                    accepted=[]
                    for c in cookies:
                        if not isinstance(c,dict) or not isinstance(c.get('name'),str) or not isinstance(c.get('domain'),str):continue
                        domain=c['domain']
                        if not (domain.endswith('zhipin.com') or domain.endswith('bosszhipin.com')):continue
                        clean={'name':c['name'][:256],'value':str(c.get('value',''))[:4096],'domain':domain[:253],'path':str(c.get('path','/'))[:512]}
                        if isinstance(c.get('expires'),(int,float)):clean['expires']=float(c['expires'])
                        for flag in ('httpOnly','secure'):
                            if isinstance(c.get(flag),bool):clean[flag]=c[flag]
                        if c.get('sameSite') in ('Strict','Lax','None'):clean['sameSite']=c['sameSite']
                        accepted.append(clean)
                    if not accepted:return JSONResponse({'error':'文件中没有 zhipin.com / bosszhipin.com 域的登录凭证'},400)
                    import hashlib,os
                    root=Path(os.environ.get('KB_EMPLOYEE_QUEUE','/var/lib/kb-employees'))
                    if root.is_symlink():return JSONResponse({'error':'员工队列不可用'},500)
                    folder=root/'session-import'
                    try:
                        folder.mkdir(mode=0o2770,exist_ok=True)
                        if folder.is_symlink():return JSONResponse({'error':'员工队列不可用'},500)
                        digest=hashlib.sha256((company+'\0'+owner).encode()).hexdigest()
                        tmp=folder/(digest+'.tmp');target=folder/(digest+'.json')
                        tmp.write_text(json.dumps({'cookies':accepted},ensure_ascii=False),encoding='utf-8')
                        os.chmod(tmp,0o640);tmp.rename(target)
                    except OSError:return JSONResponse({'error':'登录态保存失败'},500)
                    self.store.audit(owner,'employee_session_imported',True)
                    return JSONResponse({'imported':len(accepted)})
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
                self.jobs().authorize_scope(user['username'],company,access,ident,conversation)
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
                return JSONResponse(data)
            if action=='connection/installer' and not post:
                return FileResponse(Path(__file__).resolve().parents[1]/'clients'/'install.py',media_type='text/x-python',filename='wen-kb-client.py')
            if action == 'search-details' and not post:
                return JSONResponse({'records': self.store.search_details(user['username'], company)})
            if action == 'overview' and not post:
                return JSONResponse({'endpoint': self.origin + '/mcp/'+self.store.company_id(company), 'status': self.tools['kb_sync_status'](knowledge_path=company),
                    'tools': self.catalog(), 'events': self.store.events(username=None if admin else user['username']),
                    'statistics': self.store.statistics(None if admin else user['username']),
                    'search_statistics': self.store.statistics(user['username'])})
            if action == 'ai/jobs' and not post:
                jobs = self.jobs()
                return JSONResponse({'jobs': [r for r in jobs.listing(user['username'], admin, company) if visible_job(r)], 'worker': jobs.worker_status()})
            if action == 'ai/jobs' and post:
                if body.get('source', 'chat') not in ('chat', 'eval'):
                    raise ValueError('请通过对应的工厂接口提交生成任务')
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
            if action=='keys' and not post:
                target=body.get('user_id') or request.query_params.get('user_id')
                account=next((u for u in self.store.users() if u['id']==int(target or user['id'])),None)
                if not account or not self.store.manages(user,account,allow_self=True):raise ValueError('无权管理其他账号Key')
                return JSONResponse({'keys':self.store.keys(int(target) if target else user['id'],company=company)})
            if action=='keys' and post:
                target=body.get('user_id',user['id'])
                if type(target) is not int or target!=user['id']:raise ValueError('只能签发自己的Key')
                account=next((u for u in self.store.users() if u['id']==target and u['enabled']),None)
                if not account:raise ValueError('账号不存在或已停用')
                return JSONResponse(self.store.create_key(account,body.get('name',''),company))
            if action=='keys/revoke' and post:
                self.store.revoke_key(user,body.get('id',''))
                return JSONResponse({'ok':True})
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
