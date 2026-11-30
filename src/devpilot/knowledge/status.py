"""Run as agentops, outside the public MCP service. Never invokes remote Git actions."""

import json
import os
import subprocess
import time
from pathlib import Path

from devpilot.config import legacy_company, personal_company, setting

repo = setting("COMPANY_REPOSITORY", "/opt/devpilot/knowledge-base")
target = Path(setting("STATUS_FILE", "/opt/devpilot/mcp-server/status/sync.json"))
env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")


def git(*args, repository=repo):
    return subprocess.check_output(["git", "-C", repository, *args], env=env, timeout=15)


def snapshot(company, destination, repository=repo, schedule="03:00"):
    from devpilot.knowledge.tenants import segment

    segment(company)
    try:
        data = {
            "observed_at": time.time(),
            "head": git("rev-parse", "HEAD", repository=repository).decode().strip(),
            "knowledge_path": company,
            "changed_entries": len(
                [
                    s
                    for s in git(
                        "status", "--porcelain=v1", "-z", "--", company, repository=repository
                    ).split(b"\0")
                    if s
                ]
            ),
            "unmerged_entries": len(
                [
                    s
                    for s in git(
                        "ls-files", "-u", "-z", "--", company, repository=repository
                    ).split(b"\0")
                    if s
                ]
            ),
            "sync_schedule": "server daily "
            + schedule
            + " Asia/Shanghai; snapshot is local status, not remote freshness",
        }
    except (OSError, subprocess.SubprocessError):
        data = {
            "observed_at": time.time(),
            "knowledge_path": company,
            "state": "Git status unavailable",
        }
    if company == personal_company():
        import hashlib

        suffix = hashlib.sha256(company.encode()).hexdigest()[:16]
        report = (
            Path(setting("PERSONAL_EXPORT_STATE", "/var/lib/devpilot/export-" + suffix))
            / "git-sync.json"
        )
        if report.exists() and not report.is_symlink() and report.stat().st_size <= 8192:
            recorded = json.loads(report.read_text())
            data["git_sync"] = {
                k: recorded[k] for k in ("status", "observed_at", "commit") if k in recorded
            }
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(".tmp")
    temp.write_text(json.dumps(data))
    temp.chmod(0o640)
    os.replace(temp, destination)


from devpilot.knowledge.storage import repositories

registry = repositories()
roster = Path(setting("INBOX", "/var/lib/devpilot/inbox")) / ".companies.json"
if roster.exists() and not roster.is_symlink() and roster.stat().st_size <= 65536:
    import hashlib

    companies = json.loads(roster.read_text())
    if not isinstance(companies, list) or len(companies) > 20:
        raise ValueError("Invalid roster")
    for row in companies:
        name = row["name"]
        if name not in registry:
            continue
        output = (
            target
            if name == legacy_company()
            else target.with_name(
                "sync-" + hashlib.sha256(name.encode()).hexdigest()[:16] + ".json"
            )
        )
        snapshot(
            name, output, registry[name]["repo"], registry[name].get("schedule", "not configured")
        )
