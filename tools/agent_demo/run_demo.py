"""手写 Agent 问答循环 —— 本地隔离对比演示。

固定测试库（fixtures/，全部为虚构文档）+ 固定问题（questions.json），
用同一个模型对「旧方案：单次检索 → 一次 JSON 回答」与
「Agent 方案：kb_search / kb_read 工具循环」分别发起真实调用，
记录答案、执行步骤/时间线、耗时与 token 用量，
输出 JSON 记录与 HTML 对比报告（默认写入 gitignore 的 eval/报告/agent-loop-<时间戳>/）。

只在本地与固定测试数据上运行；不访问服务器，不使用生产知识库。

用法：
    python tools/agent_demo/run_demo.py --mode baseline   # 只跑旧方案（改动前基线）
    python tools/agent_demo/run_demo.py --mode agent      # 只跑 Agent 方案
    python tools/agent_demo/run_demo.py --mode all        # 两种方案对比（默认）
    可选：--model workbuddy/kimi-k3-1  --base-url http://127.0.0.1:3425  --api-key local-demo
"""

import argparse
import hashlib
import html
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(HERE))

FIXTURES = HERE / "fixtures"
QUESTIONS = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
ALLOWED_PROJECTS = {"测试项目"}
DEMO_COMPANY = "演示公司"
JOB_BASE = {"start_date": "", "end_date": "", "work_notes": "", "context": "[]"}


def build_kb(state_dir):
    from local_kb import LocalKnowledge

    return LocalKnowledge(FIXTURES, state_dir, allowed_projects=ALLOWED_PROJECTS, shared_read=True)


def fixture_manifest():
    files = {}
    for f in sorted(FIXTURES.rglob("*.md")):
        files[f.relative_to(FIXTURES).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()[:16]
    return files


def run_baseline(question, kb, args):
    """旧方案：沿用生产 worker.process_job（单次检索 → 一次 JSON Schema 回答）。"""
    from devpilot.ai.chat_completions import invoke_api
    from devpilot.ai.worker import process_job
    from devpilot.knowledge.context import retrieve_context, source_versions
    from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS

    steps = []

    def infer(prompt, schema, *_):
        stage = "rewrite" if "query" in schema.get("properties", {}) else "answer"
        t = time.monotonic()
        result = invoke_api(
            "magpie",
            args.model,
            prompt,
            schema,
            lambda: False,
            lambda *_: None,
            api_key=args.api_key,
            base_url=args.base_url,
            api_style="openai",
            timeout=180,
        )
        steps.append(
            {
                "stage": stage,
                "ms": round((time.monotonic() - t) * 1000),
                "usage": result.pop("_usage", None),
            }
        )
        return result

    def retrieve(job, query):
        t = time.monotonic()
        evidence = retrieve_context(kb, query, dict(RETRIEVAL_DEFAULTS))
        steps.append(
            {
                "stage": "retrieve",
                "query": query,
                "ms": round((time.monotonic() - t) * 1000),
                "matches": len(evidence["sources"]),
                "mode": evidence["retrieval_mode"],
            }
        )
        return evidence

    job = dict(
        JOB_BASE,
        id="demo-" + question["id"],
        kind="ask",
        question=question["question"],
        company=DEMO_COMPANY,
    )
    t = time.monotonic()
    try:
        result = process_job(
            job,
            infer=infer,
            retrieve=retrieve,
            validate=lambda j, sources: source_versions(kb, sources),
        )
        total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "turns": 0}
        for step in steps:
            u = step.get("usage")
            if isinstance(u, dict):
                total["turns"] += 1
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    total[key] += u.get(key) or 0
        result["usage"] = total if total["turns"] else None
        return {
            "ok": True,
            "elapsed_ms": round((time.monotonic() - t) * 1000),
            "steps": steps,
            "result": result,
        }
    except Exception as error:
        return {
            "ok": False,
            "elapsed_ms": round((time.monotonic() - t) * 1000),
            "steps": steps,
            "error": type(error).__name__ + ": " + str(error)[:500],
        }


def run_agent_side(question, kb, args):
    """Agent 方案：同一问题的手写工具循环（kb_search / kb_read）。"""
    from devpilot.ai.agent import AGENT_POLICY, ToolExecutor, run_agent
    from devpilot.ai.chat_completions import invoke_turn
    from devpilot.knowledge.retrieval import company_config

    config = company_config(DEMO_COMPANY)
    executor = ToolExecutor(
        search=lambda **kw: kb.search(config=config, **kw), read=lambda **kw: kb.read(**kw)
    )
    system = [{"role": "system", "content": AGENT_POLICY}]

    def call_turn(messages, tools, response_format, stage):
        # 与生产 Router.turn 一致：policy 作为 system 消息注入，对话只含 user/tool/assistant
        return invoke_turn(
            "magpie",
            args.model,
            system + list(messages),
            tools,
            lambda: False,
            api_key=args.api_key,
            base_url=args.base_url,
            response_format=response_format,
            timeout=180,
        )

    events = []
    job = dict(
        JOB_BASE,
        id="demo-agent-" + question["id"],
        kind="ask_agent",
        question=question["question"],
        company=DEMO_COMPANY,
    )
    t = time.monotonic()
    try:
        result = run_agent(
            job,
            call_turn,
            executor,
            emit=lambda kind, payload: events.append({"kind": kind, "payload": payload}),
        )
        return {
            "ok": True,
            "elapsed_ms": round((time.monotonic() - t) * 1000),
            "events": events,
            "result": result,
        }
    except Exception as error:
        return {
            "ok": False,
            "elapsed_ms": round((time.monotonic() - t) * 1000),
            "events": events,
            "error": type(error).__name__ + ": " + str(error)[:500],
        }


def esc(value):
    return html.escape("" if value is None else str(value))


def usage_text(usage):
    if not isinstance(usage, dict) or not isinstance(usage.get("total_tokens"), int):
        return "未知"
    return (
        f"prompt {usage.get('prompt_tokens', '?')} + completion {usage.get('completion_tokens', '?')}"
        f" = {usage['total_tokens']} tokens"
    )


def render_report(run_id, args, records):
    cards = []
    for record in records:
        sections = []
        for scheme_key, scheme_name in [("baseline", "旧方案"), ("agent", "Agent 方案")]:
            run = record.get(scheme_key)
            if run is None:
                continue
            if not run["ok"]:
                sections.append(
                    f'<div class="card fail"><h3>{scheme_name}</h3><pre class="err">{esc(run["error"])}</pre></div>'
                )
                continue
            r = run["result"]
            meta = [
                f"{r.get('provider', 'magpie')} / {r.get('model', args.model)}",
                f"耗时 {run['elapsed_ms']} ms",
                f"可答性 {esc(r.get('answerability', '—'))}",
                f"证据 {esc((r.get('confidence') or {}).get('label', '—'))}",
                f"状态 {esc(r.get('evidence_status', '—'))}",
                "token " + usage_text(r.get("usage")),
            ]
            rows = ""
            if scheme_key == "agent":
                agent = r.get("agent") or {}
                meta.append(
                    f"轮数 {agent.get('rounds', '?')}，工具调用 {agent.get('tool_calls', '?')} 次，"
                    f"结束原因 {esc(agent.get('stop_reason', '—'))}"
                )
                for step in agent.get("timeline", []):
                    args_text = esc(json.dumps(step.get("args"), ensure_ascii=False)[:160])
                    detail = esc(step.get("detail", ""))
                    rows += (
                        f"<tr><td>{step['seq']}</td><td>第 {step['round']} 轮</td><td>{esc(step['tool'])}</td>"
                        f"<td class='args'>{args_text}</td><td>{esc(step['status'])}</td>"
                        f"<td>{step['ms']} ms</td><td>{detail}</td></tr>"
                    )
                rows = (
                    f"<table><tr><th>#</th><th>轮次</th><th>工具</th><th>参数（已脱敏截断）</th>"
                    f"<th>结果</th><th>耗时</th><th>摘要</th></tr>{rows}</table>"
                )
            else:
                for step in run["steps"]:
                    if step["stage"] == "retrieve":
                        rows += (
                            f"<tr><td>检索</td><td colspan='2' class='args'>{esc(step['query'])}</td>"
                            f"<td>命中 {step['matches']} 段 · {esc(step.get('mode'))}</td><td>{step['ms']} ms</td></tr>"
                        )
                    else:
                        rows += (
                            f"<tr><td>推理·{esc(step['stage'])}</td><td colspan='3'>"
                            f"token {esc(usage_text(step.get('usage')))}</td><td>{step['ms']} ms</td></tr>"
                        )
                rows = f"<table><tr><th>步骤</th><th colspan='3'>内容</th><th>耗时</th></tr>{rows}</table>"
            cites = "".join(
                f"<details><summary>{esc(c['path'])}，第 {c['start_line']}–{c['end_line']} 行</summary>"
                f"<pre>{esc(c.get('excerpt', ''))}</pre><small>SHA256 {esc(c.get('sha256', ''))}</small></details>"
                for c in r.get("citations", [])
            )
            missing = "".join(f"<li>{esc(m)}</li>" for m in r.get("missing_information", []))
            sections.append(
                f'<div class="card"><h3>{scheme_name}</h3><pre class="answer">{esc(r.get("markdown", ""))}</pre>'
                f'<p class="meta">{" · ".join(meta)}</p><h4>执行过程</h4>{rows}'
                f"<h4>引用（{len(r.get('citations', []))}）</h4>{cites or '<p class=muted>无</p>'}"
                f"<h4>待补充</h4><ul>{missing or '<li>无</li>'}</ul></div>"
            )
        cards.append(
            f"<section><h2>{esc(record['id'])}：{esc(record['question'])}"
            f'<small>{esc(record["expect"])}</small></h2><div class="grid">{"".join(sections)}</div></section>'
        )
    page = f"""<!doctype html><html lang="zh"><meta charset="utf-8"><title>Agent 循环对比演示 {run_id}</title>
<style>
body{{font:14px/1.6 "Microsoft YaHei",sans-serif;margin:24px;background:#f6f7f9;color:#1c2430}}
section{{margin-bottom:32px}}h2{{font-size:18px}}h2 small{{display:block;font-weight:400;color:#667}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
.card{{background:#fff;border:1px solid #e2e5ea;border-radius:10px;padding:14px 16px;overflow:auto}}
.card.fail{{border-color:#e7b4b4}}.answer{{white-space:pre-wrap;background:#f8fafc;border-radius:8px;padding:10px;font-size:13px}}
.meta{{color:#556;font-size:12px}}table{{border-collapse:collapse;width:100%;font-size:12px}}
td,th{{border:1px solid #e2e5ea;padding:4px 6px;text-align:left;vertical-align:top}}
.args{{max-width:220px;word-break:break-all;color:#445}}details{{margin:4px 0}}pre{{white-space:pre-wrap}}
.err{{color:#a33}}.muted{{color:#889}}h4{{margin:10px 0 4px;font-size:13px}}
</style><body>
<h1>Agent 问答循环 · 前后对比（本地隔离演示）</h1>
<p class="meta">运行 {run_id} · 模型 {esc(args.model)} · 网关 {esc(args.base_url)} ·
测试库 tools/agent_demo/fixtures（虚构数据） · 同题同库同模型</p>
{"".join(cards)}
</body></html>"""
    return page


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["baseline", "agent", "all"], default="all")
    parser.add_argument("--model", default="workbuddy/kimi-k3-1")
    parser.add_argument("--base-url", default="http://127.0.0.1:3425")
    parser.add_argument(
        "--api-key", default="local-demo", help="本地回环网关所需 Bearer；本地演示用占位值"
    )
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    run_id = time.strftime("%Y%m%d-%H%M%S")
    out = Path(args.out) if args.out else REPO / "eval" / "报告" / ("agent-loop-" + run_id)
    out.mkdir(parents=True, exist_ok=True)
    state = out / "kb-state"
    os.environ["KB_STATE"] = str(state)
    kb = build_kb(state)

    records = []
    for question in QUESTIONS:
        record = {
            "id": question["id"],
            "question": question["question"],
            "expect": question["expect"],
            "model": args.model,
        }
        if args.mode in ("baseline", "all"):
            print(f"[{question['id']}] 旧方案…", flush=True)
            record["baseline"] = run_baseline(question, kb, args)
            print(
                f"    ok={record['baseline']['ok']} elapsed={record['baseline']['elapsed_ms']}ms",
                flush=True,
            )
        if args.mode in ("agent", "all"):
            print(f"[{question['id']}] Agent 方案…", flush=True)
            record["agent"] = run_agent_side(question, kb, args)
            print(
                f"    ok={record['agent']['ok']} elapsed={record['agent']['elapsed_ms']}ms",
                flush=True,
            )
        records.append(record)

    (out / "runs.json").write_text(
        json.dumps(
            {
                "run_id": run_id,
                "model": args.model,
                "base_url": args.base_url,
                "mode": args.mode,
                "fixtures": fixture_manifest(),
                "questions": QUESTIONS,
                "records": records,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (out / "report.html").write_text(render_report(run_id, args, records), encoding="utf-8")
    print(f"\n记录与报告已写入 {out}")


if __name__ == "__main__":
    main()
