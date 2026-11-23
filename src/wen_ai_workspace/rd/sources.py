"""Server-side clones of registered project remotes.

Sources live under <rd root>/sources/<project_id>; the R&D catalog inspects them
for branches/checks and task workspaces clone from them. Clones are created with
the delivery deploy key over SSH and renamed into place atomically.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess


def ssh_prefix(remote: dict | None) -> list[str]:
    if not isinstance(remote, dict):
        return []
    command = (f"ssh -i {remote.get('ssh_key', '')} -o UserKnownHostsFile={remote.get('known_hosts', '')}"
               ' -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes')
    return ['-c', f'core.sshCommand={command}']


def ensure_clone(sources_root: Path, project_id: str, url: str, remote: dict | None,
                 timeout: int = 240) -> bool:
    """Clone url into sources_root/<project_id>; return True when a clone was made."""
    if os.sep in project_id or '..' in project_id or not project_id:
        raise ValueError('项目标识无效')
    target = Path(sources_root) / project_id
    if (target / '.git').is_dir():
        return False
    git = shutil.which('git')
    if git is None:
        raise RuntimeError('服务器缺少 git 客户端')
    Path(sources_root).mkdir(mode=0o700, exist_ok=True)
    staging = target.with_name(target.name + '.tmp-clone')
    shutil.rmtree(staging, ignore_errors=True)
    command = [git, *ssh_prefix(remote), 'clone', '--quiet', url, str(staging)]
    result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            timeout=timeout, check=False)
    if result.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        raise RuntimeError('项目仓库拉取失败')
    if target.exists():
        shutil.rmtree(target)
    os.replace(staging, target)
    return True


def fetch_clone(path: Path, remote: dict | None, timeout: int = 120) -> None:
    """Fetch --prune on an existing source clone so branches stay current."""
    git = shutil.which('git')
    if git is None:
        raise RuntimeError('服务器缺少 git 客户端')
    result = subprocess.run([git, *ssh_prefix(remote), '-C', str(path), 'fetch', '--prune', 'origin'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            timeout=timeout, check=False)
    if result.returncode != 0:
        raise RuntimeError('项目仓库更新失败')


def ssh_remote(candidates) -> str | None:
    """Pick the first SSH-form remote; HTTPS remotes cannot use the deploy key."""
    for item in candidates or ():
        if isinstance(item, str) and item.strip().startswith(('git@', 'ssh://')):
            return item.strip()
    return None
