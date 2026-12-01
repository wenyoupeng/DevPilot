"""Loopback-only endpoint for the co-located magpie inference gateway."""

import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit


def normalize_base(value):
    """Accept http/https loopback gateway roots; strip a trailing /v1 so paths never double."""
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        raise ValueError("请输入有效的 Magpie 网关地址")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
            or not re.fullmatch(r"/[A-Za-z0-9._~/-]*|", parsed.path)
            or any(part in (".", "..") for part in parsed.path.split("/"))
        ):
            raise ValueError("无效地址")
        host = parsed.hostname.lower()
        if host != "localhost":
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                raise ValueError("loopback only") from None
            if not ip.is_loopback:
                raise ValueError("loopback only")
        authority = ("[" + host + "]" if ":" in host else host) + (
            (":" + str(parsed.port)) if parsed.port else ""
        )
        path = parsed.path.rstrip("/")
        while path.endswith("/v1"):
            path = path[:-3].rstrip("/")
        return urlunsplit((parsed.scheme, authority, path, "", ""))
    except ValueError as error:
        if str(error) == "loopback only":
            raise ValueError(
                "Magpie 网关只允许本机回环地址（127.0.0.0/8、::1 或 localhost）"
            ) from None
        raise ValueError(
            "Magpie 网关地址必须是 http/https 回环地址，不含账号、查询参数或片段"
        ) from None
