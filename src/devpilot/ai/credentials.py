"""Encrypted API credentials. Master key stays outside SQLite and job snapshots."""

import os
import stat
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from devpilot.config import data_path


def cipher():
    path = Path(
        data_path(
            "AI_KEY_FILE",
            "/var/lib/devpilot/ai-secrets/master.key",
            "/var/lib/kb-ai-secrets/master.key",
        )
    )
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_size != 44
        or (os.name == "posix" and info.st_mode & 0o027)
    ):
        raise ValueError("AI 凭据主密钥权限或格式无效")
    if os.environ.get("KB_AI_REQUIRE_PINNED") == "1" and info.st_uid != 0:
        raise ValueError("AI 凭据主密钥必须由管理员管理")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        if opened.st_ino != info.st_ino or opened.st_size != 44:
            raise ValueError("AI 凭据主密钥发生变化")
        return Fernet(stream.read(44))


def encrypt(value, minimum=8):
    if (
        not isinstance(value, str)
        or not minimum <= len(value) <= 512
        or any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        raise ValueError(f"API Key 必须为{minimum}–512位可见英文字符，不含空白")
    return cipher().encrypt(value.encode()).decode()


def decrypt(value):
    try:
        return cipher().decrypt(value.encode()).decode()
    except (InvalidToken, UnicodeError):
        raise ValueError("API Key 无法解密，请在模型配置中重新保存") from None
