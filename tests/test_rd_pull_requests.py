"""Durable pull-request tracking and provider reconciliation contracts."""

import sqlite3
from types import SimpleNamespace

import pytest

from devpilot.rd.delivery import DeliveryResult
from devpilot.rd.docker_worker import DockerExecution
from devpilot.rd.local_worker import _reconcile_pull_requests
from devpilot.rd.pull_requests import (
    PullRequestEventStore,
    PullRequestHandle,
    PullRequestPoller,
    PullRequestProviderError,
    PullRequestService,
    PullRequestSpec,
    PullRequestStore,
)
from devpilot.rd.storage import SCHEMA_VERSION, ConflictError, RdStore
from devpilot.rd.worker import NodePause

COMPANY = "personal"
SHA = "a" * 40
OTHER_SHA = "b" * 40


def _task(store: RdStore, company: str = COMPANY) -> str:
    employee = store.save_employee(
        company,
        "fixture-project",
        "fixture_owner",
        {
            "memory": "",
            "prompt": "",
            "baseline_branch": "main",
            "executor": "codex",
            "model": "fixture",
            "tools": [],
            "skills": [],
            "check_commands": ["pytest"],
            "rework_limit": 0,
            "concurrency_limit": 1,
        },
    )
    return str(
        store.create_task(
            company,
            employee["id"],
            "fixture_owner",
            {"requirements": "实现 PR 跟踪", "acceptance": "重试不产生重复 PR"},
        )["id"]
    )


def _spec(task_id: str, **overrides) -> PullRequestSpec:
    values = {
        "company": COMPANY,
        "task_id": task_id,
        "requirement_id": "a" * 32,
        "provider": "fake",
        "repository": "git@example.invalid:acme/project.git",
        "base_branch": "main",
        "head_branch": "rd/requirement/" + "a" * 32,
        "head_sha": SHA,
        "title": "研发交付：实现 PR 跟踪",
        "body": "任务交付分支已通过固定检查。",
    }
    values.update(overrides)
    return PullRequestSpec(**values)


class FakeProvider:
    name = "fake"

    def __init__(self, *, failures: int = 0):
        self.failures = failures
        self.calls: list[PullRequestSpec] = []
        self.existing: dict[tuple[str, str], PullRequestHandle] = {}

    def create_or_reuse(self, spec: PullRequestSpec) -> PullRequestHandle:
        self.calls.append(spec)
        key = (spec.repository, spec.head_branch)
        if key in self.existing:
            return self.existing[key]
        if self.failures:
            self.failures -= 1
            raise PullRequestProviderError("平台暂时不可用")
        handle = PullRequestHandle(
            number=str(len(self.existing) + 1),
            url="https://example.invalid/pr/" + str(len(self.existing) + 1),
            state="open",
            head_sha=spec.head_sha,
        )
        self.existing[key] = handle
        return handle

    def get(self, spec: PullRequestSpec, number: str) -> PullRequestHandle:
        handle = self.existing.get((spec.repository, spec.head_branch))
        if handle is None or handle.number != number:
            raise PullRequestProviderError("PR 不存在或暂时不可读")
        return handle


def test_pull_request_intent_is_completed_with_provider_handle(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)

    record = service.create_or_reuse(_spec(task_id))

    assert record["state"] == "open"
    assert record["number"] == "1"
    assert record["head_sha"] == SHA
    assert record["last_error"] == ""
    assert record["last_sync"] is not None
    assert len(provider.calls) == 1


def test_pull_request_tracking_accepts_configured_company_display_name(tmp_path):
    company = "示例租户"
    store = RdStore(tmp_path / "rd")
    task_id = _task(store, company)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)

    created = service.create_or_reuse(_spec(task_id, company=company))

    assert created["company"] == company
    assert PullRequestStore(store).open_tracked(company)[0]["id"] == created["id"]
    assert PullRequestStore(store).by_task(company, task_id)["id"] == created["id"]


def test_provider_failure_leaves_retryable_pending_outbox_intent(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider(failures=1)
    service = PullRequestService(PullRequestStore(store), provider)
    spec = _spec(task_id)

    with pytest.raises(PullRequestProviderError, match="平台暂时不可用"):
        service.create_or_reuse(spec)
    pending = PullRequestStore(store).by_task(COMPANY, task_id)
    assert pending is not None
    assert pending["state"] == "pending"
    assert pending["last_error"] == "平台暂时不可用"

    completed = service.create_or_reuse(spec)

    assert completed["id"] == pending["id"]
    assert completed["state"] == "open"
    assert completed["last_error"] == ""
    assert len(provider.calls) == 2


def test_retry_reuses_provider_side_pr_created_before_response_loss(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)
    spec = _spec(task_id)
    provider.create_or_reuse(spec)
    assert len(provider.existing) == 1

    record = service.create_or_reuse(spec)

    assert record["number"] == "1"
    assert len(provider.existing) == 1
    assert len(provider.calls) == 2


def test_same_task_cannot_change_delivery_identity(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)
    service.create_or_reuse(_spec(task_id))

    with pytest.raises(ConflictError, match="不同的 PR 交付身份"):
        service.create_or_reuse(_spec(task_id, head_sha=OTHER_SHA))
    assert len(provider.calls) == 1


def test_pull_request_schema_is_additive_for_existing_databases(tmp_path):
    path = tmp_path / "rd" / "rd.sqlite3"
    path.parent.mkdir()
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version=8")
    db.commit()
    db.close()

    store = RdStore(tmp_path / "rd")
    with sqlite3.connect(store.path) as check:
        version = check.execute("PRAGMA user_version").fetchone()[0]
        columns = {row[1] for row in check.execute("PRAGMA table_info(rd_pull_requests)")}
    assert version == SCHEMA_VERSION
    assert {"task_id", "provider", "head_branch", "state", "last_error"} <= columns
    with sqlite3.connect(store.path) as check:
        event_columns = {
            row[1] for row in check.execute("PRAGMA table_info(rd_pull_request_events)")
        }
    assert {"company", "provider", "digest", "processed", "error"} <= event_columns


def test_webhook_event_forces_reconciliation_before_polling_interval(tmp_path):
    store = RdStore(tmp_path / "rd")
    events = PullRequestEventStore(store)
    assert events.record(COMPANY, "gitee", "Merge Request Hook", "acme/project", "7", "a" * 64)

    class Automation:
        def __init__(self):
            self.calls = []

        def reconcile(self, company):
            self.calls.append(company)
            return {"pull_requests": [], "merge_backfill": []}

    automation = Automation()
    now = [1000.0]
    poller = PullRequestPoller(automation, 60, clock=lambda: now[0], events=events)

    assert poller.reconcile(COMPANY) is not None
    assert poller.reconcile(COMPANY) is None
    assert events.record(COMPANY, "gitee", "Merge Request Hook", "acme/project", "8", "b" * 64)
    now[0] += 1
    assert poller.reconcile(COMPANY) is not None
    assert automation.calls == [COMPANY, COMPANY]
    assert events.pending(COMPANY) == []


def test_duplicate_webhook_event_is_durable_inbox_deduped(tmp_path):
    store = RdStore(tmp_path / "rd")
    events = PullRequestEventStore(store)

    assert events.record(COMPANY, "gitee", "Merge Request Hook", "acme/project", "7", "c" * 64)
    assert not events.record(COMPANY, "gitee", "Merge Request Hook", "acme/project", "7", "c" * 64)
    pending = events.pending(COMPANY)
    assert len(pending) == 1
    events.complete([pending[0]["id"]])
    assert events.pending(COMPANY) == []


def test_worker_pull_request_failure_pauses_as_retryable_delivery_reconcile(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider(failures=1)
    runtime = object.__new__(DockerExecution)
    runtime.store = store
    runtime.pull_request_provider = provider
    context = SimpleNamespace(attempt={"config": {"effective": {}}})
    task = {
        "id": task_id,
        "company": COMPANY,
        "requirements": "实现 PR 自动创建",
        "acceptance": "失败时可重试且不重复",
    }
    order = {"req_id": "a" * 32, "branch": "main"}
    result = DeliveryResult("pushed", "已核对远端任务分支", SHA)

    with pytest.raises(NodePause) as raised:
        runtime._create_delivery_pull_request(context, task, order, None, result)

    assert raised.value.kind == "delivery_reconcile"
    pending = PullRequestStore(store).by_task(COMPANY, task_id)
    assert pending is not None
    assert pending["state"] == "pending"
    assert pending["last_error"] == "平台暂时不可用"

    record = runtime._create_delivery_pull_request(context, task, order, None, result)

    assert record is not None and record["state"] == "open"
    assert record["id"] == pending["id"]
    assert len(provider.calls) == 2


def test_reconcile_open_updates_provider_merge_state(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)
    fixture = _spec(task_id)
    created = service.create_or_reuse(fixture)
    key = (fixture.repository, fixture.head_branch)
    provider.existing[key] = PullRequestHandle(
        number=str(created["number"]),
        url=str(created["url"]),
        state="merged",
        head_sha=fixture.head_sha,
    )

    outcomes = service.reconcile_open(COMPANY)

    assert outcomes == [
        {
            "id": created["id"],
            "task_id": task_id,
            "number": created["number"],
            "state": "merged",
            "reconciled": True,
            "error": "",
        }
    ]
    record = PullRequestStore(store).by_task(COMPANY, task_id)
    assert record is not None and record["state"] == "merged"
    assert PullRequestStore(store).open_tracked(COMPANY) == []


def test_pull_request_poller_throttles_repeated_worker_maintenance():
    calls = []
    now = [1000.0]

    class Automation:
        def reconcile(self, company):
            calls.append(company)
            return {"pull_requests": [], "merge_backfill": []}

    poller = PullRequestPoller(Automation(), 60, clock=lambda: now[0])
    assert poller.reconcile(COMPANY) is not None
    assert poller.reconcile(COMPANY) is None
    now[0] += 59.9
    assert poller.reconcile(COMPANY) is None
    now[0] += 0.1
    assert poller.reconcile(COMPANY) is not None
    assert calls == [COMPANY, COMPANY]


def test_pull_request_poller_does_not_hot_loop_after_failure():
    calls = 0

    class Automation:
        def reconcile(self, company):
            nonlocal calls
            calls += 1
            raise RuntimeError("数据库暂时不可用")

    poller = PullRequestPoller(Automation(), 10, clock=lambda: 1000.0)
    with pytest.raises(RuntimeError):
        poller.reconcile(COMPANY)
    assert poller.reconcile(COMPANY) is None
    assert calls == 1


def test_worker_pull_request_reconciliation_is_fail_safe():
    calls = []
    poller = SimpleNamespace(reconcile=lambda company: calls.append(company))

    _reconcile_pull_requests(poller)

    assert calls == [COMPANY]

    def failing(company):
        raise RuntimeError("数据库暂时不可用")

    _reconcile_pull_requests(SimpleNamespace(reconcile=failing))


def test_pull_request_poll_interval_validation():
    runtime = object.__new__(DockerExecution)
    assert runtime._validate_pull_request_poll_seconds(60) == 60
    for invalid in (True, 9, 3601, "60"):
        with pytest.raises(ValueError, match="PR polling"):
            runtime._validate_pull_request_poll_seconds(invalid)
    with pytest.raises(ValueError, match="PR polling"):
        PullRequestPoller(SimpleNamespace(), 5)


def test_reconcile_open_keeps_open_record_and_error_when_provider_fails(tmp_path):
    store = RdStore(tmp_path / "rd")
    task_id = _task(store)
    provider = FakeProvider()
    service = PullRequestService(PullRequestStore(store), provider)
    fixture = _spec(task_id)
    created = service.create_or_reuse(fixture)
    provider.existing.clear()

    outcomes = service.reconcile_open(COMPANY)

    assert len(outcomes) == 1
    assert outcomes[0]["reconciled"] is False
    assert outcomes[0]["state"] == "open"
    assert outcomes[0]["error"] == "PR 不存在或暂时不可读"
    record = PullRequestStore(store).by_task(COMPANY, task_id)
    assert record is not None
    assert record["state"] == "open"
    assert record["number"] == created["number"]
    assert record["last_error"] == "PR 不存在或暂时不可读"
