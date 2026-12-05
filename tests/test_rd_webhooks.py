"""Signed Gitee webhook ingress contract."""

import base64
import hashlib
import hmac
import json
import sqlite3
import time
import urllib.parse

import httpx
import pytest

ORIGIN = "https://demo.example.com"
SECRET = "synthetic-webhook-secret"


def _headers(secret, timestamp=None):
    timestamp = str(timestamp or int(time.time() * 1000))
    signed = (timestamp + "\n" + secret).encode()
    digest = hmac.new(secret.encode(), signed, hashlib.sha256).digest()
    token = urllib.parse.quote_plus(base64.b64encode(digest).decode())
    return {
        "X-Gitee-Token": token,
        "X-Gitee-Timestamp": timestamp,
        "X-Gitee-Event": "Merge Request Hook",
    }


def _payload(number=7):
    return {
        "hook_name": "merge_request_hooks",
        "timestamp": str(int(time.time() * 1000)),
        "pull_request": {
            "number": number,
            "state": "merged",
            "html_url": "https://gitee.com/example/project/pulls/" + str(number),
        },
        "repository": {"path_with_namespace": "example/project"},
    }


def _configure(tmp_path, monkeypatch):
    secret = tmp_path / "gitee-webhook-secret"
    secret.write_text(SECRET, encoding="utf-8")
    secret.chmod(0o600)
    config = tmp_path / "runtime-config.json"
    config.write_text(
        json.dumps({"pull_request_webhook_secret_file": str(secret)}), encoding="utf-8"
    )
    monkeypatch.setenv("KB_RD_RUNTIME_CONFIG", str(config))
    monkeypatch.setenv("KB_RD_ROOT", str(tmp_path / "rd"))


@pytest.mark.asyncio
async def test_signed_gitee_webhook_is_durably_recorded_without_session(
    accounts, tmp_path, monkeypatch
):
    service, _owner, _viewer = accounts
    _configure(tmp_path, monkeypatch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.app), base_url=ORIGIN
    ) as client:
        payload = _payload()
        response = await client.post(
            "/api/webhooks/gitee/pull-request", headers=_headers(SECRET), json=payload
        )
        assert response.status_code == 202
        assert response.json() == {"accepted": True, "duplicate": False}
        duplicate = await client.post(
            "/api/webhooks/gitee/pull-request", headers=_headers(SECRET), json=payload
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["duplicate"] is True

    db_path = tmp_path / "rd" / "rd.sqlite3"
    with sqlite3.connect(db_path) as db:
        rows = db.execute(
            "SELECT provider,event,repository,number,processed,error FROM rd_pull_request_events"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "gitee"
    assert rows[0][1].startswith("Merge Request Hook:")
    assert rows[0][2] == "example/project"
    assert rows[0][3] == "7"
    assert rows[0][4] is None
    assert rows[0][5] == ""


@pytest.mark.asyncio
async def test_gitee_webhook_rejects_bad_signature_and_stale_timestamp(
    accounts, tmp_path, monkeypatch
):
    service, _owner, _viewer = accounts
    _configure(tmp_path, monkeypatch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.app), base_url=ORIGIN
    ) as client:
        bad = await client.post(
            "/api/webhooks/gitee/pull-request",
            headers=dict(_headers(SECRET), **{"X-Gitee-Token": "bad"}),
            json=_payload(),
        )
        assert bad.status_code == 401
        stale = int(time.time() * 1000) - 61 * 60 * 1000
        old = await client.post(
            "/api/webhooks/gitee/pull-request",
            headers=_headers(SECRET, stale),
            json=_payload(),
        )
        assert old.status_code == 401
        wrong_event = await client.post(
            "/api/webhooks/gitee/pull-request",
            headers=dict(_headers(SECRET), **{"X-Gitee-Event": "Push Hook"}),
            json=_payload(),
        )
        assert wrong_event.status_code == 400


@pytest.mark.asyncio
async def test_gitee_webhook_is_closed_when_not_configured(accounts, tmp_path, monkeypatch):
    monkeypatch.setenv("KB_RD_RUNTIME_CONFIG", str(tmp_path / "missing.json"))
    service, _owner, _viewer = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=service.app), base_url=ORIGIN
    ) as client:
        response = await client.post(
            "/api/webhooks/gitee/pull-request", headers=_headers(SECRET), json=_payload()
        )
    assert response.status_code == 404
