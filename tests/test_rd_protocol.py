"""研发组阶段 B 的 SQLite 协议测试。

这些测试只验证存储和状态协议，使用临时目录，不触发 Git、Docker、CLI 或远端副作用。
"""

import sqlite3

import pytest

from devpilot.rd import ConflictError, RdStore
from devpilot.rd.storage import NODE_NAMES, SCHEMA_VERSION

COMPANY = "personal"
PROJECT = "demo"
EMPLOYEE = "employee-demo"


def employee_config(*, model="model-a", rework_limit=1):
    return {
        "id": EMPLOYEE,
        "memory": "人工维护的员工记忆",
        "prompt": "执行研发任务并遵守平台检查",
        "baseline_branch": "main",
        "executor": "codex",
        "model": model,
        "tools": ["git"],
        "skills": ["python"],
        "check_commands": ["pytest"],
        "rework_limit": rework_limit,
        "concurrency_limit": 1,
    }


def platform_config(*, retry_limit=1):
    return {
        "global_concurrency": 1,
        "idle_timeout_seconds": 60,
        "retry_limit": retry_limit,
        "retention_days": 7,
        "allowed_executors": ["codex"],
        "allowed_models": ["model-a", "model-b", "model-c"],
        "allowed_tools": ["git"],
        "allowed_skills": ["python"],
        "node_retry_limits": {},
    }


def configured_store(tmp_path, *, model="model-a", rework_limit=1, retry_limit=1):
    store = RdStore(tmp_path / "rd")
    store.save_employee(
        COMPANY, PROJECT, "owner", employee_config(model=model, rework_limit=rework_limit)
    )
    store.save_settings(COMPANY, platform_config(retry_limit=retry_limit))
    return store


def new_task(store, *, overrides=None, request_id=None):
    body = {
        "requirements": "实现研发组协议链路",
        "acceptance": "所有固定检查通过并保留完整 trace",
    }
    if overrides is not None:
        body["overrides"] = overrides
    if request_id is not None:
        body["request_id"] = request_id
    return store.create_task(COMPANY, EMPLOYEE, "owner", body)


def run_success(store, task_id, node, *, auth_check=lambda *_: True):
    attempt = store.begin_attempt(COMPANY, task_id, node=node, auth_check=auth_check)
    return store.finish_attempt(COMPANY, task_id, attempt["id"], status="succeeded")


def advance_to(store, task_id, target, *, auth_check=lambda *_: True):
    """把顺序节点推进到 target 之前，人工节点由状态机自动跳过。"""
    for node in NODE_NAMES:
        if node == target:
            return
        if node == "human":
            continue
        run_success(store, task_id, node, auth_check=auth_check)
    raise AssertionError(f"未找到节点 {target}")


def test_fresh_reopen_version_guard_and_transactional_migration(tmp_path):
    store = RdStore(tmp_path / "fresh")
    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"rd_employees", "rd_tasks", "rd_nodes", "rd_attempts", "rd_events"} <= tables

    reopened = RdStore(tmp_path / "fresh")
    assert reopened.path == store.path

    with sqlite3.connect(store.path) as db:
        db.execute("PRAGMA user_version=999")
    with pytest.raises(ValueError, match="版本高于"):
        RdStore(tmp_path / "fresh")

    # A conflicting pre-existing table makes the index DDL fail. The migration
    # must leave the transaction at version 0 and remove tables it created.
    broken = tmp_path / "broken"
    broken.mkdir()
    path = broken / "rd.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE rd_tasks(id TEXT PRIMARY KEY)")
    with pytest.raises(sqlite3.OperationalError):
        RdStore(broken)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert names == {"rd_tasks"}


def test_one_project_has_one_persistent_employee_and_idempotent_task(tmp_path):
    store = configured_store(tmp_path)
    first = store.employee(COMPANY, EMPLOYEE)["employee"]
    updated = store.save_employee(COMPANY, PROJECT, "owner", employee_config(model="model-b"))
    assert updated["id"] == first["id"]
    assert updated["config_version"] == first["config_version"] + 1

    other_config = employee_config(model="model-c")
    other_config["id"] = "employee-other"
    second = store.save_employee(COMPANY, "another", "owner", other_config)
    assert second["id"] != first["id"]
    assert len(store.list_employees(COMPANY)) == 2

    task = new_task(store, request_id="request-1")
    replay = new_task(store, request_id="request-1")
    assert replay["id"] == task["id"]
    with pytest.raises(ConflictError, match="内容不同"):
        store.create_task(
            COMPANY,
            EMPLOYEE,
            "owner",
            {
                "requirements": "changed",
                "acceptance": "different",
                "request_id": "request-1",
            },
        )


def test_tool_approval_updates_task_scope_without_crossing_platform_allowlist(tmp_path):
    store = configured_store(tmp_path)
    settings = platform_config()
    settings["allowed_tools"] = ["git", "npm"]
    store.save_settings(COMPANY, settings)
    task = new_task(store)
    advance_to(store, task["id"], "execute")
    attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    human = store.pause_attempt(
        COMPANY,
        task["id"],
        attempt["id"],
        kind="tool_approval",
        context={"tool": "npm", "operation": "npm:install"},
    )

    store.decide(COMPANY, task["id"], human["id"], "owner", {"decision": "approve"})

    detail = store.task(COMPANY, task["id"])
    overrides = detail["task"]["overrides"]
    assert overrides["tools"] == ["git", "npm"]
    assert overrides["approved_operations"] == ["npm:install"]
    assert detail["task"]["status"] == "queued" and detail["task"]["current_node"] == "execute"
    assert any(event["kind"] == "tool_approval_granted" for event in detail["events"])


def test_tool_approval_cannot_cross_platform_allowlist(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    advance_to(store, task["id"], "execute")
    attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    human = store.pause_attempt(
        COMPANY,
        task["id"],
        attempt["id"],
        kind="tool_approval",
        context={"tool": "npm"},
    )

    with pytest.raises(ValueError, match="平台授权"):
        store.decide(COMPANY, task["id"], human["id"], "owner", {"decision": "approve"})

    detail = store.task(COMPANY, task["id"])
    assert detail["human_tasks"][0]["status"] == "open"
    assert detail["task"]["overrides"] == {}


def test_generic_parser_pause_can_resume_without_durable_tool_grant(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    advance_to(store, task["id"], "execute")
    attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    human = store.pause_attempt(
        COMPANY,
        task["id"],
        attempt["id"],
        kind="tool_approval",
        context={"tool": "execute", "operation": ""},
    )

    store.decide(COMPANY, task["id"], human["id"], "owner", {"decision": "resume"})

    detail = store.task(COMPANY, task["id"])
    assert detail["task"]["status"] == "queued"
    assert detail["task"]["overrides"] == {}
    assert not any(event["kind"] == "tool_approval_granted" for event in detail["events"])


def test_missing_configuration_blocks_with_explanation(tmp_path):
    store = RdStore(tmp_path / "rd")
    store.save_employee(COMPANY, PROJECT, "owner", {"id": EMPLOYEE})
    task = new_task(store)
    assert task["status"] == "waiting_info"
    assert "platform_settings" in task["blocked_reason"]
    assert "employee.executor" in task["blocked_reason"]
    with pytest.raises(ConflictError, match="缺少配置"):
        store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    detail = store.task(COMPANY, task["id"])
    assert detail["status"] == "waiting_info"
    assert any(event["kind"] == "dispatch_blocked_missing_config" for event in detail["events"])


def test_manual_override_wins_after_employee_defaults_refresh(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store, overrides={"model": "model-b"})
    first = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    assert first["config"]["effective"]["model"] == "model-b"
    store.finish_attempt(COMPANY, task["id"], first["id"], status="succeeded")

    refreshed = employee_config(model="model-c")
    store.save_employee(COMPANY, PROJECT, "owner", refreshed)
    second = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    assert second["node"] == "repository"
    assert second["config"]["effective"]["model"] == "model-b"
    assert second["config_version_id"] != first["config_version_id"]


def test_authorization_is_checked_again_at_each_dispatch(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    calls = []

    def auth(company, actor, project_id):
        calls.append((company, actor, project_id))
        return len(calls) == 1

    first = store.begin_attempt(COMPANY, task["id"], auth_check=auth)
    store.finish_attempt(COMPANY, task["id"], first["id"], status="succeeded")
    with pytest.raises(PermissionError, match="授权"):
        store.begin_attempt(COMPANY, task["id"], auth_check=auth)
    detail = store.task(COMPANY, task["id"])
    assert detail["status"] == "waiting_approval"
    assert calls == [(COMPANY, "owner", PROJECT), (COMPANY, "owner", PROJECT)]
    assert any(event["kind"] == "dispatch_blocked_authorization" for event in detail["events"])


def test_nine_nodes_attempt_history_and_paged_timeline(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    for node in NODE_NAMES:
        assert node in {item["node"] for item in task["nodes"]}

    current = task
    for node in NODE_NAMES:
        if node == "human":
            continue
        attempt = store.begin_attempt(COMPANY, task["id"], node=node, auth_check=lambda *_: True)
        current = store.finish_attempt(COMPANY, task["id"], attempt["id"], status="succeeded")

    assert current["status"] == "succeeded"
    assert current["delivery_status"] == "succeeded"
    assert current["knowledge_status"] == "succeeded"
    assert len(current["attempts"]) == len(NODE_NAMES) - 1
    assert all(item["status"] in {"succeeded", "skipped"} for item in current["nodes"])

    for index in range(3):
        store.record_event(COMPANY, task["id"], f"manual_{index}", {"index": index})
    page1 = store.timeline(COMPANY, task["id"], limit=2)
    page2 = store.timeline(COMPANY, task["id"], after=page1["next"], limit=2)
    assert len(page1["events"]) == 2
    assert page2["events"]
    assert page2["events"][0]["seq"] > page1["events"][-1]["seq"]
    assert page2["latest"] >= page2["events"][-1]["seq"]


def test_cli_prompt_event_is_attached_to_its_attempt_in_task_detail(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    for node in ("validate", "repository", "environment"):
        done = store.begin_attempt(COMPANY, task["id"], node=node, auth_check=lambda *_: True)
        store.finish_attempt(COMPANY, task["id"], done["id"], status="succeeded")
    attempt = store.begin_attempt(COMPANY, task["id"], node="execute", auth_check=lambda *_: True)
    store.record_event(
        COMPANY,
        task["id"],
        "cli_prompt",
        {"prompt": "需求：先做登录页"},
        node="execute",
        attempt_id=attempt["id"],
    )
    store.finish_attempt(COMPANY, task["id"], attempt["id"], status="succeeded")
    other = store.begin_attempt(COMPANY, task["id"], node="checks", auth_check=lambda *_: True)
    detail = store.task(COMPANY, task["id"])
    prompted = next(item for item in detail["attempts"] if item["id"] == attempt["id"])
    assert prompted["prompt"] == "需求：先做登录页"
    plain = next(item for item in detail["attempts"] if item["id"] == other["id"])
    assert "prompt" not in plain


def test_check_failure_uses_rework_budget_and_infrastructure_failure_uses_retry_budget(tmp_path):
    store = configured_store(tmp_path, rework_limit=1, retry_limit=1)
    task = new_task(store)
    advance_to(store, task["id"], "checks")
    check = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    after_check = store.finish_attempt(
        COMPANY,
        task["id"],
        check["id"],
        status="failed",
        outcome="verdict_failed",
        error="assertion failed",
    )
    assert after_check["current_node"] == "execute"
    assert after_check["rework_used"] == 1
    assert after_check["retry_used"] == 0
    assert after_check["nodes"][4]["rework_count"] == 1

    store2 = configured_store(tmp_path / "retry", retry_limit=1)
    task2 = new_task(store2)
    advance_to(store2, task2["id"], "environment")
    failed = store2.begin_attempt(COMPANY, task2["id"], auth_check=lambda *_: True)
    retry = store2.finish_attempt(
        COMPANY,
        task2["id"],
        failed["id"],
        status="failed",
        outcome="infrastructure_failure",
        error="runner unavailable",
    )
    assert retry["current_node"] == "environment"
    assert retry["retry_used"] == 1
    assert retry["rework_used"] == 0
    again = store2.begin_attempt(COMPANY, task2["id"], auth_check=lambda *_: True)
    exhausted = store2.finish_attempt(
        COMPANY,
        task2["id"],
        again["id"],
        status="failed",
        outcome="infrastructure_failure",
        error="runner unavailable",
    )
    assert exhausted["status"] == "waiting_approval"
    assert exhausted["human_tasks"][-1]["kind"] == "retry_exhausted"


def test_manual_sql_feedback_is_labeled_and_resumes_to_return_node(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    human = store.request_human(
        COMPANY,
        task["id"],
        kind="sql_feedback",
        context={"sql": "SELECT 1", "note": "仅由用户执行"},
        return_node="execute",
    )
    with pytest.raises(ValueError, match="user_feedback"):
        store.decide(
            COMPANY,
            task["id"],
            human["id"],
            "owner",
            {
                "decision": "resume",
                "feedback": "已执行",
                "feedback_source": "platform_verified",
            },
        )
    resumed = store.decide(
        COMPANY,
        task["id"],
        human["id"],
        "owner",
        {
            "decision": "resume",
            "feedback": "用户已执行并反馈结果",
            "feedback_source": "user_feedback",
        },
    )
    assert resumed["status"] == "queued"
    assert resumed["current_node"] == "execute"
    assert resumed["human_tasks"][0]["feedback_source"] == "user_feedback"


def test_cancel_requires_cleanup_before_terminal_cancelled(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    running = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    cancelling = store.cancel(COMPANY, task["id"], "owner")
    assert cancelling["status"] == "cancelling"
    assert cancelling["current_node"] == "cleanup"
    stopped = store.finish_attempt(
        COMPANY, task["id"], running["id"], status="cancelled", error="user requested"
    )
    assert stopped["status"] == "cancelling"
    cleanup = store.begin_attempt(COMPANY, task["id"], node="cleanup", auth_check=lambda *_: True)
    final = store.finish_attempt(COMPANY, task["id"], cleanup["id"], status="succeeded")
    assert final["status"] == "cancelled"


def test_delivery_and_knowledge_statuses_are_independent(tmp_path):
    store = configured_store(tmp_path, retry_limit=1)
    task = new_task(store)
    advance_to(store, task["id"], "delivery")
    delivery = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    after_delivery = store.finish_attempt(COMPANY, task["id"], delivery["id"], status="succeeded")
    assert after_delivery["delivery_status"] == "succeeded"
    assert after_delivery["knowledge_status"] == "pending"

    knowledge = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    failed = store.finish_attempt(
        COMPANY, task["id"], knowledge["id"], status="failed", error="inbox unavailable"
    )
    assert failed["delivery_status"] == "succeeded"
    assert failed["knowledge_status"] == "failed"
    assert failed["current_node"] == "knowledge"


def test_timeout_requires_observed_stop_then_waits_for_human(tmp_path):
    store = configured_store(tmp_path, retry_limit=3)
    task = new_task(store)
    advance_to(store, task["id"], "execute")
    running = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    stopped = store.finish_attempt(
        COMPANY, task["id"], running["id"], status="failed", outcome="timeout"
    )
    assert stopped["status"] == "running"
    assert "等待确认旧进程" in stopped["blocked_reason"]
    with pytest.raises(ConflictError):
        store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    waiting = store.finish_attempt(
        COMPANY, task["id"], running["id"], status="failed", outcome="timeout", process_stopped=True
    )
    assert waiting["status"] == "waiting_approval" and waiting["current_node"] == "human"
    assert waiting["retry_used"] == 0 and waiting["human_tasks"][-1]["return_node"] == "execute"
    with pytest.raises(ConflictError):
        store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)


def test_cleanup_failure_keeps_cancellation_pending_after_revocation(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    running = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    store.cancel(COMPANY, task["id"], "owner")
    late = store.finish_attempt(COMPANY, task["id"], running["id"], status="succeeded")
    assert late["current_node"] == "cleanup" and late["attempts"][-1]["status"] == "cancelled"
    store.save_settings(COMPANY, {**platform_config(), "allowed_executors": []})
    cleanup = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: False)
    failure = store.finish_attempt(
        COMPANY, task["id"], cleanup["id"], status="failed", error="清理失败"
    )
    assert failure["status"] == "waiting_approval"
    assert failure["human_tasks"][-1]["kind"] == "cleanup_failed"
    store.decide(
        COMPANY, task["id"], failure["human_tasks"][-1]["id"], "owner", {"decision": "resume"}
    )
    assert (
        run_success(store, task["id"], "cleanup", auth_check=lambda *_: False)["status"]
        == "cancelled"
    )


def test_inflight_check_resolves_using_its_snapshot(tmp_path):
    store = configured_store(tmp_path, rework_limit=1)
    task = new_task(store)
    advance_to(store, task["id"], "checks")
    check = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    store.save_employee(COMPANY, PROJECT, "owner", employee_config(rework_limit=0))
    result = store.finish_attempt(
        COMPANY, task["id"], check["id"], status="failed", outcome="verdict_failed"
    )
    assert result["rework_used"] == 1 and result["current_node"] == "execute"
    next_attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    assert next_attempt["config"]["effective"]["rework_limit"] == 0


def test_save_settings_without_defaults_keeps_saved_fields(tmp_path):
    store = configured_store(tmp_path)
    saved = store.settings(COMPANY)
    updated = store.save_settings(COMPANY, {"retention_days": 2})
    assert updated["retention_days"] == 2
    for key in (
        "global_concurrency",
        "idle_timeout_seconds",
        "retry_limit",
        "allowed_executors",
        "allowed_models",
        "allowed_tools",
        "allowed_skills",
        "node_retry_limits",
        "lease_duration_seconds",
        "lease_grace_seconds",
    ):
        assert updated[key] == saved[key]


def test_settings_save_resumes_authorization_blocked_tasks(tmp_path):
    store = configured_store(tmp_path)
    # 创建时已知的覆盖越权：授权阻塞，修复期间仍越权则不放行。
    blocked = new_task(store, overrides={"executor": "devin"})
    assert blocked["status"] == "waiting_approval"
    assert blocked["blocked_reason"].startswith("授权阻塞：")

    # 派发时平台授权拒绝：同样的 waiting_approval 但无人工单。
    dispatched = new_task(store)
    store.save_settings(COMPANY, {**platform_config(), "allowed_executors": []})
    with pytest.raises(PermissionError, match="授权"):
        store.begin_attempt(COMPANY, dispatched["id"], auth_check=lambda *_: True)
    denied = store.task(COMPANY, dispatched["id"])
    assert denied["status"] == "waiting_approval"
    assert denied["blocked_reason"] == "当前授权不允许执行此节点"

    store.save_settings(COMPANY, {**platform_config(), "allowed_executors": ["codex"]})

    restored = store.task(COMPANY, dispatched["id"])
    assert restored["status"] == "queued"
    assert restored["blocked_reason"] == ""
    validate = next(item for item in restored["nodes"] if item["node"] == "validate")
    assert validate["status"] == "queued"
    assert any(event["kind"] == "configuration_revalidated" for event in restored["events"])

    still_blocked = store.task(COMPANY, blocked["id"])
    assert still_blocked["status"] == "waiting_approval"
    assert still_blocked["blocked_reason"].startswith("授权阻塞：")


def test_interrupt_running_attempts_closes_orphan_and_flips_node(tmp_path):
    store = configured_store(tmp_path)
    task = new_task(store)
    attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)
    with pytest.raises(ConflictError):
        store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True)

    closed = store.interrupt_running_attempts(COMPANY, task["id"], "控制面冲突：测试中断")
    assert closed == 1

    conn = sqlite3.connect(store.path)
    try:
        row = conn.execute(
            "SELECT status, error FROM rd_attempts WHERE id=?", (attempt["id"],)
        ).fetchone()
        assert row[0] == "failed" and "测试中断" in row[1]
        node = conn.execute(
            "SELECT status FROM rd_nodes WHERE task_id=? AND node=?",
            (task["id"], task["current_node"]),
        ).fetchone()
        assert node[0] == "failed"
    finally:
        conn.close()
    detail = store.task(COMPANY, task["id"])
    assert any(event["kind"] == "attempt_interrupted" for event in detail["events"])
    # 第二次调用没有运行中的尝试，幂等返回零。
    assert store.interrupt_running_attempts(COMPANY, task["id"], "重复中断") == 0
