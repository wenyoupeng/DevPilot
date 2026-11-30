"""Key-bound companies stay isolated through HTTP, queue, import and mirror reads."""

import hashlib
import json
import os

import httpx
import pytest

from devpilot.knowledge import reviews
from devpilot.knowledge.export import run as import_mirror
from test_admin import ORIGIN
from test_http import headers

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX knowledge runtime")


@pytest.mark.asyncio
async def test_two_company_keys_complete_isolated_pipeline(accounts, tmp_path):
    s, admin_id, _ = accounts
    companies = ("acme-travel", "personal")
    markers = ("CorporateExclusiveToken", "PersonalUniqueMarker")
    path = "项目/demo/项目说明.md"
    owner = {"id": admin_id, "username": "qa_admin", "role": "admin"}
    roots = [s.kb.root, s.kb.root.parent / companies[1]]
    roots[1].mkdir()
    (s.inbox.root / companies[1]).mkdir()
    keys, bodies, sources = [], [], []
    for index, company in enumerate(companies):
        s.store.configure_company("qa_platform", company, {"demo": "demo"})
        s.store.configure_git_aliases(
            "qa_platform", company, {"demo": [f"git@example.com:team/repo{index}.git"]}
        )
        account = (
            owner
            if index == 0
            else s.store.identity(
                s.store.create_user(
                    "personal_owner",
                    "Synthetic-QA-password-2026",
                    "owner",
                    company,
                    s.store.identity(1),
                )
            )
        )
        keys.append(s.store.create_key(account, company, company)["token"])
        bodies.append(
            f"---\ntype: project-spec\nproject: demo\nupdated: 2026-10-23\n---\n\n# {markers[index]}\n"
        )
        source = tmp_path / f"source-{index}"
        source.mkdir()
        shared = source / "共享知识" / "common.md"
        shared.parent.mkdir()
        shared.write_text(markers[index], encoding="utf-8")
        sources.append(source)

    async with s.mcp.session_manager.run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as client:

            async def rpc(index, name, arguments=None, endpoint="/mcp", company=None):
                args = dict(arguments or {}, knowledge_path=company or companies[index])
                response = await client.post(
                    endpoint,
                    headers=headers(keys[index]),
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": args},
                    },
                )
                assert response.status_code == 200, response.text
                result = response.json()["result"]
                if result.get("isError"):
                    return result
                return result.get("structuredContent") or json.loads(result["content"][0]["text"])

            previews = []
            first = await rpc(0, "kb_resolve_project", {"remote": "https://example.com/team/repo0"})
            assert (
                first["status"] == "matched" and first["project"] == "demo" and first["project_id"]
            )
            assert (
                await rpc(
                    1,
                    "kb_resolve_project",
                    {"remote": "https://example.com/team/repo0", "directory": "demo"},
                )
            )["status"] == "unknown"
            assert (await rpc(1, "kb_resolve_project", {"remote": "", "directory": "demo"}))[
                "status"
            ] == "matched_legacy"
            for index in range(2):
                previews.append(
                    await rpc(index, "kb_preview_save", {"path": path, "content": bodies[index]})
                )
                fallback = await rpc(
                    index,
                    "kb_confirm_save",
                    {
                        "path": path,
                        "content": previews[index]["content"],
                        "preview_id": previews[index]["preview_id"],
                    },
                )
                assert fallback["status"] == "confirmation_required"
            # A receipt from the same account cannot be replayed in its other company.
            denied = await rpc(
                1,
                "kb_save",
                {"path": path, "content": bodies[0], "preview_id": previews[0]["preview_id"]},
            )
            assert denied["isError"]
            for index in range(2):
                args = {
                    "path": path,
                    "content": bodies[index],
                    "preview_id": previews[index]["preview_id"],
                }
                queued = await rpc(index, "kb_save", args)
                assert queued["status"] == "queued" and queued["knowledge_path"] == companies[index]
                assert await rpc(index, "kb_save", args) == queued
                packet = s.inbox.root / companies[index] / queued["path"]
                assert packet.read_text(encoding="utf-8").endswith(bodies[index])
                assert not (s.inbox.root / companies[1 - index] / queued["path"]).exists()
                assert not (roots[index] / path).exists()
                report = import_mirror(
                    sources[index],
                    roots[index],
                    s.inbox.root / companies[index],
                    tmp_path / f"bridge-{index}",
                    tmp_path / f"status-{index}.json",
                    s.store.company(
                        "qa_admin" if index == 0 else "personal_owner", companies[index]
                    ),
                )
                assert report["imported_notes"] == 1 and report["complete"]
                assert not packet.exists()
                assert (await rpc(index, "kb_read", {"path": path}))["isError"]
                reviewer = "qa_admin" if index == 0 else "personal_owner"
                detail = reviews.detail(
                    s.tenants, reviewer, companies[index], previews[index]["preview_id"]
                )
                reviews.decide(
                    s.tenants,
                    reviewer,
                    companies[index],
                    previews[index]["preview_id"],
                    "approve",
                    detail["proposal_sha256"],
                    "",
                )
                import_mirror(
                    sources[index],
                    roots[index],
                    s.inbox.root / companies[index],
                    tmp_path / f"bridge-{index}",
                    tmp_path / f"status-{index}.json",
                    s.store.company(reviewer, companies[index]),
                )
                read = await rpc(index, "kb_read", {"path": path})
                assert read["knowledge_path"] == companies[index]
                assert read["sha256"] == hashlib.sha256(bodies[index].encode()).hexdigest()
                assert (
                    markers[index] in read["content"] and markers[1 - index] not in read["content"]
                )
                assert (
                    markers[index]
                    in (await rpc(index, "kb_read", {"path": "共享知识/common.md"}))["content"]
                )
                assert not (await rpc(index, "kb_search", {"query": markers[1 - index]}))["matches"]
                found = await rpc(index, "kb_search", {"query": markers[index], "project": "demo"})
                assert any(match["path"] == path for match in found["matches"])
                listed = await rpc(index, "kb_list", {"directory": "项目/demo"})
                assert listed["entries"][0]["path"] == path
                # Every tool rejects an explicit company override.
                for name, arguments in [
                    ("kb_list", {}),
                    ("kb_read", {"path": path}),
                    ("kb_search", {"query": "demo"}),
                    ("kb_sync_status", {}),
                    ("kb_preview_save", {"path": path, "content": bodies[index]}),
                    ("kb_save", args),
                    ("kb_propose_update", dict(args, expected_sha256=read["sha256"])),
                ]:
                    assert (await rpc(index, name, arguments, company=companies[1 - index]))[
                        "isError"
                    ]
                wrong_endpoint = "/mcp/" + s.store.company_id(companies[1 - index])
                response = await client.post(wrong_endpoint, headers=headers(keys[index]), json={})
                assert response.status_code == 403

            # Version-bound changes become proposals; neither company's original is replaced.
            read = await rpc(1, "kb_read", {"path": path})
            updated = bodies[1] + "\nProposed revision.\n"
            preview = await rpc(
                1,
                "kb_preview_save",
                {"path": path, "content": updated, "expected_sha256": read["sha256"]},
            )
            proposal = await rpc(
                1,
                "kb_propose_update",
                {
                    "path": path,
                    "content": updated,
                    "expected_sha256": read["sha256"],
                    "preview_id": preview["preview_id"],
                },
            )
            assert proposal["status"] == "queued"
            import_mirror(
                sources[1],
                roots[1],
                s.inbox.root / companies[1],
                tmp_path / "bridge-1",
                tmp_path / "status-1.json",
                s.store.company("personal_owner", companies[1]),
            )
            assert (sources[1] / proposal["target_path"]).is_file()
            assert (await rpc(1, "kb_read", {"path": path}))["sha256"] == read["sha256"]
            assert (sources[0] / path).read_text(encoding="utf-8") == bodies[0]

            s.store.revoke_key(
                s.store.identity(
                    next(u["id"] for u in s.store.users() if u["username"] == "personal_owner")
                ),
                s.store.keys(
                    next(u["id"] for u in s.store.users() if u["username"] == "personal_owner"),
                    company=companies[1],
                )[0]["id"],
            )
            response = await client.post("/mcp", headers=headers(keys[1]), json={})
            assert response.status_code == 401
            s.store.revoke_key(owner, s.store.keys(admin_id, company=companies[0])[0]["id"])
            assert (await client.post("/mcp", headers=headers(keys[0]), json={})).status_code == 401


def test_directory_creation_does_not_request_special_mode_bits(tmp_path, monkeypatch):
    import os

    from devpilot.knowledge.core import Knowledge

    root = tmp_path / "inbox"
    root.mkdir()
    kb = Knowledge(root, tmp_path / "state")
    mkdir = os.mkdir

    def restricted(path, mode=0o777, *, dir_fd=None):
        if mode & 0o6000:
            raise PermissionError("RestrictSUIDSGID denies special mode bits")
        return mkdir(path, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", restricted)
    result = kb.save("MCP收件箱/提交/synthetic.md", "isolated test")
    assert kb.read(result["path"])["content"] == "isolated test"


def test_import_waits_for_complete_queue_publication(accounts, tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    s, _, _ = accounts
    company = "acme-travel"
    s.store.configure_company("qa_platform", company, {"demo": "demo"})
    path = "项目/demo/项目说明.md"
    body = "---\ntype: project-spec\nproject: demo\nupdated: 2026-10-23\n---\n\nConcurrent publication\n"
    preview = s.tenants.preview("qa_admin", company, path, body)
    source = tmp_path / "source"
    source.mkdir()
    publishing = threading.Event()
    release = threading.Event()
    importing = threading.Event()
    link = os.link

    def paused_link(*args, **kwargs):
        if not publishing.is_set():
            publishing.set()
            assert release.wait(10)
        return link(*args, **kwargs)

    monkeypatch.setattr(os, "link", paused_link)

    def bridge():
        importing.set()
        return import_mirror(
            source,
            s.kb.root,
            s.inbox.root / company,
            tmp_path / "bridge",
            tmp_path / "status.json",
            s.store.company("qa_admin", company),
        )

    with ThreadPoolExecutor(max_workers=2) as workers:
        saved = workers.submit(
            s.tenants.save, "qa_admin", company, path, body, preview["preview_id"]
        )
        assert publishing.wait(10)
        imported = workers.submit(bridge)
        try:
            assert importing.wait(10)
            # Import must not quarantine the writer's temporary file or prune its directories.
            time.sleep(0.2)
            assert not imported.done()
        finally:
            release.set()
        assert saved.result(timeout=10)["status"] == "queued"
        report = imported.result(timeout=10)
    assert report["imported_notes"] == 1 and report["quarantined_queue_entries"] == 0
    assert not (source / path).exists()
    assert not (s.kb.root / path).exists()
    draft = reviews.detail(s.tenants, "qa_admin", company, preview["preview_id"])
    assert draft["content"] == body and draft["mode"] == "create"


def test_mirror_copy_does_not_hold_the_upload_queue(accounts, tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from devpilot.knowledge.core import Knowledge

    s, _, _ = accounts
    company = "acme-travel"
    s.store.configure_company("qa_platform", company, {"demo": "demo"})
    source = tmp_path / "source"
    source.mkdir()
    path = "项目/demo/项目说明.md"
    body = (
        "---\ntype: project-spec\nproject: demo\nupdated: 2026-10-23\n---\n\nUpload during mirror\n"
    )
    preview = s.tenants.preview("qa_admin", company, path, body)
    mirroring = threading.Event()
    release = threading.Event()
    notes = Knowledge._notes

    def paused_notes(self, *args, **kwargs):
        if self.root == source:
            mirroring.set()
            assert release.wait(10)
        yield from notes(self, *args, **kwargs)

    monkeypatch.setattr(Knowledge, "_notes", paused_notes)
    with ThreadPoolExecutor(max_workers=2) as workers:
        mirrored = workers.submit(
            import_mirror,
            source,
            s.kb.root,
            s.inbox.root / company,
            tmp_path / "bridge",
            tmp_path / "status.json",
            s.store.company("qa_admin", company),
        )
        assert mirroring.wait(10)
        saved = workers.submit(
            s.tenants.save, "qa_admin", company, path, body, preview["preview_id"]
        )
        try:
            queued = saved.result(timeout=5)
            assert queued["status"] == "queued"
        finally:
            release.set()
        assert mirrored.result(timeout=10)["complete"]
    assert (s.inbox.root / company / queued["path"]).is_file()
