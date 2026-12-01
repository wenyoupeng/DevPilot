"""Conservative, offline normalization of Git remote identities."""

import re
from urllib.parse import urlsplit


def _parse_url_remote(value):
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in ("https", "ssh") or not parsed.hostname:
            raise ValueError("仅支持 HTTPS 和 SSH Git 地址")
        if parsed.query or parsed.fragment or parsed.password is not None:
            raise ValueError("Git 地址不能包含凭据、查询参数或片段")
        if parsed.scheme.lower() == "https" and parsed.username is not None:
            raise ValueError("HTTPS Git 地址不能包含用户信息")
        host, port, path = parsed.hostname.lower(), parsed.port, parsed.path
        if port == (443 if parsed.scheme.lower() == "https" else 22):
            port = None
    except ValueError:
        raise ValueError("Git 地址格式无效或包含不支持的信息") from None
    return host, port, path


def normalize_git_remote(value):
    """Return (host, port, path), or reject an ambiguous or unsafe remote.

    SSH account names identify transport users, not repositories. HTTPS userinfo
    is rejected so credentials cannot accidentally be retained or logged.
    """
    if not isinstance(value, str) or not value or len(value) > 2048:
        raise ValueError("无效 Git 地址")
    if value != value.strip() or any(ord(c) < 33 or ord(c) == 127 for c in value):
        raise ValueError("Git 地址包含无效字符")
    if re.match(r"^[A-Za-z]:[\\/]", value):
        raise ValueError("不支持本地 Git 路径")
    scp = re.fullmatch(r"(?:([A-Za-z0-9_.-]+)@)?([A-Za-z0-9.-]+):([^?#]+)", value)
    if scp and "://" not in value:
        host, port, path = scp.group(2).lower(), None, scp.group(3)
    else:
        host, port, path = _parse_url_remote(value)
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not path or any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("Git 仓库路径无效")
    if "%" in path or "\\" in path or "@" in host:
        raise ValueError("Git 地址包含不支持的字符")
    return host, port, path
