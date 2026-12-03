"""Read-only HTTPS acceptance. Credentials remain in memory; no model jobs submitted."""

import base64
import http.cookiejar
import importlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request

if os.name != "nt":
    raise SystemExit("This smoke test reads Windows user credentials and only runs on Windows.")
winreg = importlib.import_module("winreg")

ORIGIN = "https://demo.example.com"


def registry_value(key):
    for name in ("DEVPILOT_MCP_AUTH", "WEN_KB_MCP_AUTH"):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            pass
    raise FileNotFoundError("DEVPILOT_MCP_AUTH")


with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
    auth = registry_value(key)
    company = winreg.QueryValueEx(key, "knowledgePath")[0]
assert company and auth.startswith("Basic ")
username, password = base64.b64decode(auth[6:]).decode().split(":", 1)
opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
)


def get(path):
    req = urllib.request.Request(
        ORIGIN + "/api/admin/" + path, headers={"X-Knowledge-Path": urllib.parse.quote(company)}
    )
    with opener.open(req, timeout=30) as response:
        return json.load(response)


try:
    get("eval/runs")
    raise AssertionError("Unauthenticated access accepted")
except urllib.error.HTTPError as exc:
    assert exc.code == 401
request = urllib.request.Request(
    ORIGIN + "/api/admin/login",
    data=json.dumps({"username": username, "password": password}).encode(),
    headers={"Origin": ORIGIN, "Content-Type": "application/json"},
)
with opener.open(request, timeout=30) as response:
    session = json.load(response)
try:
    listing = get("eval/runs?page_size=100")
    assert listing["invalid_archives"] == 0
    assert listing["total"] > 0
    print("Trusted HTTPS, account session and archived runs: OK; total", listing["total"])
    for suite in ("检索", "端到端"):
        runs = [r for r in listing["runs"] if r["suite"] == suite]
        if not runs:
            continue
        latest = runs[0]
        assert latest["details_available"]
        run_id = latest["run_id"]
        detail = get("eval/runs/" + run_id)
        cases = get("eval/runs/" + run_id + "/cases?page_size=100")
        assert cases["total"] == detail["metrics"]["total"]
        case = get("eval/runs/" + run_id + "/cases/" + cases["cases"][0]["case_id"])
        assert isinstance(case["assertions"], list)
        assert all(
            type(a["passed"]) is bool and (a["score"] is None or type(a["score"]) in (int, float))
            for a in case["assertions"]
        )
        comparison = get(
            "eval/compare?" + urllib.parse.urlencode({"before": run_id, "after": run_id})
        )
        assert comparison["comparable"] and comparison["deltas"]["pass_rate"] == 0
        print(
            "Latest",
            suite,
            detail["metrics"]["passed"],
            "/",
            detail["metrics"]["total"],
            "case detail and comparison: OK",
        )
    assert all(r["details_available"] for r in listing["runs"])
    print("All archived runs have validated per-case details: OK")
finally:
    req = urllib.request.Request(
        ORIGIN + "/api/admin/logout",
        data=b"{}",
        headers={
            "Origin": ORIGIN,
            "Content-Type": "application/json",
            "X-CSRF-Token": session["csrf"],
        },
    )
    with opener.open(req, timeout=20):
        pass
