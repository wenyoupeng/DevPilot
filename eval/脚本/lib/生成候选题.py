"""从本地知识库 Markdown 生成候选测试题（JSONL），以及把已审核候选合并进基准集。

- 只做确定性的模板生成，不调用任何模型；候选必须人工审核后才进入基准集。
- 评测结果失败永远不会修改基准答案；基准集只由 --merge 显式追加。
"""

import argparse
import datetime
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import yaml

EVAL_ROOT = Path(__file__).resolve().parents[2]
CANDIDATES = EVAL_ROOT / "测试集" / "候选集.jsonl"
BASELINE = EVAL_ROOT / "测试集" / "基准集.yaml"
STATE = EVAL_ROOT / "测试集" / "生成状态.json"

SKIP_NAMES = {"00-知识库首页.md", "知识导航.md", "同步使用说明.md", "README.md"}
SKIP_PARTS = {"账号管理", ".obsidian", ".trash", "temp", "MCP收件箱"}
DOC_ID = re.compile(r"(BUG|TRB|REQ)-\d{6,8}-\d{3}")
MAX_QUERY = 480

HIT_ASSERTS = [
    {
        "type": "javascript",
        "metric": "tool_ok",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;o.isError===false",
    },
    {
        "type": "javascript",
        "metric": "hit_at_3",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;const m=(o.structured&&o.structured.matches)||[];const top3=m.slice(0,3).map(x=>x.path);const ok=top3.includes(context.vars.expected_path);({pass:ok,score:ok?1:0,reason:'期望:'+context.vars.expected_path+' 实际前三:'+JSON.stringify(top3)})",
    },
    {
        "type": "javascript",
        "metric": "hit_at_1",
        "value": "const o=typeof output==='string'?JSON.parse(output):output;const m=(o.structured&&o.structured.matches)||[];const ok=m.length>0&&m[0].path===context.vars.expected_path;({pass:ok,score:ok?1:0,reason:'期望首命中:'+context.vars.expected_path+' 实际:'+(m[0]&&m[0].path)})",
    },
]


def log(msg):
    print(msg, flush=True)


def detect_vault():
    state_dir = Path.home() / "AppData/Local/DevPilotKnowledgeSync"
    if state_dir.is_dir():
        for f in state_dir.glob("*-last-run.json"):
            try:
                repo = json.loads(f.read_text(encoding="utf-8")).get("repo", "")
            except (OSError, ValueError):
                continue
            if repo and (Path(repo) / "acme-travel").is_dir():
                return Path(repo)
    return None


def vault_head(vault):
    def run(*args):
        return (
            subprocess.run(["git", "-C", str(vault), *args], capture_output=True, timeout=30)
            .stdout.decode("utf-8", errors="replace")
            .strip()
        )

    try:
        return run("rev-parse", "HEAD"), bool(run("status", "--porcelain"))
    except (OSError, subprocess.SubprocessError):
        return "", False


def frontmatter(text):
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip("\"'")
    return meta


def section(text, name, limit=400):
    m = re.search(r"^##\s*" + re.escape(name) + r"\s*\n(.+?)(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(1)).strip()[:limit]


def tokens_of(title):
    """从标题提取检索关键词：中文短语、英文标识、错误号。"""
    title = DOC_ID.sub("", title)
    parts = re.split(r"[-—–·,，。()（）\s_/\\：:]+", title)
    out = []
    for p in parts:
        p = p.strip()
        if len(p) >= 2:
            out.append(p)
    return out


def make_queries(path, meta, text):
    stem = Path(path).stem
    terms = tokens_of(stem)
    queries = []
    if terms:
        queries.append(" ".join(terms[:4]))
        queries.append("".join(terms[:2]) + " " + " ".join(terms[2:4]))
    doc_id = DOC_ID.search(stem)
    if doc_id:
        queries.append(doc_id.group(0))
    symptom = section(text, "现象", 120)
    if symptom:
        words = tokens_of(re.sub(r"[`*#>\[\]!]", "", symptom))
        if words:
            queries.append(" ".join(words[:4]))
    seen, out = set(), []
    for q in queries:
        q = " ".join(q.split())[:MAX_QUERY].strip()
        key = re.sub(r"\W+", "", q.casefold())
        if q and key and key not in seen:
            seen.add(key)
            out.append(q)
    return out[:3]


def scan(vault):
    company = vault / "acme-travel"
    if not company.is_dir():
        raise SystemExit("知识库公司目录不存在：" + str(company))
    head, dirty = vault_head(vault)
    for f in sorted(company.rglob("*.md")):
        if f.name in SKIP_NAMES or any(p in SKIP_PARTS for p in f.parts):
            continue
        if f.is_symlink():
            continue
        rel = f.relative_to(company).as_posix()
        raw = f.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue
        meta = frontmatter(text)
        yield rel, f, raw, text, meta, head, dirty


def load_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def norm_query(q):
    return re.sub(r"\W+", "", q.casefold())


def cmd_generate(args):
    vault = args.vault or detect_vault()
    if not vault:
        raise SystemExit(
            "未找到本地知识库；请用 -VaultPath 显式指定（例如 D:/Work/obsidianPath/中旅知识库）"
        )
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"files": {}}
    existing = load_jsonl(CANDIDATES)
    baseline = (
        yaml.safe_load(BASELINE.read_text(encoding="utf-8")) or [] if BASELINE.exists() else []
    )
    used = {norm_query(t.get("vars", {}).get("query", "")) for t in baseline if isinstance(t, dict)}
    used |= {norm_query(c["query"]) for c in existing if c.get("status") != "rejected"}
    used_ids = {c.get("id") for c in existing}
    new_state_files = dict(state.get("files", {}))
    added, skipped_unchanged, skipped_dup = [], 0, 0
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    for rel, _f, raw, text, meta, head, dirty in scan(vault):
        sha = hashlib.sha256(raw).hexdigest()
        if args.incremental and new_state_files.get(rel) == sha:
            skipped_unchanged += 1
            continue
        new_state_files[rel] = sha
        queries = make_queries(rel, meta, text)
        if not queries:
            continue
        project = rel.split("/")[1] if rel.startswith("项目/") and len(rel.split("/")) > 2 else ""
        doc_id = DOC_ID.search(Path(rel).stem)
        terms = tokens_of(Path(rel).stem)[:6]
        reference = (section(text, "根因") + " " + section(text, "解决方案")).strip() or text[:400]
        for idx, q in enumerate(queries):
            key = norm_query(q)
            if key in used:
                skipped_dup += 1
                continue
            used.add(key)
            seq = 1
            while f"C-{seq:04d}" in used_ids:
                seq += 1
            cid = f"C-{seq:04d}"
            used_ids.add(cid)
            added.append(
                {
                    "id": cid,
                    "variant_of": added[-1]["id"] if idx else None,
                    "status": "pending",
                    "kind": "hit",
                    "query": q,
                    "tool": "kb_search",
                    "arguments": {"query": q, "limit": 10},
                    "expected_path": rel,
                    "checkpoints": terms,
                    "reference_answer": reference[:500],
                    "source_path": rel,
                    "source_sha256": sha,
                    "doc_id": doc_id.group(0) if doc_id else "",
                    "project": project,
                    "doc_type": meta.get("type", ""),
                    "vault_head": head,
                    "vault_dirty": dirty,
                    "generated_at": now,
                }
            )
    if added:
        with CANDIDATES.open("a", encoding="utf-8", newline="\n") as out:
            for c in added:
                out.write(json.dumps(c, ensure_ascii=False) + "\n")
    STATE.write_text(
        json.dumps(
            {"files": new_state_files, "vault": str(vault), "updated": now},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    log(
        f"候选生成完成：新增 {len(added)} 题（去重跳过 {skipped_dup}，未变更跳过 {skipped_unchanged}）→ {CANDIDATES}"
    )
    log("请人工审核后将 status 改为 approved，再执行 -Merge 合并入基准集。")


def cmd_merge(args):
    candidates = load_jsonl(CANDIDATES)
    approved = [c for c in candidates if c.get("status") == "approved"]
    if not approved:
        log("没有 status=approved 的候选题。")
        return
    baseline = yaml.safe_load(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else []
    baseline = baseline or []
    existing = {t.get("vars", {}).get("query") for t in baseline if isinstance(t, dict)}
    seq = len([t for t in baseline if str(t.get("id", "")).startswith("R-")]) + 1
    merged = 0
    for c in approved:
        if c["query"] in existing:
            continue
        entry = {
            "id": f"R-{seq:03d}",
            "description": "检索命中：" + c["query"][:60],
            "vars": {
                "query": c["query"],
                "tool": "kb_search",
                "arguments": {"query": c["query"], "limit": 10},
                "expected_path": c["expected_path"],
                "kind": "hit",
                "source_candidate": c["id"],
            },
            # checkpoints 放 metadata：vars 中的数组会被 promptfoo 展开成多个测试用例
            "metadata": {
                "checkpoints": c.get("checkpoints", []),
                "source_path": c.get("source_path", ""),
            },
            "assert": [dict(a) for a in HIT_ASSERTS],
        }
        baseline.append(entry)
        existing.add(c["query"])
        c["status"] = "merged"
        c["merged_as"] = entry["id"]
        merged += 1
        seq += 1
    BASELINE.write_text(
        "# Wen知识库检索基准集（人工审核批准；不得因评测失败自动修改）\n"
        + yaml.safe_dump(baseline, allow_unicode=True, sort_keys=False, width=200),
        encoding="utf-8",
    )
    CANDIDATES.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in candidates) + "\n", encoding="utf-8"
    )
    log(f"已合并 {merged} 题进入基准集（当前共 {len(baseline)} 题）→ {BASELINE}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["generate", "merge"], nargs="?", default="generate")
    parser.add_argument("--vault", type=Path, default=None)
    parser.add_argument("--incremental", action="store_true")
    args = parser.parse_args()
    if args.action == "merge":
        cmd_merge(args)
    else:
        cmd_generate(args)


if __name__ == "__main__":
    cast(Any, sys.stdout).reconfigure(encoding="utf-8")
    main()
