"""Durable pull-request integration tracking for delivered RD branches."""

from __future__ import annotations

import math
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .storage import ConflictError, RdStore, _identifier, _text

PR_STATES = {"pending", "open", "closed", "merged"}
PROVIDER_PR_STATES = {"open", "closed", "merged"}
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def migrate_pull_requests(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS rd_pull_requests (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            task_id TEXT NOT NULL UNIQUE REFERENCES rd_tasks(id) ON DELETE CASCADE,
            requirement_id TEXT,
            provider TEXT NOT NULL,
            repository TEXT NOT NULL,
            base_branch TEXT NOT NULL,
            head_branch TEXT NOT NULL,
            head_sha TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            number TEXT,
            url TEXT,
            state TEXT NOT NULL,
            merged_sha TEXT,
            last_error TEXT NOT NULL DEFAULT '',
            created REAL NOT NULL,
            updated REAL NOT NULL,
            last_sync REAL
        )"""
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS rd_pull_requests_state ON rd_pull_requests(company,state,updated)"
    )


def migrate_pull_request_events(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TABLE IF NOT EXISTS rd_pull_request_events (
            id TEXT PRIMARY KEY,
            company TEXT NOT NULL,
            provider TEXT NOT NULL,
            event TEXT NOT NULL,
            repository TEXT NOT NULL,
            number TEXT NOT NULL,
            digest TEXT NOT NULL UNIQUE,
            received REAL NOT NULL,
            processed REAL,
            error TEXT NOT NULL DEFAULT ''
        )"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS rd_pull_request_events_pending
        ON rd_pull_request_events(company,processed,received)"""
    )


def _company(value: Any) -> str:
    return _text(value, "公司标识", limit=200)


def _branch(value: Any, label: str) -> str:
    branch = _text(value, label, limit=200).strip()
    if (
        branch != value
        or any(char.isspace() for char in branch)
        or branch.startswith(("/", "-"))
        or branch.endswith(("/", ".lock"))
        or ".." in branch
        or any(char in branch for char in "~^:?*[\\")
    ):
        raise ValueError(f"{label}格式无效")
    return branch


def _sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError(f"{label}格式无效")
    return value


def _plain_text(value: Any, label: str, *, limit: int) -> str:
    text = _text(value, label, limit=limit).strip()
    if not text or any(char.isspace() for char in text):
        raise ValueError(f"{label}格式无效")
    return text


@dataclass(frozen=True)
class PullRequestSpec:
    """Immutable identity of the review object that one task delivery needs."""

    company: str
    task_id: str
    requirement_id: str | None
    provider: str
    repository: str
    base_branch: str
    head_branch: str
    head_sha: str
    title: str
    body: str

    def __post_init__(self) -> None:
        _company(self.company)
        _identifier(self.task_id, "任务编号")
        if self.requirement_id is not None:
            _identifier(self.requirement_id, "需求编号")
        _identifier(self.provider, "PR 平台")
        _plain_text(self.repository, "PR 仓库", limit=512)
        _branch(self.base_branch, "目标分支")
        _branch(self.head_branch, "来源分支")
        _sha(self.head_sha, "来源提交")
        _text(self.title, "PR 标题", limit=300)
        _text(self.body, "PR 正文", required=False, limit=20_000)


@dataclass(frozen=True)
class PullRequestHandle:
    """Provider-neutral state returned after create-or-reuse reconciliation."""

    number: str
    url: str
    state: str
    head_sha: str
    merged_sha: str | None = None

    def __post_init__(self) -> None:
        _text(self.number, "PR 编号", limit=64)
        _plain_text(self.url, "PR 地址", limit=2048)
        if self.state not in PROVIDER_PR_STATES:
            raise ValueError("PR 状态无效")
        _sha(self.head_sha, "PR 来源提交")
        if self.merged_sha is not None:
            _sha(self.merged_sha, "PR 合并提交")


class PullRequestProvider(Protocol):
    """Create or find the provider-native review object for a branch.

    Implementations must make this operation idempotent: if a create response is
    lost, the retry must first reconcile by repository and head branch instead
    of blindly creating a duplicate pull request.
    """

    name: str

    def create_or_reuse(self, spec: PullRequestSpec) -> PullRequestHandle: ...

    def get(self, spec: PullRequestSpec, number: str) -> PullRequestHandle: ...


class PullRequestProviderError(RuntimeError):
    """A retryable provider/network failure after local intent was persisted."""


class PullRequestStore:
    """Durable integration state; the table is the outbox for provider reconciliation."""

    def __init__(self, store: RdStore, *, clock: Callable[[], float] = time.time):
        self.store, self.clock = store, clock

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        columns = row.keys()
        return {key: row[key] for key in columns}

    @staticmethod
    def _same_intent(row: sqlite3.Row, spec: PullRequestSpec) -> bool:
        expected = {
            "company": spec.company,
            "requirement_id": spec.requirement_id,
            "provider": spec.provider,
            "repository": spec.repository,
            "base_branch": spec.base_branch,
            "head_branch": spec.head_branch,
            "head_sha": spec.head_sha,
            "title": spec.title,
            "body": spec.body,
        }
        return all(row[key] == value for key, value in expected.items())

    def ensure_intent(self, spec: PullRequestSpec) -> dict[str, Any]:
        now = self.clock()
        with self.store._tx() as db:
            db.execute(
                """INSERT OR IGNORE INTO rd_pull_requests
                (id,company,task_id,requirement_id,provider,repository,base_branch,head_branch,
                 head_sha,title,body,state,created,updated)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)""",
                (
                    secrets.token_hex(16),
                    spec.company,
                    spec.task_id,
                    spec.requirement_id,
                    spec.provider,
                    spec.repository,
                    spec.base_branch,
                    spec.head_branch,
                    spec.head_sha,
                    spec.title,
                    spec.body,
                    now,
                    now,
                ),
            )
            row = db.execute(
                "SELECT * FROM rd_pull_requests WHERE company=? AND task_id=?",
                (spec.company, spec.task_id),
            ).fetchone()
            if row is None:
                raise sqlite3.Error("PR 跟踪记录写入失败")
            if row["task_id"] != spec.task_id or not self._same_intent(row, spec):
                raise ConflictError("同一任务不能改用不同的 PR 交付身份")
            return self._row(row)

    def record_error(self, company: str, task_id: str, message: str) -> dict[str, Any]:
        message = _text(message, "PR 同步错误", limit=2000)
        with self.store._tx() as db:
            cursor = db.execute(
                "UPDATE rd_pull_requests SET last_error=?,updated=? WHERE company=? AND task_id=?",
                (message, self.clock(), company, task_id),
            )
            if not cursor.rowcount:
                raise KeyError("PR 跟踪记录不存在")
            row = db.execute(
                "SELECT * FROM rd_pull_requests WHERE company=? AND task_id=?", (company, task_id)
            ).fetchone()
            if row is None:
                raise KeyError("PR 跟踪记录不存在")
            return self._row(row)

    def complete(self, company: str, task_id: str, handle: PullRequestHandle) -> dict[str, Any]:
        now = self.clock()
        with self.store._tx() as db:
            row = db.execute(
                "SELECT * FROM rd_pull_requests WHERE company=? AND task_id=?", (company, task_id)
            ).fetchone()
            if row is None:
                raise KeyError("PR 跟踪记录不存在")
            if row["head_sha"] != handle.head_sha:
                raise ConflictError("PR 平台返回的来源提交与交付提交不一致")
            cursor = db.execute(
                """UPDATE rd_pull_requests SET number=?,url=?,state=?,merged_sha=?,last_error='',
                updated=?,last_sync=? WHERE company=? AND task_id=?""",
                (
                    handle.number,
                    handle.url,
                    handle.state,
                    handle.merged_sha,
                    now,
                    now,
                    company,
                    task_id,
                ),
            )
            if not cursor.rowcount:
                raise KeyError("PR 跟踪记录不存在")
            row = db.execute(
                "SELECT * FROM rd_pull_requests WHERE company=? AND task_id=?", (company, task_id)
            ).fetchone()
            if row is None:
                raise KeyError("PR 跟踪记录不存在")
            return self._row(row)

    def by_task(self, company: str, task_id: str) -> dict[str, Any] | None:
        _company(company)
        _identifier(task_id, "任务编号")
        with self.store._db() as db:
            row = db.execute(
                "SELECT * FROM rd_pull_requests WHERE company=? AND task_id=?", (company, task_id)
            ).fetchone()
            return self._row(row) if row is not None else None

    def open_tracked(self, company: str) -> list[dict[str, Any]]:
        _company(company)
        with self.store._db() as db:
            rows = db.execute(
                """SELECT * FROM rd_pull_requests WHERE company=? AND state='open'
                AND number IS NOT NULL ORDER BY updated""",
                (company,),
            ).fetchall()
            return [self._row(row) for row in rows]

    def merged_pending_backfill(self, company: str) -> list[dict[str, Any]]:
        _company(company)
        with self.store._db() as db:
            rows = db.execute(
                """SELECT p.* FROM rd_pull_requests p
                JOIN rd_requirements r ON r.id=p.requirement_id
                WHERE p.company=? AND p.state='merged' AND r.status='READY_FOR_MERGE'
                ORDER BY p.updated""",
                (company,),
            ).fetchall()
            return [self._row(row) for row in rows]


class PullRequestEventStore:
    """Durable webhook trigger inbox; payloads remain untrusted hints, not facts."""

    def __init__(self, store: RdStore, *, clock: Callable[[], float] = time.time):
        self.store, self.clock = store, clock

    def record(
        self,
        company: str,
        provider: str,
        event: str,
        repository: str,
        number: str,
        digest: str,
    ) -> bool:
        company = _company(company)
        provider = _identifier(provider, "PR 平台")
        event = _text(event, "Webhook 事件", limit=120)
        repository = _text(repository, "Webhook 仓库", required=False, limit=512)
        number = _text(number, "Webhook PR 编号", required=False, limit=64)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Webhook 事件摘要格式无效")
        with self.store._tx() as db:
            cursor = db.execute(
                """INSERT OR IGNORE INTO rd_pull_request_events
                (id,company,provider,event,repository,number,digest,received)
                VALUES(?,?,?,?,?,?,?,?)""",
                (
                    secrets.token_hex(16),
                    company,
                    provider,
                    event,
                    repository,
                    number,
                    digest,
                    self.clock(),
                ),
            )
            return cursor.rowcount == 1

    def pending(self, company: str, *, limit: int = 20) -> list[dict[str, Any]]:
        _company(company)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Webhook 事件读取数量无效")
        with self.store._db() as db:
            rows = db.execute(
                """SELECT * FROM rd_pull_request_events
                WHERE company=? AND processed IS NULL ORDER BY received LIMIT ?""",
                (company, limit),
            ).fetchall()
            return [PullRequestStore._row(row) for row in rows]

    def complete(self, ids: list[str], error: str = "") -> None:
        if not ids:
            return
        for item in ids:
            _text(item, "Webhook 事件编号", limit=64)
        message = _text(error, "Webhook 处理错误", required=False, limit=1000)
        with self.store._tx() as db:
            db.executemany(
                "UPDATE rd_pull_request_events SET processed=?,error=? WHERE id=?",
                [(self.clock(), message, item) for item in ids],
            )


class PullRequestService:
    """Small application service that keeps the outbox and provider call in order."""

    def __init__(self, store: PullRequestStore, provider: PullRequestProvider):
        self.store, self.provider = store, provider

    def create_or_reuse(self, spec: PullRequestSpec) -> dict[str, Any]:
        self.store.ensure_intent(spec)
        try:
            handle = self.provider.create_or_reuse(spec)
        except PullRequestProviderError as error:
            self.store.record_error(spec.company, spec.task_id, str(error))
            raise
        return self.store.complete(spec.company, spec.task_id, handle)

    @staticmethod
    def _spec_from_record(record: dict[str, Any]) -> PullRequestSpec:
        return PullRequestSpec(
            company=str(record["company"]),
            task_id=str(record["task_id"]),
            requirement_id=record["requirement_id"],
            provider=str(record["provider"]),
            repository=str(record["repository"]),
            base_branch=str(record["base_branch"]),
            head_branch=str(record["head_branch"]),
            head_sha=str(record["head_sha"]),
            title=str(record["title"]),
            body=str(record["body"]),
        )

    def reconcile_open(self, company: str) -> list[dict[str, Any]]:
        outcomes = []
        for record in self.store.open_tracked(company):
            task_id = str(record["task_id"])
            number = str(record["number"])
            spec = self._spec_from_record(record)
            try:
                handle = self.provider.get(spec, number)
            except PullRequestProviderError as error:
                self.store.record_error(company, task_id, str(error))
                outcomes.append(
                    {
                        "id": record["id"],
                        "task_id": task_id,
                        "number": number,
                        "state": record["state"],
                        "reconciled": False,
                        "error": str(error),
                    }
                )
                continue
            updated = self.store.complete(company, task_id, handle)
            outcomes.append(
                {
                    "id": record["id"],
                    "task_id": task_id,
                    "number": number,
                    "state": updated["state"],
                    "reconciled": True,
                    "error": "",
                }
            )
        return outcomes


class PullRequestPoller:
    """Rate-limit polling independently of the worker's queue idle loop."""

    def __init__(
        self,
        automation: PullRequestAutomation,
        interval_seconds: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        events: PullRequestEventStore | None = None,
    ):
        if type(interval_seconds) is not int or not 10 <= interval_seconds <= 3600:
            raise ValueError("PR polling 间隔必须是 10 到 3600 秒的整数")
        self.automation = automation
        self.interval_seconds = interval_seconds
        self.clock = clock
        self.events = events
        self._next_run = float("-inf")

    def reconcile(self, company: str) -> dict[str, Any] | None:
        now = self.clock()
        if not math.isfinite(now):
            raise ValueError("PR polling 时钟无效")
        event_store = self.events
        events = event_store.pending(company) if event_store is not None else []
        if now < self._next_run and not events:
            return None
        self._next_run = now + self.interval_seconds
        try:
            result = self.automation.reconcile(company)
        except Exception as error:
            if events and event_store is not None:
                event_store.complete([str(item["id"]) for item in events], str(error))
            raise
        if events and event_store is not None:
            event_store.complete([str(item["id"]) for item in events])
        return result


class PullRequestAutomation:
    """Compose PR reconciliation with strict merge backfill.

    This object is deliberately small: polling and webhook triggers should both
    call the same reconcile() path instead of implementing separate state logic.
    """

    def __init__(self, service: PullRequestService, requirements):
        self.service, self.requirements = service, requirements

    def reconcile(self, company: str) -> dict[str, Any]:
        pull_requests = self.service.reconcile_open(company)
        backfill = []
        for record in self.service.store.merged_pending_backfill(company):
            req_id = record["requirement_id"]
            try:
                verification = self.requirements.archive_verified_merge(company, req_id)
            except ConflictError as error:
                backfill.append(
                    {
                        "pull_request_id": record["id"],
                        "requirement_id": req_id,
                        "archived": False,
                        "error": str(error),
                    }
                )
                continue
            backfill.append(
                {
                    "pull_request_id": record["id"],
                    "requirement_id": req_id,
                    "archived": True,
                    "error": "",
                    "head_sha": verification["head_sha"],
                }
            )
        return {"pull_requests": pull_requests, "merge_backfill": backfill}


__all__ = [
    "PullRequestAutomation",
    "PullRequestEventStore",
    "PullRequestHandle",
    "PullRequestPoller",
    "PullRequestProvider",
    "PullRequestProviderError",
    "PullRequestService",
    "PullRequestSpec",
    "PullRequestStore",
    "migrate_pull_request_events",
    "migrate_pull_requests",
]
