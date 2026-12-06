"""Memory source projection tests."""

from devpilot.rd.memory_projection import employee_memory_projection


def test_memory_projection_maps_authoritative_sources_without_copying_memory():
    projection = employee_memory_projection(
        {
            "memory": "项目只能通过 SSH 交付" * 20,
            "prompt": "先读验收条件",
            "check_commands": ["pytest"],
        },
        {
            "event_count": 7,
            "artifact_count": 3,
            "human_count": 2,
            "knowledge_counts": {"succeeded": 1, "pending": 1},
            "pull_request_counts": {"merged": 1},
            "recent_tasks": [{"id": "task-1", "status": "succeeded"}],
        },
        [{"id": "workflow-1", "title": "发布流程", "slug": "release", "version": 2}],
    )
    assert projection["episodic"]["sources"][0]["count"] == 7
    assert projection["episodic"]["recent_tasks"][0]["id"] == "task-1"
    semantic = projection["semantic"]["sources"][0]
    assert semantic["configured"] is True and semantic["preview"].endswith("…")
    assert projection["semantic"]["sources"][1]["authority"] == "human_reviewed"
    assert projection["semantic"]["sources"][2]["authority"] == "review_gated"
    assert projection["semantic"]["sources"][2]["count"] == 1
    procedural = projection["procedural"]["sources"]
    assert procedural[0]["configured"] is True
    assert procedural[1]["authority"] == "human_reviewed"
    assert procedural[2]["usage"].startswith("由平台强制执行")
    assert procedural[3]["usage"] == "已入库但尚未注入研发执行环境"
    assert projection["procedural"]["workflows"][0]["slug"] == "release"
    assert any("候选必须人工接受后才会注入执行" in item for item in projection["boundaries"])


def test_memory_projection_marks_empty_manual_memory_honestly():
    projection = employee_memory_projection(
        {"memory": "", "prompt": "", "check_commands": []},
        {"event_count": 0, "artifact_count": 0, "human_count": 0},
        [],
    )
    assert projection["semantic"]["sources"][0]["configured"] is False
    assert projection["procedural"]["sources"][0]["configured"] is False
    assert projection["episodic"]["sources"][0]["count"] == 0
