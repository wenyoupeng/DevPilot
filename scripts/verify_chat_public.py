"""Validate production account login, SSE, idempotent submission and continued questions."""

import base64
import http.cookiejar
import json
import time
import urllib.request
import uuid
import winreg

BASE = "https://demo.example.com"


def registry_value(key):
    for name in ("DEVPILOT_MCP_AUTH", "WEN_KB_MCP_AUTH"):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            pass
    raise FileNotFoundError("DEVPILOT_MCP_AUTH")


def verify():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        header = registry_value(key)
    assert header.startswith("Basic ")
    username, password = base64.b64decode(header[6:], validate=True).decode().split(":", 1)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    csrf = ""

    def api(path, body=None):
        headers = {}
        if body is not None:
            headers = {"Origin": BASE, "Content-Type": "application/json", "X-CSRF-Token": csrf}
        request = urllib.request.Request(
            BASE + "/api/admin/" + path,
            data=json.dumps(body, ensure_ascii=False).encode() if body is not None else None,
            headers=headers,
        )
        with opener.open(request, timeout=25) as response:
            return json.load(response)

    logged = api("login", {"username": username, "password": password})
    csrf = logged["csrf"]
    password = None
    header = None
    total = 0

    def stream(ident):
        cursor = "0"
        counts = {}
        deadline = time.monotonic() + 920
        while time.monotonic() < deadline:
            request = urllib.request.Request(
                BASE + "/api/admin/ai/events?id=" + ident, headers={"Last-Event-ID": cursor}
            )
            with opener.open(request, timeout=25) as response:
                assert response.headers.get_content_type() == "text/event-stream"
                event = ""
                for raw in response:
                    line = raw.decode().rstrip("\r\n")
                    if line.startswith("id: "):
                        cursor = line[4:]
                    elif line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: "):
                        counts[event] = counts.get(event, 0) + 1
                        if event == "complete":
                            return counts
                        if event == "expired":
                            raise RuntimeError("Session revoked during stream")
        raise RuntimeError("SSE verification deadline exceeded")

    first = api(
        "ai/jobs",
        {
            "kind": "ask",
            "question": "知识库中接口或数据异常有哪些有原文依据的排查步骤？请说明两种。",
            "request_id": str(uuid.uuid4()),
        },
    )
    events = stream(first["job_id"])
    result = api("ai/result?id=" + first["job_id"])
    assert (
        result["status"] == "done" and result["result"]["citations"] and events.get("delta", 0) > 0
    )
    assert result["result"]["confidence"]["level"] in {"low", "medium", "high"}
    total += events.get("delta", 0)
    payload = {
        "kind": "ask",
        "question": "接着上一轮，请解释第一种方法，并重新核对原文依据。",
        "conversation_id": first["conversation_id"],
        "request_id": str(uuid.uuid4()),
    }
    second = api("ai/jobs", payload)
    duplicate = api("ai/jobs", payload)
    assert second["job_id"] == duplicate["job_id"]
    events = stream(second["job_id"])
    continued = api("ai/result?id=" + second["job_id"])
    assert continued["status"] == "done" and not continued["result"]["saved"]
    total += events.get("delta", 0)
    history = api("ai/history?id=" + first["conversation_id"])
    assert len(history["messages"]) == 2
    print(
        json.dumps(
            {
                "production": "passed",
                "authenticated_sse": True,
                "delta_events": total,
                "conversation_turns": len(history["messages"]),
                "idempotency": True,
                "saved": False,
                "provider": continued["result"]["provider"],
                "model": continued["result"]["model"],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    api("logout", {})


if __name__ == "__main__":
    verify()
