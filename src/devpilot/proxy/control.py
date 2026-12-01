"""Privileged-by-identity local Mihomo bridge; the web service never reads proxy credentials."""

import concurrent.futures
import contextlib
import http.server
import ipaddress
import json
import logging
import os
import socket
import socketserver
import struct
import subprocess
import tempfile
import threading
import time
import typing
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import yaml

from devpilot.config import setting

_log = logging.getLogger(__name__)

CONFIG_DIR = Path(
    os.environ.get(
        "DEVPILOT_PROXY_DIR", os.environ.get("WEN_PROXY_DIR", str(Path.home() / ".config/mihomo"))
    )
)
CONFIG = CONFIG_DIR / "config.yaml"
EXTRA = CONFIG_DIR / "devpilot-extra-proxies.yaml"
URLFILE = CONFIG_DIR / "devpilot-extra-subscription"
LEGACY_EXTRA_NAME = "wen-extra-proxies.yaml"
LEGACY_URLFILE_NAME = "wen-extra-subscription"
GROUP = "DEVPILOT-SELECT"
PROVIDER = "devpilot-extra"
LEGACY_GROUP = "WEN-SELECT"
LEGACY_PROVIDER = "wen-extra"
PREFIX = "新订阅 | "
SOCKET = "/run/devpilot-proxy-control/control.sock"
TEST_URL = "https://www.gstatic.com/generate_204"
lock = threading.RLock()
measure_lock = threading.Lock()
measurement = {"running": False, "done": 0, "total": 0, "updated": 0}


def _read_config():
    if CONFIG.is_symlink() or not CONFIG.is_file():
        raise ValueError("代理配置不可用")
    data = yaml.safe_load(CONFIG.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("代理配置无效")
    return data


def _controller(method, path, body=None, timeout=10):
    config = _read_config()
    host = config.get("external-controller", "")
    secret = config.get("secret", "")
    if (
        not isinstance(host, str)
        or not host.startswith("127.0.0.1:")
        or not isinstance(secret, str)
        or not secret
    ):
        raise ValueError("代理控制服务不可用")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client:
        response = client.request(
            method,
            "http://" + host + path,
            headers={"Authorization": "Bearer " + secret},
            json=body,
        )
        response.raise_for_status()
        return response.json() if response.content else {}


def _fetch(url):
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or ord(c) > 126 for c in url):
        raise ValueError("订阅地址格式无效")
    try:
        u = urlsplit(url)
        if (
            u.scheme != "https"
            or not u.hostname
            or u.username is not None
            or u.password is not None
            or u.fragment
        ):
            raise ValueError()
        host = u.hostname.encode("idna").decode("ascii")
        port = u.port or 443
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = {ipaddress.ip_address(row[4][0]) for row in records}
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise ValueError()
        ip = sorted(ips, key=lambda x: (x.version, str(x)))[0]
        netloc = ("[" + str(ip) + "]" if ip.version == 6 else str(ip)) + (
            (":" + str(port)) if port != 443 else ""
        )
        target = urlunsplit(("https", netloc, u.path or "/", u.query, ""))
        authority = host + ((":" + str(port)) if port != 443 else "")
        with (
            httpx.Client(
                trust_env=False, follow_redirects=False, timeout=httpx.Timeout(20, connect=10)
            ) as client,
            client.stream(
                "GET",
                target,
                headers={"Host": authority, "User-Agent": "clash.meta"},
                extensions={"sni_hostname": host},
            ) as response,
        ):
            if response.status_code != 200:
                raise ValueError()
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError()
        content = yaml.safe_load(bytes(raw))
        nodes = content.get("proxies") if isinstance(content, dict) else None
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 1000:
            raise ValueError()
        names = set()
        for node in nodes:
            if (
                not isinstance(node, dict)
                or not isinstance(node.get("name"), str)
                or not 1 <= len(node["name"]) <= 160
                or node["name"] in names
                or any(ord(c) < 32 for c in node["name"])
            ):
                raise ValueError()
            names.add(node["name"])
        return bytes(raw), len(nodes)
    except (
        ValueError,
        UnicodeError,
        TypeError,
        KeyError,
        socket.gaierror,
        httpx.HTTPError,
        yaml.YAMLError,
    ):
        raise ValueError("订阅读取失败，请检查地址、网络和订阅格式") from None


def _write(path, data):
    if path.is_symlink():
        raise ValueError("代理文件路径无效")
    fd, name = tempfile.mkstemp(prefix=".devpilot-proxy-", dir=CONFIG_DIR)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        else:
            os.chmod(name, 0o600)
        with os.fdopen(fd, "wb") as out:
            fd = -1
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        if fd >= 0:
            os.close(fd)
        if os.path.exists(name):
            os.unlink(name)


def _restore(path, old):
    if old is None:
        if path.exists():
            path.unlink()
    else:
        _write(path, old)


def _legacy_extra():
    return CONFIG_DIR / LEGACY_EXTRA_NAME


def _legacy_urlfile():
    return CONFIG_DIR / LEGACY_URLFILE_NAME


def _recovery_files(prefix):
    return (
        CONFIG_DIR / ("." + prefix + "-update-pending"),
        CONFIG_DIR / ("." + prefix + "-rollback-config"),
        CONFIG_DIR / ("." + prefix + "-rollback-extra"),
        CONFIG_DIR / ("." + prefix + "-rollback-url"),
    )


def recover_pending():
    """Restore an interrupted update before accepting new operations."""
    new_set = _recovery_files("devpilot")
    legacy_set = _recovery_files("wen")
    if new_set[0].exists():
        MARKER, BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL = new_set
        extra, urlfile = EXTRA, URLFILE
    elif legacy_set[0].exists():
        MARKER, BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL = legacy_set
        extra, urlfile = _legacy_extra(), _legacy_urlfile()
    else:
        return
    if MARKER.is_symlink() or any(
        p.is_symlink() for p in (BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL)
    ):
        raise ValueError("代理恢复文件无效")
    try:
        record = json.loads(MARKER.read_text(encoding="utf-8"))
        if set(record) != {"extra", "url"} or any(type(v) is not bool for v in record.values()):
            raise ValueError()
        old_config = BACKUP_CONFIG.read_bytes()
        old_extra = BACKUP_EXTRA.read_bytes() if record["extra"] else None
        old_url = BACKUP_URL.read_bytes() if record["url"] else None
        _restore(extra, old_extra)
        _restore(CONFIG, old_config)
        _restore(urlfile, old_url)
        _controller("PUT", "/configs?force=true", {"path": str(CONFIG)}, timeout=30)
        MARKER.unlink()
        for p in (BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL):
            p.unlink(missing_ok=True)
    except Exception:
        raise ValueError("代理配置恢复未完成，请检查代理服务") from None


def _write_provider_config(providers, groups):
    providers.pop(LEGACY_PROVIDER, None)
    providers[PROVIDER] = {
        "type": "file",
        "path": str(EXTRA),
        "override": {"additional-prefix": PREFIX},
        "health-check": {
            "enable": True,
            "url": TEST_URL,
            "interval": 300,
            "timeout": 5000,
            "lazy": False,
        },
    }
    groups[:] = [
        g for g in groups if not isinstance(g, dict) or g.get("name") not in {GROUP, LEGACY_GROUP}
    ]
    groups.insert(
        0,
        {
            "name": GROUP,
            "type": "select",
            "proxies": ["PREFERRED"],
            "use": ["subscription", PROVIDER],
        },
    )


def _validate_candidate_config(config, raw):
    with tempfile.TemporaryDirectory(prefix=".devpilot-proxy-check-", dir=CONFIG_DIR) as folder:
        candidate_provider = Path(folder) / "provider.yaml"
        candidate_provider.write_bytes(raw)
        candidate_provider.chmod(0o600)
        config["proxy-providers"][PROVIDER]["path"] = str(candidate_provider)
        candidate = Path(folder) / "config.yaml"
        candidate.write_text(
            yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        candidate.chmod(0o600)
        try:
            check = subprocess.run(
                [
                    str(Path.home() / ".local/bin/mihomo"),
                    "-t",
                    "-d",
                    str(CONFIG_DIR),
                    "-f",
                    str(candidate),
                ],
                capture_output=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("代理配置验证失败，原配置未更改") from None
        if check.returncode:
            raise ValueError("订阅与代理配置不兼容，原配置未更改")


def _read_subscription_url(legacy_urlfile):
    source = URLFILE if URLFILE.is_file() else legacy_urlfile
    if source.is_symlink() or not source.is_file():
        raise ValueError("尚未配置新订阅")
    return source.read_text(encoding="utf-8")


def install_subscription(url=None):
    with lock:
        recover_pending()
        legacy_urlfile = _legacy_urlfile()
        if url is None:
            url = _read_subscription_url(legacy_urlfile)
        raw, count = _fetch(url)
        config = _read_config()
        providers = config.setdefault("proxy-providers", {})
        groups = config.setdefault("proxy-groups", [])
        if (
            not isinstance(providers, dict)
            or not isinstance(groups, list)
            or "subscription" not in providers
        ):
            raise ValueError("现有代理配置不兼容")
        configured = URLFILE.exists() or legacy_urlfile.exists()
        if PROVIDER in providers and not configured:
            raise ValueError("代理来源名称冲突")
        if any(isinstance(g, dict) and g.get("name") == GROUP for g in groups) and not configured:
            raise ValueError("代理线路名称冲突")
        _write_provider_config(providers, groups)
        rules = config.get("rules")
        if not isinstance(rules, list) or not any(
            x in ("MATCH,PREFERRED", "MATCH," + GROUP, "MATCH," + LEGACY_GROUP) for x in rules
        ):
            raise ValueError("现有代理规则不兼容")
        config["rules"] = [
            "MATCH," + GROUP
            if x in ("MATCH,PREFERRED", "MATCH," + GROUP, "MATCH," + LEGACY_GROUP)
            else x
            for x in rules
        ]
        config.setdefault("profile", {})["store-selected"] = True
        old_config = CONFIG.read_bytes()
        old_extra = EXTRA.read_bytes() if EXTRA.is_file() and not EXTRA.is_symlink() else None
        old_url = URLFILE.read_bytes() if URLFILE.is_file() and not URLFILE.is_symlink() else None
        MARKER, BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL = _recovery_files("devpilot")
        if EXTRA.is_symlink() or URLFILE.is_symlink():
            raise ValueError("代理文件路径无效")
        data = yaml.safe_dump(config, allow_unicode=True, sort_keys=False).encode("utf-8")
        # Validate candidate files before replacing the running service's configuration.
        _validate_candidate_config(config, raw)
        _write(BACKUP_CONFIG, old_config)
        if old_extra is not None:
            _write(BACKUP_EXTRA, old_extra)
        if old_url is not None:
            _write(BACKUP_URL, old_url)
        _write(
            MARKER,
            json.dumps({"extra": old_extra is not None, "url": old_url is not None}).encode(),
        )
        try:
            _write(EXTRA, raw)
            _write(CONFIG, data)
            _controller("PUT", "/configs?force=true", {"path": str(CONFIG)}, timeout=30)
            selector = (_controller("GET", "/proxies").get("proxies", {}) or {}).get(GROUP, {})
            current = selector.get("now")
            choices = selector.get("all") or []
            if choices and current not in choices:
                _controller("PUT", "/proxies/" + quote(GROUP, safe=""), {"name": "PREFERRED"})
            _write(URLFILE, url.encode("utf-8"))
        except Exception:
            recover_pending()
            raise ValueError("订阅未能应用，已恢复原配置；请检查代理状态") from None
        MARKER.unlink()
        for p in (BACKUP_CONFIG, BACKUP_EXTRA, BACKUP_URL):
            p.unlink(missing_ok=True)
        return {"ok": True, "count": count}


def status():
    with lock:
        providers = _controller("GET", "/providers/proxies").get("providers", {})
        proxies = _controller("GET", "/proxies").get("proxies", {})
        result = []
        extra_provider = (
            PROVIDER
            if PROVIDER in providers or LEGACY_PROVIDER not in providers
            else LEGACY_PROVIDER
        )
        for provider, label in [("subscription", "原订阅"), (extra_provider, "新订阅")]:
            for node in (providers.get(provider, {}) or {}).get("proxies", []):
                name = node.get("name")
                history = node.get("history") or []
                if not isinstance(name, str) or not name or len(name) > 200:
                    continue
                last = history[-1] if history and isinstance(history[-1], dict) else {}
                raw_delay = last.get("delay")
                delay = raw_delay if type(raw_delay) is int and 0 < raw_delay <= 60000 else None
                result.append(
                    {
                        "name": name,
                        "source": label,
                        "delay": delay,
                        "failed": type(raw_delay) is int and raw_delay == 0,
                        "checked_at": last.get("time") if last else None,
                    }
                )
        selector = proxies.get(GROUP, proxies.get(LEGACY_GROUP, {})) or {}
        selected = selector.get("now", "PREFERRED")
        active = selected
        visited = set()
        while isinstance(active, str) and active not in visited:
            visited.add(active)
            group = proxies.get(active, {}) or {}
            next_node = group.get("now")
            if not isinstance(next_node, str) or not next_node or next_node == active:
                break
            active = next_node
        with measure_lock:
            progress = dict(measurement)
        return {
            "nodes": result,
            "selected": selected,
            "active": active,
            "configured": URLFILE.is_file(),
            "measure": progress,
            "mode": "manual" if selector.get("now") not in ("", "PREFERRED", None) else "auto",
        }


def select(name):
    with lock:
        proxies = _controller("GET", "/proxies").get("proxies", {}) or {}
        group = GROUP if GROUP in proxies or LEGACY_GROUP not in proxies else LEGACY_GROUP
        selector = proxies.get(group, {})
        if not isinstance(name, str) or name not in (selector.get("all") or []):
            raise ValueError("线路不存在，请刷新列表")
        _controller("PUT", "/proxies/" + quote(group, safe=""), {"name": name})
        return {"ok": True}


def measure():
    with measure_lock:
        if measurement["running"]:
            return {"ok": True, "started": False}
        measurement.update(running=True, done=0, total=0, updated=time.time())

    def run():
        try:
            nodes = status()["nodes"]
            with measure_lock:
                measurement["total"] = len(nodes)

            providers = _controller("GET", "/providers/proxies").get("providers", {})
            extra_provider = (
                PROVIDER
                if PROVIDER in providers or LEGACY_PROVIDER not in providers
                else LEGACY_PROVIDER
            )

            def one(node):
                provider = "subscription" if node["source"] == "原订阅" else extra_provider
                path = (
                    "/providers/proxies/"
                    + quote(provider, safe="")
                    + "/"
                    + quote(node["name"], safe="")
                    + "/healthcheck?url="
                    + quote(TEST_URL, safe="")
                    + "&timeout=5000"
                )
                with contextlib.suppress(Exception):
                    _controller("GET", path, timeout=8)
                with measure_lock:
                    measurement["done"] += 1
                    measurement["updated"] = time.time()

            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(one, nodes))
        except Exception:
            _log.exception("代理节点测量失败")
        finally:
            with measure_lock:
                measurement["running"] = False
                measurement["updated"] = time.time()

    threading.Thread(target=run, daemon=True).start()
    return {"ok": True, "started": True}


def peer_allowed(conn):
    import pwd

    _, uid, _ = struct.unpack(
        "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    )
    return uid in (0, pwd.getpwnam(setting("SERVICE_USER", "devpilot")).pw_uid)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            if not peer_allowed(self.connection):
                self.send_error(403)
                return
            length = int(self.headers.get("content-length", "0"))
            if not 0 <= length <= 4096:
                raise ValueError("请求过大")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("请求无效")
            if self.path == "/status":
                result = status()
            elif self.path == "/subscription":
                result = install_subscription(body.get("url"))
            elif self.path == "/refresh":
                result = install_subscription()
            elif self.path == "/select":
                result = select(body.get("name"))
            elif self.path == "/measure":
                result = measure()
            else:
                raise ValueError("操作不存在")
            code = 200
        except ValueError as error:
            result = {"error": str(error)}
            code = 400
        except Exception:
            result = {"error": "代理服务暂时不可用，请稍后重试"}
            code = 503
        raw = json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if typing.TYPE_CHECKING:
    ServerBase = socketserver.TCPServer
else:
    ServerBase = getattr(socketserver, "UnixStreamServer", socketserver.TCPServer)


class Server(socketserver.ThreadingMixIn, ServerBase):
    daemon_threads = True


def main():
    with lock:
        recover_pending()
    server = Server(SOCKET, Handler, bind_and_activate=False)
    server.socket = socket.fromfd(3, socket.AF_UNIX, socket.SOCK_STREAM)
    server.serve_forever()


if __name__ == "__main__":
    main()
