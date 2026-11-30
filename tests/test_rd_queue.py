"""阶段 C SQLite 调度与 fencing 的本地协议测试。"""

import pytest

from devpilot.rd import ConflictError, LeaseQueue, RdStore

COMPANY = "personal"


def employee(store, project, ident, *, limit=1):
    return store.save_employee(
        COMPANY,
        project,
        "owner",
        {
            "id": ident,
            "memory": "memory",
            "prompt": "prompt",
            "baseline_branch": "main",
            "executor": "codex",
            "model": "model-a",
            "tools": ["git"],
            "skills": ["python"],
            "check_commands": ["pytest"],
            "rework_limit": 1,
            "concurrency_limit": limit,
        },
    )


def settings(store, *, global_limit=1, lease_duration_seconds=None, lease_grace_seconds=None):
    body = {
        "global_concurrency": global_limit,
        "idle_timeout_seconds": 60,
        "retry_limit": 1,
        "retention_days": 7,
        "allowed_executors": ["codex"],
        "allowed_models": ["model-a"],
        "allowed_tools": ["git"],
        "allowed_skills": ["python"],
        "node_retry_limits": {},
    }
    if lease_duration_seconds is not None:
        body["lease_duration_seconds"] = lease_duration_seconds
    if lease_grace_seconds is not None:
        body["lease_grace_seconds"] = lease_grace_seconds
    return store.save_settings(COMPANY, body)


def task(store, employee_id, request):
    return store.create_task(
        COMPANY,
        employee_id,
        "owner",
        {
            "requirements": "做一个小改动",
            "acceptance": "固定检查通过",
            "request_id": request,
        },
    )


def configured(tmp_path, *, global_limit=1, employee_limit=1, timers=True):
    store = RdStore(tmp_path / "rd")
    employee(store, "demo", "employee-demo", limit=employee_limit)
    settings(
        store,
        global_limit=global_limit,
        lease_duration_seconds=10 if timers else None,
        lease_grace_seconds=5 if timers else None,
    )
    return store


def test_unconfigured_queue_waits_for_workbench_settings(tmp_path):
    store = RdStore(tmp_path / "rd")
    queue = LeaseQueue(store)
    assert queue.claim(COMPANY, "runner", lease_seconds=10, grace_seconds=2) is None
    employee(store, "demo", "employee-demo")
    settings(store)
    created = task(store, "employee-demo", "after-setup")
    assert (
        queue.claim(COMPANY, "runner", lease_seconds=10, grace_seconds=2)["task_id"]
        == created["id"]
    )


def test_claim_requires_explicit_lease_timers_and_holds_both_capacities(tmp_path):
    store = configured(tmp_path, global_limit=1, timers=False)
    first = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    with pytest.raises(ConflictError, match="租约时长"):
        queue.claim(COMPANY, "runner-a")

    lease = queue.claim(COMPANY, "runner-a", lease_seconds=10, grace_seconds=2)
    assert lease["task_id"] == first["id"] and lease["fencing_token"] == 1
    assert queue.claim(COMPANY, "runner-b", lease_seconds=10, grace_seconds=2) is None
    assert store.task(COMPANY, first["id"])["status"] == "running"


def test_heartbeat_progress_is_distinct_and_stale_token_is_fenced(tmp_path):
    store = configured(tmp_path)
    created = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    lease = queue.claim(COMPANY, "runner-a")
    before = lease["progress_at"]
    renewed = queue.heartbeat(lease, lease_seconds=20, progress=False, now=101.0)
    assert renewed["heartbeat_at"] == 101.0 and renewed["progress_at"] == before
    progressed = queue.heartbeat(
        renewed | {"company": COMPANY, "task_id": created["id"], "holder": "runner-a"},
        lease_seconds=20,
        progress=True,
        now=102.0,
    )
    assert progressed["progress_at"] == 102.0

    # Expiry rejects writes before the recovery transaction gets a chance to
    # quarantine the row; recovery then retains the capacity.
    queue.clock = lambda: 123.0
    store._lease_clock = queue.clock
    with pytest.raises(ConflictError, match="过期"):
        store.record_event(
            COMPANY,
            created["id"],
            "late",
            {},
            lease=progressed | {"company": COMPANY, "task_id": created["id"], "holder": "runner-a"},
        )
    quarantined = queue.recover(COMPANY, now=123.0)
    assert quarantined and quarantined[0]["status"] == "quarantined"
    assert queue.claim(COMPANY, "runner-b", lease_seconds=10, grace_seconds=2, now=123.0) is None


def test_release_requires_checkpoint_and_exit_then_reclaim_increments_token(tmp_path):
    store = configured(tmp_path)
    created = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    lease = queue.claim(COMPANY, "runner-a")
    attempt = queue.begin_attempt(lease, auth_check=lambda *_: True)
    with pytest.raises(ConflictError, match="checkpoint"):
        queue.release(lease, checkpointed=True, stopped=True)
    queue.finish_attempt(lease, attempt["id"], status="succeeded")
    queue.checkpoint(lease)
    queue.confirm_exit(lease)
    released = queue.release(lease, checkpointed=True, stopped=True)
    assert released["status"] == "released"

    # The task is now queued at repository, so claim again only after a
    # separate task is created at the same employee/global capacity.
    second = task(store, "employee-demo", "two")
    next_lease = queue.claim(COMPANY, "runner-b")
    assert next_lease["task_id"] == created["id"]
    assert next_lease["fencing_token"] == 2
    assert second["id"] != next_lease["task_id"]


def test_cancellation_cleanup_can_be_claimed_and_reconciliation_preserves_intent(tmp_path):
    store = configured(tmp_path)
    created = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    lease = queue.claim(COMPANY, "runner-a")
    attempt = queue.begin_attempt(lease, auth_check=lambda *_: True)
    cancelled = store.cancel(COMPANY, created["id"], "owner")
    assert cancelled["status"] == "cancelling"
    queue.finish_attempt(lease, attempt["id"], status="cancelled")
    queue.checkpoint(lease)
    queue.confirm_exit(lease)
    queue.release(lease, checkpointed=True, stopped=True)
    cleanup_lease = queue.claim(COMPANY, "runner-b")
    assert cleanup_lease["current_node"] == "cleanup"


def test_pause_attempt_closes_attempt_before_human_and_rejects_late_fence(tmp_path):
    store = configured(tmp_path)
    created = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    lease = queue.claim(COMPANY, "runner-a")
    attempt = queue.begin_attempt(lease, auth_check=lambda *_: True)
    human = queue.pause_attempt(
        lease,
        attempt["id"],
        kind="sql_feedback",
        context={"sql": "SELECT 1"},
        return_node="execute",
    )
    assert human["kind"] == "sql_feedback"
    detail = store.task(COMPANY, created["id"])
    assert detail["attempts"][-1]["status"] == "paused"
    assert detail["status"] == "waiting_user"
    with pytest.raises(ConflictError):
        store.begin_attempt(
            COMPANY, created["id"], lease_token=lease["fencing_token"], auth_check=lambda *_: True
        )


def test_reconcile_releases_quarantine_and_fences_old_generation(tmp_path):
    store = configured(tmp_path)
    created = task(store, "employee-demo", "one")
    queue = LeaseQueue(store, clock=lambda: 100.0)
    old = queue.claim(COMPANY, "runner-a")
    queue.recover(COMPANY, now=111.0)
    released = queue.reconcile(old, process_stopped=True, workspace_reconciled=True, now=111.0)
    assert released["status"] == "released"
    fresh = queue.claim(COMPANY, "runner-b", now=112.0)
    assert fresh["fencing_token"] == old["fencing_token"] + 1
    with pytest.raises(ConflictError):
        store.record_event(COMPANY, created["id"], "stale", {}, lease=old)
