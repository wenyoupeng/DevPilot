"""v3 改写题生成：抽样文档段落 → LLM 用户语言改写 → Jaccard 重合过滤 → 候选集。

四类改写：synonym 同义说法 / colloquial 口语化 / symptom_only 仅症状不含术语 / cross_doc 跨文档。
另有 negative 无答案题候选（相邻领域问题，必须人工核对确实无答案后才批准）。

两种用法：
1. 直连模型：python3 生成检索改写题v3.py --kb <库> --base-url <OpenAI兼容> --model <名> \
     --api-key-env DASHSCOPE_API_KEY --count 80
2. 无密钥手工流程：--emit-prompts prompts.jsonl 先出提示词，拿到模型回复填进
   responses.jsonl（{"id":..., "rewrites":{"synonym":q,"colloquial":q,"symptom_only":q,"cross_doc":q}}），
   再 --apply-responses responses.jsonl 生成候选。

产物写入 eval/测试集/候选集-v3.jsonl（status=pending，人工 approved 后才进基准）。
"""

import argparse
import hashlib
import json
import os
import random
import re
import sys
import urllib.request
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parents[2]
CANDIDATES = EVAL_ROOT / "测试集" / "候选集-v3.jsonl"
META_LINE = re.compile(r"^[A-Za-z][A-Za-z0-9_ .\-]{0,30}:\s*\S")
CJK = re.compile(r"[一-鿿]")
SKIP_PARTS = {"账号管理", ".obsidian", ".trash", "temp", "MCP收件箱", "图片和附件"}
SKIP_NAMES = {"00-知识库首页.md", "知识导航.md", "README.md"}
MAX_QUERY = 200

PROMPT = """你在为知识库检索系统生成评测改写题。知识库文档路径：{path}
文档标题：{title}
来源段落（第 {start}-{end} 行）：
---
{segment}
---
请基于该段落改写出 4 个用户可能输入的检索问题：
1. synonym：用与原文不同的同义表达，不出现段落中的关键术语原文（可换说法）
2. colloquial：口语化描述，像同事随口提问（“那个…怎么搞的”“之前遇到的…问题”）
3. symptom_only：只说现象/症状/报错场景，完全不出现 API、表名、类名等标识符
4. cross_doc：一个问题同时需要这篇文档与另一篇（自选知识库中相关的另一篇，若无合适则写本篇相关的延伸问题）
要求：每个问题 8–60 字、独立成句、像真实用户输入；不要照抄原文句子。
严格输出 JSON：{{"synonym":"...","colloquial":"...","symptom_only":"...","cross_doc":"..."}}"""


def bigrams(text):
    out = set()
    for chunk in re.findall(r"[一-鿿]+|[A-Za-z0-9_]+", text):
        if CJK.match(chunk):
            out.update(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            out.add(chunk.casefold())
    return out


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def is_meta(query):
    q = query.strip()
    return (
        len(q) < 8
        or META_LINE.match(q)
        or q.startswith(("!", "#", "|", ">", "`", ":", "---"))
        or "![" in q
    )


def paragraphs(text):
    """按空行分段，返回 [(start_line, text)]，过滤元数据/图片/过短段。"""
    out, buf, start = [], [], 0
    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        if line.strip():
            if not buf:
                start = i
            buf.append(line)
        else:
            if buf:
                out.append((start, "\n".join(buf)))
                buf = []
    if buf:
        out.append((start, "\n".join(buf)))
    good = []
    for s, seg in out:
        seg_lines = [line for line in seg.splitlines() if line.strip() and not is_meta(line)]
        body = "\n".join(seg_lines).strip()
        if 40 <= len(body) <= 600 and CJK.search(body):
            good.append((s, body, s + len(seg_lines) - 1))
    return good


def collect_docs(root):
    docs = []
    for f in sorted(Path(root).rglob("*.md")):
        if f.name in SKIP_NAMES or any(p in SKIP_PARTS for p in f.parts) or f.is_symlink():
            continue
        try:
            text = f.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            continue
        rel = f.relative_to(root).as_posix()
        docs.append(
            {
                "path": rel,
                "text": text,
                "sha": hashlib.sha256(f.read_bytes()).hexdigest(),
                "paras": paragraphs(text),
            }
        )
    return docs


def pick_samples(docs, count, seed):
    random.seed(seed)
    pool = []
    for d in docs:
        for s, body, e in d["paras"]:
            pool.append(
                {
                    "path": d["path"],
                    "sha": d["sha"],
                    "title": Path(d["path"]).stem,
                    "start": s,
                    "end": e,
                    "segment": body,
                }
            )
    random.shuffle(pool)
    picked, per_doc = [], {}
    for item in pool:
        if per_doc.get(item["path"], 0) >= 3 or len(picked) >= count:
            continue
        picked.append(item)
        per_doc[item["path"]] = per_doc.get(item["path"], 0) + 1
    return picked


def call_model(base_url, api_key, model, prompt, timeout=120):
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.8,
        "max_tokens": 800,
    }
    if "bigmodel" in base_url:  # glm-4.5 是思考模型，禁用推理避免超时
        payload["thinking"] = {"type": "disabled"}
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]


def parse_rewrites(raw):
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    return {k: " ".join(str(v).split())[:MAX_QUERY] for k, v in data.items() if isinstance(v, str)}


CLASSES = ("synonym", "colloquial", "symptom_only", "cross_doc")


def accept(query, segment, used):
    q = " ".join(query.split()).strip()
    if not 8 <= len(q) <= MAX_QUERY or not CJK.search(q):
        return False
    if re.sub(r"\W+", "", q.casefold()) in used:
        return False
    if jaccard(bigrams(q), bigrams(segment)) > 0.5:
        return False
    return True


def emit_candidates(samples, results, existing_used):
    added, used = [], set(existing_used)
    seq = 1
    for sample, rewrites in zip(samples, results, strict=False):
        for cls in CLASSES:
            q = rewrites.get(cls, "")
            if not q or not accept(q, sample["segment"], used):
                continue
            key = re.sub(r"\W+", "", q.casefold())
            used.add(key)
            while f"V3R-{seq:04d}" in used:
                seq += 1
            cid = f"V3R-{seq:04d}"
            seq += 1
            added.append(
                {
                    "id": cid,
                    "status": "pending",
                    "kind": "hit",
                    "qtype": f"rewrite_{cls}",
                    "query": q,
                    "tool": "kb_search",
                    "arguments": {"query": q, "limit": 10},
                    "expected_path": sample["path"],
                    "expected_lines": [sample["start"], sample["end"]],
                    "source_path": sample["path"],
                    "source_lines": [sample["start"], sample["end"]],
                    "source_sha256": sample["sha"],
                    "source_segment": sample["segment"][:300],
                }
            )
    return added


def negative_candidates(docs, samples, count, seed):
    """相邻领域无答案题：把 A 文档的标识符嫁接到 B 文档场景。标注 needs_verification。"""
    random.seed(seed + 7)
    ident = re.compile(r"[A-Za-z][A-Za-z0-9_.]{4,}")
    doc_idents = {d["path"]: set(ident.findall(d["text"])) for d in docs}
    titles = {d["path"]: Path(d["path"]).stem for d in docs}
    out, used_pairs = [], set()
    tries = 0
    while len(out) < count and tries < count * 20:
        tries += 1
        a, b = random.sample(docs, 2)
        if (a["path"], b["path"]) in used_pairs:
            continue
        used_pairs.add((a["path"], b["path"]))
        foreign = doc_idents[a["path"]] - doc_idents[b["path"]]
        if not foreign:
            continue
        word = random.choice(sorted(foreign))
        query = f"{word} 在{titles[b['path']][:20]}里的配置"
        # 粗筛：查询中任一实词若在某文档出现 ≥2 次，提示人工核对
        suspects = [d["path"] for d in docs if d["text"].casefold().count(word.casefold()) >= 2]
        out.append(
            {
                "id": f"V3N-{len(out) + 1:03d}",
                "status": "pending",
                "kind": "no_result",
                "qtype": "negative",
                "query": query,
                "expected_path": "",
                "needs_verification": True,
                "similar_docs": suspects[:5],
                "note": "由 "
                + a["path"]
                + " 的标识符嫁接到 "
                + b["path"]
                + "；审核时确认全库无答案",
            }
        )
    return out


def platform_endpoint(company, explicit_provider=""):
    """从平台 jobs.sqlite3 读取已配置 API 引擎的 endpoint/模型并解密 Key。

    支持 magpie/deepseek/zhipu/custom 这类 OpenAI 兼容 HTTP 引擎。"""
    import sqlite3

    from devpilot.ai.credentials import decrypt
    from devpilot.ai.jobs import Jobs

    queue_dir = os.environ.get("DEVPILOT_AI_QUEUE") or os.environ.get("KB_AI_QUEUE")
    if not queue_dir:
        legacy_queue = "/var/lib/kb-ai-queue"
        modern_queue = "/var/lib/devpilot/ai-queue"
        queue_dir = (
            legacy_queue
            if os.path.isdir(legacy_queue) and not os.path.isdir(modern_queue)
            else modern_queue
        )
    jobs = Jobs(queue_dir)
    cfg = jobs.settings(company=company)
    urls = {"deepseek": "https://api.deepseek.com", "zhipu": "https://open.bigmodel.cn/api/paas/v4"}
    with sqlite3.connect(Path(queue_dir) / "jobs.sqlite3") as db:
        db.row_factory = sqlite3.Row
        secrets = {
            r["provider"]: r["ciphertext"]
            for r in db.execute(
                "SELECT provider, ciphertext FROM company_secrets WHERE company=?", (company,)
            )
        }
    provider = explicit_provider or cfg["provider"]
    if provider not in urls and provider not in ("custom", "magpie"):
        for alt in ("magpie", "zhipu", "deepseek", "custom"):
            if alt in secrets:
                print(f"平台引擎 {provider} 不可用，改用 {alt}")
                provider = alt
                break
    if provider not in urls and provider not in ("custom", "magpie"):
        raise SystemExit(f"平台引擎 {provider} 无 API Key 引擎可用；请用 --emit-prompts")
    if provider not in secrets:
        raise SystemExit(f"平台未配置 {provider} 的 API Key")
    if provider == "custom":
        base_url = cfg["custom_base_url"].rstrip("/")
        model = cfg["custom_model"]
    elif provider == "magpie":
        base_url = cfg["magpie_base_url"].rstrip("/") + "/v1"
        model = cfg["magpie_model"]
    else:
        base_url = urls[provider]
        model = cfg[provider + "_model"]
    return base_url, model, decrypt(secrets[provider])


def load_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def write_candidates(rows):
    existing = load_jsonl(CANDIDATES)
    CANDIDATES.parent.mkdir(parents=True, exist_ok=True)
    with CANDIDATES.open("a", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(
        f"追加候选 {len(rows)} 条 → {CANDIDATES}（候选累计 {len(existing) + len(rows)} 条，请人工审核）"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kb", type=Path, required=True)
    parser.add_argument("--count", type=int, default=80, help="抽样段落数")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--negatives", type=int, default=15)
    parser.add_argument(
        "--base-url",
        default=os.environ.get("DEVPILOT_EVAL_BASE_URL", os.environ.get("WEN_EVAL_BASE_URL", "")),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("DEVPILOT_EVAL_MODEL", os.environ.get("WEN_EVAL_MODEL", "")),
    )
    parser.add_argument("--api-key-env", default="DASHSCOPE_API_KEY")
    parser.add_argument(
        "--via-platform",
        type=Path,
        help="平台 src 目录；从 jobs.sqlite3 读取已配置的 API 引擎/模型并解密 Key（仅服务器上可用）",
    )
    parser.add_argument("--company", default="acme-travel")
    parser.add_argument(
        "--provider",
        default="",
        choices=["", "deepseek", "zhipu", "custom"],
        help="via-platform 时指定引擎",
    )
    parser.add_argument("--emit-prompts", type=Path, help="只生成提示词文件，不调模型")
    parser.add_argument("--apply-responses", type=Path, help="读取模型回复 jsonl，生成候选")
    parser.add_argument("--limit-emit", type=int, default=0)
    args = parser.parse_args()

    docs = collect_docs(args.kb)
    if not docs:
        raise SystemExit("知识库无可用文档")
    samples = pick_samples(docs, args.count, args.seed)
    print(f"文档 {len(docs)} 篇，抽样段落 {len(samples)} 段")

    if args.emit_prompts:
        rows = [
            {
                "id": f"P-{i:04d}",
                "prompt": PROMPT.format(
                    path=s["path"],
                    title=s["title"],
                    start=s["start"],
                    end=s["end"],
                    segment=s["segment"],
                ),
            }
            for i, s in enumerate(samples[: args.limit_emit or None])
        ]
        args.emit_prompts.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
        )
        print(f"提示词 {len(rows)} 条 → {args.emit_prompts}")
        return

    if args.apply_responses:
        resp = {r["id"]: r.get("rewrites", {}) for r in load_jsonl(args.apply_responses)}
        prompts = load_jsonl(args.emit_prompts) if args.emit_prompts else []
        by_id = {p["id"]: i for i, p in enumerate(prompts)}
        results = [resp.get(pid, {}) for pid in sorted(resp, key=lambda x: by_id.get(x, 10**6))]
        ordered = (
            [samples[by_id[pid]] for pid in resp if pid in by_id]
            if by_id
            else samples[: len(results)]
        )
        used = {re.sub(r"\W+", "", c["query"].casefold()) for c in load_jsonl(CANDIDATES)}
        added = emit_candidates(ordered, results, used)
        write_candidates(added)
        return

    if args.via_platform:
        sys.path.insert(0, str(args.via_platform))
        base_url, model, api_key = platform_endpoint(args.company, args.provider)
    else:
        base_url, model = args.base_url, args.model
        api_key = os.environ.get(args.api_key_env, "")
    if not (base_url and model and api_key):
        raise SystemExit(
            "直连模式需要 --base-url、--model 与环境变量 "
            + args.api_key_env
            + "；或用 --via-platform 读取平台已配置引擎"
        )
    args.base_url, args.model = base_url, model
    results = []
    for i, s in enumerate(samples, 1):
        prompt = PROMPT.format(
            path=s["path"], title=s["title"], start=s["start"], end=s["end"], segment=s["segment"]
        )
        try:
            results.append(parse_rewrites(call_model(args.base_url, api_key, args.model, prompt)))
        except Exception as exc:
            print(f"[{i}/{len(samples)}] 模型调用失败跳过：{exc}", file=sys.stderr)
            results.append({})
        if i % 10 == 0:
            print(f"[{i}/{len(samples)}] 已调用")
    used = {re.sub(r"\W+", "", c["query"].casefold()) for c in load_jsonl(CANDIDATES)}
    added = emit_candidates(samples, results, used)
    write_candidates(added)
    if args.negatives:
        write_candidates(negative_candidates(docs, samples, args.negatives, args.seed))


if __name__ == "__main__":
    main()
