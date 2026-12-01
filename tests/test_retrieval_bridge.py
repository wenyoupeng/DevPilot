"""Unified reading: real lexical retrieval, original section lines and Unix transport."""

import asyncio
import json
import os
import struct
from types import SimpleNamespace

import pytest

from devpilot.ai.worker import process_job
from devpilot.knowledge import bridge, retrieval
from devpilot.knowledge.context import retrieve_context
from devpilot.knowledge.core import Knowledge

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX knowledge runtime and Unix peer credentials"
)


def write_note(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_section_reading_preserves_original_line_numbers_and_citations(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    text = (
        "---\ntype: guide\n---\n# 指南\n## 背景\n"
        + "无关背景。" * 6000
        + "\n## 连接池\n检查连接池耗尽。\n连接池恢复后核对指标。\n## 其他\n无关结尾。\n"
    )
    write_note(root, "指南.md", text)
    kb = Knowledge(root, tmp_path / "state")
    result = retrieve_context(kb, "连接池", dict(retrieval.RETRIEVAL_DEFAULTS))
    source = result["sources"][0]
    assert (source["start_line"], source["end_line"]) == (7, 9)
    assert source["text"].startswith("7: ## 连接池") and "无关背景" not in source["text"]
    job = {"kind": "ask", "question": "连接池", "start_date": "", "end_date": "", "work_notes": ""}

    def infer(*args):
        return {
            "markdown": "检查连接池 [0:8-8]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        }

    answer = process_job(job, infer=infer, retrieve=lambda *_: result, validate=lambda *_: [False])
    assert answer["citations"][0]["excerpt"] == "8: 检查连接池耗尽。"

    def forged(*args):
        return {
            "markdown": "未提供的前文 [0:2-2]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        }

    with pytest.raises(ValueError, match="未提供"):
        process_job(job, infer=forged, retrieve=lambda *_: result, validate=lambda *_: [False])


def test_small_parent_document_keeps_context_outside_matched_section(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    text = "# 项目说明\n## 项目用途\n处理通用订单与数据看板。\n## 交付规范\n交付时说明测试结果。"
    write_note(root, "项目说明.md", text)
    kb = Knowledge(root, tmp_path / "state")
    result = retrieve_context(kb, "交付规范", dict(retrieval.RETRIEVAL_DEFAULTS))
    assert result["sources"][0]["start_line"] == 1
    assert "处理通用订单与数据看板" in result["sources"][0]["text"]
    assert not result["bounded"]


def test_large_section_keeps_deep_hit_and_marks_truncation(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    text = "# 指南\n## 大章节\n" + "背景说明很长。" * 300 + "\n"
    text += "\n".join("背景内容。" * 200 for _ in range(40)) + "\n关键连接池故障\n"
    text += "\n".join("后续内容。" * 200 for _ in range(40))
    write_note(root, "指南.md", text)
    kb = Knowledge(root, tmp_path / "state")
    result = retrieve_context(kb, "关键连接池故障", dict(retrieval.RETRIEVAL_DEFAULTS))
    assert result["sources"] and "关键连接池故障" in result["sources"][0]["text"]
    assert result["bounded"] and result["sources"][0]["truncated"]
    assert len(result["sources"][0]["text"]) <= 26000


def test_changed_version_is_never_used_as_retrieved_evidence(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    root.mkdir()
    write_note(root, "a.md", "# 新文档\n新内容")
    kb = Knowledge(root, tmp_path / "state")
    monkeypatch.setattr(
        kb,
        "search",
        lambda *a, **kw: {
            "matches": [{"path": "a.md", "sha256": "outdated"}],
            "scanned_notes": 1,
            "retrieval_mode": "hybrid",
            "retrieval": {},
        },
    )
    result = retrieve_context(kb, "新内容", dict(retrieval.RETRIEVAL_DEFAULTS))
    assert not result["sources"] and result["bounded"] and result["skipped_sources"] == ["a.md"]


def test_metadata_only_hit_never_creates_an_empty_source(tmp_path):
    root = tmp_path / "notes"
    root.mkdir()
    write_note(root, "a.md", "---\ntitle: MetadataNeedle\n---\n# 正文\n只提供正文内容。")
    kb = Knowledge(root, tmp_path / "state")
    result = retrieve_context(kb, "MetadataNeedle", dict(retrieval.RETRIEVAL_DEFAULTS))
    assert all(s["text"] and s["start_line"] <= s["end_line"] for s in result["sources"])


def claimed_job(server, owner="qa_viewer", company="acme-travel"):
    jobs = server.ai_jobs()
    # Fixtures use an explicitly configured synthetic model; no inference is invoked.
    jobs.settings({"provider": "magpie", "magpie_api_key": "test"}, company=company)
    jobs.submit(
        owner,
        "ask",
        question="连接池",
        company=company,
        access_scope=server.store.access_scope(owner, company),
    )
    return jobs, jobs.claim()


def test_job_bridge_uses_same_company_config_and_search_as_mcp(accounts, monkeypatch):
    server, _, _ = accounts
    write_note(server.kb.root, "项目/finance/故障案例/连接池.md", "# 连接池\n检查连接池耗尽。")
    write_note(server.kb.root, "项目/unregistered/秘密.md", "# 连接池\n未登记项目。")
    jobs, job = claimed_job(server)
    retrieval.save_config(job["company"], {"qa_evidence_chunks": 1, "title_bonus": 9}, "")
    args = {"job_id": job["id"], "claim_token": job["claim_token"], "query": "连接池"}
    result = bridge.job_context(jobs, server.store, server.tenants, args)
    token = server.principal.set(job["owner"])
    try:
        found = server.TOOLS["kb_search"](query="连接池", limit=1, knowledge_path=job["company"])
    finally:
        server.principal.reset(token)
    assert [s["path"] for s in result["sources"]] == [m["path"] for m in found["matches"]]
    assert result["retrieval"]["config_revision"] == found["retrieval"]["config_revision"]
    assert len(result["sources"]) == 1 and "/finance/" in result["sources"][0]["path"]
    versions = {
        "job_id": job["id"],
        "claim_token": job["claim_token"],
        "sources": [{"path": s["path"], "sha256": s["sha256"]} for s in result["sources"]],
    }
    assert bridge.job_context(jobs, server.store, server.tenants, versions) == [False]
    write_note(server.kb.root, result["sources"][0]["path"], "# 连接池\n已经修改。")
    assert bridge.job_context(jobs, server.store, server.tenants, versions) == [True]
    for extra in (
        {"knowledge_path": "别家公司"},
        {"path": "../outside.md"},
        {"config": {"mode": "lexical"}},
    ):
        with pytest.raises(ValueError):
            bridge.job_context(jobs, server.store, server.tenants, dict(args, **extra))
    with pytest.raises(ValueError):
        bridge.job_context(jobs, server.store, server.tenants, dict(args, claim_token="0" * 32))
    jobs.cancel(job["owner"], job["id"])
    with pytest.raises(ValueError, match="已失效"):
        bridge.job_context(jobs, server.store, server.tenants, args)


def test_membership_change_is_rechecked_before_retrieval(accounts):
    server, _, _ = accounts
    jobs, job = claimed_job(server)
    with server.store.db() as db:
        db.execute("UPDATE users SET enabled=0 WHERE username='qa_viewer'")
    with pytest.raises(ValueError):
        bridge.job_context(
            jobs,
            server.store,
            server.tenants,
            {"job_id": job["id"], "claim_token": job["claim_token"], "query": "连接池"},
        )


def test_company_project_change_invalidates_old_retrieval_lease(accounts):
    server, _, _ = accounts
    jobs, job = claimed_job(server)
    with server.store.db() as db:
        db.execute(
            "UPDATE companies SET projects=? WHERE name=?",
            (json.dumps({"only": "only"}), job["company"]),
        )
    with pytest.raises(ValueError, match="项目配置已变化"):
        bridge.job_context(
            jobs,
            server.store,
            server.tenants,
            {"job_id": job["id"], "claim_token": job["claim_token"], "query": "连接池"},
        )


def test_query_rewrite_does_not_stream_as_answer(tmp_path):
    from devpilot.ai.jobs import Jobs
    from devpilot.ai.providers import Router
    from devpilot.ai.worker import QUERY_SCHEMA

    jobs = Jobs(tmp_path / "queue")
    jobs.settings({"provider": "magpie", "magpie_api_key": "test"})
    jobs.submit("alice", "ask", question="那怎么办？")
    job = jobs.claim()

    def call(provider, model, prompt, schema, cancel, event, **kwargs):
        event("delta", {"text": "This rewrite must stay out of the answer"})
        return {"query": "连接池"}

    router = Router(jobs, job, tmp_path, "policy", call=call)
    assert router("rewrite", QUERY_SCHEMA) == {"query": "连接池"}
    with jobs.db() as db:
        assert not db.execute("SELECT 1 FROM events WHERE kind='delta'").fetchone()
    assert router.attempts[0]["stage"] == "select"


@pytest.mark.asyncio
async def test_mcp_lifespan_starts_and_stops_retrieval_socket(accounts, tmp_path, monkeypatch):
    import pwd

    server, _, _ = accounts
    directory = tmp_path / "run"
    directory.mkdir(mode=0o700)
    path = directory / "r.sock"
    monkeypatch.setenv("KB_RETRIEVAL_SOCKET", str(path))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid()))
    async with server.inner.router.lifespan_context(server.inner):
        assert path.is_socket()
    assert not path.exists()


def test_hybrid_failure_uses_the_same_lexical_fallback_for_qa(tmp_path, monkeypatch):
    root = tmp_path / "notes"
    root.mkdir()
    write_note(root, "连接池.md", "# 连接池\n检查连接池耗尽。")
    kb = Knowledge(root, tmp_path / "state")

    def fail(*args):
        raise OSError("synthetic vector outage")

    monkeypatch.setattr(retrieval, "_hybrid", fail)
    config = dict(retrieval.RETRIEVAL_DEFAULTS, mode="hybrid")
    result = retrieve_context(kb, "连接池", config)
    assert result["sources"][0]["path"] == "连接池.md"
    assert result["retrieval_mode"] == "fallback_lexical"


@pytest.mark.asyncio
async def test_real_unix_socket_client_and_cleanup(tmp_path, monkeypatch):
    import pwd

    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    path = directory / "retrieval.sock"
    monkeypatch.setenv("KB_RETRIEVAL_SOCKET", str(path))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid()))
    monkeypatch.setattr(bridge.time, "sleep", lambda _: None)
    calls = []

    def dispatch(request):
        calls.append(request)
        return {
            "sources": [],
            "retrieval_mode": "hybrid",
            "bounded": False,
            "scanned_notes": 0,
            "retrieval": {},
        }

    job = {"id": "a" * 32, "claim_token": "b" * 32}
    async with bridge.serve(path, dispatch):
        assert path.stat().st_mode & 0o777 == 0o600
        result = await asyncio.to_thread(bridge.request_context, job, "连接池")
        assert result["retrieval_mode"] == "hybrid" and calls == [
            dict(job_id=job["id"], claim_token=job["claim_token"], query="连接池")
        ]
    assert not path.exists()
    with pytest.raises(ValueError, match="暂时不可用"):
        bridge.request_context(job, "连接池")


@pytest.mark.asyncio
async def test_socket_client_retries_a_brief_startup_gap(tmp_path, monkeypatch):
    import pwd

    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    path = directory / "r.sock"
    monkeypatch.setenv("KB_RETRIEVAL_SOCKET", str(path))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid()))

    async def delayed_server():
        await asyncio.sleep(0.1)
        async with bridge.serve(
            path,
            lambda _: {
                "sources": [],
                "retrieval_mode": "hybrid",
                "bounded": False,
                "scanned_notes": 0,
                "retrieval": {},
            },
        ):
            await asyncio.sleep(0.5)

    server = asyncio.create_task(delayed_server())
    result = await asyncio.to_thread(
        bridge.request_context, {"id": "a" * 32, "claim_token": "b" * 32}, "连接池"
    )
    assert result["retrieval_mode"] == "hybrid"
    await server


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [[], {"result": {"sources": ["bad source"]}}])
async def test_malformed_json_response_becomes_task_error(tmp_path, monkeypatch, response):
    import pwd

    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    path = directory / "r.sock"
    monkeypatch.setenv("KB_RETRIEVAL_SOCKET", str(path))
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.getuid()))

    async def malformed(reader, writer):
        size = struct.unpack("!I", await reader.readexactly(4))[0]
        await reader.readexactly(size)
        raw = json.dumps(response).encode()
        writer.write(struct.pack("!I", len(raw)) + raw)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_unix_server(malformed, str(path))
    try:
        with pytest.raises(ValueError, match=r"暂时不可用|无效证据"):
            await asyncio.to_thread(
                bridge.request_context, {"id": "a" * 32, "claim_token": "b" * 32}, "连接池"
            )
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_unix_socket_rejects_other_peer_and_oversized_frame(tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    path = directory / "retrieval.sock"

    def forbidden(_):
        raise AssertionError("Must reject before dispatch")

    async with bridge.serve(path, forbidden, worker_uid=os.getuid() + 1):
        reader, writer = await asyncio.open_unix_connection(str(path))
        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()
    async with bridge.serve(path, forbidden):
        reader, writer = await asyncio.open_unix_connection(str(path))
        writer.write(struct.pack("!I", bridge.MAX_REQUEST + 1))
        await writer.drain()
        size = struct.unpack("!I", await reader.readexactly(4))[0]
        assert "error" in json.loads(await reader.readexactly(size))
        writer.close()
        await writer.wait_closed()


def test_socket_path_never_overwrites_regular_file(tmp_path):
    directory = tmp_path / "runtime"
    directory.mkdir(mode=0o700)
    path = directory / "retrieval.sock"
    path.write_text("keep")

    async def start():
        async with bridge.serve(path, lambda _: {}):
            pass

    with pytest.raises(ValueError, match="路径无效"):
        asyncio.run(start())
    assert path.read_text() == "keep"


@pytest.mark.asyncio
async def test_admin_index_build_uses_flat_config_and_registered_scope(accounts, monkeypatch):
    import httpx

    from devpilot.knowledge import vectors
    from test_admin import ORIGIN, login

    server, _, _ = accounts
    write_note(server.kb.root, "项目/finance/故障案例/连接池.md", "# 连接池\n检查连接池。")
    write_note(server.kb.root, "项目/unregistered/秘密.md", "# 不可见\n未登记项目。")
    write_note(server.kb.root, "MCP收件箱/待审稿/a.md", "# 不可见\n待审资料。")
    observed = []

    def build(kb, company, config, rebuild):
        assert company == "acme-travel"
        assert config["mode"] == "lexical" and "retrieval" not in config
        paths = list(kb._notes())
        assert "项目/finance/故障案例/连接池.md" in paths
        assert not any("unregistered" in p or "MCP收件箱" in p for p in paths)
        observed.append(paths)
        return {"indexed": len(paths)}

    monkeypatch.setattr(vectors, "build_index", build)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        signed = await login(client, "qa_platform")
        result = await client.post(
            "/api/admin/retrieval/index",
            json={"company": "acme-travel"},
            headers={"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]},
        )
    assert result.status_code == 200, result.text
    assert result.json()["ok"] and observed


def test_platform_chat_retrieval_does_not_grant_mcp_business_access(accounts):
    server, _, _ = accounts
    company = "acme-travel"
    write_note(server.kb.root, "项目/finance/故障案例/连接池.md", "# 连接池\n检查连接池。")
    _, info, _ = server.tenants.retrieval_scope("qa_platform", company)
    jobs = server.ai_jobs()
    jobs.settings({"provider": "magpie", "magpie_api_key": "test"}, company=company)
    jobs.submit(
        "qa_platform",
        "ask",
        question="连接池",
        company=company,
        access_scope={
            "projects": sorted(set(info["projects"].values())),
            "shared_read": True,
            "unrestricted": True,
        },
    )
    job = jobs.claim()
    result = bridge.job_context(
        jobs,
        server.store,
        server.tenants,
        {"job_id": job["id"], "claim_token": job["claim_token"], "query": "连接池"},
    )
    assert result["sources"][0]["path"] == "项目/finance/故障案例/连接池.md"
    with pytest.raises(ValueError, match="无权访问"):
        server.tenants.scope("qa_platform", company)
    with server.store.db() as db:
        db.execute("UPDATE users SET enabled=0 WHERE username='qa_platform'")
    with pytest.raises(ValueError):
        bridge.job_context(
            jobs,
            server.store,
            server.tenants,
            {"job_id": job["id"], "claim_token": job["claim_token"], "sources": []},
        )
