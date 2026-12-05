"""Authenticated Gitee webhook ingestion for pull-request reconciliation triggers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import stat
import time
import urllib.parse
from pathlib import Path
from typing import Any

from devpilot.config import data_path, personal_company

from .pull_requests import PullRequestEventStore
from .storage import RdStore

_MAX_CLOCK_SKEW_MS = 60 * 60 * 1000


class WebhookNotConfigured(LookupError):
    """The deployment has not enabled signed Gitee PR webhooks."""


class WebhookUnauthorized(PermissionError):
    """The webhook authentication evidence is missing, stale or invalid."""


def _runtime_config() -> Path:
    return Path(
        data_path(
            "RD_RUNTIME_CONFIG",
            "/var/lib/devpilot/rd-runtime/runtime-config.json",
            "/var/lib/kb-rd/runtime-config.json",
        )
    )


def _webhook_secret() -> str:
    try:
        config = json.loads(_runtime_config().read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise WebhookNotConfigured("webhook runtime config unavailable") from error
    value = config.get("pull_request_webhook_secret_file")
    if not isinstance(value, str) or not value:
        raise WebhookNotConfigured("webhook secret file not configured")
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or path.is_symlink():
        raise WebhookNotConfigured("webhook secret file invalid")
    info = path.stat()
    if stat.S_IMODE(info.st_mode) & 0o077 or info.st_uid != os.getuid():
        raise WebhookNotConfigured("webhook secret file permissions invalid")
    secret = path.read_text(encoding="utf-8").strip()
    if not 8 <= len(secret) <= 256 or any(char.isspace() for char in secret):
        raise WebhookNotConfigured("webhook secret format invalid")
    return secret


def _signature(secret: str, timestamp: str) -> str:
    signed = (timestamp + "\n" + secret).encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _verify_headers(headers, secret: str) -> tuple[str, str]:
    timestamp = headers.get("x-gitee-timestamp", "")
    token = headers.get("x-gitee-token", "")
    event = headers.get("x-gitee-event", "")
    if not timestamp.isascii() or not timestamp.isdigit():
        raise WebhookUnauthorized("webhook timestamp missing")
    age = abs(int(time.time() * 1000) - int(timestamp))
    if age > _MAX_CLOCK_SKEW_MS:
        raise WebhookUnauthorized("webhook timestamp stale")
    expected = _signature(secret, timestamp)
    encoded = urllib.parse.quote_plus(expected)
    if not any(hmac.compare_digest(token, candidate) for candidate in (encoded, expected)):
        raise WebhookUnauthorized("webhook signature invalid")
    if event != "Merge Request Hook":
        raise ValueError("只接受 Gitee Merge Request Hook")
    return timestamp, event


def _payload_fields(payload: Any) -> tuple[str, str, str]:
    if not isinstance(payload, dict) or payload.get("hook_name") != "merge_request_hooks":
        raise ValueError("Webhook payload 类型无效")
    pull_request = payload.get("pull_request")
    if not isinstance(pull_request, dict):
        raise ValueError("Webhook 缺少 PR 内容")
    number = str(pull_request.get("number") or "")
    if not number.isascii() or not number.isdigit() or int(number) < 1:
        raise ValueError("Webhook PR 编号无效")
    repository = payload.get("repository") or payload.get("project") or {}
    if not isinstance(repository, dict):
        repository = {}
    repo = str(
        repository.get("path_with_namespace")
        or repository.get("full_name")
        or repository.get("name_with_namespace")
        or pull_request.get("html_url")
        or ""
    )
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return repo[:512], number, digest


def ingest_gitee_pull_request(auth_store, headers, payload: Any) -> dict[str, Any]:
    """Verify and durably record a PR event; never trust payload state as truth."""
    secret = _webhook_secret()
    timestamp, event = _verify_headers(headers, secret)
    repository, number, digest = _payload_fields(payload)
    root = Path(os.environ.get("KB_RD_ROOT") or auth_store.path.parent / "rd")
    events = PullRequestEventStore(RdStore(Path(root)))
    inserted = events.record(
        personal_company(),
        "gitee",
        event + ":" + timestamp,
        repository,
        number,
        digest,
    )
    return {"accepted": True, "duplicate": not inserted}
