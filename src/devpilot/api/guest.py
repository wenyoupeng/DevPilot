"""Guest demo request handling: strict whitelist, bound company, rate-limited read-only chat."""

import hmac
import json
import re
import time
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from devpilot.config import (
    guest_companies,
    guest_daily_global_limit,
    guest_daily_ip_limit,
    guest_daily_token_limit,
    guest_rd_archives_dir,
)

DENIED = "访客模式为只读演示，不能执行此操作"
READ_TOOLS = {"kb_list", "kb_search", "kb_read"}
ARCHIVE_SIZE_CAP = 512 * 1024
ARCHIVE_REQUIRED = {
    "demo_archive",
    "id",
    "title",
    "summary",
    "company",
    "project",
    "nodes",
    "events",
    "wiretap",
    "diff",
}


def identity(session):
    return {
        "username": session["actor"],
        "role": "guest",
        "company": session["company"],
        "account_type": "guest",
        "company_role": None,
        "capabilities": ["guest"],
    }


def status_payload(web, session):
    ip = session["ip"]
    return {
        "company": session["company"],
        "companies": guest_companies(),
        "remaining": web.guests.remaining(ip, guest_daily_ip_limit(), guest_daily_global_limit()),
        "daily_ip_limit": guest_daily_ip_limit(),
        "daily_global_limit": guest_daily_global_limit(),
    }


def guest_token_usage_today(jobs):
    """Sum recorded total_tokens of finished guest jobs for the current Asia/Shanghai day."""
    from datetime import datetime
    from datetime import time as dt_time

    from devpilot.auth.guests import SHANGHAI, shanghai_day

    day = shanghai_day()
    midnight = datetime.combine(
        datetime.fromtimestamp(time.time(), SHANGHAI).date(), dt_time.min, tzinfo=SHANGHAI
    )
    total = 0
    with jobs.db() as db:
        rows = db.execute(
            "SELECT result FROM jobs WHERE substr(owner,1,6)='guest_' AND status='done' AND finished>=? AND result IS NOT NULL",
            (midnight.timestamp(),),
        ).fetchall()
    for row in rows:
        try:
            usage = json.loads(row[0]).get("usage")
        except (ValueError, TypeError, AttributeError):
            continue
        if isinstance(usage, dict):
            total += usage.get("total_tokens") or 0
    return day, total


def _load_archives():
    root = Path(guest_rd_archives_dir())
    archives = []
    if not root.is_dir():
        return archives
    for path in sorted(root.glob("*.json")):
        try:
            if path.stat().st_size > ARCHIVE_SIZE_CAP:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not ARCHIVE_REQUIRED.issubset(data):
            continue
        if data.get("demo_archive") is not True or not re.fullmatch(
            r"[a-z0-9][a-z0-9-]{2,80}", str(data.get("id", ""))
        ):
            continue
        if not isinstance(data["nodes"], list) or not isinstance(data["events"], list):
            continue
        if not isinstance(data["wiretap"], list) or not isinstance(data["diff"], str):
            continue
        archives.append(data)
    return archives


def demo_archive_listing(company):
    return [
        {
            "id": a["id"],
            "title": a["title"],
            "summary": a["summary"],
            "company": a["company"],
            "project": a["project"],
            "employee_name": a.get("employee_name", ""),
            "status": a.get("status", ""),
            "terminal_status": a.get("terminal_status", ""),
            "created": a.get("created"),
            "updated": a.get("updated"),
        }
        for a in _load_archives()
    ]


def demo_archive(ident):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,80}", ident or ""):
        return None
    for archive in _load_archives():
        if archive["id"] == ident:
            return archive
    return None


def guest_tool(web, tenants, session, name, args):
    """Execute a read-only knowledge tool inside the guest scope, never the user principal context."""
    company, info, scoped = tenants.guest_scope(session["actor"], session["company"])
    if name == "kb_list":
        directory = args.get("directory", "")
        offset, limit = args.get("offset", 0), args.get("limit", 100)
        if type(offset) is not int or type(limit) is not int or not isinstance(directory, str):
            raise ValueError("工具参数无效")
        result = scoped.listing(directory, offset, limit)
        result.update(knowledge_path=company)
        if not directory:
            result["projects"] = info["projects"]
        return result
    if name == "kb_search":
        query = args.get("query", "")
        limit, project, doc_type = (
            args.get("limit", 0),
            args.get("project", ""),
            args.get("doc_type", ""),
        )
        if (
            not isinstance(query, str)
            or type(limit) is not int
            or not isinstance(project, str)
            or not isinstance(doc_type, str)
        ):
            raise ValueError("工具参数无效")
        if project and project not in info["projects"].values():
            raise ValueError("Unknown project")
        from devpilot.knowledge.retrieval import company_config

        result = scoped.search(query, limit, project, doc_type, config=company_config(company))
        result["knowledge_path"] = company
        return result
    path = args.get("path", "")
    start_line, line_count = args.get("start_line", 1), args.get("line_count", 120)
    if not isinstance(path, str) or type(start_line) is not int or type(line_count) is not int:
        raise ValueError("工具参数无效")
    return dict(scoped.read(path, start_line, line_count), knowledge_path=company)


def forbidden():
    return JSONResponse({"error": DENIED, "guest": True}, 403)


def _guest_archive(action, post, bound):
    if action == "rd/demo-archives" and not post:
        return JSONResponse({"archives": demo_archive_listing(bound)})
    if action.startswith("rd/demo-archives/") and not post:
        archive = demo_archive(action[len("rd/demo-archives/") :])
        if archive is None:
            return JSONResponse({"error": "演示归档不存在"}, 404)
        return JSONResponse({"archive": archive})
    return forbidden()


async def _guest_simple(web, request, session, action, body, post, bound):
    if action == "guest/status" and not post:
        return JSONResponse({"user": identity(session), "guest": status_payload(web, session)})
    if action == "logout" and post:
        web.guests.revoke(request.cookies.get(web.guest_cookie))
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            web.guest_cookie, path="/", secure=web.secure, httponly=True, samesite="strict"
        )
        return response
    if action == "companies" and not post:
        info = next((c for c in web.store.companies() if c["name"] == bound), None)
        if not info:
            return JSONResponse({"error": "公司未登记"}, 400)
        return JSONResponse({"companies": [info], "all_companies": [], "version": ""})
    if action == "tool" and post:
        name, args = body.get("name"), body.get("arguments", {})
        if name not in READ_TOOLS or not isinstance(args, dict):
            return forbidden()
        return JSONResponse(
            {"result": await run_in_threadpool(guest_tool, web, web.tenants, session, name, args)}
        )
    if action == "ai/enabled-models" and not post:
        return JSONResponse(web.jobs().enabled_models(bound))
    return None


def _ai_access(web, actor, bound):
    company_info = next((c for c in web.store.companies() if c["name"] == bound), None)
    if not company_info:
        return JSONResponse({"error": "公司未登记"}, 400)
    access = {
        "projects": sorted(set(company_info["projects"].values())),
        "shared_read": True,
        "unrestricted": True,
    }

    def authorized_job(ident="", conversation=""):
        web.jobs().authorize_scope(actor, bound, access, ident, conversation)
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

    return access, authorized_job, visible_job


def _guest_ai_read(web, request, actor, bound, action, body, post, authorized_job, visible_job):
    if action == "ai/jobs" and not post:
        jobs = web.jobs()
        return JSONResponse(
            {
                "jobs": [r for r in jobs.listing(actor, False, bound) if visible_job(r)],
                "worker": jobs.worker_status(),
            }
        )
    if action == "ai/result" and not post:
        authorized_job(request.query_params.get("id", ""))
        return JSONResponse(web.jobs().result(actor, request.query_params.get("id"), False, bound))
    if action == "ai/conversations" and not post:
        return JSONResponse(
            {
                "conversations": [
                    r for r in web.jobs().conversations(actor, bound) if visible_job(r, True)
                ]
            }
        )
    if action == "ai/history" and not post:
        authorized_job(conversation=request.query_params.get("id", ""))
        return JSONResponse(web.jobs().history(actor, request.query_params.get("id", ""), bound))
    if action == "ai/conversations/title" and post:
        return JSONResponse(web.jobs().rename(actor, body.get("id", ""), body.get("title"), bound))
    if action == "ai/conversations/delete" and post:
        return JSONResponse(web.jobs().delete_conversation(actor, body.get("id", ""), bound))
    if action == "ai/cancel" and post:
        return JSONResponse(web.jobs().cancel(actor, body.get("id"), bound))
    return forbidden()


def _guest_events(web, request, actor, bound, authorized_job):
    from devpilot.api.stream import response as stream_response

    ident = request.query_params.get("id", "")
    authorized_job(ident)
    jobs = web.jobs()
    jobs.result(actor, ident, company=bound)
    cursor = int(request.headers.get("last-event-id") or request.query_params.get("after", "0"))
    if not 0 <= cursor < 2**63:
        raise ValueError("无效事件编号")
    if web.streams.get(actor, 0) >= 2 or sum(web.streams.values()) >= 16:
        return JSONResponse({"error": "流式连接已达上限，请关闭其他窗口"}, 429)
    web.streams[actor] = web.streams.get(actor, 0) + 1

    def release():
        remaining = web.streams.get(actor, 1) - 1
        if remaining:
            web.streams[actor] = remaining
        else:
            web.streams.pop(actor, None)

    raw = request.cookies.get(web.guest_cookie)

    def still_authorized():
        try:
            return web.guests.session(raw) and authorized_job(ident)
        except ValueError:
            return False

    return stream_response(jobs, actor, ident, cursor, still_authorized, release)


async def _guest_submit(web, session, actor, bound, body, access):
    if body.get("source", "chat") != "chat" or body.get("kind") not in {"ask", "ask_agent"}:
        return forbidden()
    ip = session["ip"]
    valve = web.guests.consume(ip, guest_daily_ip_limit(), guest_daily_global_limit())
    if valve:
        message = (
            "今日访客演示提问次数已用完，明天再来试试"
            if valve == "ip"
            else "今日访客演示总次数已用完，明天再来试试"
        )
        return JSONResponse({"error": message, "guest": status_payload(web, session)}, 429)
    try:
        token_cap = guest_daily_token_limit()
        if token_cap:
            _, used = await run_in_threadpool(guest_token_usage_today, web.jobs())
            if used >= token_cap:
                web.guests.refund(ip)
                return JSONResponse(
                    {
                        "error": "今日访客演示用量已用完，明天再来试试",
                        "guest": status_payload(web, session),
                    },
                    429,
                )
        result = await run_in_threadpool(
            lambda: web.jobs().submit(
                actor,
                body.get("kind"),
                body.get("question", ""),
                "",
                "",
                "",
                body.get("conversation_id", ""),
                body.get("request_id", ""),
                bound,
                "chat",
                body.get("expected_config_revision", ""),
                access,
                model=body.get("model", ""),
            )
        )
    except Exception:
        web.guests.refund(ip)
        raise
    return JSONResponse(result)


async def guest_api(web, request, session, action, body, post):
    """Whitelist-only guest dispatch; everything else is a uniform read-only-demo refusal."""
    if post and not hmac.compare_digest(request.headers.get("x-csrf-token", ""), session["csrf"]):
        return JSONResponse({"error": "会话验证失败，请刷新页面"}, 403)
    bound = session["company"]
    actor = session["actor"]
    requested = [
        __import__("urllib.parse", fromlist=["unquote"]).unquote(
            request.headers.get("x-knowledge-path", "")
        ),
        body.get("knowledge_path"),
        request.query_params.get("knowledge_path"),
    ]
    if any(value and value != bound for value in requested):
        return JSONResponse({"error": "访客会话只能访问绑定公司"}, 403)
    try:
        simple = await _guest_simple(web, request, session, action, body, post, bound)
        if simple is not None:
            return simple
        access = None
        authorized_job = visible_job = None
        if action.startswith("ai/") or action == "ai/jobs":
            gate = _ai_access(web, actor, bound)
            if isinstance(gate, JSONResponse):
                return gate
            access, authorized_job, visible_job = gate
        if action == "ai/jobs" and post:
            return await _guest_submit(web, session, actor, bound, body, access)
        if action in (
            "ai/jobs",
            "ai/result",
            "ai/conversations",
            "ai/history",
            "ai/conversations/title",
            "ai/conversations/delete",
            "ai/cancel",
        ):
            return _guest_ai_read(
                web, request, actor, bound, action, body, post, authorized_job, visible_job
            )
        if action == "ai/events" and not post:
            return _guest_events(web, request, actor, bound, authorized_job)
        return _guest_archive(action, post, bound)
    except (ValueError, TypeError, KeyError, OSError) as error:
        message = "文档不存在或无法访问" if isinstance(error, OSError) else str(error)[:200]
        return JSONResponse({"error": message or "请求无效"}, 400)
