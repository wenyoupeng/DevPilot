"""Authenticated interactive MCP sessions, alongside legacy stateless calls."""

import time

from starlette.responses import JSONResponse


class MCPTransportRouter:
    def __init__(self, legacy, interactive, manager, idle_timeout=900):
        self.legacy, self.interactive, self.manager = legacy, interactive, manager
        self.idle_timeout = idle_timeout
        self.bindings = {}
        self.active = {}

    def _release(self, active_session, identity, status, method):
        if not active_session:
            return
        self.active[active_session] = max(0, self.active.get(active_session, 1) - 1)
        if active_session in self.bindings:
            self.bindings[active_session] = (identity, time.monotonic())
        if status == 404 or (method == "DELETE" and status in (200, 202, 204)):
            self.bindings.pop(active_session, None)

    def _session_gate(self, session, identity, method, now):
        if session:
            bound = self.bindings.get(session)
            if not bound:
                return JSONResponse({"error": "Session expired; initialize again"}, 404)
            if not identity or bound[0] != identity:
                return JSONResponse({"error": "Session belongs to another credential"}, 403)
            self.bindings[session] = (identity, now)
            return None
        if method != "initialize":
            return "legacy"
        if not identity:
            return JSONResponse({"error": "Unauthorized session"}, 401)
        if len(self.bindings) >= 256:
            return JSONResponse({"error": "Too many sessions"}, 429)
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async with self.manager.run():
                return await self.legacy(scope, receive, send)
        if scope["type"] != "http":
            return await self.legacy(scope, receive, send)
        headers = scope.get("headers", [])
        sessions = [
            v.decode("ascii", errors="replace")
            for k, v in headers
            if k.lower() == b"mcp-session-id"
        ]
        if len(sessions) > 1:
            return await JSONResponse({"error": "Invalid session header"}, 400)(
                scope, receive, send
            )
        session = sessions[0] if sessions else None
        now = time.monotonic()
        self.bindings = {
            sid: bound
            for sid, bound in self.bindings.items()
            if self.active.get(sid, 0) > 0 or bound[1] + self.idle_timeout > now
        }
        self.active = {sid: n for sid, n in self.active.items() if n > 0}
        identity = scope.get("devpilot_key_digest")
        method = scope.get("devpilot_rpc_method")
        gate = self._session_gate(session, identity, method, now)
        if gate == "legacy":
            return await self.legacy(scope, receive, send)
        if gate is not None:
            return await gate(scope, receive, send)

        active_session = session
        if session:
            self.active[session] = self.active.get(session, 0) + 1
        status = 500

        async def observed(message):
            nonlocal active_session, status
            if message["type"] == "http.response.start":
                status = message["status"]
            if (
                message["type"] == "http.response.start"
                and message["status"] == 200
                and method == "initialize"
            ):
                for key, value in message.get("headers", []):
                    if key.lower() == b"mcp-session-id":
                        active_session = value.decode("ascii")
                        self.bindings[active_session] = (identity, time.monotonic())
                        self.active[active_session] = self.active.get(active_session, 0) + 1
            await send(message)

        try:
            await self.interactive(scope, receive, observed)
        finally:
            self._release(active_session, identity, status, scope.get("method"))
