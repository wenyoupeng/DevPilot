"""Control-plane routes and company-scoped account administration."""

import re
import secrets

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

ADMIN_COMPANY_ACTIONS = {
    "ai/jobs",
    "ai/result",
    "ai/conversations",
    "ai/history",
    "ai/conversations/title",
    "ai/conversations/delete",
    "ai/cancel",
    "ai/events",
    "ai/enabled-models",
}


async def _proxy_action(action, body, post):
    if not post:
        return JSONResponse({"error": "请求方法不支持"}, 405)
    from devpilot.api.proxy import proxy_api

    return await run_in_threadpool(proxy_api, action, body)


def _list_users(user, store):
    users = store.users()
    if user["role"] == "owner":
        users = [u for u in users if u["company"] == user["company"] and u["identity_version"] == 1]
    return {
        "users": users,
        "companies": store.companies()
        if user["role"] == "admin"
        else store.companies(user["username"]),
    }


async def _manage_user(web, user, action, body, post, store):
    if action == "users/delete" and post:
        store.delete_user(user, body.get("id"))
        return JSONResponse({"ok": True})
    if action == "users/enabled" and post:
        store.set_user_enabled(user, body.get("id"), body.get("enabled"))
        return JSONResponse({"ok": True})
    if action == "users/role" and post:
        store.set_user_role(user, body.get("id"), body.get("role"))
        return JSONResponse({"ok": True})
    if action == "users/password" and post:
        if web.password_slots.locked():
            return JSONResponse({"error": "请稍后再试"}, 429)
        async with web.password_slots:
            await run_in_threadpool(
                store.reset_password, user, body.get("id"), body.get("password")
            )
        return JSONResponse({"ok": True})
    return None


async def _change_password(web, request, user, body, store):
    if web.password_slots.locked():
        return JSONResponse({"error": "请稍后再试"}, 429)
    async with web.password_slots:
        checked = await run_in_threadpool(
            store.verify_password,
            user["username"],
            body.get("current"),
            request.client.host if request.client else "unknown",
        )
        if not checked:
            return JSONResponse({"error": "当前密码不正确"}, 403)
        await run_in_threadpool(
            store.change_password, user["id"], body.get("current"), body.get("password")
        )
    return JSONResponse({"ok": True, "reauthenticate": True})


async def _chat_test(web, request, user, body, post, store, company):
    from devpilot.ai.inbox import Inbox

    box = Inbox()
    if not post:
        ref = request.query_params.get("ref", "")
        if not re.fullmatch(r"chat:[a-f0-9]{16}", ref or ""):
            raise ValueError("无效测试编号")
        return box.results("admin_probe", ref).get(ref) or {"status": "unknown"}
    message = body.get("message", "")
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= 500:
        raise ValueError("测试消息限 1-500 字")
    ref = "chat:" + secrets.token_hex(8)
    box.submit(
        "admin_probe",
        ref,
        company,
        "请用中文一两句话回答以下测试消息：\n" + message.strip(),
        {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
        },
    )
    store.audit(user["username"], "ai_chat_test_submitted", True)
    return {"ref": ref, "status": "queued"}


async def _connection_probe(web, body, post, company):
    if not post:
        return JSONResponse({"error": "请求方法不支持"}, 405)
    from devpilot.ai.connection_test import check

    result = await run_in_threadpool(check, web.jobs(), company, body)
    if body.get("provider") == "magpie" and body.get("operation") == "models" and result.get("ok"):
        web.jobs().save_models(
            "magpie",
            {"models": result["models"], "error": None, "source": "admin_refresh"},
            company,
        )
    return result


async def _ai_api(web, request, user, action, body, post, store):
    from urllib.parse import unquote

    company = (
        unquote(request.headers.get("x-knowledge-path", ""))
        or body.get("knowledge_path")
        or request.query_params.get("knowledge_path", "")
    )
    if not any(c["name"] == company for c in store.companies()):
        raise ValueError("请选择已登记的目标公司")
    if action == "ai/settings":
        result = web.jobs().settings(body if post else None, company)
        if post:
            store.audit(user["username"], "ai_settings_updated", True)
    elif action == "ai/models":
        result = web.jobs().request_models(company) if post else web.jobs().models(company)
    elif action == "ai/chat-test":
        result = await _chat_test(web, request, user, body, post, store, company)
    else:
        result = await _connection_probe(web, body, post, company)
        if isinstance(result, JSONResponse):
            return result
    return JSONResponse(result)


async def _create_user(web, user, body, store):
    if web.password_slots.locked():
        return JSONResponse({"error": "请稍后再试"}, 429)
    company = body.get("company")
    if user["role"] == "owner":
        if company is not None and company != user["company"]:
            raise ValueError("只能创建本公司普通成员")
        company = user["company"]
    async with web.password_slots:
        uid = await run_in_threadpool(
            store.create_user,
            body.get("username"),
            body.get("password"),
            body.get("role", "viewer"),
            company,
            user,
        )
    store.audit(user["username"], "user_created", True)
    return JSONResponse({"id": uid})


def _admin_business_gate(action):
    from devpilot.config import admin_full_access

    if action in ADMIN_COMPANY_ACTIONS or admin_full_access():
        return None
    return JSONResponse({"error": "平台管理员不能访问公司业务，请使用公司账号"}, 403)


async def account_api(web, request, user, action, body, post):
    store = web.store
    manager = user["role"] in ("admin", "owner")
    if action == "password" and post:
        return await _change_password(web, request, user, body, store)
    if action.startswith("users"):
        if not manager:
            return JSONResponse({"error": "需要平台管理员或公司负责人权限"}, 403)
        if action == "users" and not post:
            return JSONResponse(_list_users(user, store))
        if action == "users" and post:
            return await _create_user(web, user, body, store)
        managed = await _manage_user(web, user, action, body, post, store)
        if managed is not None:
            return managed
        return JSONResponse({"error": "账号接口不存在"}, 404)
    if user["role"] != "admin":
        return None
    if action == "overview" and not post:
        return JSONResponse(
            {
                "platform": True,
                "companies": len(store.companies()),
                "accounts": len(store.users()),
                "worker": web.jobs().worker_status(),
                "events": store.events(),
                "statistics": store.statistics(),
                "tools": [],
                "status": {},
            }
        )
    if action.startswith("proxy/"):
        return await _proxy_action(action, body, post)
    if action in ("ai/settings", "ai/models", "ai/connection", "ai/chat-test"):
        return await _ai_api(web, request, user, action, body, post, store)
    return _admin_business_gate(action)
