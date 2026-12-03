"""研发组阶段 C：任务级产物文件与索引测试。"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from pathlib import Path

import pytest

from devpilot.rd import RdStore
from devpilot.rd.artifacts import (
    ArtifactConflict,
    ArtifactForbidden,
    ArtifactIntegrityError,
    ArtifactPathError,
    ArtifactStore,
)
from devpilot.rd.storage import NODE_NAMES

COMPANY = "personal"
PROJECT = "demo"
EMPLOYEE = "employee-demo"


def _employee_config() -> dict:
    return {
        "id": EMPLOYEE,
        "memory": "memory",
        "prompt": "prompt",
        "baseline_branch": "main",
        "executor": "codex",
        "model": "model-a",
        "tools": ["git"],
        "skills": ["python"],
        "check_commands": ["pytest"],
        "rework_limit": 1,
        "concurrency_limit": 1,
    }


def _settings(retention_days: int | None = 7) -> dict:
    return {
        "global_concurrency": 1,
        "idle_timeout_seconds": 60,
        "retry_limit": 1,
        "retention_days": retention_days,
        "allowed_executors": ["codex"],
        "allowed_models": ["model-a"],
        "allowed_tools": ["git"],
        "allowed_skills": ["python"],
        "node_retry_limits": {},
    }


def _store(tmp_path: Path, *, retention_days: int | None = 7) -> RdStore:
    store = RdStore(tmp_path / "rd")
    store.save_employee(COMPANY, PROJECT, "owner", _employee_config())
    store.save_settings(COMPANY, _settings(retention_days))
    return store


def _task(store: RdStore) -> dict:
    return store.create_task(
        COMPANY,
        EMPLOYEE,
        "owner",
        {"requirements": "requirements", "acceptance": "acceptance"},
    )


def _finish_success(store: RdStore, task_id: str) -> dict:
    current = store.task(COMPANY, task_id)
    for node in NODE_NAMES:
        if node == "human":
            continue
        attempt = store.begin_attempt(COMPANY, task_id, node=node, auth_check=lambda *_: True)
        current = store.finish_attempt(COMPANY, task_id, attempt["id"], status="succeeded")
    return current


def _raw_artifact_path(
    artifacts: ArtifactStore, store: RdStore, task_id: str, artifact_id: str
) -> Path:
    with sqlite3.connect(store.path) as db:
        path = db.execute(
            "SELECT path FROM rd_artifacts WHERE id=? AND task_id=?", (artifact_id, task_id)
        ).fetchone()[0]
    return artifacts.root / Path(path)


def _lease(
    store: RdStore, task_id: str, *, token: int = 1, status: str = "active", exit_confirmed: int = 0
) -> None:
    now = time.time()
    with sqlite3.connect(store.path) as db:
        db.execute(
            """
            INSERT INTO rd_leases(task_id,holder,fencing_token,heartbeat_at,progress_at,status,
                                  lease_until,grace_until,quarantine_reason,checkpoint_confirmed,
                                  exit_confirmed,released_at,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                task_id,
                "runner",
                token,
                now,
                now,
                status,
                now + 600,
                now + 1200,
                None,
                0,
                exit_confirmed,
                None,
                now,
            ),
        )


def test_publish_checksum_metadata_and_scoped_public_open(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    data = b"diff --git a/a.txt b/a.txt\n+safe\n"
    digest = hashlib.sha256(data).hexdigest()

    record = artifacts.publish_bytes(COMPANY, task["id"], "diff", data, expected_sha256=digest)
    assert record["sha256"] == digest
    assert record["size"] == len(data)
    assert "path" not in record
    assert not any(str(artifacts.root) in str(value) for value in record.values())

    with artifacts.open(COMPANY, task["id"], record["id"], public=True) as stream:
        assert stream.read() == data
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["ref_count"] == 0

    with pytest.raises(ArtifactForbidden):
        artifacts.open(
            COMPANY,
            task["id"],
            artifacts.publish_bytes(COMPANY, task["id"], "session", b"secret")["id"],
            public=True,
        )
    with artifacts.open(COMPANY, task["id"], record["id"], public=False) as stream:
        assert stream.read() == data


def test_run_view_links_artifact_events_to_their_running_attempt(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    _lease(store, task["id"], token=1)
    attempt = store.begin_attempt(COMPANY, task["id"], auth_check=lambda *_: True, lease_token=1)

    record = artifacts.publish_bytes(COMPANY, task["id"], "cli_transcript", b"trace", lease_token=1)
    detail = store.task(COMPANY, task["id"])

    artifact = next(item for item in detail["artifacts"] if item["id"] == record["id"])
    assert artifact["node"] == "validate"
    assert artifact["attempt_id"] == attempt["id"]
    publish_events = [
        event
        for event in detail["events"]
        if event["kind"] == "artifact_published"
        and event["payload"].get("artifact_id") == record["id"]
    ]
    assert publish_events[0]["node"] == "validate"
    assert publish_events[0]["attempt_id"] == attempt["id"]
    assert detail["run"]["counts"]["running_attempts"] == 1
    assert detail["run"]["counts"]["artifacts"] == 1
    assert detail["run"]["counts"]["events"] >= 3


def test_checksum_mismatch_does_not_publish_an_available_record(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    with pytest.raises(ArtifactIntegrityError):
        artifacts.publish_bytes(COMPANY, task["id"], "patch", b"actual", expected_sha256="0" * 64)
    records = artifacts.list(COMPANY, task["id"])
    assert len(records) == 1 and records[0]["status"] == "failed"
    assert not list(artifacts.root.rglob("*.blob"))


def test_open_checksum_failure_releases_download_reference(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"valid")
    _raw_artifact_path(artifacts, store, task["id"], record["id"]).write_bytes(b"same!")
    source = artifacts.open(COMPANY, task["id"], record["id"], public=True)
    with pytest.raises(ArtifactIntegrityError):
        source.__enter__()
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["ref_count"] == 0


def test_publish_requires_current_worker_fence_and_does_not_append_stale_event(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    _lease(store, task["id"], token=1)

    with pytest.raises(ArtifactConflict):
        artifacts.publish_bytes(COMPANY, task["id"], "report", b"blocked")
    assert artifacts.list(COMPANY, task["id"]) == []

    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"accepted", lease_token=1)
    with sqlite3.connect(store.path) as db:
        before = db.execute(
            "SELECT COUNT(*) FROM rd_events WHERE task_id=?", (task["id"],)
        ).fetchone()[0]
        db.execute("UPDATE rd_leases SET fencing_token=? WHERE task_id=?", (2, task["id"]))
    with pytest.raises(ArtifactConflict):
        artifacts.publish_bytes(COMPANY, task["id"], "report", b"stale", lease_token=1)
    assert len(artifacts.list(COMPANY, task["id"])) == 1
    with sqlite3.connect(store.path) as db:
        after = db.execute(
            "SELECT COUNT(*) FROM rd_events WHERE task_id=?", (task["id"],)
        ).fetchone()[0]
    assert after == before
    assert record["status"] == "available"


def test_publish_file_rejects_symlink_input_and_accepts_regular_file(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    source = tmp_path / "source.bin"
    source.write_bytes(b"source")
    record = artifacts.publish_file(COMPANY, task["id"], "report", source)
    assert record["size"] == 6

    link = tmp_path / "source-link.bin"
    try:
        link.symlink_to(source)
    except (OSError, NotImplementedError):
        pytest.skip("当前 Windows 环境不允许创建符号链接")
    with pytest.raises(ArtifactPathError):
        artifacts.publish_file(COMPANY, task["id"], "report", link)


def test_restore_is_atomic_and_rejects_escape_paths(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "delivery_bundle", b"bundle")
    destination = tmp_path / "workspace"

    target = artifacts.restore(COMPANY, task["id"], record["id"], destination, "nested/output.bin")
    assert target.read_bytes() == b"bundle"
    with pytest.raises(ArtifactConflict):
        artifacts.restore(COMPANY, task["id"], record["id"], destination, "nested/output.bin")
    with pytest.raises(ArtifactPathError):
        artifacts.restore(COMPANY, task["id"], record["id"], destination, "../outside.bin")
    with pytest.raises(ArtifactPathError):
        artifacts.restore(COMPANY, task["id"], record["id"], destination, "nested\\outside.bin")
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["ref_count"] == 0


def test_pin_and_download_lease_block_terminal_ttl_cleanup(tmp_path):
    store = _store(tmp_path, retention_days=0)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    terminal = _finish_success(store, task["id"])
    pin = artifacts.pin(COMPANY, task["id"], record["id"])
    result = artifacts.sweep(COMPANY, now=float(terminal["updated"]) + 1)
    assert result["expired"] == 0
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["status"] == "available"
    pin.release()

    result = artifacts.sweep(COMPANY, now=float(terminal["updated"]) + 1)
    assert result["expired"] == 1
    metadata = artifacts.metadata(COMPANY, task["id"], record["id"])
    assert metadata["status"] == "expired"
    assert metadata["ref_count"] == 0
    assert not _raw_artifact_path(artifacts, store, task["id"], record["id"]).exists()
    kinds = [event["kind"] for event in store.task(COMPANY, task["id"])["events"]]
    assert "artifact_expiry_scheduled" in kinds
    assert "artifact_delete_started" in kinds
    assert "artifact_expired" in kinds


def test_active_or_quarantined_runner_lease_blocks_ttl_cleanup(tmp_path):
    store = _store(tmp_path, retention_days=0)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    terminal = _finish_success(store, task["id"])
    _lease(store, task["id"], status="quarantined")

    result = artifacts.sweep(COMPANY, now=float(terminal["updated"]) + 1)
    assert result["expired"] == 0
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["status"] == "available"

    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE rd_leases SET status='released',exit_confirmed=1 WHERE task_id=?", (task["id"],)
        )
    assert artifacts.sweep(COMPANY, now=float(terminal["updated"]) + 1)["expired"] == 1


def test_nonterminal_task_and_unconfigured_retention_are_never_deleted(tmp_path):
    store = _store(tmp_path, retention_days=0)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    assert artifacts.sweep(COMPANY, now=time.time() + 100)["expired"] == 0
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["status"] == "available"

    task = _task(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report-2")
    _finish_success(store, task["id"])
    store.save_settings(COMPANY, _settings(None))
    result = artifacts.sweep(COMPANY, now=time.time() + 100)
    assert result["expired"] == 0
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["expires_at"] is None


def test_reconcile_recovers_delete_leftovers_and_unindexed_files(tmp_path):
    store = _store(tmp_path, retention_days=0)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    _finish_success(store, task["id"])
    artifacts.sweep(COMPANY, now=time.time() + 100)
    path = _raw_artifact_path(artifacts, store, task["id"], record["id"])
    # Simulate a process dying after the file unlink but before the index update.
    assert not path.exists()
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE rd_artifacts SET status='deleting' WHERE id=?", (record["id"],))
    assert artifacts.reconcile(now=time.time() + 100)["expired"] == 1
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["status"] == "expired"

    orphan_dir = artifacts.root / "orphan-scope"
    orphan_dir.mkdir()
    orphan = orphan_dir / "orphan.blob"
    orphan.write_bytes(b"orphan")
    old = time.time() - 60
    os.utime(orphan, (old, old))
    result = artifacts.reconcile(now=time.time(), orphan_age=0)
    assert result["orphans"] == 1
    assert not orphan.exists()


def test_reconcile_does_not_remove_a_recent_publishing_part(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    scope = artifacts._scope_key(COMPANY, task["id"])
    scope_dir = artifacts.root / scope
    scope_dir.mkdir()
    part = scope_dir / ".publishing.part"
    part.write_bytes(b"still writing")
    now = time.time()
    with sqlite3.connect(store.path) as db:
        db.execute(
            "INSERT INTO rd_artifacts(id,task_id,kind,path,sha256,size,status,ref_count,expires_at,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                "a" * 32,
                task["id"],
                "report",
                f"{scope}/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.blob",
                "",
                0,
                "publishing",
                0,
                None,
                now,
                now,
            ),
        )
    assert artifacts.reconcile(now=now, orphan_age=300)["orphans"] == 0
    assert part.exists()
    result = artifacts.reconcile(now=now + 301, orphan_age=300)
    assert result["failed"] == 1
    assert not part.exists()


def test_company_scoped_reconcile_does_not_touch_other_company_files(tmp_path):
    store = _store(tmp_path)
    _task(store)
    artifacts = ArtifactStore(store)
    other_scope = artifacts.root / "other-company-scope"
    other_scope.mkdir()
    other = other_scope / "foreign.blob"
    other.write_bytes(b"foreign")
    old = time.time() - 100
    os.utime(other, (old, old))
    artifacts.reconcile(COMPANY, now=time.time(), orphan_age=0)
    assert other.exists()


def test_corrupt_index_path_is_rejected_without_following_it(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    outside = tmp_path / "outside.txt"
    outside.write_text("must remain", encoding="utf-8")
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE rd_artifacts SET path=? WHERE id=?", ("../outside.txt", record["id"]))
    with pytest.raises(ArtifactPathError):
        artifacts.acquire_download(COMPANY, task["id"], record["id"])
    assert outside.read_text(encoding="utf-8") == "must remain"


def test_corrupt_index_path_cannot_alias_another_artifact(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    first = artifacts.publish_bytes(COMPANY, task["id"], "report", b"same-size")
    second = artifacts.publish_bytes(COMPANY, task["id"], "report", b"same-size")
    second_path = _raw_artifact_path(artifacts, store, task["id"], second["id"])
    with sqlite3.connect(store.path) as db:
        db.execute(
            "UPDATE rd_artifacts SET path=? WHERE id=?",
            (str(second_path.relative_to(artifacts.root)), first["id"]),
        )
    with pytest.raises(ArtifactPathError):
        artifacts.acquire_download(COMPANY, task["id"], first["id"])


def test_reconcile_does_not_delete_pending_artifact_after_task_reopened(tmp_path):
    store = _store(tmp_path, retention_days=0)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    terminal = _finish_success(store, task["id"])
    artifacts.sweep(COMPANY, now=float(terminal["updated"]) + 1)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE rd_artifacts SET status='deleting' WHERE id=?", (record["id"],))
        db.execute("UPDATE rd_tasks SET status='running' WHERE id=?", (task["id"],))
    result = artifacts.reconcile(now=float(terminal["updated"]) + 2)
    assert result["expired"] == 0
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["status"] == "deleting"


def test_concurrent_leases_never_drop_reference_count_below_zero(tmp_path):
    store = _store(tmp_path)
    task = _task(store)
    artifacts = ArtifactStore(store)
    record = artifacts.publish_bytes(COMPANY, task["id"], "report", b"report")
    leases = [artifacts.acquire_download(COMPANY, task["id"], record["id"]) for _ in range(4)]
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["ref_count"] == 4
    for lease in leases:
        lease.release()
    leases[0].release()
    assert artifacts.metadata(COMPANY, task["id"], record["id"])["ref_count"] == 0
