"""评测运行清单：收集版本信息、聚合指标、生成中文摘要.md 与 清单.json。

用法：python 运行清单.py --run-dir <报告/runs/<runId>> --result <result.json> [--suite 检索]
只读本地文件与只读 MCP 工具；任何外部信息采集失败都记为 unavailable，不阻塞本地结果。
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

EVAL_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(EVAL_ROOT.parent / "src"))
from devpilot.evaluation import aggregate, clean, export_cases

MCP_URL = "https://demo.example.com/mcp"
ORIGIN = "https://demo.example.com"


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def shasum_paths(paths):
    h = hashlib.sha256()
    for p in sorted(paths):
        p = Path(p)
        if not p.is_file():
            raise ValueError("评测规则文件缺失：" + p.name)
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def user_env(name):
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                return winreg.QueryValueEx(k, name)[0]
        except (FileNotFoundError, OSError):
            return ""
    return os.environ.get(name, "")


def git_info(repo):
    def run(*args):
        return (
            subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=30)
            .stdout.decode("utf-8", errors="replace")
            .strip()
        )

    try:
        return {"head": run("rev-parse", "HEAD"), "dirty": bool(run("status", "--porcelain"))}
    except (OSError, subprocess.SubprocessError):
        return {"head": "unavailable", "dirty": None}


def mcp_call(auth, name, arguments, timeout=30):
    req = urllib.request.Request(
        MCP_URL + "/" + hashlib.sha256(arguments["knowledge_path"].encode()).hexdigest()[:16],
        data=json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        ).encode(),
        headers={
            "Authorization": auth,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        req, timeout=timeout
    ) as r:
        payload = json.loads(r.read(1024 * 1024))
    if payload.get("error"):
        raise ValueError(str(payload["error"])[:200])
    result = payload.get("result") or {}
    if result.get("structuredContent"):
        return result["structuredContent"]
    content = result.get("content") or []
    if content and content[0].get("text"):
        return json.loads(content[0]["text"])
    return {}


def platform_version(auth):
    """使用账号 Key 获取只读接入版本；不交换后台会话。"""
    try:
        if not re.fullmatch(r"Bearer kbm_[A-Za-z0-9_-]{43}", auth):
            return "unavailable"
        company = user_env("knowledgePath") or ""
        req = urllib.request.Request(
            ORIGIN + "/client/connection?" + urllib.parse.urlencode({"knowledge_path": company}),
            headers={"Authorization": auth},
        )
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=20
        ) as response:
            return json.load(response).get("version", "unavailable")
    except Exception:
        return "unavailable"


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    idx = min(len(values) - 1, max(0, int(round((p / 100) * (len(values) - 1)))))
    return values[idx]


def summarize(result_json):
    data = json.loads(Path(result_json).read_text(encoding="utf-8"))
    results = (data.get("results") or {}).get("results") or []
    rows = []
    for r in results:
        tc = r.get("testCase") or {}
        named = {}
        latency = r.get("latencyMs")
        out = (r.get("response") or {}).get("output") or {}
        if isinstance(out, dict) and out.get("latency_ms") is not None:
            latency = out.get("latency_ms")
        passed = bool(r.get("success"))
        reasons = []
        for g in (r.get("gradingResult") or {}).get("componentResults") or []:
            a = g.get("assertion") or {}
            if a.get("metric"):
                named[a["metric"]] = bool(g.get("pass"))
            if not g.get("pass"):
                reasons.append(f"{a.get('metric') or a.get('type')}: {str(g.get('reason'))[:300]}")
        err = (r.get("response") or {}).get("error")
        if err:
            reasons.append(str(err)[:300])
        rows.append(
            {
                "id": tc.get("id") or str(tc.get("vars", {}).get("_testIdx", "")),
                "description": tc.get("description", ""),
                "query": (tc.get("vars") or {}).get("query", ""),
                "tool": (tc.get("vars") or {}).get("tool", ""),
                "expected_path": (tc.get("vars") or {}).get("expected_path", ""),
                "passed": passed,
                "named": named,
                "latency_ms": latency,
                "retries": out.get("retries") if isinstance(out, dict) else None,
                "reasons": reasons,
            }
        )
    total = len(rows)
    passed_n = sum(1 for x in rows if x["passed"])
    hit_tests = [x for x in rows if "hit_at_3" in x["named"]]
    lat = [x["latency_ms"] for x in rows if isinstance(x["latency_ms"], (int, float))]
    metrics = {
        "total": total,
        "passed": passed_n,
        "failed": total - passed_n,
        "pass_rate": round(passed_n / total, 4) if total else None,
        "hit_at_3_total": len(hit_tests),
        "hit_at_3": round(sum(1 for x in hit_tests if x["named"]["hit_at_3"]) / len(hit_tests), 4)
        if hit_tests
        else None,
        "hit_at_1": round(
            sum(1 for x in hit_tests if x["named"].get("hit_at_1")) / len(hit_tests), 4
        )
        if hit_tests
        else None,
        "latency_p50_ms": pct(lat, 50),
        "latency_p95_ms": pct(lat, 95),
        "failed_ids": [x["id"] for x in rows if not x["passed"]],
    }
    return rows, metrics


def write_summary_md(run_dir, manifest, rows, metrics):
    lines = [
        "# DevPilot 知识库评测摘要",
        "",
        f"- 运行编号：`{manifest['run_id']}`",
        f"- 套件：{manifest['suite']} ｜ 时间：{manifest['finished_at']}",
        f"- 测试集 sha256：`{manifest['test_set_sha256'][:16]}…` ｜ 评测规则 sha256：`{manifest['eval_rules_sha256'][:16]}…`",
        f"- 知识库本地版本：`{str(manifest['knowledge_base'].get('head', 'unavailable'))[:12]}`（脏：{manifest['knowledge_base'].get('dirty')}）",
        f"- 服务器索引观测时间：{manifest['knowledge_base'].get('server_index_observed_at', 'unavailable')}",
        f"- 平台规则版本：{manifest.get('mcp_service_version', 'unavailable')} ｜ promptfoo {manifest.get('promptfoo_version')} ｜ node {manifest.get('node_version')}",
        "",
        "## 指标",
        "",
        f"- 总数 {metrics['total']}，通过 {metrics['passed']}，失败 {metrics['failed']}（通过率 {metrics['pass_rate']}）",
        f"- 检索命中 Hit@3：{metrics['hit_at_3']}（{metrics['hit_at_3_total']} 题），Hit@1：{metrics['hit_at_1']}",
        f"- 延迟 p50 {metrics['latency_p50_ms']}ms，p95 {metrics['latency_p95_ms']}ms",
        f"- 失败题 ID：{', '.join(metrics['failed_ids']) or '无'}",
        "",
        "## 每题明细",
        "",
        "| ID | 描述 | 结果 | 耗时ms | 重试 | 失败原因 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for x in rows:
        reason = "<br>".join(x["reasons"]).replace("|", "｜")[:200]
        lines.append(
            f"| {x['id']} | {x['description'].replace('|', '｜')[:50]} | {'通过' if x['passed'] else '失败'} | {x['latency_ms']} | {x['retries'] if x['retries'] is not None else ''} | {reason} |"
        )
    lines += [
        "",
        "> 摘要含指标、题目描述及失败原因；网页逐题详情见 cases.json。原始 result.json / report.html 默认不同步。",
        "",
    ]
    (run_dir / "摘要.md").write_text(clean("\n".join(lines), 200000), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run-dir", type=Path, required=True)
    ap.add_argument("--result", type=Path, required=True)
    ap.add_argument("--suite", default="检索")
    ap.add_argument("--test-set", type=Path, default=EVAL_ROOT / "测试集" / "基准集.yaml")
    ap.add_argument("--vault", type=Path, default=None)
    ap.add_argument(
        "--collect-remote", action="store_true", help="实际调用 kb_sync_status / 登录获取平台版本"
    )
    args = ap.parse_args()

    run_dir = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    run_id = run_dir.name

    if args.vault is None:
        state_dir = Path.home() / "AppData/Local/DevPilotKnowledgeSync"
        for f in sorted(state_dir.glob("*-last-run.json")) if state_dir.is_dir() else []:
            try:
                repo = json.loads(f.read_text(encoding="utf-8")).get("repo", "")
                if repo:
                    args.vault = Path(repo)
                    break
            except (OSError, ValueError):
                continue

    company = user_env("knowledgePath")
    suffix = (
        ""
        if company == "acme-travel"
        else "_" + hashlib.sha256(company.encode()).hexdigest()[:16].upper()
    )
    auth = user_env("DEVPILOT_MCP_AUTH" + suffix) or user_env("WEN_KB_MCP_AUTH" + suffix)
    server_index, observed = {"status": "not_collected"}, None
    if args.collect_remote and re.fullmatch(r"Bearer kbm_[A-Za-z0-9_-]{43}", auth) and company:
        try:
            server_index = mcp_call(auth, "kb_sync_status", {"knowledge_path": company})
            observed = server_index.get("observed_at")
        except Exception as e:
            server_index = {"status": "unavailable", "error": str(e)[:200]}

    rules_files = [
        EVAL_ROOT / "promptfooconfig.yaml",
        EVAL_ROOT / "promptfooconfig.agent.yaml",
        EVAL_ROOT / "promptfooconfig.smoke.yaml",
        EVAL_ROOT / "脚本" / "providers" / "mcp_tool.js",
        EVAL_ROOT / "脚本" / "providers" / "agent_ask.js",
        EVAL_ROOT / "脚本" / "lib" / "eval_archive.py",
        EVAL_ROOT / "脚本" / "lib" / "运行清单.py",
        EVAL_ROOT.parent / "src" / "devpilot" / "evaluation.py",
        EVAL_ROOT / "package-lock.json",
    ]

    rows, metrics = summarize(args.result)
    cases = export_cases(json.loads(args.result.read_text(encoding="utf-8-sig")), run_id, company)
    metrics = aggregate(cases["cases"])
    raw_rows = (
        json.loads(args.result.read_text(encoding="utf-8-sig"))
        .get("results", {})
        .get("results", [])
    )
    engine_config = []
    for row in raw_rows:
        metadata = row.get("metadata") or {}
        item = {
            k: metadata[k]
            for k in ("selected_provider", "selected_model", "fallback_enabled", "config_revision")
            if k in metadata
        }
        if item and item not in engine_config:
            engine_config.append(item)
    manifest = {
        "run_id": run_id,
        "schema_version": 2,
        "knowledge_path": company,
        "details_available": True,
        "engine_config": engine_config,
        "suite": args.suite,
        "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "test_set": str(args.test_set.name),
        "test_set_sha256": sha256_file(args.test_set) if args.test_set.exists() else "unavailable",
        "eval_rules_sha256": shasum_paths(rules_files),
        "knowledge_base": {
            **(git_info(args.vault) if args.vault else {"head": "unavailable", "dirty": None}),
            "server_index": server_index,
            "server_index_observed_at": observed or "unavailable",
        },
        "mcp_service_version": platform_version(auth) if args.collect_remote else "unavailable",
        "promptfoo_version": "0.124.1",
        "node_version": subprocess.run(["node", "--version"], capture_output=True, timeout=15)
        .stdout.decode()
        .strip()
        or "unavailable",
        "metrics": metrics,
        "sanitized": True,
    }
    (run_dir / "清单.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (run_dir / "cases.json").write_text(
        json.dumps(cases, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    write_summary_md(run_dir, manifest, rows, metrics)
    print(
        f"清单与摘要已写入 {run_dir}；通过 {metrics['passed']}/{metrics['total']}，Hit@3={metrics['hit_at_3']}"
    )
    return 0


if __name__ == "__main__":
    cast(Any, sys.stdout).reconfigure(encoding="utf-8")
    sys.exit(main())
