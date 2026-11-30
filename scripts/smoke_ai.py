"""Opt-in live inference smoke using synthetic documents only; exercises the configured engine end to end."""

import argparse
import getpass
import json
import os
import tempfile
from pathlib import Path

from devpilot.ai.jobs import Jobs
from devpilot.ai.providers import Router
from devpilot.ai.worker import POLICY, process_job
from devpilot.knowledge.context import retrieve_context, source_versions
from devpilot.knowledge.core import Knowledge
from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DevPilot AI 链路冒烟检查（合成文档，真实推理）。")
    parser.add_argument(
        "--model", default="", help="以白名单中的指定模型提问；省略时使用公司默认模型"
    )
    parser.add_argument(
        "--list-models", action="store_true", help="只打印当前公司的启用模型与默认模型，不发起推理"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="devpilot-ai-smoke-") as folder:
        root = Path(folder)
        notes = root / "notes"
        notes.mkdir()
        (notes / "排障.md").write_text(
            "# 连接池排障\n先检查活动连接数，再检查连接是否及时释放。\n2026-10-21：完成连接池监控检查，发现两处连接未释放并修复。\n",
            encoding="utf-8",
        )
        from cryptography.fernet import Fernet

        master = root / "master.key"
        master.write_bytes(Fernet.generate_key())
        master.chmod(0o600)
        os.environ["KB_AI_KEY_FILE"] = str(master)
        jobs = Jobs(root / "queue")
        kb = Knowledge(notes, root / "state")
        key = getpass.getpass("Magpie API Key (hidden, 回车使用 magpie): ").strip() or "magpie"
        jobs.settings({"provider": "magpie", "magpie_api_key": key})
        if args.model:
            jobs.settings({"magpie_model": args.model})
        if args.list_models:
            print(json.dumps(jobs.enabled_models(), ensure_ascii=False, indent=2), flush=True)
            raise SystemExit(0)
        first = jobs.submit("qa_smoke", "ask", question="连接池异常怎么排查？", model=args.model)
        for number, description in [(1, "query"), (2, "continued_question"), (3, "daily_draft")]:
            if number == 2:
                submitted = jobs.submit(
                    "qa_smoke",
                    "ask",
                    question="上一轮说的第二步，请具体解释",
                    conversation_id=first["conversation_id"],
                )
            elif number == 3:
                # The production per-minute limit is respected: this is the third task.
                submitted = jobs.submit(
                    "qa_smoke",
                    "daily",
                    start_date="2026-10-21",
                    end_date="2026-10-21",
                    work_notes="完成连接池监控检查，发现两处连接未释放并修复。",
                    conversation_id=first["conversation_id"],
                )
            else:
                submitted = first
            job = jobs.claim()
            router = Router(jobs, job, root, POLICY)
            result = process_job(
                job,
                infer=router,
                retrieve=lambda _, query: retrieve_context(
                    kb, query, dict(RETRIEVAL_DEFAULTS, coverage_floor=0)
                ),
                validate=lambda _, sources: source_versions(kb, sources),
            )
            result.update(
                provider=router.provider,
                model=router.model_used or router.config[router.provider + "_model"],
                attempts=router.attempts,
            )
            jobs.finish(job["id"], result=result)
            assert result["provider"] == "magpie" and result["citations"], "Missing grounded result"
            assert not result["saved"]
            with jobs.db() as db:
                deltas = db.execute(
                    "SELECT count(*) FROM events WHERE job_id=? AND kind='delta'", (job["id"],)
                ).fetchone()[0]
            assert deltas > 0
            print(
                json.dumps(
                    {
                        "scenario": description,
                        "provider": result["provider"],
                        "model": result["model"],
                        "citations": len(result["citations"]),
                        "delta_events": deltas,
                        "confidence": result["confidence"]["level"],
                        "history_turns": len(json.loads(job["context"])),
                        "saved": result["saved"],
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
