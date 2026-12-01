"""Read-only discovery for options shown by the R&D configuration forms.

The catalog only describes what this process can see. In particular, a CLI
being installed on a web host does not establish that a Worker or credential
has been configured for task execution.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from devpilot.knowledge.git_identity import normalize_git_remote
from devpilot.rd.sources import clone_branch_info

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_EXECUTORS = (("codex", "Codex"), ("devin", "Devin"))
_COMMANDS = (
    ("git", "Git"),
    ("python", "Python"),
    ("python3", "Python 3"),
    ("node", "Node.js"),
    ("npm", "npm"),
    ("dotnet", ".NET"),
)
_CHECKS = (
    (("pyproject.toml", "pytest.ini", "tox.ini"), "python -m pytest", "Python 测试"),
    (("package.json",), "npm test", "npm 测试"),
)
_GIT_CHECK = {
    "id": "git show --format= --check HEAD",
    "label": "Git 提交空白检查",
    "commands": ["git show --format= --check HEAD"],
}


def _which(name: str) -> str | None:
    """Search only the service PATH, never another user's private home."""
    found = shutil.which(name)
    if not found:
        return None
    path = Path(found)
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    return str(path)


def _run(command: list[str], *, cwd: Path | None = None, timeout: int = 3) -> str | None:
    # Do not inherit host credentials or Git configuration into discovery.
    env = {
        name: os.environ[name]
        for name in ("PATH", "SystemRoot", "WINDIR", "TEMP", "TMP")
        if name in os.environ
    }
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        LC_ALL="C",
    )
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or len(result.stdout) > 64 * 1024:
        return None
    return result.stdout.decode("utf-8", errors="replace").strip()


def _executor_options() -> list[dict]:
    result = []
    for name, label in _EXECUTORS:
        binary = _which(name)
        version = _run([binary, "--version"]) if binary else None
        # Never return arbitrary command output in the web page.
        if version and len(version) <= 200 and "\n" not in version and name in version.lower():
            result.append(
                {
                    "id": name,
                    "label": label,
                    "version": version,
                    "status": "detected",
                    "models": [{"id": "default", "label": "执行器默认模型"}],
                }
            )
    return result


def _tool_options() -> list[dict]:
    return [
        {"id": name, "label": label, "status": "detected"}
        for name, label in _COMMANDS
        if _which(name)
    ]


def _skills(entries: Iterable[Mapping]) -> list[dict]:
    result = []
    seen = set()
    for entry in entries:
        ident = entry.get("slug")
        if (
            entry.get("kind") != "skill"
            or not isinstance(ident, str)
            or not _ID.fullmatch(ident)
            or ident in seen
        ):
            continue
        seen.add(ident)
        name = entry.get("title")
        label = name if isinstance(name, str) and 0 < len(name) <= 200 else ident
        result.append({"id": ident, "label": label})
    return result


def _local_repository(raw_path: object) -> Path | None:
    if not isinstance(raw_path, (str, os.PathLike)):
        return None
    path = Path(raw_path)
    if not path.is_absolute():
        return None
    # Refuse symlinks and Windows junctions throughout the path. The mapping
    # must be supplied by the host, never from the browser.
    try:
        for item in (path, *path.parents):
            info = item.lstat()
            if item.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x0400:
                return None
        if not path.is_dir():
            return None
    except OSError:
        return None
    return path


def _project_options(
    projects: Iterable[Mapping], mappings: Mapping[str, str | os.PathLike]
) -> list[dict]:
    result = []
    git = _which("git")
    for item in projects:
        ident, name = item.get("id"), item.get("name")
        if not isinstance(ident, str) or not isinstance(name, str):
            continue
        project: dict[str, Any] = {
            "id": ident,
            "name": name,
            "branches": [],
            "default_branch": None,
            "checks": [dict(_GIT_CHECK)],
            "repository_status": "unmapped",
        }
        path = _local_repository(mappings.get(ident))
        if path is not None and git:
            info = clone_branch_info(path)
            if info["status"] in {"available", "empty"}:
                project["repository_status"] = info["status"]
                names = info["branches"]
                project["branches"] = [{"id": branch, "label": branch} for branch in names[:500]]
                if info["default_branch"] in names[:500]:
                    project["default_branch"] = info["default_branch"]
                for markers, command, label in _CHECKS:
                    if any(
                        (path / marker).is_file() and not (path / marker).is_symlink()
                        for marker in markers
                    ):
                        project["checks"].append(
                            {"id": command, "label": label, "commands": [command]}
                        )
                if any(path.glob("*.sln")) or any(path.glob("*.slnx")):
                    project["checks"].append(
                        {"id": "dotnet test", "label": ".NET 测试", "commands": ["dotnet test"]}
                    )
        result.append(project)
    return result


def _host_catalog(path: object) -> dict:
    if not isinstance(path, (str, os.PathLike)) or not Path(path).is_absolute():
        return {}
    path = Path(path)
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > 256 * 1024
            or (os.name != "nt" and (info.st_uid != 0 or info.st_mode & 0o022))
        ):
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _remote(value: object):
    try:
        return normalize_git_remote(value)
    except ValueError:
        return None


def _merge_executors(result: dict, executors: object) -> None:
    existing = {item["id"]: item for item in result["executors"]}
    valid_names = dict(_EXECUTORS)
    for row in executors if isinstance(executors, list) else ():
        if not isinstance(row, dict):
            continue
        ident, version = row.get("id"), row.get("version")
        if (
            not isinstance(ident, str)
            or ident not in valid_names
            or not isinstance(version, str)
            or not re.fullmatch(r"(?:codex-cli|devin) [0-9][A-Za-z0-9. ()_-]{0,100}", version)
        ):
            continue
        if ident not in existing:
            item = {
                "id": ident,
                "label": valid_names[ident],
                "version": version,
                "status": "detected",
                "models": [{"id": "default", "label": "执行器默认模型"}],
            }
            result["executors"].append(item)
            existing[ident] = item
        models = row.get("models")
        if existing[ident]["version"] != version or not isinstance(models, list):
            continue
        seen = {model["id"] for model in existing[ident]["models"]}
        for model in models[:100]:
            if not isinstance(model, dict):
                continue
            model_id, label = model.get("id"), model.get("label")
            if (
                isinstance(model_id, str)
                and _ID.fullmatch(model_id)
                and model_id not in seen
                and isinstance(label, str)
                and 0 < len(label) <= 100
                and label.isprintable()
            ):
                seen.add(model_id)
                existing[ident]["models"].append({"id": model_id, "label": label})


def _merge_tools(result: dict, tools: object) -> None:
    available_tools = {name: label for name, label in _COMMANDS}
    existing_tools = {item["id"] for item in result["tools"]}
    for tool in tools if isinstance(tools, list) else ():
        name = tool.get("id") if isinstance(tool, dict) else tool
        if isinstance(name, str) and name in available_tools and name not in existing_tools:
            result["tools"].append(
                {"id": name, "label": available_tools[name], "status": "detected"}
            )
            existing_tools.add(name)


def _valid_branches(values) -> list[str]:
    branches = []
    for name in values[:500]:
        if (
            isinstance(name, str)
            and 0 < len(name) <= 255
            and not any(ord(char) < 32 or ord(char) == 127 for char in name)
            and name not in branches
        ):
            branches.append(name)
    return branches


def _merge_checks(project: dict, checks: object) -> None:
    if not isinstance(checks, list):
        return
    allowed = {_GIT_CHECK["id"]: _GIT_CHECK}
    allowed.update(
        {
            command: {"id": command, "label": label, "commands": [command]}
            for _, command, label in _CHECKS
        }
    )
    allowed["dotnet test"] = {
        "id": "dotnet test",
        "label": ".NET 测试",
        "commands": ["dotnet test"],
    }
    for check in checks:
        if (
            isinstance(check, dict)
            and isinstance(check.get("id"), str)
            and check["id"] in allowed
            and check["id"] != _GIT_CHECK["id"]
        ):
            project["checks"].append(allowed[check["id"]])


def _merge_project_aliases(result: dict, projects: list[Mapping], host_projects: object) -> None:
    aliases: dict[Any, dict[str, Any] | None] = {}
    for row in host_projects if isinstance(host_projects, list) else ():
        if isinstance(row, dict) and (identity := _remote(row.get("remote"))) is not None:
            if identity in aliases:
                aliases[identity] = None
            else:
                aliases[identity] = row
    originals = {
        item["id"]: item
        for item in projects
        if isinstance(item.get("id"), str) and isinstance(item.get("name"), str)
    }
    for project in result["projects"]:
        original = originals[project["id"]]
        if project["repository_status"] in {"available", "empty"}:
            continue
        remotes = original.get("remotes", [])
        if not isinstance(remotes, list):
            continue
        matches: list[dict[str, Any]] = []
        for identity in {_remote(remote) for remote in remotes}:
            match = aliases.get(identity)
            if isinstance(match, dict):
                matches.append(match)
        if len(matches) != 1:
            continue
        entry = matches[0]
        values = entry.get("branches", [])
        if not isinstance(values, list):
            continue
        branches = _valid_branches(values)
        project["branches"] = [{"id": branch, "label": branch} for branch in branches]
        default = entry.get("default_branch")
        project["default_branch"] = default if default in branches else None
        project["repository_status"] = "available"
        _merge_checks(project, entry.get("checks", []))


def _merge_host_options(result: dict, projects: list[Mapping], host: dict) -> None:
    _merge_executors(result, host.get("executors"))
    _merge_tools(result, host.get("tools"))
    _merge_project_aliases(result, projects, host.get("projects"))


def discover_catalog(
    projects: Iterable[Mapping],
    *,
    skills: Iterable[Mapping] = (),
    project_paths: Mapping[str, str | os.PathLike] | None = None,
    host_catalog: str | os.PathLike | None = None,
) -> dict:
    """Return selectable, bounded facts for the authorized owner's projects."""
    project_list = list(projects)
    result = {
        "executors": _executor_options(),
        "models": [],
        "tools": _tool_options(),
        "skills": _skills(skills),
        "projects": _project_options(project_list, project_paths or {}),
    }
    snapshot = (
        host_catalog or os.environ.get("KB_RD_HOST_CATALOG") or "/etc/devpilot/rd-catalog.json"
    )
    _merge_host_options(result, project_list, _host_catalog(snapshot))
    return result
