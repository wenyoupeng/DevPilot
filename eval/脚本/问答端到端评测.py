"""问答端到端评测：直接调用生产问答函数 worker.process_job()，而不是自己拼上下文。
上下文组装（retrieve_context：小文档整篇、大文档按章节）、提示词（POLICY + 生产指令 + JSON Schema）
和引用校验全部走生产代码；只把模型调用换成 magpie（temperature=0），检索指向 /tmp/rrf-exp 只读副本。
用法: TAG=base python e2e_eval.py [答题模型] [裁判模型]
裁判：按要点 0/0.5/1 三档打分（J3），拒答由裁判看内容判定（JREFUSE）；生产兜底文案直接算拒答。"""

import json
import logging
import os
import re
import statistics
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date

ROOT = os.environ.get("E2E_ROOT", "/tmp/rrf-exp")
os.environ["KB_STATE"] = f"{ROOT}/state"
os.environ["KB_AI_QUEUE"] = f"{ROOT}/queue"
# 百炼 key 只从服务器文件读入环境变量，不打印、不落盘
if "KB_EVAL_BAILIAN_KEY" not in os.environ:
    os.environ["KB_EVAL_BAILIAN_KEY"] = (
        open("/var/lib/kb-eval/work/.env")
        .read()
        .split("DASHSCOPE_API_KEY=")[1]
        .split("\n")[0]
        .strip()
    )
sys.path.insert(0, os.environ.get("E2E_SRC", f"{ROOT}/src_e2e/src"))
logging.disable(logging.WARNING)
from devpilot.ai import worker
from devpilot.knowledge.context import retrieve_context
from devpilot.knowledge.core import Knowledge
from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS

MODEL = sys.argv[1] if len(sys.argv) > 1 else "auto/gpt-6-luna"
JUDGE = sys.argv[2] if len(sys.argv) > 2 else "auto/gpt-6-sol"
TAG = os.environ.get("TAG", "base")
LLM = "http://127.0.0.1:3425/v1/chat/completions"
FALLBACK = "未找到带有效原文引用支持的答案"
# 实验检索配置 + 生产默认的 qa_evidence_chunks（retrieval.RETRIEVAL_DEFAULTS = 8）
CFG = {
    "mode": "hybrid_rerank",
    "rrf_k": 60,
    "rerank_min_score": 0.0,
    "embedding_timeout_s": 10,
    "qa_evidence_chunks": RETRIEVAL_DEFAULTS["qa_evidence_chunks"],
}
JUDGE_PROMPT3 = (
    "你是严格的评测裁判。给你：问题、参考要点、检索到的文档、被测回答。对每个参考要点打分：1=完整覆盖（意思对即可），0.5=部分覆盖（说到了但缺关键细节），0=没覆盖或说错；"
    "再判断回答里有没有文档不支持的具体事实，有则 hallucination 为 true；判断回答是否明确说明了文档没覆盖的部分（admits_gap）；"
    "再判断这个回答实质上是不是在说“文档里没有答案/无法回答”（refusal）。\n"
    '只输出 JSON：{"scores": [按要点顺序的 1/0.5/0], "hallucination": true/false, "admits_gap": true/false, "refusal": true/false, "reason": "一句话"}'
)


def post(model, messages, json_mode=True):
    body = {"model": model, "temperature": 0, "max_tokens": 8192, "messages": messages}
    if json_mode:
        body["response_format"] = {"type": "json_object"}  # 生产 magpie 调用同样带 json_object
    req = urllib.request.Request(
        LLM, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    out = json.load(urllib.request.urlopen(req, timeout=300))
    txt = out["choices"][0]["message"]["content"]
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt.strip())
    return json.loads(re.search(r"\{.*\}", txt, re.S).group(0))


def make_infer(stats):
    """复刻生产：Router 前置 POLICY，chat_completions 追加 JSON Schema 指令；重试 3 次。"""

    def infer(prompt, schema):
        content = (
            worker.POLICY
            + "\n"
            + prompt
            + "\n只输出 JSON，遵循以下 JSON Schema：\n"
            + json.dumps(schema, ensure_ascii=False)
        )
        stats["prompt_chars"] = stats.get("prompt_chars", 0) + len(content)
        err = None
        for attempt in range(3):
            try:
                t = time.time()
                out = post(MODEL, [{"role": "user", "content": content}])
                stats["llm_s"] = stats.get("llm_s", 0) + time.time() - t
                if not all(k in out for k in schema.get("required", [])):  # 生产会做 Schema 校验
                    raise ValueError("缺少必填字段")
                stats["raw_answer"] = out
                return out
            except Exception as e:
                err = repr(e)
                stats["infer_retries"] = attempt + 1
                time.sleep(2 * (attempt + 1))
        raise RuntimeError("模型调用失败: " + err)

    return infer


items = json.load(open(f"{ROOT}/问答题集-v1.json", encoding="utf-8"))["items"]
kb = Knowledge(f"{ROOT}/kb/acme-travel", f"{ROOT}/state/kb")
today = date.today().isoformat()


def run(it):
    stats, ev = {}, {}

    def retrieve(job, query):
        t = time.time()
        ev.update(retrieve_context(kb, query, dict(CFG)))
        stats["retrieve_s"] = round(time.time() - t, 2)
        return ev

    job = {
        "kind": "ask",
        "question": it["query"],
        "work_notes": "",
        "start_date": today,
        "end_date": today,
        "context": "[]",
    }
    gold = set(it.get("source_paths", [])) | set(it.get("alt_paths", []))
    row = {"id": it["id"], "label": it["label"], "query": it["query"]}
    t0 = time.time()
    try:
        res = worker.process_job(
            job, make_infer(stats), retrieve=retrieve, validate=lambda j, s: [False] * len(s)
        )
        row["status"] = "ok"
    except ValueError as e:
        res = None
        row["status"] = "citation_fail"
        row["error"] = str(e)  # 生产对坏引用直接抛 ValueError
    except Exception as e:
        res = None
        row["status"] = "error"
        row["error"] = repr(e)[:300]
    row["latency_s"] = round(time.time() - t0, 2)
    srcs = ev.get("sources", [])
    paths = [s["path"] for s in srcs]
    row.update(
        retrieval_mode=ev.get("retrieval_mode"),
        n_sources=len(srcs),
        source_paths=paths,
        ctx_chars=sum(len(s["text"]) for s in srcs),
        prompt_chars=stats.get("prompt_chars"),
        truncated_sources=sum(bool(s.get("truncated")) for s in srcs),
        bounded=ev.get("bounded"),
        gold_rank=next((i + 1 for i, p in enumerate(paths) if p in gold), None) if gold else None,
        retrieve_s=stats.get("retrieve_s"),
        llm_s=round(stats.get("llm_s", 0), 2),
    )
    row["gold_in_ctx"] = row["gold_rank"] is not None if it["label"] != "unanswerable" else None
    raw = stats.get("raw_answer") or {}
    if res is None:
        row["raw_markdown"] = raw.get("markdown", "")[:3000]
        row["raw_citations"] = raw.get("citations")
        row["answerability"] = raw.get("answerability")
        row["top1_score"] = ev.get("retrieval", {}).get("top1_score")
        return row
    md = res["markdown"]
    row.update(
        markdown=md,
        confidence=res["confidence"]["level"],
        evidence_status=res["evidence_status"],
        n_citations=len(res["citations"]),
        missing_information=res["missing_information"],
        fallback=md.startswith(FALLBACK),
        answerability=res.get("answerability") or raw.get("answerability"),
        top1_score=(res.get("retrieval") or {}).get("top1_score"),
        confidence_conflict=bool((res.get("confidence") or {}).get("conflict")),
    )
    if row["fallback"]:
        row["refused"] = True
        row["raw_markdown"] = raw.get("markdown", "")[:3000]
        return row
    kp = it.get("key_points") or []
    docs = "\n\n".join(f"【文档{s['source_id']}】{s['path']}\n{s['text']}" for s in srcs)
    try:
        j = None
        for attempt in range(3):
            try:
                j = post(
                    JUDGE,
                    [
                        {"role": "system", "content": JUDGE_PROMPT3},
                        {
                            "role": "user",
                            "content": f"问题：{it['query']}\n参考要点：{json.dumps(kp, ensure_ascii=False)}\n\n文档：\n{docs}\n\n被测回答：{md}",
                        },
                    ],
                )
                break
            except Exception:
                time.sleep(2 * (attempt + 1))
        sc = [
            float(x) if x in (0, 0.5, 1, "0", "0.5", "1") else 0.0 for x in (j.get("scores") or [])
        ][: len(kp)]
        row.update(
            coverage=(sum(sc) / len(kp)) if kp else None,
            scores=sc,
            hallucination=bool(j.get("hallucination")),
            admits_gap=bool(j.get("admits_gap")),
            refused=bool(j.get("refusal")),
            judge_reason=j.get("reason", ""),
        )
    except Exception as e:
        row["judge_error"] = repr(e)[:200]
        row["refused"] = False
    return row


print(f"端到端评测 {len(items)} 题：答题 {MODEL}，裁判 {JUDGE}，检索 {CFG}", flush=True)
with ThreadPoolExecutor(int(os.environ.get("WORKERS", "4"))) as ex:
    rows = list(ex.map(run, items))
os.makedirs(f"{ROOT}/results", exist_ok=True)
json.dump(
    rows,
    open(f"{ROOT}/results/qa_e2e_{TAG}.json", "w", encoding="utf-8"),
    ensure_ascii=False,
    indent=1,
)


def by(label):
    return [r for r in rows if r["label"] == label]


A, P, U = by("answerable"), by("partial"), by("unanswerable")


def med(xs):
    return statistics.median(xs) if xs else None


print(f"\n== [{TAG}] 端到端（生产 process_job）")
for name, grp in (("能答", A), ("部分", P), ("不能答", U)):
    cf = sum(r["status"] == "citation_fail" for r in grp)
    er = sum(r["status"] == "error" for r in grp)
    print(
        f"{name}({len(grp)})：引用/格式校验失败 {cf}，其他异常 {er}，兜底文案 {sum(bool(r.get('fallback')) for r in grp)}"
    )
okA = [r for r in A if r["status"] == "ok"]
fr = [r for r in okA if r.get("refused")]
print(
    f"能答题误拒 {len(fr)}/{len(A)}（没召回 {sum(not r['gold_in_ctx'] for r in fr)} / 不敢答 {sum(bool(r['gold_in_ctx']) for r in fr)}）"
)
# 覆盖率口径1：只算作答题；口径2：20题全算（拒答/异常记0）
covs = [r["coverage"] for r in okA if not r.get("refused") and r.get("coverage") is not None]
all20 = [
    (r.get("coverage") or 0) if (r["status"] == "ok" and not r.get("refused")) else 0 for r in A
]
if covs:
    print(
        f"作答题要点覆盖 {sum(covs) / len(covs):.2f}（{len(covs)}题），要点全中 {sum(c == 1 for c in covs)}/{len(A)}；20题全口径 {sum(all20) / len(A):.2f}"
    )
print(f"能答题正确文档进上下文 {sum(bool(r['gold_in_ctx']) for r in A)}/{len(A)}")
print(
    f"部分能答({len(P)})：作答 {sum(r['status'] == 'ok' and not r.get('refused') for r in P)}，说明缺口 {sum(bool(r.get('admits_gap')) for r in P)}"
)
print(f"不能答({len(U)})：正确拒答 {sum(bool(r.get('refused')) for r in U)}/{len(U)}")
ans = [r for r in rows if r["status"] == "ok" and not r.get("refused")]
print(f"作答中编造 {sum(bool(r.get('hallucination')) for r in ans)}/{len(ans)}")
print(
    f"延迟中位 {med([r['latency_s'] for r in rows])}s（检索 {med([r['retrieve_s'] for r in rows if r.get('retrieve_s')])}s），最慢 {max(r['latency_s'] for r in rows)}s"
)
# 第 4 课：可答性标签与置信度分布（不打印问句或证据正文以外的已有逐题行）
gold_map = {"answerable": "能答", "partial": "部分能答", "unanswerable": "不能答"}
labeled = [r for r in rows if r.get("answerability") in gold_map.values()]
if labeled:
    acc = sum(r.get("answerability") == gold_map.get(r["label"]) for r in labeled)
    print(f"可答性标签准确 {acc}/{len(labeled)}")
    for name, grp in (("能答", A), ("部分", P), ("不能答", U)):
        lvl: dict[str, int] = {}
        for r in grp:
            lvl[r.get("confidence") or "无"] = lvl.get(r.get("confidence") or "无", 0) + 1
        print(f"  置信度[{name}]：" + ", ".join(f"{k} {v}" for k, v in sorted(lvl.items())))
    print(f"answerability_conflict {sum(bool(r.get('confidence_conflict')) for r in rows)} 题")
print(
    f"上下文字数中位 {med([r['ctx_chars'] for r in rows])}，最大 {max(r['ctx_chars'] for r in rows)}；提示词字数中位 {med([r['prompt_chars'] or 0 for r in rows])}；"
    f"来源数中位 {med([r['n_sources'] for r in rows])}；检索模式 {sorted(set(str(r['retrieval_mode']) for r in rows))}"
)
print("\n逐题：")
for r in rows:
    if r["status"] != "ok":
        tag = f"{r['status']}: {r.get('error', '')[:40]}"
    elif r.get("refused"):
        tag = "拒答" + ("(兜底)" if r.get("fallback") else "")
    else:
        tag = f"覆盖{r['coverage']:.0%}" if r.get("coverage") is not None else "作答"
    flag = " ⚠编造" if r.get("hallucination") else ""
    print(
        f"  {r['id']} {r['label']:<12} gold位次={r['gold_rank']} ctx={r['ctx_chars']} 引用={r.get('n_citations')} {tag}{flag}  {r['query'][:28]}"
    )
