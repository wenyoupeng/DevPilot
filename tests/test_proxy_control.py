import json
import os
import socket
from types import SimpleNamespace

import httpx
import pytest
import yaml

from devpilot.proxy import control
from test_admin import ORIGIN, accounts, login
from test_http import service

_IMPORTED_FIXTURES = (accounts, service)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "CONFIG_DIR", tmp_path)
    for attr, name in [
        ("CONFIG", "config.yaml"),
        ("EXTRA", "extra.yaml"),
        ("URLFILE", "subscription-secret"),
    ]:
        monkeypatch.setattr(control, attr, tmp_path / name)
    initial = {
        "external-controller": "127.0.0.1:19090",
        "secret": "synthetic-controller-secret",
        "proxy-providers": {"subscription": {"type": "http", "url": "https://secret.example/old"}},
        "proxy-groups": [{"name": "PREFERRED", "type": "fallback", "proxies": ["AUTO"]}],
        "rules": ["MATCH,PREFERRED"],
    }
    control.CONFIG.write_text(yaml.safe_dump(initial), encoding="utf-8")
    return initial


def test_subscription_preserves_old_and_secrets_are_not_returned(sandbox, monkeypatch):
    nodes = b"proxies:\n  - name: sample-node\n    type: ss\n    server: example.com\n    port: 443\n    cipher: aes-128-gcm\n    password: synthetic-password\n"
    monkeypatch.setattr(control, "_fetch", lambda url: (nodes, 1))
    monkeypatch.setattr(control.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    calls = []
    monkeypatch.setattr(control, "_controller", lambda *a, **k: calls.append(a) or {})
    result = control.install_subscription("https://new.example/private-secret")
    assert result == {"ok": True, "count": 1} and "private-secret" not in json.dumps(result)
    config = yaml.safe_load(control.CONFIG.read_bytes())
    assert config["proxy-providers"]["subscription"] == sandbox["proxy-providers"]["subscription"]
    assert config["rules"] == ["MATCH,DEVPILOT-SELECT"]
    group = config["proxy-groups"][0]
    assert group["proxies"] == ["PREFERRED"] and group["use"] == ["subscription", "devpilot-extra"]
    if os.name == "posix":
        assert control.URLFILE.stat().st_mode & 0o077 == 0
    assert control.URLFILE.read_text() == "https://new.example/private-secret"
    assert calls[0][0:2] == ("PUT", "/configs?force=true")


def test_failure_rolls_back_all_files(sandbox, monkeypatch):
    original = control.CONFIG.read_bytes()
    monkeypatch.setattr(control, "_fetch", lambda url: (b"proxies: []", 1))
    monkeypatch.setattr(control.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(control, "_controller", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    with pytest.raises(ValueError):
        control.install_subscription("https://new.example/secret")
    assert (
        control.CONFIG.read_bytes() == original
        and not control.EXTRA.exists()
        and not control.URLFILE.exists()
    )


def test_invalid_config_never_replaces_production(sandbox, monkeypatch):
    original = control.CONFIG.read_bytes()
    monkeypatch.setattr(control, "_fetch", lambda url: (b"proxies: []", 1))
    monkeypatch.setattr(control.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))
    with pytest.raises(ValueError):
        control.install_subscription("https://new.example/secret")
    assert control.CONFIG.read_bytes() == original and not control.EXTRA.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_interrupted_update_recovers_original_configuration(sandbox, monkeypatch, legacy):
    original = control.CONFIG.read_bytes()
    root = control.CONFIG_DIR
    prefix = "wen" if legacy else "devpilot"
    extra = root / "wen-extra-proxies.yaml" if legacy else control.EXTRA
    (root / ("." + prefix + "-rollback-config")).write_bytes(original)
    (root / ("." + prefix + "-update-pending")).write_text(
        json.dumps({"extra": False, "url": False})
    )
    control.CONFIG.write_bytes(b"partially updated")
    extra.write_bytes(b"new nodes")
    calls = []
    monkeypatch.setattr(control, "_controller", lambda *a, **k: calls.append(a) or {})
    control.recover_pending()
    assert control.CONFIG.read_bytes() == original and not extra.exists()
    assert not (root / ("." + prefix + "-update-pending")).exists() and calls[0][0:2] == (
        "PUT",
        "/configs?force=true",
    )


def test_legacy_mihomo_entries_migrate_to_devpilot_names(sandbox, monkeypatch):
    config = yaml.safe_load(control.CONFIG.read_bytes())
    config["proxy-providers"]["wen-extra"] = {
        "type": "file",
        "path": str(control.CONFIG_DIR / "wen-extra-proxies.yaml"),
    }
    config["proxy-groups"].insert(
        0, {"name": "WEN-SELECT", "type": "select", "proxies": ["PREFERRED"], "use": ["wen-extra"]}
    )
    config["rules"] = ["MATCH,WEN-SELECT"]
    control.CONFIG.write_text(yaml.safe_dump(config), encoding="utf-8")
    (control.CONFIG_DIR / "wen-extra-subscription").write_text(
        "https://new.example/private-secret", encoding="utf-8"
    )
    monkeypatch.setattr(
        control, "_fetch", lambda url: (b"proxies:\n  - name: node\n    type: ss\n", 1)
    )
    monkeypatch.setattr(control.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(control, "_controller", lambda *a, **k: {})
    result = control.install_subscription()
    assert result == {"ok": True, "count": 1}
    migrated = yaml.safe_load(control.CONFIG.read_bytes())
    assert "wen-extra" not in migrated["proxy-providers"]
    assert "devpilot-extra" in migrated["proxy-providers"]
    assert all(group.get("name") != "WEN-SELECT" for group in migrated["proxy-groups"])
    assert migrated["proxy-groups"][0]["name"] == "DEVPILOT-SELECT"
    assert migrated["rules"] == ["MATCH,DEVPILOT-SELECT"]


def test_private_subscription_destination_rejected(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError):
        control._fetch("https://private.example/sub?token=secret")


def test_socket_requires_web_service_identity(monkeypatch):
    pwd = pytest.importorskip("pwd")
    import struct

    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=1234))

    class Peer:
        def __init__(self, uid):
            self.uid = uid

        def getsockopt(self, *args):
            return struct.pack("3i", 99, self.uid, 99)

    assert control.peer_allowed(Peer(1234)) and control.peer_allowed(Peer(0))
    assert not control.peer_allowed(Peer(4321))


def test_fetch_parses_bounded_subscription_without_leaking_url(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    original = httpx.Client

    def respond(request):
        assert (
            request.headers["host"] == "sub.example"
            and request.extensions["sni_hostname"] == "sub.example"
        )
        return httpx.Response(200, content=b"proxies:\n  - name: node\n    type: ss\n")

    monkeypatch.setattr(
        control.httpx,
        "Client",
        lambda **kw: original(**dict(kw, transport=httpx.MockTransport(respond))),
    )
    data, count = control._fetch("https://sub.example/private-secret")
    assert count == 1 and data.startswith(b"proxies:")


def test_status_exposes_only_node_metadata(sandbox, monkeypatch):
    def controller(method, path, *args, **kwargs):
        if path == "/providers/proxies":
            return {
                "providers": {
                    "subscription": {
                        "url": "secret",
                        "proxies": [
                            {
                                "name": "node",
                                "password": "secret",
                                "history": [{"time": "now", "delay": 35}],
                            }
                        ],
                    }
                }
            }
        return {
            "proxies": {
                "DEVPILOT-SELECT": {"now": "PREFERRED", "all": ["node", "PREFERRED"]},
                "PREFERRED": {"now": "AUTO"},
                "AUTO": {"now": "node"},
            }
        }

    monkeypatch.setattr(control, "_controller", controller)
    state = control.status()
    assert state["nodes"] == [
        {"name": "node", "source": "原订阅", "delay": 35, "failed": False, "checked_at": "now"}
    ]
    assert state["selected"] == "PREFERRED" and state["active"] == "node"
    assert "secret" not in json.dumps(state)
    with pytest.raises(ValueError):
        control.select("unlisted")


def test_failed_latency_is_not_reported_as_unmeasured(sandbox, monkeypatch):
    def controller(method, path, *args, **kwargs):
        if path == "/providers/proxies":
            return {
                "providers": {
                    "subscription": {
                        "proxies": [{"name": "node", "history": [{"time": "now", "delay": 0}]}]
                    }
                }
            }
        return {"proxies": {}}

    monkeypatch.setattr(control, "_controller", controller)
    node = control.status()["nodes"][0]
    assert node["delay"] is None and node["failed"] and node["checked_at"] == "now"


def test_measure_uses_provider_healthcheck(monkeypatch):
    import time

    paths = []
    monkeypatch.setattr(
        control, "status", lambda: {"nodes": [{"name": "新订阅 | node", "source": "新订阅"}]}
    )
    monkeypatch.setattr(control, "_controller", lambda method, path, **kw: paths.append(path) or {})
    with control.measure_lock:
        control.measurement.update(running=False, done=0, total=0, updated=0)
    control.measure()
    for _ in range(100):
        with control.measure_lock:
            running = control.measurement["running"]
        if not running:
            break
        time.sleep(0.01)
    healthchecks = [p for p in paths if "/healthcheck?" in p]
    assert (
        not running
        and len(healthchecks) == 1
        and healthchecks[0].startswith("/providers/proxies/devpilot-extra/")
    )


@pytest.mark.asyncio
async def test_proxy_admin_access(accounts, monkeypatch):
    server, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        headers = {"Origin": ORIGIN}
        for username in ("qa_viewer", "qa_admin"):
            signed = await login(client, username)
            headers["X-CSRF-Token"] = signed.json()["csrf"]
            for action in ("status", "select", "subscription", "measure"):
                r = await client.post("/api/admin/proxy/" + action, headers=headers, json={})
                assert r.status_code == 403
        signed = await login(client, "qa_platform")
        headers["X-CSRF-Token"] = signed.json()["csrf"]
        from devpilot.api import proxy

        monkeypatch.setattr(
            proxy,
            "proxy_api",
            lambda action, body: __import__(
                "starlette.responses", fromlist=["JSONResponse"]
            ).JSONResponse({"ok": True}),
        )
        r = await client.post("/api/admin/proxy/status", headers=headers, json={})
        assert r.status_code == 200 and r.json()["ok"]
