"""Removed asset entry points must not expose retained backups."""

import os

import httpx
import pytest

from test_admin import ORIGIN, accounts, login
from test_http import service

_IMPORTED_FIXTURES = (accounts, service)


@pytest.fixture(autouse=True)
def portable_flags(monkeypatch):
    if not hasattr(os, "O_NOFOLLOW"):
        monkeypatch.setattr(os, "O_NOFOLLOW", 0, raising=False)


@pytest.mark.asyncio
async def test_removed_persona_routes_and_navigation(accounts):
    app, _, _ = accounts
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.app), base_url=ORIGIN
    ) as client:
        for user in (None, "qa_platform", "qa_admin", "qa_viewer"):
            if user:
                await login(client, user)
            for route in (
                "/api/admin/personas/list",
                "/api/admin/personas/upload",
                "/api/personas/wen-xingxing",
                "/api/personas/wen-xingxing/bot.md",
                "/api/personas/wen-xingxing/session",
                "/personas/wen-xingxing/",
            ):
                for method in ("GET", "POST"):
                    assert (await client.request(method, route)).status_code == 404
        for route in ("/admin/personas.js", "/admin/personas.css", "/admin/persona-bot.js"):
            assert (await client.get(route)).status_code == 404
        html = (await client.get("/admin/")).text
        js = (await client.get("/admin/app.js")).text
        assert 'data-view="personas"' not in html and "personas.js" not in html
        assert "renderPersonas" not in js and "personaMayLeave" not in js
