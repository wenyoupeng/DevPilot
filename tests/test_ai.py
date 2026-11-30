import json
import logging

import httpx
import pytest

from devpilot.ai.evidence import HIGH_RETRIEVAL_SCORE, PARTIAL_UNANSWERABLE_SCORE, confidence
from devpilot.ai.jobs import Jobs
from devpilot.ai.worker import ANSWERABILITY_NOTE, MODEL, process_job
from devpilot.knowledge.core import Knowledge
from test_admin import ORIGIN, login


def test_jobs_ownership_budgets_and_dates(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    first = jobs.submit("alice", "ask", question="如何排障？")
    jobs.submit("alice", "weekly", start_date="2026-10-19", end_date="2026-10-20")
    with pytest.raises(ValueError, match="待处理"):
        jobs.submit("alice", "ask", question="x")
    with pytest.raises(ValueError, match="无权"):
        jobs.result("bob", first["job_id"])
    with pytest.raises(ValueError, match="无权"):
        jobs.result("bob", first["job_id"], admin=True)
    assert not jobs.listing("bob")
    claimed = jobs.claim()
    assert claimed["id"] == first["job_id"]
    jobs.finish(first["job_id"], result={"markdown": "Answer"})
    assert jobs.result("alice", first["job_id"])["result"]["markdown"] == "Answer"
    assert jobs.worker_status()["online"] is False
    jobs.heartbeat()
    assert jobs.worker_status()["online"] is True
    for kind, start, end in [
        ("daily", "2026-10-19", "2026-10-20"),
        ("weekly", "2026-10-01", "2026-10-20"),
        ("weekly", "20261019", "20261020"),
    ]:
        with pytest.raises(ValueError):
            jobs.submit("bob", kind, start_date=start, end_date=end)
    with pytest.raises(ValueError):
        jobs.submit("bob", "shell", question="id")
    with pytest.raises(ValueError):
        jobs.submit("bob", "ask", question="x" * 2001)


def test_pinned_queue_requires_root_fixed_regular_files(tmp_path, monkeypatch):
    directory = tmp_path / "queue"
    Jobs(directory)
    monkeypatch.setenv("KB_AI_REQUIRE_PINNED", "1")
    with pytest.raises((ValueError, FileNotFoundError)):
        Jobs(directory)


@pytest.fixture
def knowledge(tmp_path, monkeypatch):
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "数据库连接.md").write_text(
        "# 数据库连接\n检查连接池是否耗尽。\n不要盲目扩大池大小。\n", encoding="utf-8"
    )
    (notes / "对账.md").write_text("# 对账\n逐笔核对原始账单。\n", encoding="utf-8")
    kb = Knowledge(notes, tmp_path / "state")
    from devpilot.knowledge import bridge
    from devpilot.knowledge.context import retrieve_context, source_versions
    from devpilot.knowledge.retrieval import RETRIEVAL_DEFAULTS

    monkeypatch.setattr(
        bridge,
        "request_context",
        lambda job, query: retrieve_context(kb, query, dict(RETRIEVAL_DEFAULTS)),
    )
    monkeypatch.setattr(
        bridge, "request_versions", lambda job, sources: source_versions(kb, sources)
    )
    return kb


def base_job(kind="ask"):
    return {
        "kind": kind,
        "question": "连接池",
        "start_date": "2026-10-20",
        "end_date": "2026-10-20",
        "work_notes": "",
    }


def test_unified_retrieval_and_grounded_sources(knowledge, tmp_path):
    seen = []

    def fake(prompt, schema, *args):
        seen.append(prompt)
        return {
            "markdown": "检查连接池 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": ["缺少现场指标"],
            "answerability": "能答",
        }

    answer = process_job(base_job(), infer=fake)
    assert answer["model"] == MODEL
    assert answer["catalog_notes"] == 2
    assert answer["citations"][0]["start_line"] == 2
    assert answer["saved"] is False
    assert len(seen) == 1 and "document_index" not in seen[0]
    assert "对账.md" not in seen[0] and "数据库连接.md" in seen[0]
    assert "2: " in seen[0]
    assert answer["retrieval_mode"] == "lexical" and answer["retrieval"]["query"] == "连接池"
    assert len(list(knowledge.root.rglob("*.md"))) == 2


def test_invalid_citation_is_rejected(knowledge, tmp_path):
    def fake(prompt, *args):
        if "document_index" in prompt:
            return {"files": [0], "reason": "x"}
        return {
            "markdown": "x",
            "citations": [{"source_id": 0, "start_line": 1, "end_line": 999}],
            "missing_information": [],
            "answerability": "能答",
        }

    with pytest.raises(ValueError, match="未提供"):
        process_job(base_job(), infer=fake)


def test_markdown_citation_cannot_bypass_structured_validation(knowledge, tmp_path):
    def fake(prompt, *args):
        if "document_index" in prompt:
            return {"files": [0], "reason": "x"}
        return {
            "markdown": "伪造来源 [99:1-2]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        }

    with pytest.raises(ValueError, match="未提供"):
        process_job(base_job(), infer=fake)


def test_report_marks_missing_evidence_without_saving(knowledge, tmp_path):
    def fake(prompt, *args):
        if "document_index" in prompt:
            return {"files": [], "reason": "无本期资料"}
        assert "Git提交时间、文件修改时间、历史排障文档不能证明本期完成" in prompt
        return {
            "markdown": "# 日报\n缺少本期工作记录。",
            "citations": [],
            "missing_information": ["请补充本期实际工作记录"],
            "answerability": "不能答",
        }

    result = process_job(base_job("daily"), infer=fake)
    assert result["draft"] and not result["saved"] and not result["sources"]
    assert result["evidence_status"] == "missing"


def test_uncited_answers_are_not_returned_as_supported_facts(knowledge, tmp_path):
    def fake(prompt, *args):
        if "document_index" in prompt:
            return {"files": [0], "reason": "x"}
        return {
            "markdown": "今天已经完成了虚构的三项工作。",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        }

    for kind in ["ask", "daily"]:
        result = process_job(base_job(kind), infer=fake)
        assert result["evidence_status"] == "missing"
        assert "虚构的三项工作" not in result["markdown"]


def test_invalid_query_rewrite_is_rejected(knowledge, tmp_path):
    job = dict(base_job(), context=json.dumps([{"question": "之前的问题"}]))
    for query in ["", None, True, "x" * 501]:
        with pytest.raises(ValueError, match="检索问题"):
            process_job(job, infer=lambda *args: {"query": query})


def test_followup_retrieves_rewritten_query_and_keeps_diagnostics(knowledge, tmp_path):
    seen = []

    def fake(prompt, schema, *args):
        seen.append(prompt)
        if "只输出query" in prompt:
            return {"query": "连接池"}
        return {
            "markdown": "核对连接池 [0:2-2]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        }

    job = dict(
        base_job(),
        question="那该怎么查？",
        context=json.dumps([{"question": "连接池问题", "answer": "旧回答不能当证据"}]),
    )
    result = process_job(job, infer=fake)
    assert len(seen) == 2 and result["retrieval"]["rewritten"]
    assert result["retrieval"]["original_question"] == "那该怎么查？"
    assert (
        result["retrieval"]["query"] == "连接池"
        and result["citations"][0]["path"] == "数据库连接.md"
    )


@pytest.mark.asyncio
async def test_ai_http_accounts_and_csrf(accounts):
    s, a, b = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        assert (await c.get("/api/admin/ai/jobs")).status_code == 401
        r = await login(c, "qa_viewer")
        h = {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}
        assert (
            await c.post(
                "/api/admin/ai/jobs",
                headers={"Origin": ORIGIN},
                json={"kind": "ask", "question": "x"},
            )
        ).status_code == 403
        r = await c.post(
            "/api/admin/ai/jobs", headers=h, json={"kind": "ask", "question": "查对账排障"}
        )
        assert r.status_code == 200
        job_id = r.json()["job_id"]
        assert (await c.get("/api/admin/ai/result?id=" + job_id)).json()["owner"] == "qa_viewer"
        assert len((await c.get("/api/admin/ai/jobs")).json()["jobs"]) == 1
        await c.post("/api/admin/logout", headers=h, json={})
        await login(c)
        # Administrator also cannot inspect another account's private conversations.
        assert (await c.get("/api/admin/ai/result?id=" + job_id)).status_code == 400


@pytest.mark.asyncio
async def test_platform_admin_runs_company_scoped_chat(accounts):
    s, a, b = accounts
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        signed = await login(c, "qa_platform")
        h = {
            "Origin": ORIGIN,
            "X-CSRF-Token": signed.json()["csrf"],
            "X-Knowledge-Path": "acme-travel",
        }
        r = await c.post(
            "/api/admin/ai/jobs", headers=h, json={"kind": "ask", "question": "查对账排障"}
        )
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        listed = (await c.get("/api/admin/ai/jobs", headers=h)).json()
        assert listed["jobs"] and listed["jobs"][0]["owner"] == "qa_platform"
        assert (await c.get("/api/admin/ai/result?id=" + job_id, headers=h)).status_code == 200
        assert (
            await c.get("/api/admin/ai/history?id=" + r.json()["conversation_id"], headers=h)
        ).status_code == 200
        assert (await c.get("/api/admin/ai/conversations", headers=h)).status_code == 200
        bare = {"Origin": ORIGIN, "X-CSRF-Token": signed.json()["csrf"]}
        assert (
            await c.post("/api/admin/ai/jobs", headers=bare, json={"kind": "ask", "question": "x"})
        ).status_code == 400
        unknown = dict(
            bare, **{"X-Knowledge-Path": "%E4%B8%8D%E5%AD%98%E5%9C%A8%E5%85%AC%E5%8F%B8"}
        )
        assert (await c.get("/api/admin/ai/jobs", headers=unknown)).status_code == 400
        assert (
            await c.post(
                "/api/admin/ai/jobs",
                headers=h,
                json={"kind": "ask", "question": "x", "source": "eval"},
            )
        ).status_code == 403
        assert (
            await c.post("/api/admin/tool", headers=h, json={"name": "kb_list", "arguments": {}})
        ).status_code == 403
        assert (await c.get("/api/admin/keys", headers=h)).status_code == 403
        viewer = await login(c, "qa_viewer")
        vh = {"Origin": ORIGIN, "X-CSRF-Token": viewer.json()["csrf"]}
        own = await c.post(
            "/api/admin/ai/jobs", headers=vh, json={"kind": "ask", "question": "成员自己的问题"}
        )
        assert own.status_code == 200
        signed = await login(c, "qa_platform")
        h["X-CSRF-Token"] = signed.json()["csrf"]
        assert (
            await c.get("/api/admin/ai/result?id=" + own.json()["job_id"], headers=h)
        ).status_code == 400
        ids = {
            row["id"]
            for row in (await c.get("/api/admin/ai/conversations", headers=h)).json()[
                "conversations"
            ]
        }
        assert r.json()["conversation_id"] in ids and own.json()["conversation_id"] not in ids


@pytest.mark.asyncio
async def test_mcp_ai_uses_authenticated_principal(accounts):
    from test_http import headers

    s, a, b = accounts
    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as c:
            h = headers(
                s.store.create_key({"id": b, "username": "qa_viewer", "role": "viewer"}, "test")[
                    "token"
                ]
            )
            r = await c.post(
                "/mcp",
                headers=h,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "kb_ai_ask", "arguments": {"question": "如何对账？"}},
                },
            )
            assert r.status_code == 200 and r.json()["result"].get("isError")
            assert not s.ai_jobs().listing("qa_viewer")


def test_ask_confidence_uses_answerability_and_retrieval_score(caplog):
    # 不能答一律低置信，部分能答为中，能答要再看检索第一名分数。
    assert confidence([], [], [], False, answerability="不能答")["level"] == "low"
    assert confidence([], [{}], [], False, answerability="部分能答")["level"] == "medium"
    high = confidence(
        [], [{}], [], False, answerability="能答", top1_score=0.76, top1_score_kind="rerank"
    )
    assert high["level"] == "high" and high["label"] == "高" and not high["conflict"]
    assert (
        confidence(
            [],
            [{}],
            [],
            False,
            answerability="能答",
            top1_score=HIGH_RETRIEVAL_SCORE,
            top1_score_kind="rerank",
        )["level"]
        == "high"
    )
    with caplog.at_level(logging.WARNING, logger="devpilot.ai.evidence"):
        mid = confidence(
            [],
            [{"path": "a.md", "start_line": 1, "end_line": 2}],
            [],
            False,
            answerability="能答",
            top1_score=0.31,
            job_id="job-1",
            query="连接池如何排障",
            top1_score_kind="rerank",
        )
    assert mid["level"] == "medium" and mid["conflict"]
    assert "answerability_conflict" in caplog.text
    assert "job-1" in caplog.text and "0.31" in caplog.text and "连接池如何排障" in caplog.text
    assert "a.md:1-2" in caplog.text
    # 旧调用（日报周报、无 answerability）仍按有无引用分中/低，不会标高。
    assert confidence([], [], [], False)["level"] == "low"
    assert confidence([], [{}], [], False)["level"] == "medium"

    # 部分能答但检索分低于兜底阈值，按不能答处理为低置信。
    with caplog.at_level(logging.WARNING, logger="devpilot.ai.evidence"):
        backed = confidence(
            [],
            [{}],
            [],
            False,
            answerability="部分能答",
            top1_score=0.31,
            job_id="job-2",
            top1_score_kind="rerank",
        )
    assert backed["level"] == "low" and "低于不能答兜底阈值" in backed["reasons"][0]
    assert "partial_unanswerable_backstop" in caplog.text
    assert "job-2" in caplog.text and "0.31" in caplog.text
    assert (
        confidence(
            [],
            [{}],
            [],
            False,
            answerability="部分能答",
            top1_score=PARTIAL_UNANSWERABLE_SCORE,
            top1_score_kind="rerank",
        )["level"]
        == "medium"
    )
    assert (
        confidence(
            [], [{}], [], False, answerability="部分能答", top1_score=0.42, top1_score_kind="rerank"
        )["level"]
        == "medium"
    )
    assert confidence([], [{}], [], False, answerability="部分能答")["level"] == "medium"


def test_unanswerable_label_with_citations_keeps_content_as_low(knowledge):
    # 判定不能答但有已校验引用：保留正文、加提示、低置信，不再整段换成拒答文案。
    def fake(prompt, *args):
        return {
            "markdown": "目前无法确定，但资料显示连接池耗尽 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "不能答",
        }

    result = process_job(base_job(), infer=fake)
    assert result["answerability"] == "不能答"
    assert result["confidence"]["level"] == "low"
    assert result["markdown"].startswith(ANSWERABILITY_NOTE)
    assert "资料显示连接池耗尽" in result["markdown"]
    assert not result["markdown"].startswith("未找到带有效原文引用支持的答案")
    assert result["evidence_status"] == "cited_sources"
    assert result["citations"]


def test_unanswerable_without_citations_uses_refusal_fallback(knowledge):
    # 没有任何有效引用时仍走拒答文案。
    def fake(prompt, *args):
        return {
            "markdown": "我猜是连接池耗尽",
            "citations": [],
            "missing_information": [],
            "answerability": "不能答",
        }

    result = process_job(base_job(), infer=fake)
    assert result["confidence"]["level"] == "low"
    assert result["markdown"].startswith("未找到带有效原文引用支持的答案")
    assert result["evidence_status"] == "missing"


def test_ask_prompt_requires_factual_answerability(knowledge):
    seen = []

    def fake(prompt, *args):
        seen.append(prompt)
        return {
            "markdown": "检查连接池 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "能答",
        }

    process_job(base_job(), infer=fake)
    assert "基于事实说话" in seen[0]
    assert "证据只覆盖问题的一部分" in seen[0]
    assert "证据完全不涉及这个问题才标不能答" in seen[0]
    assert "不要用部分能答留余地" not in seen[0]


def _evidence_with_score(score, kind="rerank"):
    return {
        "sources": [
            {
                "source_id": 0,
                "path": "数据库连接.md",
                "sha256": "abc",
                "start_line": 1,
                "end_line": 3,
                "total_lines": 3,
                "included_lines": 3,
                "truncated": False,
                "text": "1: # 数据库连接\n2: 检查连接池是否耗尽。\n3: 不要盲目扩大池大小。",
            }
        ],
        "bounded": False,
        "skipped_sources": [],
        "scanned_notes": 1,
        "retrieval_mode": "hybrid_rerank" if kind == "rerank" else "hybrid",
        "retrieval": {"top1_score": score, "top1_score_kind": kind},
    }


def test_partial_low_rerank_backstop_marks_unanswerable_low(caplog):
    # 精排分量纲：部分能答且 top-1 低于兜底线，仍按不能答处理；有引用则保留正文并提示。
    def fake(*args):
        return {
            "markdown": "根据资料，原因是连接池耗尽 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "部分能答",
        }

    with caplog.at_level(logging.WARNING, logger="devpilot.ai.evidence"):
        result = process_job(
            dict(base_job(), id="job-3"),
            infer=fake,
            retrieve=lambda *_: _evidence_with_score(0.31),
            validate=lambda *_: [False],
        )
    assert result["answerability"] == "不能答"
    assert result["confidence"]["level"] == "low"
    assert result["markdown"].startswith(ANSWERABILITY_NOTE)
    assert "连接池耗尽" in result["markdown"]
    assert "partial_unanswerable_backstop" in caplog.text
    assert "job-3" in caplog.text and "0.31" in caplog.text


def test_rrf_scale_skips_backstop_and_high_threshold(caplog):
    # RRF 融合分（约 0.03）和精排阈值不在一个量纲：不兜底、不比高置信线、不记冲突。
    def partial(*args):
        return {
            "markdown": "检查连接池 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "部分能答",
        }

    def answerable(*args):
        return dict(partial(), answerability="能答")

    with caplog.at_level(logging.WARNING, logger="devpilot.ai.evidence"):
        p = process_job(
            base_job(),
            infer=partial,
            retrieve=lambda *_: _evidence_with_score(0.03, "rrf"),
            validate=lambda *_: [False],
        )
        a = process_job(
            base_job(),
            infer=answerable,
            retrieve=lambda *_: _evidence_with_score(0.03, "rrf"),
            validate=lambda *_: [False],
        )
    assert p["answerability"] == "部分能答" and p["confidence"]["level"] == "medium"
    assert not p["markdown"].startswith(ANSWERABILITY_NOTE)
    assert a["answerability"] == "能答" and a["confidence"]["level"] == "medium"
    assert not a["confidence"]["conflict"]
    assert "partial_unanswerable_backstop" not in caplog.text
    assert "answerability_conflict" not in caplog.text
    # 即使 RRF 分很高（不可能达到但做防御），也不给高置信。
    assert (
        confidence(
            [], [{}], [], False, answerability="能答", top1_score=0.9, top1_score_kind="rrf"
        )["level"]
        == "medium"
    )
    # 缺少量纲信息时按不可比处理。
    assert (
        confidence([], [{}], [], False, answerability="部分能答", top1_score=0.1)["level"]
        == "medium"
    )


def test_rerank_scale_keeps_threshold_behaviour():
    # 精排分量纲：能答且达到 0.60 给高置信，部分能答高于兜底线不受影响。
    def answerable(*args):
        return {
            "markdown": "检查连接池 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "能答",
        }

    result = process_job(
        base_job(),
        infer=answerable,
        retrieve=lambda *_: _evidence_with_score(0.76),
        validate=lambda *_: [False],
    )
    assert result["confidence"]["level"] == "high"


def test_partial_high_retrieval_is_not_forced_unanswerable():
    def fake(*args):
        return {
            "markdown": "检查连接池 [0:2-2]",
            "citations": [{"source_id": 0, "start_line": 2, "end_line": 2}],
            "missing_information": [],
            "answerability": "部分能答",
        }

    result = process_job(
        base_job(),
        infer=fake,
        retrieve=lambda *_: _evidence_with_score(0.42),
        validate=lambda *_: [False],
    )
    assert result["answerability"] == "部分能答"
    assert result["confidence"]["level"] == "medium"
    assert not result["markdown"].startswith("未找到带有效原文引用支持的答案")
    assert result["evidence_status"] == "cited_sources"


def test_retrieve_context_reports_top1_score_kind():
    # context.py 要告诉下游 top-1 分数是哪种量纲，阈值只在精排分上生效。
    import hashlib

    from devpilot.knowledge.context import retrieve_context

    raw = "# 连接池\n检查连接池是否耗尽。\n".encode()

    class FakeKb:
        def __init__(self, mode, match):
            self.mode, self.match = mode, match

        def search(self, query, limit, config):
            return {
                "matches": [self.match] if self.match else [],
                "retrieval_mode": self.mode,
                "retrieval": {"mode": self.mode},
            }

        def raw(self, path):
            return raw

    hit = {
        "path": "a.md",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "start_line": 1,
        "end_line": 2,
        "score": 0.03,
    }
    cfg = {"qa_evidence_chunks": 8}
    assert (
        retrieve_context(FakeKb("hybrid", dict(hit, score_kind="rrf")), "q", cfg)["retrieval"][
            "top1_score_kind"
        ]
        == "rrf"
    )
    assert (
        retrieve_context(FakeKb("hybrid_rerank", dict(hit, score_kind="rerank")), "q", cfg)[
            "retrieval"
        ]["top1_score_kind"]
        == "rerank"
    )
    assert (
        retrieve_context(FakeKb("lexical", hit), "q", cfg)["retrieval"]["top1_score_kind"]
        == "lexical"
    )
    empty = retrieve_context(FakeKb("hybrid", None), "q", cfg)["retrieval"]
    assert empty["top1_score"] is None and empty["top1_score_kind"] is None
