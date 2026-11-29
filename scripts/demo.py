"""Run a disposable, offline DevPilot demo using the real API and SQLite queues."""

import argparse
import json
import logging
import os
import secrets
import tempfile
import threading
from pathlib import Path

import uvicorn
from cryptography.fernet import Fernet
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from wen_ai_workspace.rd.artifacts import ArtifactStore
from wen_ai_workspace.rd.storage import NODE_NAMES, RdStore
from wen_ai_workspace.rd.worker import ExecutionContext, NodeResult, SavedExecution, Worker

LOG = logging.getLogger("devpilot.demo")
PORT = 18765
SESSION_FILE = Path(tempfile.gettempdir()) / "devpilot-demo-session.json"
PRIMARY = "个人项目"
SECONDARY = "星光工坊"
PROJECT = "示例应用"
QUERY = "缓存设计规范"
DOCUMENT = "共享知识/缓存设计规范.md"
RD_REQUIREMENTS = "为合成缓存模块生成验收报告"
RD_ACCEPTANCE = "产出可下载的模拟测试报告"
REPORT = "# DevPilot 模拟测试报告\n\n缓存模块验收样本已生成。未执行外部命令或推送远端。\n"


class DemoApp:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] == "POST":
            path = scope["path"]
            if path == "/api/admin/companies" or path.startswith(("/api/admin/rd/projects", "/api/admin/proxy/")):
                await JSONResponse({"error": "演示环境已禁用外部连接配置"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def configure(root: Path, origin: str) -> None:
    for company, title, body in (
        (PRIMARY, QUERY, "热点缓存 TTL 为 60 秒，并加上随机抖动。"),
        (SECONDARY, "星图标注规范", "星图标注采用虚构编号 DEMO-STAR-7。"),
    ):
        library = root / "library" / company / "共享知识"
        library.mkdir(parents=True)
        (library / f"{title}.md").write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        (root / "inbox" / company).mkdir(parents=True)
    key = root / "local.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    for name in (
        "KB_RETRIEVAL_SOCKET",
        "KB_INDEX_TASK_DB",
        "KB_RD_HOST_CATALOG",
        "KB_EVAL_ROOT",
        "KB_INFERENCE_COMPANIES",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
    ):
        os.environ.pop(name, None)
    os.environ.update(
        KB_DEFAULT_COMPANY=PRIMARY,
        KB_PUBLIC_ORIGIN=origin,
        KB_LEGACY_BEARER="0",
        KB_INDEX_CONSUMER="0",
        KB_ROOT=str(root / "library" / PRIMARY),
        KB_INBOX=str(root / "inbox"),
        KB_STATE=str(root / "state"),
        KB_AUTH_FILE=str(root / "unused-auth.json"),
        KB_STATUS_FILE=str(root / "sync.json"),
        KB_AI_QUEUE=str(root / "ai"),
        KB_AI_KEY_FILE=str(key),
        KB_AI_REQUIRE_PINNED="0",
        KB_RD_ROOT=str(root / "rd"),
        KB_RD_DISABLED="0",
        KB_SKILLS_OUTBOX=str(root / "skills-outbox"),
        KB_SKILLS_REQUIRE_PINNED="0",
        KB_SKILLS_GIT_REMOTE="",
        KB_INFERENCE_INBOX=str(root / "inference"),
        WEN_ENABLE_SKILL_PUBLISH="0",
        WEN_PROXY_DIR=str(root / "proxy"),
    )


def seed_accounts(store):
    admin_id = store.create_user("demo_platform", secrets.token_urlsafe(24), "admin")
    admin = store.identity(admin_id)
    store.configure_company_with_git(
        admin["username"],
        PRIMARY,
        {"sample": PROJECT},
        {PROJECT: ["https://example.invalid/demo/sample.git"]},
    )
    store.configure_company(admin["username"], SECONDARY, {})
    owner_password = secrets.token_urlsafe(18)
    guest_password = secrets.token_urlsafe(18)
    owner_id = store.create_user("demo", owner_password, "owner", PRIMARY, admin)
    store.create_user("demo_guest", guest_password, "viewer", SECONDARY, admin)
    token = store.create_key(store.identity(owner_id), "local demo MCP")["token"]
    project_id = store.registered_git_projects("demo", PRIMARY)[0]["id"]
    return {
        "username": "demo",
        "password": owner_password,
        "guest_username": "demo_guest",
        "guest_password": guest_password,
        "primary_id": store.company_id(PRIMARY),
        "secondary_id": store.company_id(SECONDARY),
        "mcp_token": token,
    }, project_id


def seed_rd(store: RdStore, project_id: str):
    store.save_settings(
        PRIMARY,
        {
            "global_concurrency": 1,
            "idle_timeout_seconds": 30,
            "retry_limit": 0,
            "retention_days": 1,
            "allowed_executors": ["codex"],
            "allowed_models": ["fixture"],
            "allowed_tools": [],
            "allowed_skills": [],
        },
    )
    return store.save_employee(
        PRIMARY,
        project_id,
        "demo",
        {
            "memory": "",
            "prompt": "离线合成验收任务",
            "baseline_branch": "main",
            "executor": "codex",
            "model": "fixture",
            "tools": [],
            "skills": [],
            "check_commands": ["fixture-check"],
            "rework_limit": 0,
            "concurrency_limit": 1,
        },
    )["id"]


def demo_worker(store: RdStore, auth) -> Worker:
    from wen_ai_workspace.api.rd import authorize_rd_project

    artifacts = ArtifactStore(store)

    def handler(context: ExecutionContext) -> NodeResult:
        node = context.task["current_node"]
        evidence = {"source": "demo", "message": f"模拟节点 {node}"}
        if node == "checks":
            context.authorize()
            artifact = artifacts.publish_bytes(
                PRIMARY,
                context.task["id"],
                "test_report",
                REPORT.encode("utf-8"),
                lease_token=context.lease["fencing_token"],
            )
            evidence["report_id"] = artifact["id"]
        if node in {"delivery", "knowledge"}:
            return NodeResult(status="skipped", evidence={**evidence, "reason": "演示不向外部系统交付"})
        return NodeResult(evidence=evidence)

    return Worker(
        store,
        PRIMARY,
        "demo-worker",
        lease_seconds=60,
        grace_seconds=5,
        heartbeat_seconds=2,
        authorize=lambda company, actor, project: authorize_rd_project(auth, company, actor, project),
        handlers={node: handler for node in NODE_NAMES if node != "human"},
        prepare=lambda task, lease: None,
        suspend=lambda task, lease: SavedExecution(checkpointed=True, stopped=True),
    )


def answer_jobs(jobs, tenants, stop: threading.Event) -> None:
    while not stop.is_set():
        jobs.heartbeat()
        job = jobs.claim()
        if job is None:
            stop.wait(0.25)
            continue
        try:
            _, _, library = tenants.scope(job["owner"], job["company"])
            matches = library.search(job["question"], limit=1, config={"mode": "lexical"})["matches"]
            citations = []
            answer = "资料不足，未找到可引用的合成文档。"
            if matches:
                source = library.read(matches[0]["path"], line_count=8)
                answer = source["content"]
                citations.append(
                    {
                        "path": source["path"],
                        "sha256": source["sha256"],
                        "start_line": 1,
                        "end_line": min(8, source["total_lines"]),
                        "excerpt": answer,
                    }
                )
            result = {
                "provider": "devpilot-demo",
                "model": "fixture",
                "markdown": answer,
                "citations": citations,
                "sources": [],
                "missing_information": [] if citations else ["缺少可引用资料"],
                "confidence": {
                    "level": "high" if citations else "low",
                    "label": "合成样本",
                    "meaning": "演示回答只使用当前租户的合成文档。",
                    "reasons": ["引用已核对原文及版本。"] if citations else ["词法检索未命中合成文档。"],
                },
                "draft": False,
                "saved": False,
                "notice": "离线演示，回答摘自合成文档。",
                "attempts": [],
            }
            jobs.finish(job["id"], result=result, claim_token=job["claim_token"])
        except (OSError, ValueError, KeyError):
            LOG.exception("Demo answer failed")
            jobs.finish(job["id"], error="离线演示无法处理此请求", claim_token=job["claim_token"])


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--container", action="store_true", help="Listen on the container interface")
    args = cli.parse_args()
    port = int(os.environ.get("DEVPILOT_PORT", str(PORT)))
    if not 1 <= port <= 65535:
        raise ValueError("DEVPILOT_PORT must be between 1 and 65535")
    origin = f"http://127.0.0.1:{port}"
    server_host = "0.0.0.0" if args.container else "127.0.0.1"
    server_port = PORT if args.container else port
    with tempfile.TemporaryDirectory(prefix="devpilot-demo-") as temporary:
        configure(Path(temporary), origin)
        from wen_ai_workspace.api import server

        credentials, project_id = seed_accounts(server.store)
        jobs = server.ai_jobs()
        mock_key = secrets.token_urlsafe(24)
        for company in (PRIMARY, SECONDARY):
            jobs.settings(
                {
                    "provider": "magpie",
                    "magpie_api_key": mock_key,
                    "magpie_model": "devpilot-demo",
                    "magpie_models": ["devpilot-demo"],
                },
                company,
            )
        rd = RdStore()
        employee = seed_rd(rd, project_id)
        initial = rd.create_task(
            PRIMARY, employee, "demo", {"requirements": RD_REQUIREMENTS, "acceptance": RD_ACCEPTANCE}
        )
        worker = demo_worker(rd, server.store)
        session_fd = os.open(SESSION_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(session_fd, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    **credentials,
                    "origin": origin,
                    "server_port": server_port,
                    "employee": employee,
                    "initial_task": initial["id"],
                },
                handle,
            )
        stop = threading.Event()
        threads = (
            threading.Thread(target=answer_jobs, args=(jobs, server.tenants, stop), daemon=True),
            threading.Thread(target=worker.run, args=(stop,), kwargs={"idle_wait": 0.25}, daemon=True),
        )
        for thread in threads:
            thread.start()
        try:
            LOG.warning("DevPilot demo: %s/admin/", origin)
            LOG.warning("Demo login: %s / %s", credentials["username"], credentials["password"])
            LOG.warning("Guest login: %s / %s", credentials["guest_username"], credentials["guest_password"])
            LOG.warning("MCP endpoint: %s/mcp/%s", origin, credentials["primary_id"])
            LOG.warning("MCP Bearer Key: %s", credentials["mcp_token"])
            uvicorn.run(DemoApp(server.app), host=server_host, port=server_port, access_log=False)
        finally:
            stop.set()
            for thread in threads:
                thread.join(timeout=5)
            SESSION_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
