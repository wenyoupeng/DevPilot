"""Personal repository sync, serialized with its inbox importer and isolated from work."""

import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from devpilot.config import personal_company, personal_repository, setting
from devpilot.knowledge.storage import repositories
from devpilot.sync.engine import synchronize


def main():
    os.umask(0o077)
    company = personal_company()
    info = repositories()[company]
    repo = Path(info["repo"])
    if repo != repo.resolve():
        raise ValueError("Repository must not use symlinks")
    suffix = hashlib.sha256(company.encode()).hexdigest()[:16]
    state = Path(setting("PERSONAL_EXPORT_STATE", "/var/lib/devpilot/export-" + suffix))
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "bridge.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = {"observed_at": time.time(), "knowledge_path": company}
        try:
            report.update(
                status="ok",
                commit=synchronize(
                    repo,
                    "main",
                    state,
                    "personal",
                    expected_repository=personal_repository(),
                    namespace=company,
                ),
            )
        except Exception:
            report["status"] = "failed"
            raise
        finally:
            target = state / "git-sync.json"
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(report))
            temp.chmod(0o600)
            os.replace(temp, target)


if __name__ == "__main__":
    main()
