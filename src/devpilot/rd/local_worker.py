"""Worker entry point for an explicitly mapped project and execution host."""

from __future__ import annotations

import argparse
import json
import signal
import threading
from pathlib import Path

from devpilot.api.rd import PERSONAL_COMPANY, authorize_rd_project
from devpilot.auth.store import AuthStore

from .artifacts import ArtifactStore
from .storage import RdStore
from .worker import ExecutionContext, NodeResult, SavedExecution, Worker
from .workspace import WorkspaceManager


class LocalWorkspace:
    """Persist the clone and internal snapshot across a pause or worker restart."""

    def __init__(self, store: RdStore, project_id: str, origin: Path):
        self.project_id = project_id
        self.origin = origin
        self.workspaces = WorkspaceManager(store.root / "workspaces")
        self.artifacts = ArtifactStore(store)
        self.sources_root = store.root / "sources"
        self.fetch = None

    def prepare(self, task, lease):
        if task["current_node"] == "cleanup":
            return
        task_id, company = task["id"], task["company"]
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
        configuration = context.attempt["config"]["effective"]
        project_id = configuration["project_id"]
        if project_id == self.project_id:
            source = self.origin
        else:
            source = self.sources_root / project_id
            if not (source / ".git").is_dir():
                return NodeResult(pause_kind="execution_unavailable", evidence={"message": "项目仓库尚未在平台拉取"})
            context.authorize()
            if self.fetch is not None:
                self.fetch(source)
        context.authorize()
        if (self.workspaces.tasks_root / task_id / "workspace.json").is_file():
            record = self.workspaces.reopen(task_id)
        else:
            record = self.workspaces.prepare(task_id, source, configuration["baseline_branch"])
        evidence = {key: record[key] for key in ("baseline_sha", "baseline_branch", "task_branch", "head_sha")}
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
    local = LocalWorkspace(store, args.project_id, args.origin)
    handlers = {"validate": lambda context: NodeResult(), "repository": local.repository, "cleanup": local.cleanup}
    suspend = local.suspend
    if args.runtime_config is not None:
        from .docker_worker import DockerExecution

        runtime = DockerExecution(local, args.runtime_config)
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
                    ["-c", f"core.sshCommand={ssh_command}", "-C", str(source), "fetch", "--prune", "origin"],
                    timeout=120,
                )

            local.fetch = fetch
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
        authorize=lambda company, actor, project: authorize_rd_project(auth, company, actor, project),
        handlers=handlers,
        prepare=local.prepare,
        suspend=suspend,
        reconcile=reconcile,
    )
    if args.once:
        worker.run_once()
        return
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_args: stop.set())
    try:
        worker.run(stop, idle_wait=args.idle_wait, maintenance=lambda: local.artifacts.sweep(PERSONAL_COMPANY))
    except KeyboardInterrupt:
        return


if __name__ == "__main__":
    main()
