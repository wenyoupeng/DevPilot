"""Admin-only, narrowly scoped access to the local proxy bridge."""

import os

import httpx
from starlette.responses import JSONResponse

SOCKET = "/run/devpilot-proxy-control/control.sock"
LEGACY_SOCKET = "/run/wen-proxy-control/control.sock"
ALLOWED = {
    "proxy/status": "/status",
    "proxy/subscription": "/subscription",
    "proxy/refresh": "/refresh",
    "proxy/select": "/select",
    "proxy/measure": "/measure",
}


def proxy_api(action, body):
    path = ALLOWED.get(action)
    if not path:
        return JSONResponse({"error": "代理接口不存在"}, 404)
    permitted = {"proxy/subscription": {"url"}, "proxy/select": {"name"}}.get(action, set())
    if set(body) - permitted - {"knowledge_path"}:
        return JSONResponse({"error": "请求参数无效"}, 400)
    data = {key: body[key] for key in permitted if key in body}
    try:
        transport = httpx.HTTPTransport(
            uds=SOCKET if os.path.exists(SOCKET) else LEGACY_SOCKET, retries=0
        )
        with httpx.Client(transport=transport, timeout=100, trust_env=False) as client:
            with client.stream("POST", "http://localhost" + path, json=data) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024 * 1024:
                        raise ValueError("response too large")
                import json

                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError("invalid response")
                return JSONResponse(value, response.status_code)
    except (httpx.HTTPError, ValueError, OSError):
        return JSONResponse({"error": "代理控制服务暂时不可用"}, 503)
