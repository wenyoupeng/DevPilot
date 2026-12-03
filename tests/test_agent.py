import json

import pytest

from devpilot.agents.runtime import ToolDispatcher
from devpilot.ai.agent import AGENT_TOOLS, DEFAULT_BUDGET, ToolExecutor, _arguments, run_agent

SHA = "a" * 64
SEARCH_RESULT = {
    "matches": [
        {
            "path": "项目/p/说明.md",
            "start_line": 1,
            "end_line": 3,
            "excerpt": "L1\nL2\nL3",
            "sha256": SHA,
            "score": 5.0,
            "score_kind": "lexical",
        }
    ],
    "scanned_notes": 3,
    "retrieval_mode": "lexical",
    "incomplete": False,
}
READ_RESULT = {
    "path": "项目/p/说明.md",
    "sha256": SHA,
    "total_lines": 3,
    "start_line": 1,
    "line_count": 3,
    "content": "L1\nL2\nL3",
    "truncated": False,
}
FINAL = json.dumps(
    {
        "markdown": "结论 [项目/p/说明.md:1-3]",
        "citations": [{"path": "项目/p/说明.md", "start_line": 1, "end_line": 3}],
        "missing_information": [],
        "answerability": "能答",
    },
    ensure_ascii=False,
)


def turn(content=None, calls=None, finish="stop", usage=None):
    result = {"content": content, "tool_calls": calls or [], "finish_reason": finish}
    if usage:
        result["_usage"] = usage
    return result


def call(name, arguments, ident="call-1"):
    return {"id": ident, "type": "function", "name": name, "arguments": arguments}


def scripted(turns):
    seen = []

    def call_turn(messages, tools, response_format, stage):
        seen.append(
            {
                "messages": [dict(m) for m in messages],
                "tools": tools,
                "response_format": response_format,
                "stage": stage,
            }
        )
        return turns[min(len(seen), len(turns)) - 1]

    return call_turn, seen


def job(question="连接池怎么查？"):
    return {"id": "j" + "0" * 31, "kind": "ask_agent", "question": question, "context": "[]"}


def executor(search=None, read=None, retries=1):
    return ToolExecutor(
        search=search or (lambda **kw: dict(SEARCH_RESULT)),
        read=read or (lambda **kw: dict(READ_RESULT)),
        retries=retries,
        sleep=lambda s: None,
    )


def test_tool_executor_implements_shared_runtime_dispatcher_port():
    assert isinstance(executor(), ToolDispatcher)


def test_whitelist_rejects_unknown_tool():
    result = executor().dispatch("shell_exec", {"cmd": "x"})
    assert result.status == "rejected" and result.error_code == "unknown_tool"
    assert result.payload["error"]["code"] == "unknown_tool"
    assert not result.payload["error"]["retryable"]


@pytest.mark.parametrize(
    "name,args",
    [
        ("kb_search", {}),  # 缺必填 query
        ("kb_search", {"query": "x", "limit": 0}),  # 越界
        ("kb_search", {"query": "x", "limit": True}),  # bool 不是 int
        ("kb_search", {"query": "x", "company": "evil"}),  # 身份信息一律视为未知参数
        ("kb_search", {"query": "x", "doc_type": "root"}),
        ("kb_search", {"query": "  "}),  # 空白 query
        ("kb_read", {"path": "../etc/passwd", "start_line": "a"}),
        ("kb_read", {"path": "a.md", "line_count": 999}),
        ("kb_read", {"path": ""}),
    ],
)
def test_argument_validation(name, args):
    parsed, invalid = _arguments(name, args)
    assert parsed is None and invalid["error"]["code"] == "invalid_arguments"


def test_argument_validation_accepts_strings_and_bounds():
    args, err = _arguments("kb_search", '{"query":"缓存","limit":8}')
    assert err is None and args == {"query": "缓存", "limit": 8}
    args, err = _arguments("kb_read", {"path": "项目/p/a.md", "start_line": 2, "line_count": 200})
    assert err is None and args["line_count"] == 200


def test_permission_denied_is_not_retried():
    hits = []

    def denied(**kw):
        hits.append(1)
        raise ValueError("无权访问此项目文档")

    result = executor(read=denied, retries=3).dispatch(
        "kb_read", {"path": "项目/邻区项目/需求规格/门禁改造方案.md"}
    )
    assert result.error_code == "permission_denied" and result.status == "error"
    assert not result.payload["error"]["retryable"]
    assert len(hits) == 1


def test_transient_failure_retries_limited_times():
    hits = []

    def flaky(**kw):
        hits.append(1)
        if len(hits) < 2:
            raise ValueError("知识库检索暂时不可用")
        return dict(READ_RESULT)

    result = executor(read=flaky, retries=2).dispatch("kb_read", {"path": "项目/p/说明.md"})
    assert result.status == "ok" and len(hits) == 2
    hits.clear()

    def always_down(**kw):
        hits.append(1)
        raise ValueError("知识库检索暂时不可用")

    result = executor(read=always_down, retries=2).dispatch("kb_read", {"path": "项目/p/说明.md"})
    assert result.error_code == "unavailable" and len(hits) == 3  # 1 + 2 retries，不无限重试


def test_tool_result_bounded_for_model():
    big = dict(READ_RESULT, content="x" * 50000)
    result = executor(read=lambda **kw: big).dispatch("kb_read", {"path": "a.md"}, limit=12000)
    assert result.status == "ok"
    assert len(result.payload["content"]) < 12000 and result.payload["truncated"]

    many = dict(SEARCH_RESULT, matches=[dict(SEARCH_RESULT["matches"][0], excerpt="e" * 800)] * 30)
    result = executor(search=lambda **kw: many).dispatch(
        "kb_search", {"query": "x", "limit": 30}, limit=12000
    )
    assert result.status == "ok" and len(json.dumps(result.payload, ensure_ascii=False)) <= 12000


def test_loop_pairs_assistant_calls_with_tool_messages():
    turns = [
        turn(
            calls=[
                call("kb_search", {"query": "缓存"}, "c1"),
                call("kb_read", {"path": "项目/p/说明.md"}, "c2"),
            ],
            finish="tool_calls",
        ),
        turn(content=FINAL),
    ]
    call_turn, seen = scripted(turns)
    result = run_agent(job(), call_turn, executor())
    assert result["agent"]["stop_reason"] == "completed" and result["agent"]["tool_calls"] == 2
    second = seen[1]["messages"]
    assistant = second[-3]
    assert assistant["role"] == "assistant"
    assert [c["id"] for c in assistant["tool_calls"]] == ["c1", "c2"]
    tools = second[-2:]
    assert all(m["role"] == "tool" for m in tools)
    assert [m["tool_call_id"] for m in tools] == ["c1", "c2"]  # 顺序与 id 一一配对
    assert result["citations"][0]["sha256"] == SHA


def test_unknown_tool_inside_loop_becomes_safe_error_and_continues():
    turns = [turn(calls=[call("delete_all", {}, "bad1")], finish="tool_calls"), turn(content=FINAL)]
    call_turn, seen = scripted(turns)
    run_agent(job(), call_turn, executor())
    tool_msg = seen[1]["messages"][-1]
    payload = json.loads(tool_msg["content"])
    assert payload["error"]["code"] == "unknown_tool" and tool_msg["tool_call_id"] == "bad1"


def test_tool_error_recovers_to_final_answer():
    hits = []

    def read(**kw):
        hits.append(1)
        if len(hits) == 1:
            raise FileNotFoundError("项目/p/说明.md")
        return dict(READ_RESULT)

    turns = [
        turn(calls=[call("kb_read", {"path": "项目/p/说明.md"}, "r1")], finish="tool_calls"),
        turn(calls=[call("kb_read", {"path": "项目/p/说明.md"}, "r2")], finish="tool_calls"),
        turn(content=FINAL),
    ]
    result = run_agent(job(), scripted(turns)[0], executor(read=read))
    assert (
        result["agent"]["tool_calls"] == 2
        and result["agent"]["timeline"][0]["detail"] == "not_found"
    )
    assert any("工具调用未成功" in m for m in result["missing_information"])


def test_tool_call_budget_finalizes_without_tools():
    hits = []

    def search(**kw):
        return hits.append(1) or dict(SEARCH_RESULT)

    turns = [
        turn(
            calls=[
                call("kb_search", {"query": "a"}, "c1"),
                call("kb_search", {"query": "b"}, "c2"),
            ],
            finish="tool_calls",
        ),
        turn(
            calls=[
                call("kb_search", {"query": "c"}, "c3"),
                call("kb_search", {"query": "d"}, "c4"),
            ],
            finish="tool_calls",
        ),
        turn(content=FINAL),
    ]
    call_turn, seen = scripted(turns)
    budget = dict(DEFAULT_BUDGET, max_tool_calls=3)
    result = run_agent(job(), call_turn, executor(search=search), budget=budget)
    assert result["agent"]["stop_reason"] == "max_tool_calls" and result["agent"]["tool_calls"] == 3
    assert len(hits) == 3  # 第 4 次调用被预算闸拦下，收到结构化错误而非执行
    c4_msg = [m for m in seen[2]["messages"] if m.get("tool_call_id") == "c4"]
    assert c4_msg and json.loads(c4_msg[0]["content"])["error"]["code"] == "budget"
    final = seen[-1]
    assert final["tools"] is None and final["response_format"] == {"type": "json_object"}
    assert final["stage"] == "agent_finalize"
    assert any("预算已耗尽" in m for m in result["missing_information"])


def test_round_budget_finalizes():
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c1")], finish="tool_calls"),
        turn(calls=[call("kb_search", {"query": "x"}, "c2")], finish="tool_calls"),
        turn(content=FINAL),
    ]
    call_turn, seen = scripted(turns)
    result = run_agent(job(), call_turn, executor(), budget=dict(DEFAULT_BUDGET, max_rounds=2))
    assert result["agent"]["stop_reason"] == "max_rounds" and result["agent"]["rounds"] == 3
    assert seen[-1]["tools"] is None


def test_markdown_citations_also_verified():
    answer = json.dumps(
        {
            "markdown": "依据 [项目/p/说明.md:2-2] 与 [项目/p/说明.md:1-3]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        },
        ensure_ascii=False,
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls"),
        turn(content=answer),
    ]
    result = run_agent(job(), scripted(turns)[0], executor())
    assert len(result["citations"]) == 2  # 正文引用同样纳入校验


def test_forged_citation_is_dropped_not_silenced():
    answer = json.dumps(
        {
            "markdown": "依据 [项目/p/说明.md:1-3] 与 [伪造/不存在.md:1-9]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        },
        ensure_ascii=False,
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls"),
        turn(content=answer),
    ]
    result = run_agent(job(), scripted(turns)[0], executor())
    assert len(result["citations"]) == 1
    assert any("无法对应已读取的原文" in m for m in result["missing_information"])


def test_prose_without_json_gets_correction_then_fails_clean():
    turns = [turn(content="这是散文不是JSON")] * 5
    with pytest.raises(ValueError, match="最终回答"):
        run_agent(job(), scripted(turns)[0], executor())


def test_usage_aggregated_per_turn():
    u = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls", usage=u),
        turn(content=FINAL, usage=u),
    ]
    result = run_agent(job(), scripted(turns)[0], executor())
    assert result["usage"] == {
        "prompt_tokens": 20,
        "completion_tokens": 10,
        "total_tokens": 30,
        "turns": 2,
    }
    assert result["agent"]["timeline"][0]["tool"] == "kb_search"
    assert result["retrieval_mode"] == "agent"


def test_cancelled_stops_loop():
    turns = [turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls")] * 5
    states = iter([False, True])
    with pytest.raises(ValueError, match="取消"):
        run_agent(job(), scripted(turns)[0], executor(), cancelled=lambda: next(states, True))


def test_bridge_request_shapes_validate(monkeypatch):
    """worker 侧桥接：只认规定的响应结构，畸形返回一律拒绝。"""
    from devpilot.knowledge import bridge

    sent = []
    monkeypatch.setattr(bridge, "_exchange", lambda j, req: sent.append(req) or dict(SEARCH_RESULT))
    result = bridge.request_search({"id": "j"}, "缓存", limit=8, project="测试项目")
    assert sent[0]["search"] == {"query": "缓存", "limit": 8, "project": "测试项目"}
    assert result["matches"][0]["path"] == "项目/p/说明.md"

    monkeypatch.setattr(bridge, "_exchange", lambda j, req: dict(READ_RESULT))
    assert bridge.request_read({"id": "j"}, "项目/p/说明.md")["sha256"] == SHA

    for bad in [{"matches": "x"}, {"matches": list(range(31))}, "oops", None]:
        monkeypatch.setattr(bridge, "_exchange", lambda j, req, bad=bad: bad)
        with pytest.raises(ValueError, match="无效检索结果"):
            bridge.request_search({"id": "j"}, "x")
    for bad in [
        {"path": "a.md"},
        {"path": "a.md", "sha256": "zz", "content": "", "total_lines": 1},
        {"path": "a.md", "sha256": SHA, "content": 1, "total_lines": 1},
    ]:
        monkeypatch.setattr(bridge, "_exchange", lambda j, req, bad=bad: bad)
        with pytest.raises(ValueError, match="无效文档"):
            bridge.request_read({"id": "j"}, "a.md")


def test_search_excerpt_tail_not_verifiable():
    """kb_search 的 excerpt 被截断后，引用超出实际返回行数的范围必须被拒。"""
    clipped = dict(
        SEARCH_RESULT,
        matches=[
            dict(SEARCH_RESULT["matches"][0], start_line=10, end_line=14, excerpt="L10\nL11\nL12")
        ],
    )
    answer = json.dumps(
        {
            "markdown": "依据 [项目/p/说明.md:10-14]",
            "citations": [{"path": "项目/p/说明.md", "start_line": 10, "end_line": 14}],
            "missing_information": [],
            "answerability": "能答",
        },
        ensure_ascii=False,
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls"),
        turn(content=answer),
    ]
    result = run_agent(job(), scripted(turns)[0], executor(search=lambda **kw: clipped))
    assert result["citations"] == [] and any(
        "无法对应已读取的原文" in m for m in result["missing_information"]
    )
    # 而覆盖在真实返回范围内的引用仍然有效
    answer2 = json.dumps(
        {
            "markdown": "依据 [项目/p/说明.md:10-12]",
            "citations": [],
            "missing_information": [],
            "answerability": "能答",
        },
        ensure_ascii=False,
    )
    turns2 = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls"),
        turn(content=answer2),
    ]
    result2 = run_agent(job(), scripted(turns2)[0], executor(search=lambda **kw: clipped))
    assert len(result2["citations"]) == 1 and result2["citations"][0]["end_line"] == 12


def test_sources_capped_and_disclosed():
    many = dict(
        SEARCH_RESULT,
        matches=[
            dict(SEARCH_RESULT["matches"][0], path=f"项目/p/d{i:03d}.md", excerpt="L1\nL2")
            for i in range(100)
        ],
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x", "limit": 30}, "c1")], finish="tool_calls"),
        turn(content=FINAL),
    ]
    result = run_agent(
        job(),
        scripted(turns)[0],
        executor(search=lambda **kw: many),
        budget=dict(DEFAULT_BUDGET, tool_result_chars=60000),
    )
    assert len(result["sources"]) == 60
    assert any("仅保留前 60 段" in m for m in result["missing_information"])
    assert len(json.dumps(result, ensure_ascii=False)) < 180000


def test_finalize_turn_tool_calls_not_dispatched():
    """预算耗尽后的收尾轮即使模型仍输出 tool_calls，也绝不派发执行。"""
    hits = []

    def search(**kw):
        return hits.append(1) or dict(SEARCH_RESULT)

    rogue_final = turn(
        content=FINAL, calls=[call("kb_search", {"query": "x"}, "late")], finish="tool_calls"
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c1")], finish="tool_calls"),
        rogue_final,
    ]
    result = run_agent(
        job(),
        scripted(turns)[0],
        executor(search=search),
        budget=dict(DEFAULT_BUDGET, max_tool_calls=1),
    )
    assert result["agent"]["stop_reason"] == "max_tool_calls"
    assert len(hits) == 1  # 收尾轮的工具调用未被执行


def test_timeout_budget_stops_with_tools_down():
    turns = [turn(content=FINAL)]
    result = run_agent(
        job(), scripted(turns)[0], executor(), budget=dict(DEFAULT_BUDGET, timeout_s=0)
    )
    assert result["agent"]["stop_reason"] == "timeout"


def test_per_turn_call_overflow_paired_with_stub():
    many_calls = [call("kb_search", {"query": str(i)}, f"c{i}") for i in range(6)]
    turns = [turn(calls=many_calls, finish="tool_calls"), turn(content=FINAL)]
    call_turn, seen = scripted(turns)
    result = run_agent(
        job(), call_turn, executor(), budget=dict(DEFAULT_BUDGET, max_calls_per_turn=4)
    )
    assert result["agent"]["tool_calls"] == 4
    stubs = [m for m in seen[1]["messages"] if m.get("tool_call_id") in ("c4", "c5")]
    assert len(stubs) == 2 and all(
        json.loads(m["content"])["error"]["code"] == "budget" for m in stubs
    )


def test_inverted_citation_range_rejected():
    answer = json.dumps(
        {
            "markdown": "x",
            "citations": [{"path": "项目/p/说明.md", "start_line": 3, "end_line": 1}],
            "missing_information": [],
            "answerability": "能答",
        },
        ensure_ascii=False,
    )
    turns = [
        turn(calls=[call("kb_search", {"query": "x"}, "c")], finish="tool_calls"),
        turn(content=answer),
    ]
    result = run_agent(job(), scripted(turns)[0], executor())
    assert result["citations"] == [] and any(
        "无法对应已读取的原文" in m for m in result["missing_information"]
    )


def test_router_turn_reattaches_usage():
    """Router._run 会摘掉 _usage 进 attempts；turn() 须补回给 run_agent 累加。"""
    from devpilot.ai.providers import Router

    class FakeJobs:
        def cancelled(self, ident):
            return False

        def event(self, ident, kind, payload):
            pass

        def api_key(self, revision, company, provider="magpie"):
            return "test-key"

    usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}

    def fake(*a, **kw):
        return {"content": "{}", "tool_calls": [], "_usage": dict(usage)}

    router = Router(
        FakeJobs(),
        {"id": "j" * 32, "company": "演示公司", "config": '{"provider":"magpie"}'},
        None,
        "policy",
        turn_call=fake,
    )
    result = router.turn([{"role": "user", "content": "q"}], AGENT_TOOLS)
    assert result["_usage"]["total_tokens"] == 10
    assert router.attempts[0]["usage"]["total_tokens"] == 10


def test_submit_accepts_ask_agent_and_defaults_stay_ask(tmp_path):
    from devpilot.ai.jobs import Jobs

    jobs = Jobs(tmp_path / "queue")
    jobs.submit("alice", "ask_agent", question="缓存击穿怎么查？")
    assert jobs.claim()["kind"] == "ask_agent"
    classic = jobs.submit("alice", "ask", question="对账怎么做？")
    assert classic["status"] == "queued"
