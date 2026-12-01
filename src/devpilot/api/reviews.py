"""Session-only administration for reviewing knowledge changes; Keys cannot approve."""

import hmac
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from devpilot.knowledge import reviews


def _valid_host(scope, origin):
    headers = scope.get("headers", [])
    hosts = [v.decode("latin1") for k, v in headers if k.lower() == b"host"]
    return hosts == [urlsplit(origin).netloc]


async def _read_body(receive):
    chunks = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None, False
        size += len(message.get("body", b""))
        if size > 16384:
            return chunks, True
        chunks.append(message)
        if not message.get("more_body"):
            return chunks, False


class ReviewWeb:
    def __init__(self, wrapped, store, tenants):
        self.wrapped, self.store, self.tenants = wrapped, store, tenants
        self.static = Path(__file__).resolve().parents[1] / "web"
        reviews.recover_outbox(tenants)

    def __getattr__(self, name):
        return getattr(self.wrapped, name)

    def __setattr__(self, name, value):
        if (
            name not in {"wrapped", "store", "tenants", "static"}
            and "wrapped" in self.__dict__
            and hasattr(self.wrapped, name)
        ):
            setattr(self.wrapped, name, value)
        else:
            object.__setattr__(self, name, value)

    async def _serve_asset(self, scope, receive, send, asset):
        response = (
            FileResponse(self.static / asset)
            if scope["method"] == "GET"
            else JSONResponse({"error": "Method not allowed"}, 405)
        )
        return await response(scope, receive, send)

    async def _respond_safe(self, request, path):
        try:
            return await self._respond(request, path)
        except FileNotFoundError:
            return JSONResponse({"error": "建议尚未进入镜像，请稍后刷新"}, 404)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except (KeyError, TypeError):
            return JSONResponse({"error": "建议数据无效，请重新打开后重试"}, 400)
        except (OSError, sqlite3.Error):
            return JSONResponse(
                {"error": "审核存储暂不可用，可重试同一决定；持久化决定会自动恢复。"}, 503
            )

    async def _respond(self, request, path):
        session = await run_in_threadpool(
            self.store.session, request.cookies.get(self.wrapped.cookie)
        )
        if not session:
            return JSONResponse({"error": "请先登录管理后台"}, 401)
        if session["role"] != "owner":
            return JSONResponse({"error": "知识审核仅对本公司负责人开放"}, 403)
        if path.endswith("/decision"):
            return await self._decide(request, session)
        if request.method != "GET":
            return JSONResponse({"error": "Method not allowed"}, 405)
        return await self._query(request, session, path)

    async def _query(self, request, session, path):
        company = request.query_params.get("knowledge_path", "")
        # 已决定的建议不再进入列表；先恢复未入队的持久化决定，避免卡住后失联。
        if company:
            await run_in_threadpool(reviews.recover_outbox, self.tenants)
        if path.endswith("/detail"):
            if not company:
                raise ValueError("请先选择审核公司")
            result = await run_in_threadpool(
                reviews.detail,
                self.tenants,
                session["username"],
                company,
                request.query_params.get("id"),
            )
        else:
            result = (
                await run_in_threadpool(reviews.listing, self.tenants, session["username"], company)
                if company
                else {"entries": [], "knowledge_path": ""}
            )
            result["companies"] = [c["name"] for c in self.store.companies(session["username"])]
            result["csrf"] = session["csrf"]
        return JSONResponse(result)

    async def _decide(self, request, session):
        if request.method != "POST":
            return JSONResponse({"error": "Method not allowed"}, 405)
        if request.headers.get("origin") != self.wrapped.origin or not hmac.compare_digest(
            request.headers.get("x-csrf-token", ""), session["csrf"]
        ):
            return JSONResponse({"error": "来源或会话验证失败，请刷新页面"}, 403)
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "需要 JSON 请求"}, 415)
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("无效请求")
        company = data.get("knowledge_path", "")
        if not company:
            raise ValueError("请先选择审核公司")
        result = await run_in_threadpool(
            reviews.decide,
            self.tenants,
            session["username"],
            company,
            data.get("id"),
            data.get("decision"),
            data.get("proposal_sha256"),
            data.get("original_sha256"),
        )
        self.store.audit(session["username"], "knowledge_review_" + data["decision"], True)
        return JSONResponse(result)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        assets = {
            "/admin/reviews": "reviews.html",
            "/admin/reviews.js": "reviews.js",
            "/admin/reviews.css": "reviews.css",
        }
        actions = {
            "/api/admin/knowledge-reviews",
            "/api/admin/knowledge-reviews/detail",
            "/api/admin/knowledge-reviews/decision",
        }
        if scope["type"] != "http" or path not in assets.keys() | actions:
            return await self.wrapped(scope, receive, send)
        if not _valid_host(scope, self.wrapped.origin):
            return await JSONResponse({"error": "Invalid host"}, 421)(scope, receive, send)

        async def secured(message):
            if message["type"] == "http.response.start":
                message["headers"] += [
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                    ),
                ]
            await send(message)

        if path in assets:
            return await self._serve_asset(scope, receive, secured, assets[path])
        chunks, too_long = await _read_body(receive)
        if chunks is None:
            return
        if too_long:
            return await JSONResponse({"error": "请求过长"}, 413)(scope, receive, secured)

        async def replay():
            return chunks.pop(0) if chunks else await receive()

        request = Request(scope, replay)
        response = await self._respond_safe(request, path)
        await response(scope, receive, secured)
