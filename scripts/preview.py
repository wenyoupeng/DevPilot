"""Loopback-only disposable UI QA with a synthetic worker, never production accounts."""

import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    port = int(os.environ.get("KB_PREVIEW_PORT", "18766"))
    with tempfile.TemporaryDirectory(prefix="devpilot-ui-preview-") as folder:
        root = Path(folder)
        (root / "notes").mkdir()
        (root / "inbox").mkdir()
        os.environ.update(
            KB_ROOT=str(root / "notes"),
            KB_INBOX=str(root / "inbox"),
            KB_STATE=str(root / "state"),
            KB_AI_QUEUE=str(root / "queue"),
            KB_AUTH_FILE=str(root / "unused.json"),
            KB_LEGACY_BEARER="0",
            KB_SKILLS_OUTBOX=str(root / "skills-outbox"),
            KB_SKILLS_REQUIRE_PINNED="0",
            KB_AI_REQUIRE_PINNED="0",
            KB_PUBLIC_ORIGIN=f"http://127.0.0.1:{port}",
        )
        from devpilot.api import server

        pid = server.store.create_user("qa_platform", "Local-QA-Only-2026", "admin")
        server.store.create_user(
            "qa_admin", "Local-QA-Only-2026", "owner", "acme-travel", server.store.identity(pid)
        )
        # Disposable, synthetic long-title/list/history fixtures for viewport QA.
        (root / "notes" / "示例排障.md").write_text(
            "# 示例排障\n\n先核对输入，再检查处理链路。\n", encoding="utf-8"
        )
        from cryptography.fernet import Fernet

        master = root / "master.key"
        master.write_bytes(Fernet.generate_key())
        master.chmod(0o600)
        os.environ["KB_AI_KEY_FILE"] = str(master)
        jobs = server.ai_jobs()
        now = time.time()
        jobs.settings({"provider": "magpie", "magpie_api_key": "preview-only"})
        import subprocess

        from devpilot.skills.store import Skills
        from devpilot.skills.sync import Publisher, process_one

        skills = Skills(root / "state")
        skills.create(
            "acme-travel",
            "qa_admin",
            {
                "kind": "skill",
                "slug": "api-regression-check",
                "title": "接口回归检查",
                "description": "针对接口变更，整理输入、预期结果与回归检查清单。",
                "tags": ["研发", "测试"],
                "dependencies": "本地接口测试工具",
                "files": [
                    {
                        "path": "SKILL.md",
                        "text": "---\nname: api-regression-check\ndescription: 针对接口变更整理回归检查清单。\n---\n\n# 接口回归检查\n\n## 输入\n接口变更与预期行为。\n\n## 步骤\n核对变更范围，列出正常、异常与权限场景。\n\n## 输出\n回归清单。\n\n## 验收\n逐项核对真实请求结果；不能把推测标记为通过。\n",
                    }
                ],
            },
        )
        remote = root / "synthetic-remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        publisher = Publisher(root / "synthetic-sync", str(remote), allow_local=True)
        titles = [
            "接口返回金额与账单不一致的核对方法",
            "服务响应慢时，如何区分连接池与下游超时",
            "整理本周项目推进与待办事项",
            "对账差异排查：按批次核对来源数据",
            "AI开发规范与代码评审清单",
            "这是一个特别长的会话标题用于检查列表是否正确单行省略并且不会把日期挤乱或撑破左侧栏",
        ]
        with jobs.db() as db:
            for index in range(27):
                ident = secrets.token_hex(16)
                stamp = now - index * 3600 if index < 8 else now - (index - 6) * 86400
                db.execute(
                    "INSERT INTO conversations(id,owner,title,created,updated) VALUES(?,?,?,?,?)",
                    (ident, "qa_admin", titles[index % len(titles)], stamp, stamp),
                )
                for turn in range(12 if index == 0 else 1):
                    answer = {
                        "provider": "qa-synthetic",
                        "model": "preview",
                        "markdown": "## 先明确核对范围\n\n这是一份**界面验证资料**，不代表真实业务结论。先固定账单日期、批次与唯一流水号，再逐步缩小差异。\n\n"
                        "### 建议的核对顺序\n\n1. 核对输入口径与时间范围。\n2. 按唯一流水号逐笔核对。\n3. 记录差异与待确认事项。\n\n"
                        "> 资料不足时，不把推测作为已确认的原因。\n\n| 项目 | 检查内容 |\n| --- | --- |\n| 输入 | 范围与批次 |\n| 处理 | 中间环节与输出 |\n\n"
                        "```sql\nSELECT batch_id, COUNT(*)\nFROM example_records\nGROUP BY batch_id;\n```\n\n未核实的HTML始终当文本：<img src=x onerror=alert(1)>",
                        "citations": [
                            {
                                "path": "示例排障.md",
                                "start_line": 1,
                                "end_line": 3,
                                "sha256": "preview-version",
                                "excerpt": "先核对输入，再检查处理链路。",
                            }
                        ],
                        "sources": [],
                        "missing_information": ["需要现场日志与本期记录"],
                        "confidence": {
                            "level": "medium",
                            "label": "中",
                            "meaning": "证据充分程度，不代表答案正确概率",
                            "reasons": ["这是虚构的页面验证来源"],
                        },
                        "draft": False,
                        "saved": False,
                        "notice": "界面验证，不是真实业务结论。",
                        "attempts": [],
                    }
                    db.execute(
                        "INSERT INTO jobs(id,owner,kind,question,start_date,end_date,work_notes,status,created,started,finished,result,conversation_id) VALUES(?,?,'ask',?,'','','','done',?,?,?,?,?)",
                        (
                            secrets.token_hex(16),
                            "qa_admin",
                            "第" + str(turn + 1) + "轮：接口金额出现差异，应该从哪些环节开始核对？",
                            stamp,
                            stamp,
                            stamp,
                            json.dumps(answer, ensure_ascii=False),
                            ident,
                        ),
                    )

        def worker():
            jobs = server.ai_jobs()
            while True:
                jobs.heartbeat()
                job = jobs.claim()
                if not job:
                    process_one(skills.outbox, publisher)
                    time.sleep(0.3)
                    continue
                if job["kind"] == "skill_factory":
                    data = json.loads(job["work_notes"])
                    jobs.finish(
                        job["id"],
                        result={
                            "provider": "qa-synthetic",
                            "model": "fixture",
                            "markdown": "已整理一份待检查的回归清单。此为界面验证数据，尚未执行任何接口请求。",
                            "changes": [
                                {
                                    "path": "references/CHECKLIST.md",
                                    "action": "write",
                                    "text": "# 回归清单\n\n- 核对正常请求与异常输入。\n- 核对公司与账号权限。\n- 记录真实结果与未验证项。\n",
                                }
                            ],
                            "draft_id": data["id"],
                            "base_revision": data["revision"],
                        },
                        claim_token=job["claim_token"],
                    )
                    continue
                jobs.event(
                    job["id"],
                    "stage",
                    {
                        "stage": "answer",
                        "provider": "qa-synthetic",
                        "model": "fixture",
                        "attempt": 1,
                    },
                )
                content = "这是隔离的页面验证回答。\n资料不足，需要补充现场记录。\n"
                for char in content:
                    if jobs.cancelled(job["id"]):
                        break
                    jobs.event(job["id"], "delta", {"text": char})
                    time.sleep(0.06)
                jobs.finish(
                    job["id"],
                    result={
                        "provider": "qa-synthetic",
                        "model": "fixture",
                        "markdown": content,
                        "citations": [],
                        "sources": [],
                        "missing_information": ["现场记录"],
                        "confidence": {
                            "label": "低",
                            "meaning": "证据充分程度，不代表正确率",
                            "reasons": ["测试资料不足"],
                        },
                        "draft": True,
                        "saved": False,
                        "notice": "测试回答，未保存。",
                        "attempts": [],
                    },
                )

        threading.Thread(target=worker, daemon=True).start()
        uvicorn.run(server.app, host="127.0.0.1", port=port, access_log=False, log_level="warning")
