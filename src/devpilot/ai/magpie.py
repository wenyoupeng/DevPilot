"""Loopback-or-service-name endpoint for the co-located inference gateway.

信任边界推导：裸机时代网关无鉴权、明文 HTTP，回环即信任边界；
容器化部署中 compose 内网是内核强制隔离的等价边界。单标签主机名
（无点，如 `llm-gateway`）无法被公网 DNS 解析，只会命中 docker DNS
或本地解析，因此它精确表达了"容器内网服务"这一意图；而带点的域名
与私有 IP 仍被拒绝——192.168.x 可能是局域网任何设备，越出了内核
强制边界。网关引入鉴权后该约束是纵深防御而非唯一防线。
"""

import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

_SERVICE_NAME = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")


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
        if host != "localhost" and not _SERVICE_NAME.fullmatch(host):
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                raise ValueError("loopback only") from None
            if not ip.is_loopback:
                raise ValueError("loopback only")
        elif host != "localhost" and _SERVICE_NAME.fullmatch(host):
            # 数字单标签（如 "10"）是合法的 IPv4 简写形式，不能当服务名放过
            try:
                ip = ipaddress.ip_address(host)
            except ValueError:
                ip = None
            if ip is not None and not ip.is_loopback:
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
                "Magpie 网关只允许回环地址（127.0.0.0/8、::1、localhost）或容器内网服务名（无点单标签）"
            ) from None
        raise ValueError(
            "Magpie 网关地址必须是 http/https 回环地址，不含账号、查询参数或片段"
        ) from None
