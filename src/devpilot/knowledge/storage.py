"""Root-managed company repository registry; never supplied by web clients."""

import json
import os
import re
import stat
from pathlib import Path

from devpilot.config import legacy_company, setting, storage_file

DEFAULT = legacy_company()


def _repository_path(value):
    if not isinstance(value, str) or not value or len(value) > 240 or "\0" in value:
        raise ValueError("Invalid repository root")
    if any(ord(c) < 32 for c in value) or ".." in Path(value).parts:
        raise ValueError("Invalid repository root")
    posix = value.startswith("/")
    windows = re.match(r"^[A-Za-z]:[\/]", value) is not None
    if not (posix or windows):
        raise ValueError("Repository root must be absolute")
    return value


def repositories():
    path = Path(storage_file())
    if not path.exists():
        return {
            DEFAULT: {
                "repo": setting("COMPANY_REPOSITORY", "/opt/devpilot/knowledge-base"),
                "schedule": "03:00",
            }
        }
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_size > 65536
            or info.st_mode & 0o022
        ):
            raise ValueError("Invalid company storage registry")
        if str(path) == "/etc/devpilot-storage.json" and info.st_uid != 0:
            raise ValueError("Storage registry must be root-owned")
        data = json.load(stream)
    from devpilot.knowledge.tenants import segment

    if not isinstance(data, dict) or not data or len(data) > 20:
        raise ValueError("Invalid repository registry")
    for name, row in data.items():
        segment(name)
        if not isinstance(row, dict) or set(row) - {"repo", "schedule"}:
            raise ValueError("Invalid repository registry entry")
        _repository_path(row.get("repo"))
        schedule = row.get("schedule", "")
        if (
            not isinstance(schedule, str)
            or len(schedule) > 40
            or any(ord(c) < 32 for c in schedule)
        ):
            raise ValueError("Invalid repository schedule")
    return data
