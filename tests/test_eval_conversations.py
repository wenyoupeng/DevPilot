import hashlib
import json

import httpx
import pytest

from devpilot.ai.jobs import Jobs
from test_admin import ORIGIN, login

COMPANY = "acme-travel"


def evidence(job, question, company=COMPANY):
    return {k: job[k] for k in ("job_id", "conversation_id")} | {
        "company": company,
        "question_sha256": hashlib.sha256(question.encode()).hexdigest(),
    }


def test_eval_hidden_from_chat_but_worker_and_result_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_AI_UNLIMITED_OWNERS", "alice")
    jobs = Jobs(tmp_path / "queue")
    normal = jobs.submit("alice", "ask", "普通问题")
    evaluation = jobs.submit(
        "alice", "ask", "评测问题", source="eval", request_id="eval-test-request"
    )
    assert [c["id"] for c in jobs.conversations("alice")] == [normal["conversation_id"]]
    assert [j["job_id"] for j in jobs.listing("alice")] == [normal["job_id"]]
    jobs.finish(jobs.claim()["id"], result={"markdown": "普通回答"})
    claimed = jobs.claim()
    assert claimed["id"] == evaluation["job_id"] and claimed["source"] == "eval"
    jobs.finish(claimed["id"], result={"markdown": "评测回答"})
    assert jobs.result("alice", evaluation["job_id"])["result"]["markdown"] == "评测回答"
    with pytest.raises(ValueError, match="评测会话"):
        jobs.history("alice", evaluation["conversation_id"])
    with pytest.raises(ValueError, match="混用"):
        jobs.submit(
            "alice", "ask", "误用", conversation_id=normal["conversation_id"], source="eval"
        )
    with pytest.raises(ValueError, match="来源不匹配"):
        jobs.submit("alice", "ask", "误用", request_id="eval-test-request")


def test_exact_historical_isolation_preserves_human_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_AI_UNLIMITED_OWNERS", "alice")
    jobs = Jobs(tmp_path / "queue")
    old_eval = jobs.submit("alice", "ask", "同名问题")
    ordinary = jobs.submit("alice", "ask", "同名问题")
    mixed = jobs.submit("alice", "ask", "评测后人工追问")
    for _ in range(3):
        row = jobs.claim()
        jobs.finish(row["id"], result={"markdown": "回答"})
    followup = jobs.submit("alice", "ask", "人工追问", conversation_id=mixed["conversation_id"])
    result = jobs.isolate_evaluations(
        "alice", [evidence(old_eval, "同名问题"), evidence(mixed, "评测后人工追问")]
    )
    assert result == {"matched_jobs": 2, "hidden_conversations": 1}
    assert {c["id"] for c in jobs.conversations("alice")} == {
        ordinary["conversation_id"],
        mixed["conversation_id"],
    }
    assert [m["job_id"] for m in jobs.history("alice", mixed["conversation_id"])["messages"]] == [
        followup["job_id"]
    ]
    assert jobs.result("alice", old_eval["job_id"])["result"]["markdown"] == "回答"
    assert (
        jobs.isolate_evaluations("alice", [evidence(old_eval, "同名问题")])["hidden_conversations"]
        == 0
    )
    with jobs.db() as db:
        assert (
            db.execute(
                "SELECT deleted_at FROM conversations WHERE id=?", (old_eval["conversation_id"],)
            ).fetchone()[0]
            is None
        )
        assert json.loads(
            db.execute("SELECT context FROM jobs WHERE id=?", (followup["job_id"],)).fetchone()[0]
        )
    row = jobs.claim()
    jobs.finish(row["id"], result={"markdown": "人工回答"})
    next_job = jobs.submit("alice", "ask", "继续", conversation_id=mixed["conversation_id"])
    with jobs.db() as db:
        context = json.loads(
            db.execute("SELECT context FROM jobs WHERE id=?", (next_job["job_id"],)).fetchone()[0]
        )
        assert [m["question"] for m in context] == ["人工追问"]


def test_wrong_company_owner_or_question_does_not_hide(tmp_path):
    jobs = Jobs(tmp_path / "queue")
    job = jobs.submit("alice", "ask", "普通问题")
    assert jobs.isolate_evaluations("bob", [evidence(job, "普通问题")])["matched_jobs"] == 0
    assert (
        jobs.isolate_evaluations("alice", [evidence(job, "普通问题", "其他公司")])["matched_jobs"]
        == 0
    )
    assert jobs.isolate_evaluations("alice", [evidence(job, "不同问题")])["matched_jobs"] == 0
    assert len(jobs.conversations("alice")) == 1


@pytest.mark.asyncio
async def test_only_admin_can_submit_eval_and_chat_stays_default(accounts):
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        await login(client, "qa_viewer")
        session = (await client.get("/api/admin/session")).json()
        headers = {"Origin": ORIGIN, "X-CSRF-Token": session["csrf"]}
        assert (
            await client.post(
                "/api/admin/ai/jobs",
                headers=headers,
                json={"kind": "ask", "question": "评测", "source": "eval"},
            )
        ).status_code == 403
        signed = await login(client)
        headers["X-CSRF-Token"] = signed.json()["csrf"]
        r = await client.post(
            "/api/admin/ai/jobs",
            headers=headers,
            json={"kind": "ask", "question": "评测", "source": "eval"},
        )
        assert r.status_code == 200, r.text
        assert (await client.get("/api/admin/ai/conversations")).json()["conversations"] == []
        assert (await client.get("/api/admin/ai/jobs")).json()["jobs"] == []
        assert (
            await client.get("/api/admin/ai/result?id=" + r.json()["job_id"])
        ).status_code == 200
        r = await client.post(
            "/api/admin/ai/jobs", headers=headers, json={"kind": "ask", "question": "普通问题"}
        )
        assert r.status_code == 200
        assert len((await client.get("/api/admin/ai/conversations")).json()["conversations"]) == 1
