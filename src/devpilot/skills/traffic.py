"""Bound peak package memory, including slow response transmission."""

import asyncio
import hmac
from urllib.parse import unquote, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse


class SkillTraffic:
    def __init__(self, wrapped):
        self.wrapped = wrapped
        self.slot = asyncio.Semaphore(2)
        self.companies = {}

    def __getattr__(self, name):
        return getattr(self.wrapped, name)

    def __setattr__(self, name, value):
        if (
            name not in ("wrapped", "slot", "companies")
            and "wrapped" in self.__dict__
            and hasattr(self.wrapped, name)
        ):
            setattr(self.wrapped, name, value)
        else:
            object.__setattr__(self, name, value)

    async def _throttled(self, company_slot, scope, receive, send):
        held_company = held_global = False
        started = False

        async def observed(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            try:
                await asyncio.wait_for(company_slot.acquire(), timeout=2)
                held_company = True
                await asyncio.wait_for(self.slot.acquire(), timeout=2)
                held_global = True
            except TimeoutError:
                return await JSONResponse(
                    {"error": "技能文件正在处理，请稍后重试"}, 429, headers={"Retry-After": "2"}
                )(scope, receive, send)
            try:
                async with asyncio.timeout(60):
                    await self.wrapped(scope, receive, observed)
            except TimeoutError:
                if started:
                    raise  # Uvicorn closes a partially transmitted response.
                await JSONResponse({"error": "技能请求超时，请重试"}, 408)(scope, receive, send)
        finally:
            if held_global:
                self.slot.release()
            if held_company:
                company_slot.release()

    async def _session_identity(self, scope, request):
        if scope["method"] == "POST" and request.headers.get("origin") != self.wrapped.origin:
            return "", "", False, JSONResponse({"error": "来源验证失败"}, 403)
        session = await run_in_threadpool(
            self.wrapped.store.session, request.cookies.get(self.wrapped.cookie)
        )
        if not session:
            return "", "", False, JSONResponse({"error": "请先登录"}, 401)
        from devpilot.config import admin_full_access

        if session["role"] == "admin" and not admin_full_access():
            return "", "", False, JSONResponse({"error": "平台管理员不能访问公司业务"}, 403)
        if scope["method"] == "POST" and not hmac.compare_digest(
            request.headers.get("x-csrf-token", ""), session["csrf"]
        ):
            return "", "", False, JSONResponse({"error": "会话验证失败"}, 403)
        actor = session["username"]
        actor_is_admin = session["role"] == "admin"
        company = unquote(request.headers.get("x-knowledge-path", "")) or request.query_params.get(
            "knowledge_path", ""
        )
        if not company:
            choices = (
                self.wrapped.store.companies()
                if actor_is_admin
                else self.wrapped.store.companies(actor)
            )
            if len(choices) != 1:
                return "", "", False, JSONResponse({"error": "请明确选择公司"}, 400)
            company = choices[0]["name"]
        return company, actor, actor_is_admin, None

    async def _authenticate(self, scope):
        request = Request(scope)
        if request.headers.get("host") != urlsplit(self.wrapped.origin).netloc:
            return "", JSONResponse({"error": "Invalid host"}, 421)
        if scope["path"].startswith("/api/admin/"):
            company, actor, actor_is_admin, error = await self._session_identity(scope, request)
            if error is not None:
                return "", error
        else:
            authorization = request.headers.get("authorization", "")
            identity = (
                await run_in_threadpool(self.wrapped.store.bearer, authorization[7:])
                if authorization.startswith("Bearer ")
                else None
            )
            if not identity or identity["id"].startswith("legacy-"):
                return "", JSONResponse({"error": "unauthorized"}, 401)
            company, actor = identity["company"], identity["actor"]
            actor_is_admin = False
        try:
            if actor_is_admin:
                registered = await run_in_threadpool(self.wrapped.store.companies)
                if company not in {c["name"] for c in registered}:
                    raise ValueError("公司未登记")
            else:
                await run_in_threadpool(self.wrapped.store.company, actor, company)
        except ValueError:
            return "", JSONResponse({"error": "公司未授权"}, 403)
        return company, None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith(
            ("/api/admin/skills/", "/api/admin/skill-factory/", "/client/skills")
        ):
            return await self.wrapped(scope, receive, send)
        company = "isolated-test"
        if hasattr(self.wrapped, "store"):
            company, error = await self._authenticate(scope)
            if error is not None:
                return await error(scope, receive, send)
        if company not in self.companies:
            if len(self.companies) >= 512:
                return await JSONResponse({"error": "技能公司队列已满"}, 429)(scope, receive, send)
            self.companies[company] = asyncio.Semaphore(1)
        company_slot = self.companies[company]
        return await self._throttled(company_slot, scope, receive, send)
