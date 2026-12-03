"""Real password-authenticated web AI smoke test (AI is no longer an MCP tool). Reads the local credential without printing it."""

import base64
import http.cookiejar
import importlib
import json
import os
import time
import urllib.request
from datetime import datetime, timedelta, timezone

if os.name != "nt":
    raise SystemExit("This smoke test reads Windows user credentials and only runs on Windows.")
winreg = importlib.import_module("winreg")


def registry_value(key):
    for name in ("DEVPILOT_MCP_AUTH", "WEN_KB_MCP_AUTH"):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            pass
    raise FileNotFoundError("DEVPILOT_MCP_AUTH")


with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
    authorization: str | None = registry_value(key)
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)
password: str | None
username, password = base64.b64decode(str(authorization)[6:], validate=True).decode().split(":", 1)
csrf = ""


def api(path, body=None):
    headers = (
        {
            "Origin": "https://demo.example.com",
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
        }
        if body is not None
        else {}
    )
    req = urllib.request.Request(
        "https://demo.example.com/api/admin/" + path,
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers,
    )
    with opener.open(req, timeout=25) as r:
        return json.load(r)


csrf = api("login", {"username": username, "password": password})["csrf"]
password = None
authorization = None


def call(name, args):
    if name == "kb_ai_result":
        return api("ai/result?id=" + args["job_id"])
    if name == "kb_ai_report":
        args = dict(args, kind=args.pop("report_type"))
    else:
        args = dict(args, kind="ask")
    return api("ai/jobs", args)


def wait(job):
    until = time.monotonic() + 920
    while time.monotonic() < until:
        result = call("kb_ai_result", {"job_id": job["job_id"]})
        if result["status"] == "failed":
            raise RuntimeError("AI worker reported task failure")
        if result["status"] == "done":
            return result["result"]
        time.sleep(5)
    raise RuntimeError("AI task did not complete within verification window")


query = wait(
    call(
        "kb_ai_ask",
        {
            "question": "知识库里有哪些接口或数据异常的排查经验？请概括三种有原文依据的排查方法，并标明文档来源。"
        },
    )
)
assert (
    query.get("provider") in {"magpie", "deepseek", "zhipu", "custom"}
    and query["markdown"]
    and query["citations"]
)
print("Public password-authenticated web -> private configured AI engine: OK", flush=True)
print(
    json.dumps(
        {
            "catalog_notes": query["catalog_notes"],
            "read_sources": len(query["sources"]),
            "verified_citations": len(query["citations"]),
            "saved": query["saved"],
        },
        ensure_ascii=False,
    ),
    flush=True,
)
today = datetime.now(timezone(timedelta(hours=8))).date()
monday = today - timedelta(days=today.weekday())
report = wait(
    call(
        "kb_ai_report",
        {
            "report_type": "weekly",
            "start_date": monday.isoformat(),
            "end_date": today.isoformat(),
            "work_notes": today.isoformat()
            + "：验证用途的部署记录：完成知识库 HTTPS 后台账号权限配置；梳理知识库查询流程；验证 AI 问答的原文引用。未提供其他日期的工作记录。请明确这是待审核的功能验证草稿。",
        },
    )
)
assert (
    report.get("provider") in {"magpie", "deepseek", "zhipu", "custom"}
    and report["draft"]
    and report["saved"] is False
    and report["markdown"]
)
print(
    "Public web weekly draft generation: OK; no knowledge file saved or Git push triggered.",
    flush=True,
)

api("logout", {})
