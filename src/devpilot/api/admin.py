"""Same-origin, password-authenticated administration; no remote command execution."""

import asyncio
import inspect
import logging
import os
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.routing import Route

from devpilot.config import personal_company


def _eval_case_row(row, ident):
    for case in row["cases"]:
        if case["case_id"] == ident:
            return case
    return None


def _eval_case_page(row, query):
    from devpilot.evaluation import pagination

    page, size = pagination(query)
    cases = row["cases"]
    if query.get("outcome") == "failed":
        cases = [c for c in cases if not c["passed"]]
    return {
        "cases": [
            {
                k: v
                for k, v in c.items()
                if k
                not in {
                    "answer",
                    "citations",
                    "sources",
                    "hits",
                    "assertions",
                    "expected_sources",
                    "expected_checkpoints",
                }
            }
            for c in cases[(page - 1) * size : page * size]
        ],
        "total": len(cases),
        "page": page,
        "page_size": size,
        "details_available": row["details_available"],
    }


def _csrf_valid(request, session, post):
    return not post or __import__("hmac").compare_digest(
        request.headers.get("x-csrf-token", ""), session["csrf"]
    )


def _requested_company(request, body, user, platform_admin):
    unquote = __import__("urllib.parse", fromlist=["unquote"]).unquote
    company = (
        unquote(request.headers.get("x-knowledge-path", ""))
        or body.get("knowledge_path")
        or request.query_params.get("knowledge_path", "")
    )
    if not platform_admin:
        requested = [
            unquote(request.headers.get("x-knowledge-path", "")),
            body.get("knowledge_path"),
            request.query_params.get("knowledge_path"),
        ]
        if any(value and value != user["company"] for value in requested):
            return company, True
    return company, False


def _clone_personal_sources(store, username, company):
    """Personal-workspace projects get background clones after alias changes."""
    from devpilot.api.rd import PERSONAL_COMPANY, _delivery_config
    from devpilot.rd.sources import ensure_clone, ssh_remote

    if company != PERSONAL_COMPANY:
        return []
    aliases = store.git_project_aliases(company)
    root = Path(os.environ.get("KB_RD_ROOT") or store.path.parent / "rd") / "sources"
    pending = []
    for project in store.company_git_projects(company):
        if (root / project["id"] / ".git").is_dir():
            continue
        url = ssh_remote(aliases.get(project["name"]))
        if url is not None:
            pending.append((project["id"], project["name"], url))
    if not pending:
        return []
    remote = _delivery_config()

    def work():
        for project_id, name, url in pending:
            try:
                ensure_clone(root, project_id, url, remote)
            except (OSError, RuntimeError, ValueError) as error:
                logging.getLogger(__name__).warning("项目 %s 后台拉取失败: %s", name, error)

    threading.Thread(target=work, daemon=True, name="rd-source-clone").start()
    return [name for _, name, _ in pending]


def _rd_sources_root(store):
    return Path(os.environ.get("KB_RD_ROOT") or store.path.parent / "rd") / "sources"


def _account_project_row(store, company, project, aliases=None):
    from devpilot.api.rd import PERSONAL_COMPANY
    from devpilot.rd.sources import clone_branch_info, ssh_remote

    aliases = aliases if aliases is not None else store.git_project_aliases(company)
    remotes = aliases.get(project["name"], [])
    url = ssh_remote(remotes)
    enabled = company == PERSONAL_COMPANY
    info = (
        clone_branch_info(_rd_sources_root(store) / project["id"])
        if enabled
        else {
            "status": "rd_disabled",
            "empty": False,
            "branches": [],
            "default_branch": None,
            "current_branch": None,
            "error": "",
        }
    )
    status = "rd_disabled" if not enabled else "no_ssh_remote" if not url else info["status"]
    return {
        "id": project["id"],
        "name": project["name"],
        "remote": url or "",
        "remotes": remotes,
        "status": status,
        "rd_enabled": enabled,
        "empty": bool(info.get("empty")),
        "branches": info.get("branches", []),
        "default_branch": info.get("default_branch"),
        "current_branch": info.get("current_branch"),
        "connectivity": "unchecked",
        "connection_error": "",
        "error": info.get("error", ""),
    }


def _personal_project(store, company, project_name):
    from devpilot.api.rd import PERSONAL_COMPANY
    from devpilot.rd.sources import ssh_remote

    if company != PERSONAL_COMPANY:
        raise ValueError("研发组仓库同步目前仅支持「personal」")
    if not isinstance(project_name, str) or not project_name.strip():
        raise ValueError("请选择项目")
    aliases = store.git_project_aliases(company)
    project = next(
        (
            item
            for item in store.company_git_projects(company)
            if item["name"] == project_name.strip()
        ),
        None,
    )
    if project is None:
        raise ValueError("项目未登记或没有 Git 地址")
    url = ssh_remote(aliases.get(project["name"]))
    if url is None:
        raise ValueError("项目没有 SSH 形式的 Git 地址")
    return project, url, aliases


def _probe_account_project(store, company, project_name):
    from devpilot.api.rd import _delivery_config
    from devpilot.rd.sources import probe_remote

    project, url, aliases = _personal_project(store, company, project_name)
    probe = probe_remote(url, _delivery_config())
    row = _account_project_row(store, company, project, aliases)
    row.update(
        {
            "connectivity": "ok" if probe["ok"] else "failed",
            "connection_error": probe["error"],
            "remote_empty": probe["empty"],
            "remote_branches": probe["branches"],
            "remote_default_branch": probe["default_branch"],
        }
    )
    return row


def _pull_account_project(store, company, project_name):
    from devpilot.api.rd import _delivery_config
    from devpilot.rd.sources import ensure_clone, fetch_clone

    project, url, aliases = _personal_project(store, company, project_name)
    root = _rd_sources_root(store)
    target = root / project["id"]
    error = ""
    try:
        if (target / ".git").is_dir():
            fetch_clone(target, _delivery_config())
        else:
            ensure_clone(root, project["id"], url, _delivery_config())
    except RuntimeError as exc:
        error = str(exc)[:500]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        error = "项目仓库同步失败"
    row = _account_project_row(store, company, project, aliases)
    row["pulled"] = not error
    row["connectivity"] = "failed" if error else "ok"
    if error:
        row["status"] = "failed"
        row["error"] = error
        row["connection_error"] = error
    return row


class AdminWeb:
    def __init__(
        self,
        wrapped,
        store,
        tools,
        role,
        origin,
        status,
        jobs,
        principal,
        tenants=None,
        guests=None,
    ):
        self.wrapped, self.store, self.tools, self.role = wrapped, store, tools, role
        self.origin, self.status = origin.rstrip("/"), status
        self.jobs, self.principal, self.tenants = jobs, principal, tenants
        if guests is None:
            from devpilot.auth.guests import GuestStore

            guests = GuestStore(self.store.path.parent)
        self.guests = guests
        self.guest_cookie = "devpilot_guest"
        self.guest_attempts = {}
        parsed = urlsplit(self.origin)
        self.secure = parsed.scheme == "https"
        if not self.secure and parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise ValueError("Administration requires HTTPS")
        self.cookie = "__Host-kb_admin" if self.secure else "kb_admin_preview"
        self.password_slots = asyncio.Semaphore(2)
        self.skill_upload_slots = asyncio.Semaphore(1)
        self.attempts = {}
        self.streams = {}
        from devpilot.evaluation import EvalStore

        self.evaluations = EvalStore()
        from devpilot.skills.store import Outbox, Skills

        self.skills = Skills(
            self.store.path.parent,
            Outbox(
                os.environ.get("KB_SKILLS_OUTBOX", str(self.store.path.parent / "skills-outbox"))
            ),
        )
        self.skills.recover_outbox()
        from devpilot.platform_content import Content

        self.content = Content(self.store.path.parent)
        self.static = Path(__file__).resolve().parents[1] / "web"
        self.web = Starlette(
            routes=[
                Route("/", self.home),
                Route("/admin", self.home),
                Route("/admin/", self.page),
                Route("/admin/{asset}", self.asset),
                Route("/api/admin/{action:path}", self.api, methods=["GET", "POST"]),
                Route(
                    "/api/webhooks/gitee/pull-request",
                    self.gitee_pull_request_webhook,
                    methods=["POST"],
                ),
            ]
        )

    @property
    def request_windows(self):
        return self.wrapped.request_windows

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith(
            ("/api/admin/personas/", "/api/personas/", "/personas/")
        ):
            return await JSONResponse({"error": "Not found"}, 404)(scope, receive, send)
        large = scope["type"] == "http" and scope["path"] in {
            "/api/admin/skills/import",
            "/api/admin/skills/save",
            "/api/admin/skills/create",
        }
        if not large:
            return await self._serve(scope, receive, send)
        request = Request(scope)
        if request.headers.get("host") != urlsplit(self.origin).netloc:
            return await JSONResponse({"error": "Invalid host"}, 421)(scope, receive, send)
        if scope["method"] != "POST" or request.headers.get("origin") != self.origin:
            return await JSONResponse({"error": "来源或请求方法无效"}, 403)(scope, receive, send)
        session = await run_in_threadpool(self.store.session, request.cookies.get(self.cookie))
        if not session:
            return await JSONResponse({"error": "请先登录"}, 401)(scope, receive, send)
        if not __import__("hmac").compare_digest(
            request.headers.get("x-csrf-token", ""), session["csrf"]
        ):
            return await JSONResponse({"error": "会话验证失败"}, 403)(scope, receive, send)
        length = request.headers.get("content-length", "0")
        if not length.isascii() or not length.isdigit() or int(length) > 42 * 1024 * 1024:
            return await JSONResponse({"error": "Request too large"}, 413)(scope, receive, send)
        if self.skill_upload_slots.locked():
            return await JSONResponse({"error": "另一个技能上传正在处理，请稍后重试"}, 429)(
                scope, receive, send
            )
        async with self.skill_upload_slots:
            return await self._serve(scope, receive, send)

    async def _serve(self, scope, receive, send):
        if scope["type"] != "http" or not (
            scope["path"] in {"/", "/admin", "/api/webhooks/gitee/pull-request"}
            or scope["path"].startswith(("/admin/", "/api/admin/"))
        ):
            return await self.wrapped(scope, receive, send)
        # No trust in a caller-supplied Host, forwarded origin or cross-origin requests.
        headers = dict(scope.get("headers", []))
        if headers.get(b"host", b"").decode("latin1") != urlsplit(self.origin).netloc:
            return await JSONResponse({"error": "Invalid host"}, 421)(scope, receive, send)
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            size += len(msg.get("body", b""))
            large_skill_request = scope["path"] in {
                "/api/admin/skills/import",
                "/api/admin/skills/save",
                "/api/admin/skills/create",
            }
            if size > (42 * 1024 * 1024 if large_skill_request else 768 * 1024):
                return await JSONResponse({"error": "Request too large"}, 413)(scope, receive, send)
            chunks.append(msg)
            if not msg.get("more_body"):
                break

        async def replay():
            return chunks.pop(0) if chunks else await receive()

        async def secured(message):
            if message["type"] == "http.response.start":
                message["headers"] += [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    ),
                ]
            await send(message)

        await self.web(scope, replay, secured)

    async def home(self, request):
        return RedirectResponse("/admin/")

    async def page(self, request):
        return FileResponse(self.static / "index.html")

    async def asset(self, request):
        name = request.path_params["asset"]
        if name not in {
            "app.js",
            "ai.js",
            "ui.js",
            "nav.js",
            "connection.js",
            "eval.js",
            "models.js",
            "retrieval.js",
            "glossary.js",
            "proxy.js",
            "accounts.js",
            "rd.js",
            "rd.css",
            "studio.js",
            "skills.js",
            "skills.css",
            "style.css",
            "content.js",
            "content.css",
        }:
            return JSONResponse({"error": "Not found"}, 404)
        return FileResponse(
            self.static / name, media_type="text/javascript" if name.endswith(".js") else "text/css"
        )

    def catalog(self):
        result = []
        for name, fn in self.tools.items():
            params = []
            for p in inspect.signature(fn).parameters.values():
                params.append(
                    {
                        "name": p.name,
                        "type": "integer" if p.annotation is int else "string",
                        "required": p.default is inspect.Parameter.empty,
                        "default": None if p.default is inspect.Parameter.empty else p.default,
                    }
                )
            result.append(
                {
                    "name": name,
                    "description": inspect.getdoc(fn).split("\n\n")[0],
                    "write": name in {"kb_save", "kb_propose_update"},
                    "parameters": params,
                }
            )
        return result

    async def _company_section(
        self, request, user, company, platform_admin, admin, action, body, post
    ):
        if action == "companies" and not post:
            return JSONResponse(self._companies_payload(user, platform_admin))
        if action in ("companies", "git-projects/probe", "git-projects/pull", "git-projects") and (
            platform_admin or admin
        ):
            return self._company_git_actions(request, user, platform_admin, action, body, post)
        if action == "companies/membership":
            return JSONResponse({"error": "公司绑定不可直接修改，请创建独立公司账号"}, 403)
        if action in ("retrieval/settings", "retrieval/index"):
            return await self._retrieval_actions(
                request, user, company, platform_admin, action, body, post
            )
        return None

    async def _preauth_action(self, request, session, action, body, post):
        if action == "session" and not post:
            return JSONResponse(await self._session_payload(request, session))
        if action == "login" and post:
            return await self._login(request, body)
        if action == "guest/login" and post:
            return await self._guest_login(request, body)
        return None

    def _reset_tokens(self, request_actor, request_role):
        if request_actor is not None:
            self.principal.reset(request_actor)
        if request_role is not None:
            self.role.reset(request_role)

    def _companies_payload(self, user, platform_admin):
        return {
            "companies": [
                self.store.company(user["username"], c["name"])
                for c in self.store.companies(user["username"])
            ],
            "all_companies": self.store.companies() if platform_admin else [],
            "version": __import__("devpilot.clients.catalog", fromlist=["VERSION"]).VERSION,
        }

    async def _platform_gate(self, request, user, platform_admin, action, body, post):
        if action in ("prompts", "todos") or action.startswith(("prompts/", "todos/")):
            from devpilot.platform_content import content_api

            return await run_in_threadpool(content_api, self, request, user, action, body, post)
        from devpilot.api.accounts import ADMIN_COMPANY_ACTIONS, account_api

        account_response = await account_api(self, request, user, action, body, post)
        if account_response is not None:
            return account_response
        if action.startswith("proxy/"):
            return JSONResponse({"error": "代理设置仅对平台管理员开放"}, 403)
        if action in ("ai/settings", "ai/models", "ai/connection"):
            return JSONResponse({"error": "模型配置仅对平台管理员开放"}, 403)
        from devpilot.config import admin_full_access

        if platform_admin and action not in ADMIN_COMPANY_ACTIONS and not admin_full_access():
            return JSONResponse({"error": "平台管理员不能访问公司业务，请使用公司账号"}, 403)
        return None

    async def _business_actions(
        self,
        request,
        user,
        company,
        company_info,
        admin,
        platform_admin,
        action,
        body,
        post,
        access,
        raw,
    ):
        authorized_job, visible_job = self._job_scopes(user["username"], company, access)
        if action.startswith(("skills/", "skill-factory/")):
            from devpilot.skills.http import web_api

            return await run_in_threadpool(
                web_api, self, request, company, user, action, body, post
            )
        if action.startswith("rd/"):
            from devpilot.api.rd import rd_api

            return await run_in_threadpool(
                rd_api, self.store, request, company, user, action, body, post, self.skills
            )
        if action.startswith("employees/"):
            return JSONResponse({"error": "BOSS 直聘职位采集员已下线"}, 410)

        if action.startswith("eval/"):
            return await self._eval_actions(request, company, admin, action, post)
        if (
            action
            in (
                "connection",
                "connection/installer",
                "search-details",
                "overview",
                "ai/enabled-models",
                "ai/jobs",
            )
            and not post
        ):
            return self._read_actions(
                request, user, company, company_info, admin, action, visible_job
            )
        if action == "ai/jobs" and post:
            return self._submit_job(user, company, admin, body, access)
        if action in (
            "ai/result",
            "ai/conversations",
            "ai/history",
            "ai/conversations/title",
            "ai/conversations/delete",
            "ai/cancel",
        ):
            return self._ai_read(
                request, user, company, admin, action, body, post, authorized_job, visible_job
            )
        if action == "ai/events" and not post:
            return self._ai_events(request, user, company, raw, authorized_job)
        if action in ("keys", "keys/revoke"):
            return self._keys_actions(request, user, company, action, body, post)
        if action == "tool" and post:
            return await self._invoke_tool(user, company, body)
        return JSONResponse({"error": "无权操作或接口不存在"}, 403)

    def _logout(self, raw):
        self.store.logout(raw)
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            self.cookie, path="/", secure=self.secure, httponly=True, samesite="strict"
        )
        return response

    async def _json_body(self, request, post):
        if not post:
            return {}, None
        if request.headers.get("origin") != self.origin:
            return None, JSONResponse({"error": "来源验证失败"}, 403)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return None, JSONResponse({"error": "需要 JSON 请求"}, 415)
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("无效请求")
        return body, None

    def _read_actions(self, request, user, company, company_info, admin, action, visible_job):
        if action == "connection":
            from devpilot.clients.catalog import catalog

            return JSONResponse(catalog(self.origin, company, company_info["projects"]))
        if action == "connection/installer":
            return FileResponse(
                Path(__file__).resolve().parents[1] / "clients" / "install.py",
                media_type="text/x-python",
                filename="devpilot-client.py",
            )
        if action == "search-details":
            return JSONResponse({"records": self.store.search_details(user["username"], company)})
        if action == "overview":
            return JSONResponse(
                {
                    "endpoint": self.origin + "/mcp/" + self.store.company_id(company),
                    "status": self.tools["kb_sync_status"](knowledge_path=company),
                    "tools": self.catalog(),
                    "events": self.store.events(username=None if admin else user["username"]),
                    "statistics": self.store.statistics(None if admin else user["username"]),
                    "search_statistics": self.store.statistics(user["username"]),
                }
            )
        if action == "ai/enabled-models":
            return JSONResponse(self.jobs().enabled_models(company))
        jobs = self.jobs()
        return JSONResponse(
            {
                "jobs": [
                    r for r in jobs.listing(user["username"], admin, company) if visible_job(r)
                ],
                "worker": jobs.worker_status(),
            }
        )

    async def _guest_fallback(self, request, action, body, post):
        from devpilot.config import guest_mode

        if guest_mode():
            guest_session = await run_in_threadpool(
                self.guests.session, request.cookies.get(self.guest_cookie)
            )
            if guest_session:
                from devpilot.api.guest import guest_api

                return await guest_api(self, request, guest_session, action, body, post)
        return JSONResponse({"error": "请先登录"}, 401)

    async def _session_payload(self, request, session):
        from devpilot.config import admin_full_access, guest_mode

        payload = {
            "configured": self.store.configured(),
            "user": self.store.identity(session["user_id"]) if session else None,
            "csrf": session["csrf"] if session else None,
            "guest_mode": guest_mode(),
            "rd_company": personal_company(),
            "admin_full_access": admin_full_access(),
        }
        if not session and guest_mode():
            from devpilot.api.guest import identity as guest_identity
            from devpilot.api.guest import status_payload

            guest_session = await run_in_threadpool(
                self.guests.session, request.cookies.get(self.guest_cookie)
            )
            if guest_session:
                payload["user"] = guest_identity(guest_session)
                payload["csrf"] = guest_session["csrf"]
                payload["guest"] = status_payload(self, guest_session)
        return payload

    def _resolve_company(self, user, company, platform_admin, action):
        from devpilot.api.accounts import ADMIN_COMPANY_ACTIONS

        if not company:
            choices = self.store.companies(user["username"])
            if len(choices) != 1:
                raise ValueError("请明确选择公司")
            company = choices[0]["name"]
        if platform_admin:
            from devpilot.config import admin_full_access

            if action not in ADMIN_COMPANY_ACTIONS and not admin_full_access():
                return JSONResponse({"error": "平台管理员不能访问公司业务，请使用公司账号"}, 403)
            company_info = next((c for c in self.store.companies() if c["name"] == company), None)
            if not company_info:
                raise ValueError("请选择已登记的目标公司")
            access = {
                "projects": sorted(set(company_info["projects"].values())),
                "shared_read": True,
                "unrestricted": True,
            }
        else:
            company_info = self.store.company(user["username"], company)
            access = self.store.access_scope(user["username"], company)
        return company, company_info, access

    def _job_scopes(self, username, company, access):
        def authorized_job(ident="", conversation=""):
            self.jobs().authorize_scope(username, company, access, ident, conversation)
            return True

        def visible_job(row, conversation=False):
            try:
                return (
                    authorized_job(conversation=row["id"])
                    if conversation
                    else authorized_job(row["job_id"])
                )
            except ValueError:
                return False

        return authorized_job, visible_job

    async def _login(self, request, body):
        from devpilot.config import admin_full_access

        ip, now = request.client.host if request.client else "unknown", time.monotonic()
        self.attempts = {k: v for k, v in self.attempts.items() if v[-1] > now - 600}
        if len(self.attempts) >= 1000 and ip not in self.attempts:
            return JSONResponse({"error": "请求过多，请稍后再试"}, 429)
        window = [t for t in self.attempts.get(ip, []) if t > now - 600]
        if len(window) >= 30 or self.password_slots.locked():
            return JSONResponse({"error": "登录尝试过多，请稍后再试"}, 429)
        self.attempts[ip] = [*window, now]
        async with self.password_slots:
            logged = await run_in_threadpool(
                self.store.login, body.get("username"), body.get("password"), ip
            )
        if not logged:
            return JSONResponse({"error": "账号或密码不正确"}, 401)
        response = JSONResponse(
            {
                "user": logged["user"],
                "csrf": logged["csrf"],
                "rd_company": personal_company(),
                "admin_full_access": admin_full_access(),
            }
        )
        response.set_cookie(
            self.cookie,
            logged["token"],
            max_age=8 * 3600,
            path="/",
            secure=self.secure,
            httponly=True,
            samesite="strict",
        )
        return response

    async def _guest_login(self, request, body):
        from devpilot.config import guest_companies, guest_mode

        if not guest_mode():
            return JSONResponse({"error": "Not found"}, 404)
        ip, now = request.client.host if request.client else "unknown", time.monotonic()
        self.guest_attempts = {k: v for k, v in self.guest_attempts.items() if v[-1] > now - 600}
        if len(self.guest_attempts) >= 1000 and ip not in self.guest_attempts:
            return JSONResponse({"error": "请求过多，请稍后再试"}, 429)
        window = [t for t in self.guest_attempts.get(ip, []) if t > now - 600]
        if len(window) >= 10:
            return JSONResponse({"error": "登录尝试过多，请稍后再试"}, 429)
        self.guest_attempts[ip] = [*window, now]
        companies = guest_companies()
        company = body.get("company") or companies[0]
        registered = {c["name"] for c in self.store.companies()}
        if company not in companies or company not in registered:
            return JSONResponse({"error": "访客演示未开放此公司"}, 403)
        try:
            created = await run_in_threadpool(
                self.guests.create,
                company,
                ip,
                request.cookies.get(self.guest_cookie) or None,
            )
        except ValueError as error:
            return JSONResponse({"error": str(error)[:200]}, 429)
        from devpilot.api.guest import identity as guest_identity
        from devpilot.api.guest import status_payload

        guest_session = self.guests.session(created["token"])
        response = JSONResponse(
            {
                "user": guest_identity(guest_session),
                "csrf": created["csrf"],
                "guest": status_payload(self, guest_session),
            }
        )
        response.set_cookie(
            self.guest_cookie,
            created["token"],
            max_age=2 * 3600,
            path="/",
            secure=self.secure,
            httponly=True,
            samesite="strict",
        )
        return response

    def _configure_company(self, user, body):
        if "git_aliases" in body:
            projects = body.get("projects")
            if projects is None:
                try:
                    projects = dict(
                        self.store.company(user["username"], body.get("name"))["projects"]
                    )
                except ValueError:
                    projects = {}
                if isinstance(body["git_aliases"], dict):
                    for key in body["git_aliases"]:
                        projects.setdefault(key, key)
            self.store.configure_company_with_git(
                user["username"], body.get("name"), projects, body["git_aliases"]
            )
        else:
            self.store.configure_company(user["username"], body.get("name"), body.get("projects"))

    def _company_git_actions(self, request, user, platform_admin, action, body, post):
        if action == "companies" and post:
            if not platform_admin and body.get("name") != user["company"]:
                return JSONResponse({"error": "只能维护本公司的项目配置"}, 403)
            self._configure_company(user, body)
            cloning = _clone_personal_sources(self.store, user["username"], body.get("name"))
            self.tenants.publish()
            return JSONResponse(
                {
                    "ok": True,
                    "status": "provisioning; refresh within 60 seconds",
                    "cloning": cloning,
                }
            )
        if action in ("git-projects/probe", "git-projects/pull") and post:
            selected = body.get("name")
            if not platform_admin and selected != user["company"]:
                return JSONResponse({"error": "只能维护本公司的 Git 地址"}, 403)
            row = (_probe_account_project if action.endswith("/probe") else _pull_account_project)(
                self.store, selected, body.get("project")
            )
            self.store.audit(
                user["username"],
                "git_project_probe" if action.endswith("/probe") else "git_project_pull",
                not row.get("connection_error"),
            )
            return JSONResponse({"project": row})
        if action == "git-projects":
            selected = body.get("name") if post else request.query_params.get("name", "")
            if not platform_admin and selected != user["company"]:
                return JSONResponse({"error": "只能维护本公司的 Git 地址"}, 403)
            if post:
                self.store.configure_git_aliases(user["username"], selected, body.get("aliases"))
                return JSONResponse({"ok": True})
            aliases = self.store.git_project_aliases(selected)
            return JSONResponse(
                {
                    "aliases": aliases,
                    "projects": [
                        _account_project_row(self.store, selected, project, aliases)
                        for project in self.store.company_git_projects(selected)
                    ],
                }
            )
        return JSONResponse({"error": "无权操作或接口不存在"}, 403)

    async def _retrieval_actions(self, request, user, company, platform_admin, action, body, post):
        if action == "retrieval/settings":
            if not platform_admin:
                return JSONResponse({"error": "检索配置仅对平台管理员开放"}, 403)
            selected = company or body.get("company") or request.query_params.get("company", "")
            if selected not in {row["name"] for row in self.store.companies()}:
                raise ValueError("未知公司")
            from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS, load_config, save_config

            if post:
                saved = save_config(
                    selected, body.get("retrieval"), body.get("expected_revision", "")
                )
                self.store.audit(user["username"], "retrieval_configured", True)
                return JSONResponse(saved)
            return JSONResponse({**load_config(selected), "defaults": dict(RETRIEVAL_DEFAULTS)})
        if not platform_admin:
            return JSONResponse({"error": "索引管理仅对平台管理员开放"}, 403)
        selected = company or body.get("company") or request.query_params.get("company", "")
        if selected not in {row["name"] for row in self.store.companies()}:
            raise ValueError("未知公司")
        from devpilot.knowledge import vectors

        if not post:
            return JSONResponse(vectors.build_status(selected))
        from devpilot.knowledge.retrieval import company_config

        _, _, kb = self.tenants.retrieval_scope(user["username"], selected)
        cfg = company_config(selected)
        rebuild = body.get("operation") == "rebuild"
        try:
            stats = await run_in_threadpool(vectors.build_index, kb, selected, cfg, rebuild)
        except Exception as exc:
            return JSONResponse({"error": str(exc)[:200]}, 400)
        self.store.audit(
            user["username"],
            "retrieval_index_rebuilt" if rebuild else "retrieval_index_built",
            True,
        )
        return JSONResponse({"ok": True, "stats": stats})

    def _submit_job(self, user, company, admin, body, access):
        if body.get("source", "chat") not in ("chat", "eval"):
            raise ValueError("请通过对应的工厂接口提交生成任务")
        if body.get("source", "chat") == "eval" and not admin:
            return JSONResponse({"error": "仅管理员可提交评测任务"}, 403)
        result = self.jobs().submit(
            user["username"],
            body.get("kind"),
            body.get("question", ""),
            body.get("start_date", ""),
            body.get("end_date", ""),
            body.get("work_notes", ""),
            body.get("conversation_id", ""),
            body.get("request_id", ""),
            company,
            body.get("source", "chat"),
            body.get("expected_config_revision", ""),
            access,
            model=body.get("model", ""),
        )
        self.store.audit(user["username"], "ai_submitted", True)
        return JSONResponse(result)

    def _keys_actions(self, request, user, company, action, body, post):
        if action == "keys" and not post:
            target = body.get("user_id") or request.query_params.get("user_id")
            account = next(
                (u for u in self.store.users() if u["id"] == int(target or user["id"])), None
            )
            if not account or not self.store.manages(user, account, allow_self=True):
                raise ValueError("无权管理其他账号Key")
            return JSONResponse(
                {"keys": self.store.keys(int(target) if target else user["id"], company=company)}
            )
        if action == "keys" and post:
            target = body.get("user_id", user["id"])
            if type(target) is not int or target != user["id"]:
                raise ValueError("只能签发自己的Key")
            account = next(
                (u for u in self.store.users() if u["id"] == target and u["enabled"]), None
            )
            if not account:
                raise ValueError("账号不存在或已停用")
            return JSONResponse(self.store.create_key(account, body.get("name", ""), company))
        if action == "keys/revoke" and post:
            self.store.revoke_key(user, body.get("id", ""))
            return JSONResponse({"ok": True})
        return JSONResponse({"error": "无权操作或接口不存在"}, 403)

    async def _invoke_tool(self, user, company, body):
        name, args = body.get("name"), body.get("arguments", {})
        if name not in self.tools or not isinstance(args, dict):
            raise ValueError("工具或参数无效")
        write = name in {"kb_save", "kb_propose_update"}
        if write and body.get("confirmed") is not True:
            return JSONResponse({"error": "写入需要明确确认"}, 403)
        args.setdefault("knowledge_path", company)
        fn = self.tools[name]
        inspect.signature(fn).bind(**args)
        for key, value in args.items():
            annotation = inspect.signature(fn).parameters[key].annotation
            if type(value) is not annotation:
                raise ValueError("参数类型错误：" + key)
        started, token = time.monotonic(), self.role.set("write")
        actor_token = self.principal.set(user["username"])
        try:
            result = await run_in_threadpool(fn, **args)
        except (ValueError, OSError, TypeError):
            self.store.audit(
                user["username"], name, False, int((time.monotonic() - started) * 1000)
            )
            raise
        finally:
            self.role.reset(token)
            self.principal.reset(actor_token)
        self.store.audit(user["username"], name, True, int((time.monotonic() - started) * 1000))
        return JSONResponse({"result": result})

    async def _eval_actions(self, request, company, admin, action, post):
        if not admin:
            return JSONResponse({"error": "仅管理员可查看评测"}, 403)
        if post:
            return JSONResponse({"error": "评测接口只支持读取"}, 405)
        parts = action.split("/")
        query = request.query_params
        try:
            if action == "eval/runs":
                return JSONResponse(
                    await run_in_threadpool(self.evaluations.listing, company, query)
                )
            if action == "eval/compare":
                return JSONResponse(
                    await run_in_threadpool(
                        self.evaluations.compare,
                        query.get("before", ""),
                        query.get("after", ""),
                        company,
                    )
                )
            if len(parts) >= 3 and parts[1] == "runs":
                row = await run_in_threadpool(self.evaluations.get, parts[2], company)
                if len(parts) == 3:
                    return JSONResponse(
                        {**self.evaluations.overview(row), "summary": row["summary"]}
                    )
                if parts[3] == "cases" and len(parts) == 4:
                    return JSONResponse(_eval_case_page(row, query))
                if parts[3] == "cases" and len(parts) == 5:
                    case = _eval_case_row(row, parts[4])
                    if case is not None:
                        return JSONResponse(case)
            return JSONResponse({"error": "评测记录不存在"}, 404)
        except FileNotFoundError:
            return JSONResponse({"error": "评测记录不存在或无权访问"}, 404)
        except (OSError, ValueError, TypeError, KeyError):
            return JSONResponse({"error": "评测归档或查询参数无效，请检查同步与完整性校验"}, 400)
        return JSONResponse({"error": "评测记录不存在"}, 404)

    def _ai_read(
        self, request, user, company, admin, action, body, post, authorized_job, visible_job
    ):
        if action == "ai/result" and not post:
            authorized_job(request.query_params.get("id", ""))
            return JSONResponse(
                self.jobs().result(user["username"], request.query_params.get("id"), admin, company)
            )
        if action == "ai/conversations" and not post:
            return JSONResponse(
                {
                    "conversations": [
                        r
                        for r in self.jobs().conversations(user["username"], company)
                        if visible_job(r, True)
                    ]
                }
            )
        if action == "ai/history" and not post:
            authorized_job(conversation=request.query_params.get("id", ""))
            return JSONResponse(
                self.jobs().history(user["username"], request.query_params.get("id", ""), company)
            )
        if action == "ai/conversations/title" and post:
            return JSONResponse(
                self.jobs().rename(user["username"], body.get("id", ""), body.get("title"), company)
            )
        if action == "ai/conversations/delete" and post:
            return JSONResponse(
                self.jobs().delete_conversation(user["username"], body.get("id", ""), company)
            )
        if action == "ai/cancel" and post:
            return JSONResponse(self.jobs().cancel(user["username"], body.get("id"), company))
        return JSONResponse({"error": "无权操作或接口不存在"}, 403)

    def _ai_events(self, request, user, company, raw, authorized_job):
        from devpilot.api.stream import response as stream_response

        owner = user["username"]
        ident = request.query_params.get("id", "")
        authorized_job(ident)
        jobs = self.jobs()
        jobs.result(owner, ident, company=company)
        cursor = int(request.headers.get("last-event-id") or request.query_params.get("after", "0"))
        if not 0 <= cursor < 2**63:
            raise ValueError("无效事件编号")
        if self.streams.get(owner, 0) >= 2 or sum(self.streams.values()) >= 16:
            return JSONResponse({"error": "流式连接已达上限，请关闭其他窗口"}, 429)
        self.streams[owner] = self.streams.get(owner, 0) + 1

        def release():
            remaining = self.streams.get(owner, 1) - 1
            if remaining:
                self.streams[owner] = remaining
            else:
                self.streams.pop(owner, None)

        def still_authorized():
            try:
                return self.store.session(raw) and authorized_job(ident)
            except ValueError:
                return False

        return stream_response(jobs, owner, ident, cursor, still_authorized, release)

    async def gitee_pull_request_webhook(self, request: Request):
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "Webhook content type invalid"}, 415)
        try:
            body = await request.json()
        except (UnicodeDecodeError, ValueError):
            return JSONResponse({"error": "Webhook JSON invalid"}, 400)
        from devpilot.rd.webhooks import (
            WebhookNotConfigured,
            WebhookUnauthorized,
            ingest_gitee_pull_request,
        )

        try:
            result = await run_in_threadpool(
                ingest_gitee_pull_request, self.store, request.headers, body
            )
        except WebhookNotConfigured:
            return JSONResponse({"error": "Not found"}, 404)
        except WebhookUnauthorized:
            return JSONResponse({"error": "Webhook authentication failed"}, 401)
        except ValueError as error:
            return JSONResponse({"error": str(error)}, 400)
        except (OSError, sqlite3.Error):
            return JSONResponse({"error": "Webhook inbox unavailable"}, 503)
        return JSONResponse(result, 202)

    async def api(self, request: Request):
        action, post = request.path_params["action"], request.method == "POST"
        request_actor = request_role = None
        try:
            body, rejection = await self._json_body(request, post)
            if rejection is not None:
                return rejection
            raw = request.cookies.get(self.cookie)
            session = await run_in_threadpool(self.store.session, raw)
            preauth = await self._preauth_action(request, session, action, body, post)
            if preauth is not None:
                return preauth
            if not session:
                return await self._guest_fallback(request, action, body, post)
            if not _csrf_valid(request, session, post):
                return JSONResponse({"error": "会话验证失败，请刷新页面"}, 403)
            if action == "logout" and post:
                return self._logout(raw)
            user = self.store.identity(session["user_id"])
            platform_admin = user["role"] == "admin"
            admin = user["role"] == "owner"
            request_actor = self.principal.set(user["username"])
            request_role = self.role.set("write")
            company, binding_error = _requested_company(request, body, user, platform_admin)
            if binding_error:
                return JSONResponse({"error": "只能访问账号绑定公司"}, 403)
            handled = await self._company_section(
                request, user, company, platform_admin, admin, action, body, post
            )
            if handled is not None:
                return handled
            gated = await self._platform_gate(request, user, platform_admin, action, body, post)
            if gated is not None:
                return gated
            resolved = self._resolve_company(user, company, platform_admin, action)
            if isinstance(resolved, JSONResponse):
                return resolved
            company, company_info, access = resolved
            return await self._business_actions(
                request,
                user,
                company,
                company_info,
                admin,
                platform_admin,
                action,
                body,
                post,
                access,
                raw,
            )
        except (ValueError, TypeError, KeyError, OSError) as error:
            # Filesystem exceptions can contain internal paths; never return those.
            message = "文档不存在或无法访问" if isinstance(error, OSError) else str(error)[:200]
            return JSONResponse({"error": message or "请求无效"}, 400)

        finally:
            self._reset_tokens(request_actor, request_role)
