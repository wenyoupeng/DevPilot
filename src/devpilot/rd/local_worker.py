"""Worker entry point for an explicitly mapped project and execution host."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
from pathlib import Path

from devpilot.api.rd import PERSONAL_COMPANY, authorize_rd_project
from devpilot.auth.store import AuthStore
from devpilot.config import setting

from .artifacts import ArtifactStore
from .knowledge_drafts import KnowledgeDraftSubmitter
from .pull_requests import PullRequestEventStore, PullRequestPoller
from .requirement_git import BASELINE, RequirementGit
from .requirement_worker import RequirementRoles
from .requirements import RequirementStore
from .storage import RdStore
from .worker import ExecutionContext, NodeResult, SavedExecution, Worker
from .workspace import WorkspaceManager


class LocalWorkspace:
    """Persist the clone and internal snapshot across a pause or worker restart."""

    def __init__(
        self,
        store: RdStore,
        project_id: str,
        origin: Path,
        auth: AuthStore | None = None,
        knowledge_inbox: Path | None = None,
        knowledge_state: Path | None = None,
    ):
        self.project_id = project_id
        self.origin = origin
        self.workspaces = WorkspaceManager(store.root / "workspaces")
        self.artifacts = ArtifactStore(store)
        self.sources_root = store.root / "sources"
        self.fetch = None
        self.requirements = RequirementStore(store)
        self.requirement_git = RequirementGit(self.requirements, self.workspaces)
        self.base_mirror_credentials: dict | None = None
        self.knowledge_drafts = (
            KnowledgeDraftSubmitter(auth, knowledge_inbox, knowledge_state)
            if auth is not None and knowledge_inbox is not None and knowledge_state is not None
            else None
        )

    def prepare(self, task, lease):
        if task["current_node"] == "cleanup":
            return
        task_id, company = task["id"], task["company"]
        if task["current_node"] == "delivery":
            order = self.requirements.order(task_id)
            if order and order["status"] == "VERIFIED":
                record = self.workspaces.reopen(task_id)
                if record["head_sha"] == order["delivered_sha"]:
                    # Delivery rechecks cleanliness and the exact accepted SHA before pushing.
                    return
        snapshot = next(
            (
                item
                for item in reversed(self.artifacts.list(company, task_id))
                if item["kind"] == "workspace_snapshot" and item["status"] == "available"
            ),
            None,
        )
        if snapshot is not None:
            with self.artifacts.open(company, task_id, snapshot["id"]) as stream:
                self.workspaces.restore(task_id, json.load(stream))

    def repository(self, context: ExecutionContext) -> NodeResult:
        task_id = context.task["id"]
        order = self.requirements.order(task_id)
        if order:
            context.authorize()
            sha = order["previous_sha"] or order["base_sha"]
            if order.get("remote"):
                self.requirement_git.ensure(sha, order["remote"], self.base_mirror_credentials)
            source = self.requirement_git.checked(sha)
            if (self.workspaces.tasks_root / task_id / "workspace.json").is_file():
                record = self.workspaces.reopen(task_id)
            else:
                record = self.workspaces.prepare(task_id, source, BASELINE)
            self.requirements.mark_running(
                order, context.lease["fencing_token"], record["baseline_sha"]
            )
            return NodeResult(evidence={"baseline_sha": sha, "task_branch": record["task_branch"]})
        configuration = context.attempt["config"]["effective"]
        project_id = configuration["project_id"]
        if project_id == self.project_id:
            source = self.origin
        else:
            source = self.sources_root / project_id
            if not (source / ".git").is_dir():
                return NodeResult(
                    pause_kind="execution_unavailable",
                    evidence={"message": "项目仓库尚未在平台拉取"},
                )
            context.authorize()
            if self.fetch is not None:
                self.fetch(source)
        context.authorize()
        if (self.workspaces.tasks_root / task_id / "workspace.json").is_file():
            record = self.workspaces.reopen(task_id)
        else:
            record = self.workspaces.prepare(task_id, source, configuration["baseline_branch"])
        evidence = {
            key: record[key]
            for key in ("baseline_sha", "baseline_branch", "task_branch", "head_sha")
        }
        return NodeResult(evidence=evidence)

    def suspend(self, task, lease) -> SavedExecution:
        task_id, company = task["id"], task["company"]
        if not (self.workspaces.tasks_root / task_id / "workspace.json").is_file():
            return SavedExecution(True, True)
        snapshot = self.workspaces.snapshot(task_id)
        self.artifacts.publish_bytes(
            company,
            task_id,
            "workspace_snapshot",
            json.dumps(snapshot, ensure_ascii=False).encode("utf-8"),
            lease_token=lease["fencing_token"],
        )
        # C uses synchronous local Git calls and has no long-lived task container.
        return SavedExecution(True, True)

    def cleanup(self, context: ExecutionContext) -> NodeResult:
        context.authorize()
        self.suspend(context.task, context.lease)
        self.workspaces.cleanup(context.task["id"])
        return NodeResult()

    def reconcile(self, lease) -> bool:
        """Local execution leaves no external process; require a resumable workspace."""
        task_id = lease["task_id"]
        if (self.workspaces.tasks_root / task_id / "workspace.json").is_file():
            return True
        return any(
            item["kind"] == "workspace_snapshot" and item["status"] == "available"
            for item in self.artifacts.list(lease["company"], task_id)
        )


def _maintain(local, roles, enabled):
    local.artifacts.sweep(PERSONAL_COMPANY)
    if enabled:
        try:
            roles.maintain(PERSONAL_COMPANY)
        except Exception:
            logging.getLogger(__name__).error("需求协调未完成，将在下轮重试")


def _reconcile_pull_requests(pull_request_poller):
    try:
        pull_request_poller.reconcile(PERSONAL_COMPANY)
    except Exception:
        logging.getLogger(__name__).exception("PR 状态重核对未完成，将在下轮重试")


def _pull_request_loop(pull_request_poller, stop):
    while not stop.is_set():
        _reconcile_pull_requests(pull_request_poller)
        stop.wait(5)


def _reap_loop(worker, stop):
    while not stop.is_set():
        try:
            worker.queue.recover_expired(PERSONAL_COMPANY)
            worker.reconcile_quarantined()
        except Exception:
            logging.getLogger(__name__).error("需求运行恢复暂不可用")
        stop.wait(60)


def _build_pull_request_poller(runtime):
    if runtime is None or runtime.pull_request_automation is None:
        return None
    return PullRequestPoller(
        runtime.pull_request_automation,
        runtime.pull_request_poll_seconds,
        events=PullRequestEventStore(runtime.store),
    )


def _start_background_threads(worker, pull_request_poller, stop, enabled):
    if not enabled:
        return
    threading.Thread(target=_reap_loop, args=(worker, stop), daemon=True).start()
    if pull_request_poller is not None:
        threading.Thread(
            target=_pull_request_loop, args=(pull_request_poller, stop), daemon=True
        ).start()


def _wire_runtime(local, runtime_config, roles, handlers, enabled):
    from .docker_worker import DockerExecution

    runtime = DockerExecution(local, runtime_config)
    if enabled:
        runtime.requirement_qa.triage = roles.triage
    handlers.update(runtime.handlers)
    suspend = runtime.suspend
    if runtime.delivery_remote is not None:
        remote = runtime.delivery_remote
        ssh_command = (
            f"ssh -i {remote['key']} -o UserKnownHostsFile={remote['known_hosts']}"
            " -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes"
        )

        def fetch(source):
            local.workspaces._run(
                [
                    "-c",
                    f"core.sshCommand={ssh_command}",
                    "-C",
                    str(source),
                    "fetch",
                    "--prune",
                    "origin",
                ],
                timeout=120,
            )

        local.fetch = fetch
        local.base_mirror_credentials = {
            "ssh_key": str(remote["key"]),
            "known_hosts": str(remote["known_hosts"]),
        }
    return runtime, suspend


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("auth-dir", "rd-dir", "origin"):
        parser.add_argument("--" + flag, required=True, type=Path)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--holder", required=True)
    parser.add_argument("--lease-seconds", required=True, type=int)
    parser.add_argument("--grace-seconds", required=True, type=int)
    parser.add_argument("--heartbeat-seconds", required=True, type=float)
    parser.add_argument("--idle-wait", required=True, type=float)
    parser.add_argument("--runtime-config", type=Path)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    if not (args.auth_dir / "admin.sqlite3").is_file():
        parser.error("auth-dir 必须指向已配置的开发账号库")
    store = RdStore(args.rd_dir)
    auth = AuthStore(args.auth_dir, args.auth_dir / "unused-local-legacy.json")
    local = LocalWorkspace(
        store,
        args.project_id,
        args.origin,
        auth,
        Path(setting("INBOX", "/var/lib/devpilot/inbox")),
        Path(setting("STATE", str(args.auth_dir))),
    )
    enabled = PERSONAL_COMPANY in {
        name.strip() for name in os.environ.get("RD_REQUIREMENT_COMPANIES", "").split(",")
    }

    def authorize(company, actor, project):
        return authorize_rd_project(auth, company, actor, project)

    from .integration import PlanIntegrator

    integrator = PlanIntegrator(local.requirements, local.requirement_git, local.workspaces)
    roles = RequirementRoles(local.requirements, local.requirement_git, authorize, integrator)
    handlers = {
        "validate": lambda context: NodeResult(),
        "repository": local.repository,
        "cleanup": local.cleanup,
    }
    runtime = None
    suspend = local.suspend
    if args.runtime_config is not None:
        runtime, suspend = _wire_runtime(local, args.runtime_config, roles, handlers, enabled)
    pull_request_poller = _build_pull_request_poller(runtime)
    reconcile = local.reconcile
    if args.runtime_config is not None:
        reconcile = runtime.reconcile
    worker = Worker(
        store,
        PERSONAL_COMPANY,
        args.holder,
        lease_seconds=args.lease_seconds,
        grace_seconds=args.grace_seconds,
        heartbeat_seconds=args.heartbeat_seconds,
        authorize=authorize,
        handlers=handlers,
        prepare=local.prepare,
        suspend=suspend,
        reconcile=reconcile,
    )

    if args.once:
        if enabled:
            _maintain(local, roles, enabled)
        worker.run_once()
        if enabled:
            worker.reconcile_quarantined()
            _maintain(local, roles, enabled)
            if pull_request_poller is not None:
                _reconcile_pull_requests(pull_request_poller)
        return
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_args: stop.set())
    _start_background_threads(worker, pull_request_poller, stop, enabled)
    try:
        worker.run(
            stop,
            idle_wait=args.idle_wait,
            maintenance=lambda: _maintain(local, roles, enabled),
        )
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
