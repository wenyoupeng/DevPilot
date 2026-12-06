"""Memory layering contract tests."""

import pytest

from devpilot.agents.memory import MemoryItem, MemoryLayer, render_memory_context
from devpilot.rd.docker_worker import DockerExecution


def test_memory_item_requires_typed_layer_source_and_clean_text():
    with pytest.raises(ValueError, match="memory layer"):
        MemoryItem("semantic", "事实", "test")
    with pytest.raises(ValueError, match="memory 内容"):
        MemoryItem(MemoryLayer.SEMANTIC, "  ", "test")
    with pytest.raises(ValueError, match="控制字符"):
        MemoryItem(MemoryLayer.EPISODIC, "bad\x01text", "test")
    item = MemoryItem(MemoryLayer.PROCEDURAL, "先读验收条件", "employee.prompt/manual")
    assert item.layer is MemoryLayer.PROCEDURAL and item.source == "employee.prompt/manual"


def test_render_memory_context_groups_layers_with_contract_and_sources():
    rendered = render_memory_context(
        [
            MemoryItem(MemoryLayer.PROCEDURAL, "先跑固定检查", "employee.prompt/manual"),
            MemoryItem(MemoryLayer.EPISODIC, "负责人反馈：补充边界测试", "human/review"),
            MemoryItem(MemoryLayer.SEMANTIC, "项目只允许 SSH 交付", "employee.memory/manual"),
        ]
    )
    assert "记忆分层合同" in rendered and "不是授权" in rendered
    assert rendered.index("episodic") < rendered.index("semantic") < rendered.index("procedural")
    assert "负责人反馈" in rendered and "项目只允许 SSH 交付" in rendered
    assert "来源 `human/review`" in rendered


def test_render_memory_context_budget_is_explicit_and_deterministic():
    items = [
        MemoryItem(MemoryLayer.EPISODIC, "很长" * 200, "episode/long"),
        MemoryItem(MemoryLayer.EPISODIC, "第二条" * 80, "episode/second"),
        MemoryItem(MemoryLayer.SEMANTIC, "稳定事实", "semantic/fact"),
    ]
    first = render_memory_context(items, item_chars=100, layer_chars=180)
    second = render_memory_context(items, item_chars=100, layer_chars=180)
    assert first == second
    assert "…[已截断]" in first
    assert "另有" in first and "因本层预算未展示" in first
    assert "稳定事实" in first
    episodic = first.split("## episodic：本次任务/运行证据", 1)[1].split("## semantic", 1)[0]
    assert len("## episodic：本次任务/运行证据" + episodic) <= 180


def test_render_memory_context_rejects_unsafe_budgets():
    with pytest.raises(ValueError, match="预算"):
        render_memory_context([], item_chars=20)
    with pytest.raises(ValueError, match="MemoryItem"):
        render_memory_context([{"layer": "episodic"}])


def test_rd_execute_prompt_separates_episodic_semantic_and_procedural_memory():
    worker = object.__new__(DockerExecution)

    class Store:
        @staticmethod
        def task(_company, _task_id):
            return {
                "human_tasks": [
                    {
                        "kind": "tool_approval",
                        "status": "accepted",
                        "feedback": "只批准容器内 git",
                    }
                ]
            }

    worker.store = Store()
    prompt = worker._execute_prompt(
        {
            "company": "personal",
            "id": "task-memory",
            "requirements": "实现需求",
            "acceptance": "测试通过",
            "rework_used": 1,
        },
        {"id": "wo-memory", "kind": "开发", "repro": "qa 复现步骤"},
        {"memory": "项目只使用 SSH 交付", "prompt": "先读验收条件"},
        {"feedback": "补上边界情况"},
    )
    assert "角色说明：" not in prompt and "\n记忆：" not in prompt
    assert "记忆分层合同" in prompt and "不是授权" in prompt
    assert "episodic：本次任务/运行证据" in prompt
    assert "semantic：人工维护的稳定事实" in prompt
    assert "procedural：人工维护的方法约束" in prompt
    assert "项目只使用 SSH 交付" in prompt
    assert "先读验收条件" in prompt
    assert "负责人反馈：补上边界情况" in prompt
    assert "工具审批反馈：只批准容器内 git" in prompt
    assert "固定检查未通过" in prompt
    assert "独立 QA 复现摘要：qa 复现步骤" in prompt


def test_rd_execute_prompt_includes_only_accepted_memory_items():
    worker = object.__new__(DockerExecution)

    class Store:
        @staticmethod
        def task(_company, _task_id):
            return {"human_tasks": []}

        @staticmethod
        def accepted_memory_items(company, employee_id, layer, limit=5):
            assert (company, employee_id, limit) == ("personal", "employee-1", 5)
            return [
                {
                    "id": "mem-1",
                    "layer": layer,
                    "text": "合并事实必须经 Git ancestor verification 确认",
                }
            ]

    worker.store = Store()
    prompt = worker._execute_prompt(
        {
            "company": "personal",
            "id": "task-memory",
            "employee_id": "employee-1",
            "requirements": "实现需求",
            "acceptance": "测试通过",
        },
        None,
        {"memory": "", "prompt": ""},
        None,
    )
    assert "memory_item/mem-1/accepted" in prompt
    assert "合并事实必须经 Git ancestor verification 确认" in prompt
