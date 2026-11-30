"""HTTPS endpoints for administrator-configured OpenAI-compatible services."""

import ipaddress
import re
import socket
from urllib.parse import urlsplit, urlunsplit


def normalize_base(value):
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(c) < 33 or ord(c) > 126 for c in value)
    ):
        raise ValueError("请输入有效的 HTTPS API 地址")
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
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
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        if not re.fullmatch(r"[a-z0-9.-]+", host) or ".." in host or not host.strip("."):
            raise ValueError("无效主机")
        try:
            ipaddress.ip_address(host)
            raise ValueError("请使用公网域名")
        except ValueError as exc:
            if str(exc) == "请使用公网域名":
                raise
        authority = host + ((":" + str(parsed.port)) if parsed.port and parsed.port != 443 else "")
        return urlunsplit(("https", authority, parsed.path.rstrip("/"), "", ""))
    except (ValueError, UnicodeError):
        raise ValueError("API 地址必须是公网 HTTPS 域名，不含账号、查询参数或片段") from None


def pinned_endpoint(base, suffix):
    """Resolve once and connect to a public IP with TLS SNI and Host fixed to the configured domain."""
    parsed = urlsplit(normalize_base(base))
    host = parsed.hostname
    port = parsed.port or 443
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = {ipaddress.ip_address(row[4][0]) for row in addresses}
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError("API 地址必须解析到公网")
        ip = sorted(ips, key=lambda x: (x.version, str(x)))[0]
    except (socket.gaierror, ValueError):
        raise ValueError("API 地址无法解析到公网，请检查域名") from None
    authority = ("[" + str(ip) + "]" if ip.version == 6 else str(ip)) + (
        (":" + str(port)) if port != 443 else ""
    )
    host_header = host + ((":" + str(port)) if port != 443 else "")
    return urlunsplit(("https", authority, parsed.path + "/" + suffix, "", "")), host_header, host
