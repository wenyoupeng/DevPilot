import os

import httpx
import pytest

from test_admin import ORIGIN, login

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX knowledge runtime")


@pytest.mark.asyncio
async def test_company_owner_manages_only_own_projects(accounts):
    s, _, _ = accounts
    s.store.configure_company("qa_platform", "Other", {"other": "Other"})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        response = await login(c)
        headers = {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf"]}
        data = {
            "name": "acme-travel",
            "projects": {"repo": "Demo"},
            "git_aliases": {"Demo": ["https://example.com/team/repo.git"]},
        }
        assert (await c.post("/api/admin/companies", headers=headers, json=data)).status_code == 200
        assert (await c.get("/api/admin/git-projects?name=acme-travel")).json()["aliases"] == data[
            "git_aliases"
        ]
        result = s.store.resolve_git_project(
            "qa_admin", "acme-travel", "git@example.com:team/repo.git"
        )
        assert result["status"] == "matched"
        assert (await c.get("/api/admin/git-projects?name=Other")).status_code == 403
        for name in ("Other", "NewCompany"):
            denied = await c.post(
                "/api/admin/companies", headers=headers, json=dict(data, name=name)
            )
            assert denied.status_code == 403
        assert (
            await c.post(
                "/api/admin/git-projects", headers=headers, json={"name": "Other", "aliases": {}}
            )
        ).status_code == 403
        assert s.store.company("qa_admin", "acme-travel")["projects"] == {"repo": "Demo"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        response = await login(c, "qa_viewer")
        headers = {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf"]}
        assert (await c.post("/api/admin/companies", headers=headers, json=data)).status_code == 403
        assert (await c.get("/api/admin/git-projects?name=acme-travel")).status_code == 403
    with pytest.raises(ValueError):
        s.store.configure_git_aliases("qa_viewer", "acme-travel", {})
    with pytest.raises(ValueError):
        s.store.configure_company("qa_admin", "Other", {})
    assert s.store.git_project_aliases("acme-travel") == data["git_aliases"]
