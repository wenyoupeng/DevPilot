"""Root-only personal-company provisioning. Repository is prepared separately."""

import hashlib
import json
import os
import pwd
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from devpilot.auth.store import AuthStore
from devpilot.config import (
    knowledge_remote,
    legacy_company,
    personal_company,
    personal_owner,
    personal_repository,
    setting,
    storage_file,
)
from devpilot.knowledge.storage import repositories
from devpilot.knowledge.tenants import Tenants


def _validate_personal_repo(repo, company, repository):
    if (
        repo.is_symlink()
        or not (repo / ".git").is_dir()
        or not (repo / company / "00-知识库首页.md").is_file()
    ):
        raise ValueError("Prepare the private personal repository first")
    actual = subprocess.check_output(
        ["runuser", "-u", "agentops", "--", "git", "-C", str(repo), "remote", "get-url", "origin"],
        text=True,
    ).strip()
    if actual != knowledge_remote(repository):
        raise ValueError("Personal repository origin differs")


def _ensure_state_directory(state, agent):
    if state.is_symlink():
        raise ValueError("Invalid personal sync state directory")
    if state.exists():
        info = state.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != agent.pw_uid
            or info.st_gid != agent.pw_gid
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise ValueError("Personal sync state permissions differ")
    else:
        subprocess.run(
            ["install", "-d", "-o", "agentops", "-g", "agentops", "-m", "700", str(state)],
            check=True,
        )


def main():
    if os.geteuid() != 0:
        raise ValueError("Administrator installation required")
    company = personal_company()
    repository = personal_repository()
    repo = Path(setting("PERSONAL_REPOSITORY_ROOT", "/opt/devpilot/" + repository))
    _validate_personal_repo(repo, company, repository)
    mapping = repositories()
    if company in mapping and mapping[company]["repo"] != str(repo):
        raise ValueError("Existing personal repository configuration differs")
    mapping[company] = {"repo": str(repo), "schedule": "03:10"}
    path = Path(storage_file())
    fd, temp = tempfile.mkstemp(prefix=".devpilot-storage-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o644)
            json.dump(mapping, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)

    library_root = Path(setting("LIBRARY_ROOT", "/var/lib/devpilot/library"))
    inbox_root = Path(setting("INBOX_ROOT", "/var/lib/devpilot/inbox"))
    mirror = library_root / company
    inbox = inbox_root / company
    subprocess.run(
        ["install", "-d", "-o", "agentops", "-g", "agentops", "-m", "2750", str(mirror)], check=True
    )
    service_user = setting("SERVICE_USER", "devpilot")
    subprocess.run(
        [
            "setfacl",
            "-m",
            "u:" + service_user + ":rx",
            "-m",
            "d:u:" + service_user + ":rx",
            str(mirror),
        ],
        check=True,
    )
    subprocess.run(
        ["install", "-d", "-o", service_user, "-g", service_user, "-m", "2770", str(inbox)],
        check=True,
    )
    subprocess.run(
        ["setfacl", "-m", "u:agentops:rwx", "-m", "d:u:agentops:rwx", str(inbox)], check=True
    )

    suffix = hashlib.sha256(company.encode()).hexdigest()[:16]
    state = Path(setting("PERSONAL_EXPORT_STATE", "/var/lib/devpilot/export-" + suffix))
    agent = pwd.getpwnam("agentops")
    _ensure_state_directory(state, agent)
    subprocess.run(
        [
            "runuser",
            "-u",
            "agentops",
            "--",
            "/usr/bin/python3",
            "-c",
            "import os,tempfile; fd,path=tempfile.mkstemp(dir="
            + repr(str(state))
            + "); os.write(fd,b'ok'); os.close(fd); os.unlink(path)",
        ],
        check=True,
    )

    state_root = setting("STATE_ROOT", "/var/lib/devpilot")
    store = AuthStore(state_root, setting("AUTH_FILE", "/etc/devpilot/auth.json"))
    owner_name = personal_owner()
    owner = next(
        (
            u
            for u in store.users()
            if u["username"] == owner_name and u["role"] == "admin" and u["enabled"]
        ),
        None,
    )
    if not owner:
        raise ValueError("Personal workspace owner is unavailable")
    if not any(c["name"] == company for c in store.companies()):
        store.configure_company(owner_name, company, {})
    Tenants(store, str(library_root / legacy_company()), str(inbox_root), state_root).publish()
    uid = pwd.getpwnam(service_user).pw_uid
    gid = pwd.getpwnam(service_user).pw_gid
    for name in (str(inbox_root / ".companies.json"), str(Path(state_root) / "previews.sqlite3")):
        os.chown(name, uid, gid)

    logdir = Path(
        setting("PERSONAL_SYNC_LOG_DIR", "/home/agentops/.local/state/DevPilotKnowledgeSync")
    )
    for part in (logdir, *logdir.parents):
        if part.is_symlink() or (part.exists() and not part.is_dir()):
            raise ValueError("Invalid sync log directory")
    subprocess.run(
        ["install", "-d", "-o", "agentops", "-g", "agentops", "-m", "700", str(logdir)], check=True
    )
    prior = subprocess.run(["crontab", "-u", "agentops", "-l"], capture_output=True, text=True)
    if prior.returncode not in (0, 1):
        raise ValueError("Cannot read sync schedule")
    begin = "# BEGIN DEVPILOT_PERSONAL_SYNC"
    end = "# END DEVPILOT_PERSONAL_SYNC"
    if prior.stdout.count(begin) != prior.stdout.count(end) or prior.stdout.count(begin) > 1:
        raise ValueError("Personal cron markers differ")
    text = re.sub(re.escape(begin) + r".*?" + re.escape(end) + r"\n?", "", prior.stdout, flags=re.S)
    app_root = setting("APP_ROOT", "/opt/devpilot")
    command = (
        "10 3 * * * PYTHONPATH="
        + app_root
        + " PYTHONDONTWRITEBYTECODE=1 "
        + app_root
        + "/venv/bin/python -m devpilot.sync.personal >> "
        + str(logdir)
        + "/personal-cron.log 2>&1"
    )
    subprocess.run(
        ["crontab", "-u", "agentops", "-"],
        input=text.rstrip() + "\n\n" + begin + "\n" + command + "\n" + end + "\n",
        text=True,
        check=True,
    )


if __name__ == "__main__":
    main()
