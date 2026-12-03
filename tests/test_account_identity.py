import json
import sqlite3

import httpx
import pytest

from devpilot.auth.migrate import apply, inventory
from devpilot.auth.store import AuthStore
from test_http import service

_IMPORTED_FIXTURES = (service,)

PASS = "Synthetic-identity-password-2026"
ORIGIN = "https://demo.example.com"
COMPANY = "acme-travel"


@pytest.fixture
def identities(service, monkeypatch):
    monkeypatch.setattr("os.geteuid", lambda: -1, raising=False)
    store = service.store
    admin = store.create_user("platform", PASS, "admin")
    actor = store.identity(admin)
    store.configure_company("platform", "第二公司", {"demo": "demo"})
    owner = store.create_user("owner_one", PASS, "owner", COMPANY, actor)
    member = store.create_user("member_one", PASS, "viewer", COMPANY, actor)
    other = store.create_user("owner_two", PASS, "owner", "第二公司", actor)
    return service, actor, store.identity(owner), store.identity(member), store.identity(other)


async def login(client, user):
    r = await client.post(
        "/api/admin/login",
        headers={"Origin": ORIGIN},
        json={"username": user["username"], "password": PASS},
    )
    assert r.status_code == 200, r.text
    return {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}


@pytest.mark.asyncio
async def test_delete_account_revokes_access_and_reserves_identity(identities):
    s, admin, owner, member, _other = identities
    key = s.store.create_key(member, "delete test")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
    ) as victim:
        await login(victim, member)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN
        ) as manager:
            h = await login(manager, owner)
            assert (await manager.get("/api/admin/users/delete")).status_code == 404
            assert (
                await manager.post(
                    "/api/admin/users/delete", headers={"Origin": ORIGIN}, json={"id": member["id"]}
                )
            ).status_code == 403
            r = await manager.post("/api/admin/users/delete", headers=h, json={"id": member["id"]})
            assert r.status_code == 200, r.text
            assert member["id"] not in {
                u["id"] for u in (await manager.get("/api/admin/users")).json()["users"]
            }
        assert (await victim.get("/api/admin/users")).status_code == 401
    assert s.store.bearer(key["token"]) is None
    assert s.store.verify_password(member["username"], PASS) is None
    with pytest.raises(ValueError):
        s.store.set_user_enabled(admin, member["id"], True)
    with pytest.raises(ValueError):
        s.store.reset_password(admin, member["id"], PASS)
    with pytest.raises(ValueError):
        s.store.set_user_role(admin, member["id"], "owner")
    with pytest.raises(ValueError, match="已存在"):
        s.store.create_user(member["username"], PASS, "viewer", COMPANY, admin)
    with s.store.db() as db:
        assert (
            db.execute("SELECT username FROM users WHERE id=?", (member["id"],)).fetchone()[0]
            == member["username"]
        )
        assert (
            db.execute("SELECT count(*) FROM sessions WHERE user_id=?", (member["id"],)).fetchone()[
                0
            ]
            == 0
        )
        assert (
            db.execute("SELECT enabled FROM api_keys WHERE id=?", (key["id"],)).fetchone()[0] == 0
        )


@pytest.mark.asyncio
async def test_delete_account_permission_and_last_owner_protection(identities):
    s, admin, owner, member, other = identities
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        h = await login(c, member)
        assert (
            await c.post("/api/admin/users/delete", headers=h, json={"id": owner["id"]})
        ).status_code == 403
        h = await login(c, owner)
        for target in (admin, owner, other):
            assert (
                await c.post("/api/admin/users/delete", headers=h, json={"id": target["id"]})
            ).status_code == 400
        h = await login(c, admin)
        for target in (admin, owner, other):
            assert (
                await c.post("/api/admin/users/delete", headers=h, json={"id": target["id"]})
            ).status_code == 400
        replacement = s.store.create_user("replacement_owner", PASS, "owner", COMPANY, admin)
        assert (
            await c.post("/api/admin/users/delete", headers=h, json={"id": owner["id"]})
        ).status_code == 200
        assert s.store.identity(replacement)["role"] == "owner"


def test_delete_disabled_account_and_survives_restart(identities):
    s, admin, owner, member, _other = identities
    s.store.set_user_enabled(owner, member["id"], False)
    s.store.delete_user(owner, member["id"])
    restarted = AuthStore(s.store.path.parent, s.store.legacy_file)
    assert member["id"] not in {u["id"] for u in restarted.users()}
    with pytest.raises(ValueError):
        restarted.set_user_enabled(admin, member["id"], True)
    with pytest.raises(ValueError):
        restarted.delete_user(admin, member["id"])


def test_database_identity_and_key_boundaries(identities):
    s, admin, owner, member, other = identities
    assert s.store.companies(admin["username"]) == []
    assert member["company"] == COMPANY and member["company_role"] == "member"
    assert "review" in owner["capabilities"] and "review" not in member["capabilities"]
    with pytest.raises(ValueError):
        s.store.create_key(admin, "forbidden")
    with pytest.raises(ValueError):
        s.store.create_key(member, "wrong company", other["company"])
    with s.store.db() as db:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE users SET company=? WHERE id=?", (other["company"], member["id"]))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE users SET role='admin' WHERE id=?", (member["id"],))
        # Legacy membership entries never confer access.
        db.execute(
            "INSERT INTO company_members VALUES(?,?)", (member["username"], other["company"])
        )
    with pytest.raises(ValueError):
        s.store.company(member["username"], other["company"])
    key = s.store.create_key(member, "self")
    assert s.store.bearer(key["token"])["company"] == COMPANY
    with pytest.raises(ValueError):
        s.store.revoke_key(other, key["id"])
    s.store.revoke_key(owner, key["id"])
    assert s.store.bearer(key["token"]) is None
    key = s.store.create_key(member, "self again")
    s.store.set_user_enabled(owner, member["id"], False)
    assert s.store.bearer(key["token"]) is None
    with pytest.raises(ValueError, match="保留"):
        s.store.set_user_enabled(admin, owner["id"], False)
    with pytest.raises(ValueError, match="保留"):
        s.store.set_user_role(admin, owner["id"], "viewer")


@pytest.mark.asyncio
async def test_control_plane_company_roles_and_spoofing(identities):
    s, admin, owner, member, other = identities
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=s.app), base_url=ORIGIN) as c:
        h = await login(c, admin)
        assert (await c.get("/api/admin/overview")).json()["platform"]
        assert (await c.get("/api/admin/users")).status_code == 200
        assert (await c.get("/api/admin/companies")).json()["companies"] == []
        for route in ("tool", "skills/create", "keys"):
            assert (await c.post("/api/admin/" + route, headers=h, json={})).status_code == 403
        assert (await c.post("/api/admin/ai/jobs", headers=h, json={})).status_code == 400
        assert (await c.get("/api/admin/knowledge-reviews")).status_code == 403
        r = await c.post(
            "/api/admin/users",
            headers=h,
            json={"username": "new_owner", "password": PASS, "role": "owner", "company": COMPANY},
        )
        assert r.status_code == 200, r.text
        h = await login(c, owner)
        assert {u["company"] for u in (await c.get("/api/admin/users")).json()["users"]} == {
            COMPANY
        }
        for body in (
            {"role": "admin"},
            {"role": "owner", "company": COMPANY},
            {"role": "viewer", "company": "第二公司"},
        ):
            r = await c.post(
                "/api/admin/users", headers=h, json=dict(username="illegal", password=PASS, **body)
            )
            assert r.status_code == 400, r.text
        r = await c.post(
            "/api/admin/users",
            headers=h,
            json={"username": "new_member", "password": PASS, "role": "viewer"},
        )
        assert r.status_code == 200
        assert (
            await c.post(
                "/api/admin/users/enabled", headers=h, json={"id": other["id"], "enabled": False}
            )
        ).status_code == 400
        assert (
            await c.post(
                "/api/admin/users/role", headers=h, json={"id": member["id"], "role": "owner"}
            )
        ).status_code == 400
        assert (await c.get("/api/admin/ai/settings")).status_code == 403
        assert (await c.get("/api/admin/skills/catalog?scope=reviews")).status_code == 200
        h = await login(c, member)
        assert (await c.get("/api/admin/users")).status_code == 403
        assert (await c.get("/api/admin/knowledge-reviews")).status_code == 403
        assert (await c.get("/api/admin/skills/catalog?scope=reviews")).status_code == 400
        assert (await c.get("/api/admin/skills/catalog?knowledge_path=第二公司")).status_code in (
            400,
            403,
        )
        assert (await c.get("/api/admin/overview?knowledge_path=第二公司")).status_code == 403
        assert (await c.post("/api/admin/keys", headers=h, json={"name": "own"})).status_code == 200
        assert (
            await c.post(
                "/api/admin/keys", headers=h, json={"name": "other", "user_id": owner["id"]}
            )
        ).status_code == 400
        assert (
            await c.post(
                "/api/admin/users/password", headers=h, json={"id": other["id"], "password": PASS}
            )
        ).status_code == 403


def legacy_database(tmp_path):
    store = AuthStore(tmp_path / "state", tmp_path / "none")
    aid = store.create_user("old_admin", PASS, "admin")
    actor = store.identity(aid)
    store.create_user("old_member", PASS, "viewer", COMPANY, actor)
    with store.db() as db:
        db.execute("DROP TRIGGER identity_update")
        db.execute("UPDATE users SET identity_version=0")
        db.execute("INSERT INTO company_members VALUES(?,?)", ("old_admin", COMPANY))
    jobs = tmp_path / "jobs.sqlite3"
    with sqlite3.connect(jobs) as db:
        db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,owner TEXT,company TEXT,status TEXT)")
        db.execute("CREATE TABLE conversations(id TEXT PRIMARY KEY,owner TEXT,company TEXT)")
        db.execute("INSERT INTO jobs VALUES(?,?,?,?)", ("job", "old_admin", COMPANY, "done"))
        db.execute("INSERT INTO conversations VALUES(?,?,?)", ("conv", "old_admin", COMPANY))
    return store, {"auth": store.path, "jobs": jobs}


def mapping_for(paths):
    return {
        "inventory_sha256": inventory(paths)["inventory_sha256"],
        "maintenance_confirmed": True,
        "accounts": [
            {"username": "old_admin", "role": "admin", "company": None},
            {"username": "old_member", "role": "viewer", "company": COMPANY},
            {"username": "new_owner", "role": "owner", "company": COMPANY},
        ],
        "transfers": [{"from": "old_admin", "company": COMPANY, "to": "new_owner"}],
    }


def test_migration_requires_mapping_preserves_history_and_revokes(tmp_path):
    store, paths = legacy_database(tmp_path)
    before = paths["auth"].read_bytes()
    m = mapping_for(paths)
    missing = dict(m, transfers=[])
    with pytest.raises(ValueError, match="每份私有数据"):
        apply(paths, missing, tmp_path / "missing", {"new_owner": PASS})
    assert paths["auth"].read_bytes() == before
    result = apply(paths, m, tmp_path / "backup", {"new_owner": PASS})
    assert result["status"] == "migrated"
    assert (tmp_path / "backup/auth.sqlite3").exists()
    with sqlite3.connect(paths["jobs"]) as db:
        assert (
            db.execute("SELECT owner FROM jobs WHERE id=?", ("job",)).fetchone()[0] == "new_owner"
        )
    store = AuthStore(store.path.parent, tmp_path / "none")
    assert store.companies("old_admin") == []
    assert store.verify_password("new_owner", PASS)["role"] == "owner"


def test_migration_rolls_back_all_databases_on_destination_conflict(tmp_path):
    _store, paths = legacy_database(tmp_path)
    with sqlite3.connect(paths["jobs"]) as db:
        db.execute(
            "CREATE TRIGGER migration_failure BEFORE UPDATE ON conversations BEGIN SELECT RAISE(ABORT,'conflict'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="conflict"):
        apply(paths, mapping_for(paths), tmp_path / "backup", {"new_owner": PASS})
    with sqlite3.connect(paths["auth"]) as db:
        assert (
            db.execute("SELECT count(*) FROM users WHERE username=?", ("new_owner",)).fetchone()[0]
            == 0
        )
        assert db.execute("SELECT identity_version FROM users LIMIT 1").fetchone()[0] == 0
    with sqlite3.connect(paths["jobs"]) as db:
        assert db.execute("SELECT owner FROM jobs").fetchone()[0] == "old_admin"


def test_migration_refuses_inflight_and_stale_inventory(tmp_path):
    _, paths = legacy_database(tmp_path)
    m = mapping_for(paths)
    with sqlite3.connect(paths["jobs"]) as db:
        db.execute("UPDATE jobs SET status='running'")
    with pytest.raises(ValueError, match="已变化"):
        apply(paths, m, tmp_path / "backup", {"new_owner": PASS})
    m = mapping_for(paths)
    with pytest.raises(ValueError, match="在途"):
        apply(paths, m, tmp_path / "backup", {"new_owner": PASS})


def test_migration_rejects_missing_or_wrong_database(tmp_path):
    _, paths = legacy_database(tmp_path)
    with pytest.raises(ValueError, match="不存在"):
        inventory(dict(paths, employees=tmp_path / "wrong.sqlite3"))
    wrong = tmp_path / "empty.sqlite3"
    sqlite3.connect(wrong).close()
    with pytest.raises(ValueError, match="结构"):
        inventory(dict(paths, outbox=wrong))


def test_migration_blocks_knowledge_queue_and_preserves_journal(tmp_path):
    _, paths = legacy_database(tmp_path)
    inbox = tmp_path / "inbox"
    queue = inbox / COMPANY / "MCP收件箱" / "提交"
    queue.mkdir(parents=True)
    packet = queue / "packet.md"
    packet.write_text("synthetic queue entry")
    m = mapping_for(paths)
    m["inventory_sha256"] = inventory(paths, inbox)["inventory_sha256"]
    with pytest.raises(ValueError, match="在途"):
        apply(paths, m, tmp_path / "backup", {"new_owner": PASS}, inbox)
    packet.unlink()
    m["inventory_sha256"] = inventory(paths, inbox)["inventory_sha256"]
    apply(paths, m, tmp_path / "backup", {"new_owner": PASS}, inbox)
    journal = paths["jobs"].with_name(paths["jobs"].name + "-journal")
    assert journal.is_file()
    if __import__("os").name == "posix":
        assert journal.stat().st_uid == paths["jobs"].stat().st_uid
        assert journal.stat().st_gid == paths["jobs"].stat().st_gid
        assert journal.stat().st_mode & 0o777 == paths["jobs"].stat().st_mode & 0o777


def test_migration_blocks_durable_knowledge_decision(tmp_path):
    _, paths = legacy_database(tmp_path)
    previews = tmp_path / "previews.sqlite3"
    with sqlite3.connect(previews) as db:
        db.execute("CREATE TABLE receipts(expires REAL)")
        db.execute("CREATE TABLE review_decisions(result TEXT)")
        db.execute(
            "INSERT INTO review_decisions VALUES(?)",
            (json.dumps({"status": "pending_publication"}),),
        )
    paths["previews"] = previews
    with pytest.raises(ValueError, match="在途"):
        apply(paths, mapping_for(paths), tmp_path / "backup", {"new_owner": PASS})


def test_migration_auto_backs_up_prompts_and_keeps_admin_private_todo(tmp_path):
    from devpilot.platform_content import Content

    store, paths = legacy_database(tmp_path)
    content = Content(store.path.parent)
    task = content.save_todo("old_admin", {"title": "后续功能"})
    prompt = content.save_prompt(
        {"username": "old_admin", "role": "admin", "company": None},
        {"title": "定制模板", "category": "测试", "body": "请审阅 {{Plan}}"},
    )
    report = inventory(paths)
    assert "platform" in report["databases"]
    assert report["platform_todos"] == [{"owner": "old_admin", "count": 1}]
    apply(paths, mapping_for(paths), tmp_path / "backup", {"new_owner": PASS})
    assert content.todos("old_admin")["items"][0]["id"] == task["id"]
    assert content.todos("new_owner")["items"] == []
    with sqlite3.connect(tmp_path / "backup/platform.sqlite3") as db:
        assert (
            db.execute("SELECT title FROM todos WHERE id=?", (task["id"],)).fetchone()[0]
            == "后续功能"
        )
        assert (
            db.execute("SELECT body FROM prompts WHERE id=?", (prompt["id"],)).fetchone()[0]
            == "请审阅 {{Plan}}"
        )
