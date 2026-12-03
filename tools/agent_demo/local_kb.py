"""Windows 可运行的只读 Knowledge 兼容层，仅供本目录的固定演示夹具使用。

生产 Knowledge 依赖 dir_fd / O_NOFOLLOW 等 POSIX IO，Windows 没有这些接口。
本 shim 保持相同的外部契约：parts() 路径校验、visible() 项目范围控制、
read() 输出结构，以及由 retrieval.retrieve 提供的真实 FTS5 词法检索。
只实现演示所需的只读接口；写接口与加锁不在此实现。
"""

import os
import sys
from pathlib import Path

if os.name != "posix":  # knowledge.core 在模块级 import fcntl
    import types

    if "fcntl" not in sys.modules:
        fcntl = types.ModuleType("fcntl")
        for name, value in {
            "LOCK_EX": 0,
            "LOCK_NB": 0,
            "LOCK_UN": 0,
            "flock": lambda *a, **k: None,
        }.items():
            setattr(fcntl, name, value)
        sys.modules["fcntl"] = fcntl

from devpilot.knowledge.core import MAX_BYTES, Knowledge, parts


class LocalKnowledge(Knowledge):
    """Plain-pathlib read of a fixed demo root; same checks and return shapes."""

    def __init__(self, root, state, allowed_projects=None, shared_read=True):
        super().__init__(
            root,
            state,
            enforce_quota=False,
            allowed_projects=allowed_projects,
            shared_read=shared_read,
        )
        self.root = Path(root).resolve()

    def _resolve(self, path):
        p = parts(path)
        if not self.visible(path):
            raise ValueError("无权访问此项目文档")
        target = self.root.joinpath(*p).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError("Invalid relative path")
        return target

    def raw(self, path):
        target = self._resolve(path)
        try:
            info = target.stat()
        except FileNotFoundError:
            raise FileNotFoundError(path) from None
        if not target.is_file() or info.st_size > MAX_BYTES:
            raise ValueError("Note is too large or not an ordinary private file")
        data = target.read_bytes()
        data.decode("utf-8-sig")
        return data

    def _notes(self, directory="", depth=0, budget=None, scan_state=None):
        budget = budget if budget is not None else [2000]
        scan_state = scan_state if scan_state is not None else {}
        prefix = directory + "/" if directory else ""
        for file in sorted(self.root.rglob("*.md")):
            rel = file.relative_to(self.root).as_posix()
            if directory and not rel.startswith(prefix):
                continue
            if file.is_symlink():
                continue
            try:
                parts(rel)
            except ValueError:
                continue
            if not self.visible(rel):
                continue
            if budget[0] <= 0:
                scan_state["incomplete"] = True
                return
            budget[0] -= 1
            yield rel
