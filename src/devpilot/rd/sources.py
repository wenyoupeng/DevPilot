"""Server-side clones of registered project remotes.

Sources live under <rd root>/sources/<project_id>; the R&D catalog inspects them
for branches/checks and task workspaces clone from them. Clones are created with
the delivery deploy key over SSH and renamed into place atomically.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_BAD_REF_CHARS = set(" ~^:?*[\\\x00\x7f")


def ssh_prefix(remote: dict | None) -> list[str]:
    if not isinstance(remote, dict):
        return []
    command = (
        f"ssh -i {remote.get('ssh_key', '')} -o UserKnownHostsFile={remote.get('known_hosts', '')}"
        " -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes"
    )
    return ["-c", f"core.sshCommand={command}"]


def _git() -> str:
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("服务器缺少 git 客户端")
    return git


def _run(args: list[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [_git(), *args],
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _redact(text: str) -> str:
    text = re.sub(r"(?i)(https?|ssh|git)://[^\s/@]+:[^\s/@]+@", r"\1://<redacted>@", text)
    return re.sub(
        r"(?i)(password|token|secret|authorization)\s*[=:]\s*[^\s]+", r"\1=<redacted>", text
    )


def _detail(result: subprocess.CompletedProcess[bytes]) -> str:
    text = _redact(result.stderr.decode("utf-8", errors="replace").strip())
    return text[:500] + ("…" if len(text) > 500 else "")


def _failed(label: str, result: subprocess.CompletedProcess[bytes]) -> RuntimeError:
    detail = _detail(result)
    return RuntimeError(label + ("：" + detail if detail else ""))


def _valid_branch(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 255:
        return False
    if (
        value.startswith(("-", "/"))
        or value.endswith("/")
        or ".." in value
        or "@{" in value
        or "//" in value
    ):
        return False
    if any(char in _BAD_REF_CHARS or ord(char) < 32 for char in value):
        return False
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", value):
        return False
    parts = value.split("/")
    return bool(parts) and not any(
        not part or part in {".", ".."} or part.endswith((".", ".lock")) for part in parts
    )


def _refs(path: Path, prefix: str, strip: int, timeout: int = 20) -> dict[str, str]:
    result = _run(
        [
            "-C",
            str(path),
            "for-each-ref",
            f"--format=%(refname:strip={strip})%09%(objectname)",
            prefix,
        ],
        timeout,
    )
    if result.returncode != 0:
        raise _failed("读取项目分支失败", result)
    refs: dict[str, str] = {}
    for line in result.stdout.decode("utf-8", errors="replace").splitlines():
        name, _, sha = line.partition("\t")
        if name != "HEAD" and _valid_branch(name) and _HEX40.fullmatch(sha):
            refs[name] = sha
    return refs


def remote_branches(path: Path) -> dict[str, str]:
    return _refs(path, "refs/remotes/origin", 3)


def local_branches(path: Path) -> dict[str, str]:
    return _refs(path, "refs/heads", 2)


def _symbolic_branch(path: Path, ref: str) -> str | None:
    result = _run(["-C", str(path), "symbolic-ref", "--quiet", "--short", ref], 10)
    if result.returncode != 0:
        return None
    value = result.stdout.decode("utf-8", errors="replace").strip()
    return value if _valid_branch(value) else None


def _remote_head(path: Path) -> str | None:
    value = _symbolic_branch(path, "refs/remotes/origin/HEAD")
    if value and value.startswith("origin/"):
        value = value.removeprefix("origin/")
    return value if value and _valid_branch(value) else None


def clone_branch_info(path: Path) -> dict:
    path = Path(path)
    if not (path / ".git").is_dir():
        return {
            "status": "missing",
            "empty": False,
            "branches": [],
            "default_branch": None,
            "current_branch": None,
            "error": "",
        }
    try:
        remote = remote_branches(path)
        local = local_branches(path)
        current = _symbolic_branch(path, "HEAD")
        head = _remote_head(path)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        return {
            "status": "error",
            "empty": False,
            "branches": [],
            "default_branch": None,
            "current_branch": None,
            "error": str(error)[:500],
        }
    names = sorted(set(remote) | set(local))
    default = (
        head if head in names else current if current in names else (names[0] if names else None)
    )
    return {
        "status": "available" if names else "empty",
        "empty": not names,
        "branches": names,
        "default_branch": default,
        "current_branch": current,
        "remote_branch_count": len(remote),
        "local_branch_count": len(local),
        "error": "",
    }


def _sync_remote_refs(path: Path, remote: dict, current: str | None, timeout: int) -> None:
    for name, sha in sorted(remote.items()):
        if name == current:
            continue
        result = _run(["-C", str(path), "update-ref", "refs/heads/" + name, sha], timeout)
        if result.returncode != 0:
            raise _failed("写入项目分支失败", result)


def _prune_deleted_branches(path: Path, remote: dict, timeout: int) -> None:
    for name in local_branches(path):
        if name not in remote:
            result = _run(["-C", str(path), "update-ref", "-d", "refs/heads/" + name], timeout)
            if result.returncode != 0:
                raise _failed("清理已删除分支失败", result)


def materialize_clone_branches(path: Path, timeout: int = 60) -> dict:
    """Materialize every fetched origin branch as a local branch in the controlled cache."""
    path = Path(path)
    remote = remote_branches(path)
    if not remote:
        return clone_branch_info(path)
    status = _run(["-C", str(path), "status", "--porcelain"], 20)
    if status.returncode != 0:
        raise _failed("检查项目缓存状态失败", status)
    if status.stdout.strip():
        raise RuntimeError("项目缓存目录存在本地改动，为避免覆盖已停止同步")
    current = _symbolic_branch(path, "HEAD")
    head = _remote_head(path)
    names = sorted(remote)
    default = head if head in remote else current if current in remote else names[0]
    _sync_remote_refs(path, remote, current, timeout)
    previous = current
    if current != default:
        result = _run(["-C", str(path), "switch", default], timeout)
        if result.returncode != 0:
            raise _failed("切换项目默认分支失败", result)
        current = default
    if previous != current and previous in remote:
        result = _run(
            ["-C", str(path), "update-ref", "refs/heads/" + previous, remote[previous]], timeout
        )
        if result.returncode != 0:
            raise _failed("写入项目分支失败", result)
    result = _run(["-C", str(path), "reset", "--hard", remote[default]], timeout)
    if result.returncode != 0:
        raise _failed("重置项目默认分支失败", result)
    _prune_deleted_branches(path, remote, timeout)
    _run(
        [
            "-C",
            str(path),
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/" + default,
        ],
        timeout,
    )
    info = clone_branch_info(path)
    info["default_branch"] = default
    return info


def ensure_clone(
    sources_root: Path, project_id: str, url: str, remote: dict | None, timeout: int = 240
) -> bool:
    """Clone url into sources_root/<project_id>; return True when a clone was made."""
    if os.sep in project_id or ".." in project_id or not project_id:
        raise ValueError("项目标识无效")
    target = Path(sources_root) / project_id
    if (target / ".git").is_dir():
        return False
    Path(sources_root).mkdir(mode=0o700, exist_ok=True)
    staging = target.with_name(target.name + ".tmp-clone")
    shutil.rmtree(staging, ignore_errors=True)
    command = [*ssh_prefix(remote), "clone", "--quiet", url, str(staging)]
    result = _run(command, timeout)
    if result.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        raise _failed("项目仓库拉取失败", result)
    if target.exists():
        shutil.rmtree(target)
    for attempt in range(20):
        try:
            os.replace(staging, target)
            break
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                raise
            time.sleep(0.05 * (attempt + 1))
    materialize_clone_branches(target)
    return True


def fetch_clone(path: Path, remote: dict | None, timeout: int = 120) -> dict:
    """Fetch --prune on an existing source clone so branches stay current."""
    result = _run([*ssh_prefix(remote), "-C", str(path), "fetch", "--prune", "origin"], timeout)
    if result.returncode != 0:
        raise _failed("项目仓库更新失败", result)
    return materialize_clone_branches(path)


def probe_remote(url: str, remote: dict | None, timeout: int = 30) -> dict:
    command = [*ssh_prefix(remote), "ls-remote", "--symref", url, "HEAD", "refs/heads/*"]
    try:
        result = _run(command, timeout)
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "empty": False,
            "branches": [],
            "default_branch": None,
            "error": "连接仓库超时",
        }
    if result.returncode != 0:
        return {
            "ok": False,
            "empty": False,
            "branches": [],
            "default_branch": None,
            "error": _detail(result) or "无法连接仓库",
        }
    branches = set()
    default = None
    for line in result.stdout.decode("utf-8", errors="replace").splitlines():
        if line.startswith("ref: refs/heads/") and line.endswith("\tHEAD"):
            candidate = line[len("ref: refs/heads/") : -len("\tHEAD")]
            if _valid_branch(candidate):
                default = candidate
            continue
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/") and _HEX40.fullmatch(sha):
            branch = ref.removeprefix("refs/heads/")
            if _valid_branch(branch):
                branches.add(branch)
    if default not in branches:
        default = default if default in branches else None
    return {
        "ok": True,
        "empty": not branches,
        "branches": sorted(branches),
        "default_branch": default,
        "error": "",
    }


def ssh_remote(candidates) -> str | None:
    """Pick the first SSH-form remote; HTTPS remotes cannot use the deploy key."""
    for item in candidates or ():
        if isinstance(item, str) and item.strip().startswith(("git@", "ssh://")):
            return item.strip()
    return None
