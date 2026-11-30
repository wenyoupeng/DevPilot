import contextvars
import sqlite3

import httpx
import pytest
from starlette.responses import JSONResponse

from devpilot.api.admin import AdminWeb
from devpilot.auth.store import AuthStore
from devpilot.platform_content import Content, RevisionConflict
from devpilot.premium_prompts import PREMIUM_PROMPTS
from devpilot.prompts import CODING_PROMPTS, PROMPT_CATEGORIES

ORIGIN = "https://demo.example.com"
PASS = "Synthetic-content-password-2026"
ADMIN = {"username": "admin_one", "role": "admin", "company": None}


def test_prompt_seed_edit_delete_and_restart(tmp_path):
    store = Content(tmp_path)
    seeded = store.prompts(ADMIN)["items"]
    assert len(seeded) == 20
    assert len({p["id"] for p in seeded}) == 20
    assert all(p["scope"] == "public" for p in seeded)
    assert store.prompts(ADMIN, "工程师")["items"]
    p = store.prompts(ADMIN, scope="public")["items"][0]
    updated = store.save_prompt(ADMIN, dict(p, body="<script>alert(1)</script> {{上下文}}"))
    assert updated["body"].startswith("<script>")  # Stored as data; UI uses text nodes.
    with pytest.raises(RevisionConflict):
        store.save_prompt(ADMIN, dict(p, title="stale edit"))
    with pytest.raises(RevisionConflict):
        store.delete_prompt(ADMIN, p)
    store.delete_prompt(ADMIN, updated)
    restarted = Content(tmp_path).prompts(ADMIN, scope="public")["items"]
    assert len(restarted) == 19 and all(row["id"] != p["id"] for row in restarted)
    with pytest.raises(ValueError):
        store.save_prompt(ADMIN, {"title": "", "category": "研发", "body": "content"})


def test_todos_private_revision_status_and_persistence(tmp_path):
    store = Content(tmp_path)
    task = store.save_todo(
        "admin_one",
        {"title": "想增加功能", "notes": "<img src=x onerror=alert(1)>", "priority": "high"},
    )
    assert store.todos("admin_two")["items"] == []
    with pytest.raises(ValueError):
        store.save_todo("admin_two", dict(task, title="steal"))
    with pytest.raises(ValueError):
        store.delete("todos", task, "admin_two")
    updated = store.save_todo("admin_one", dict(task, status="done"))
    with pytest.raises(RevisionConflict):
        store.save_todo("admin_one", dict(task, notes="stale overwrite"))
    assert Content(tmp_path).todos("admin_one")["items"][0]["status"] == "done"
    with pytest.raises(ValueError):
        store.save_todo("admin_one", dict(updated, status="invalid"))
    store.delete("todos", updated, "admin_one")
    assert store.todos("admin_one")["items"] == []


def test_todo_skip_and_restore_preserves_other_users(tmp_path):
    store = Content(tmp_path)
    first = store.save_todo("admin_one", {"title": "第一项", "priority": "high"})
    second = store.save_todo("admin_one", {"title": "第二项", "priority": "high"})
    other = store.save_todo("admin_two", {"title": "私人事项"})
    skipped = store.save_todo(
        "admin_one", dict(first, status="done", resolution="skipped", outcome_note="暂不适用")
    )
    assert skipped["outcome_note"] == "暂不适用"
    assert Content(tmp_path).todos("admin_one")["items"][1]["resolution"] == "skipped"
    restored = store.save_todo(
        "admin_one", dict(skipped, status="pending", resolution="", outcome_note="")
    )
    assert [x["id"] for x in store.todos("admin_one")["items"]] == [restored["id"], second["id"]]
    assert store.todos("admin_two")["items"][0]["id"] == other["id"]
    with pytest.raises(ValueError):
        store.save_todo("admin_one", dict(restored, resolution="skipped"))


def test_todo_planning_columns_migrate_and_survive_legacy_updates(tmp_path):
    # The existing database has no problem column before upgrading.
    with sqlite3.connect(tmp_path / "platform-content.sqlite3") as db:
        db.execute(
            "CREATE TABLE todos(id TEXT PRIMARY KEY,owner TEXT NOT NULL,title TEXT NOT NULL,"
            "notes TEXT NOT NULL,status TEXT NOT NULL,priority TEXT NOT NULL,revision INTEGER NOT NULL,"
            "created REAL NOT NULL,updated REAL NOT NULL)"
        )
        db.execute(
            "INSERT INTO todos VALUES('legacy','admin_one','旧待办','原说明','pending','high',1,1,1)"
        )
    store = Content(tmp_path)
    legacy = store.todos("admin_one")["items"][0]
    assert legacy["notes"] == "原说明" and legacy["problem"] == ""
    task = store.save_todo(
        "admin_one", dict(legacy, notes="隔离工作区", problem="避免污染开发目录")
    )
    # An older open page can still mark a task complete without losing the new column.
    old_payload = {key: value for key, value in task.items() if key != "problem"}
    done = store.save_todo("admin_one", dict(old_payload, status="done"))
    assert done["problem"] == "避免污染开发目录"
    assert Content(tmp_path).todos("admin_one")["items"][0]["problem"] == done["problem"]
    with pytest.raises(ValueError):
        store.save_todo("admin_two", dict(done, problem="越权"))
    for invalid in [None, "x" * 10001, "bad\x00value"]:
        with pytest.raises(ValueError):
            store.save_todo("admin_one", dict(done, problem=invalid))
    cleared = store.save_todo("admin_one", dict(done, problem=""))
    assert cleared["problem"] == ""
    new = store.save_todo("admin_two", {"title": "新规划", "notes": "实现", "problem": "问题"})
    assert new["notes"] == "实现" and new["problem"] == "问题"


@pytest.fixture
def content_app(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_SKILLS_OUTBOX", str(tmp_path / "outbox"))
    monkeypatch.delenv("KB_SKILLS_REQUIRE_PINNED", raising=False)
    store = AuthStore(tmp_path / "state", tmp_path / "unused.json")
    first = store.create_user("admin_one", PASS, "admin")
    actor = store.identity(first)
    store.create_user("admin_two", PASS, "admin", actor=actor)
    store.create_user("member_one", PASS, "viewer", "acme-travel", actor)
    store.configure_company("admin_one", "第二公司", {})
    store.create_user("member_two", PASS, "viewer", "第二公司", actor)
    store.create_user("owner_one", PASS, "owner", "acme-travel", actor)
    store.create_user("owner_two", PASS, "owner", "第二公司", actor)

    async def wrapped(scope, receive, send):
        await JSONResponse({"error": "not found"}, 404)(scope, receive, send)

    web = AdminWeb(
        wrapped,
        store,
        {},
        contextvars.ContextVar("role", default="none"),
        ORIGIN,
        lambda: {},
        lambda: None,
        contextvars.ContextVar("actor", default=""),
        None,
    )
    return web


async def login(c, username):
    r = await c.post(
        "/api/admin/login",
        headers={"Origin": ORIGIN},
        json={"username": username, "password": PASS},
    )
    assert r.status_code == 200, r.text
    return {"Origin": ORIGIN, "X-CSRF-Token": r.json()["csrf"]}


@pytest.mark.asyncio
async def test_content_routes_auth_roles_owner_and_csrf(content_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=content_app), base_url=ORIGIN
    ) as c:
        assert (await c.get("/api/admin/prompts")).status_code == 401
        h = await login(c, "admin_one")
        assert (
            await c.post("/api/admin/todos/save", json={"title": "missing csrf"})
        ).status_code == 403
        r = await c.post(
            "/api/admin/todos/save",
            headers=h,
            json={"title": "管理员功能想法", "owner": "admin_two"},
        )
        assert r.status_code == 200, r.text
        task = r.json()
        assert task["owner"] == "admin_one"
        r = await c.post(
            "/api/admin/prompts/save",
            headers=h,
            json={
                "title": "测试模板",
                "category": "测试",
                "body": "任务：{{任务}}",
                "scope": "public",
            },
        )
        assert r.status_code == 200, r.text
        prompt = r.json()
        assert (
            await c.post("/api/admin/prompts/save", headers=h, json=dict(prompt, revision=0))
        ).status_code == 409
        h = await login(c, "admin_two")
        assert (await c.get("/api/admin/todos")).json()["items"] == []
        assert (
            await c.post("/api/admin/todos/save", headers=h, json=dict(task, title="cross-account"))
        ).status_code == 400
        assert (await c.post("/api/admin/todos/delete", headers=h, json=task)).status_code == 400
        for member in ("member_one", "member_two"):
            h = await login(c, member)
            assert any(
                p["id"] == prompt["id"] for p in (await c.get("/api/admin/prompts")).json()["items"]
            )
            assert (await c.get("/api/admin/todos")).status_code == 403
            assert (
                await c.post("/api/admin/todos/save", headers=h, json={"title": "forbidden"})
            ).status_code == 403
            assert (
                await c.post("/api/admin/prompts/save", headers=h, json=prompt)
            ).status_code == 403
            assert (
                await c.post("/api/admin/prompts/delete", headers=h, json=prompt)
            ).status_code == 403
        h = await login(c, "admin_one")
        assert (await c.get("/api/admin/todos")).json()["items"][0]["title"] == "管理员功能想法"
        assert (
            await c.post("/api/admin/todos/save", headers=h, json=dict(task, status="done"))
        ).status_code == 200
        assert (await c.post("/api/admin/todos/delete", headers=h, json=task)).status_code == 409
        assert (await c.get("/admin/content.js")).status_code == 200
        assert (await c.get("/admin/content.css")).status_code == 200


@pytest.mark.asyncio
async def test_prompt_public_company_private_boundaries(content_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=content_app), base_url=ORIGIN
    ) as c:
        h = await login(c, "owner_one")
        r = await c.post(
            "/api/admin/prompts/save",
            headers=h,
            json={
                "title": "公司内部",
                "body": "公司方法",
                "scope": "company",
                "company": "第二公司",
                "owner": "owner_two",
            },
        )
        assert r.status_code == 200, r.text
        company = r.json()
        assert company["company"] == "acme-travel" and company["owner"] == "owner_one"
        h = await login(c, "member_one")
        visible = (await c.get("/api/admin/prompts")).json()["items"]
        assert any(p["id"] == company["id"] and not p["can_edit"] for p in visible)
        assert (await c.post("/api/admin/prompts/save", headers=h, json=company)).status_code == 403
        assert (
            await c.post(
                "/api/admin/prompts/save",
                headers=h,
                json={"title": "越权公司发布", "body": "x", "scope": "company"},
            )
        ).status_code == 403
        private = (
            await c.post(
                "/api/admin/prompts/save",
                headers=h,
                json={
                    "title": "我的提示词",
                    "body": "私人上下文",
                    "scope": "private",
                    "owner": "member_two",
                },
            )
        ).json()
        assert private["owner"] == "member_one"
        assert len((await c.get("/api/admin/prompts?scope=private")).json()["items"]) == 1
        for username in ("admin_one", "owner_one", "member_two", "owner_two"):
            h = await login(c, username)
            visible = (await c.get("/api/admin/prompts")).json()["items"]
            assert not any(p["id"] == private["id"] for p in visible)
            assert (
                await c.post("/api/admin/prompts/delete", headers=h, json=private)
            ).status_code == 400
            assert (
                await c.post("/api/admin/prompts/save", headers=h, json=private)
            ).status_code == 400
            if username != "owner_one":
                assert not any(p["id"] == company["id"] for p in visible)
                assert (
                    await c.post("/api/admin/prompts/delete", headers=h, json=company)
                ).status_code == 400
        h = await login(c, "admin_one")
        mine = (
            await c.post(
                "/api/admin/prompts/save", headers=h, json={"title": "平台私人", "body": "仅本人"}
            )
        ).json()
        assert mine["scope"] == "private"
        h = await login(c, "admin_two")
        assert not any(
            p["id"] == mine["id"] for p in (await c.get("/api/admin/prompts")).json()["items"]
        )


def test_legacy_prompt_cleanup_keeps_custom_edits_and_todos(tmp_path):
    store = legacy_content(tmp_path)
    custom = store.save_prompt(
        ADMIN, {"title": "自定义内容", "body": "不要删除", "scope": "public"}
    )
    review = store.prompts(ADMIN, scope="public")["items"][0]
    review = store.save_prompt(ADMIN, dict(review, body="我自己修改的审阅说明"))
    todo = store.save_todo("admin_one", {"title": "保留待办"})
    with store.db() as db:
        db.execute("DELETE FROM content_meta WHERE name='prompts-simple-v2'")
        db.execute(
            "INSERT INTO prompts(id,title,category,summary,body,revision,updated) VALUES('order-troubleshooting','旧模板','旧分类','','旧正文',1,0)"
        )
    store = legacy_content(tmp_path)
    prompts = store.prompts(ADMIN)["items"]
    assert {p["id"] for p in prompts} == {
        "plan-review",
        custom["id"],
        *(p[0] for p in CODING_PROMPTS),
    }
    assert next(p for p in prompts if p["id"] == "plan-review")["body"] == "我自己修改的审阅说明"
    assert store.todos("admin_one")["items"][0]["id"] == todo["id"]


def test_coding_prompts_catalog_and_restart(tmp_path):
    store = legacy_content(tmp_path)
    items = {p["id"]: p for p in store.prompts(ADMIN)["items"]}
    assert len(CODING_PROMPTS) == 34
    assert set(p[2] for p in CODING_PROMPTS) == set(PROMPT_CATEGORIES)
    for ident, title, category, summary, body in CODING_PROMPTS:
        p = items[ident]
        assert (p["title"], p["category"], p["summary"], p["body"]) == (
            title,
            category,
            summary,
            body,
        )
        assert summary and len(summary) <= 300 and len(body) <= 16000
        assert not any(
            marker in summary + body for marker in ("来源：", "https://x.com/", "Asia/Shanghai")
        )
    assert items["coding-claude-review-agent"]["body"].startswith("---\nname: code-reviewer\n")
    assert "[Feature X]" in items["coding-specification-draft"]["body"]
    assert "npx playwright test" in items["coding-playwright-tests"]["body"]
    edited = store.save_prompt(ADMIN, dict(items["coding-expert-coder"], body="管理员修改"))
    deleted = items["coding-test-engineer"]
    store.delete_prompt(ADMIN, deleted)
    after = {p["id"]: p for p in legacy_content(tmp_path).prompts(ADMIN)["items"]}
    assert len(after) == 34 and deleted["id"] not in after
    assert after[edited["id"]] == edited


@pytest.mark.parametrize("category", ["方案审阅", "我的审阅分类"])
def test_coding_prompt_migration_preserves_existing_content(tmp_path, category):
    store = legacy_content(tmp_path)
    review = store.prompts(ADMIN)["items"][0]
    review = store.save_prompt(
        ADMIN, dict(review, title="管理员标题", body="管理员正文", category=category)
    )
    custom = store.save_prompt(ADMIN, {"title": "自定义", "body": "自定义正文", "scope": "public"})
    todo = store.save_todo(ADMIN["username"], {"title": "私人待办"})
    with store.db() as db:
        db.execute("DELETE FROM prompts WHERE id LIKE 'coding-%'")
        db.execute("DELETE FROM content_meta WHERE name='coding-prompts-20261111-v1'")
    upgraded = legacy_content(tmp_path)
    items = {p["id"]: p for p in upgraded.prompts(ADMIN)["items"]}
    assert len(items) == 36
    assert items[custom["id"]] == custom
    current = items["plan-review"]
    assert current["title"] == review["title"] and current["body"] == review["body"]
    assert current["category"] == ("Review" if category == "方案审阅" else category)
    assert current["revision"] == review["revision"] + (category == "方案审阅")
    assert upgraded.todos(ADMIN["username"])["items"][0] == todo
    assert legacy_content(tmp_path).prompts(ADMIN) == upgraded.prompts(ADMIN)


def test_coding_migration_does_not_restore_deleted_plan(tmp_path):
    store = legacy_content(tmp_path)
    store.delete_prompt(ADMIN, store.prompts(ADMIN)["items"][0])
    with store.db() as db:
        db.execute("DELETE FROM prompts WHERE id LIKE 'coding-%'")
        db.execute("DELETE FROM content_meta WHERE name='coding-prompts-20261111-v1'")
    assert len(legacy_content(tmp_path).prompts(ADMIN)["items"]) == 34


def test_prompt_categories_filter_visible_scope_before_search(tmp_path):
    store = Content(tmp_path)
    member = {"username": "member", "role": "viewer", "company": "第一公司"}
    owner = dict(member, username="owner", role="owner")
    other = dict(owner, username="other", company="第二公司")
    company = store.save_prompt(
        owner, {"title": "公司方法", "body": "内容", "scope": "company", "category": "公司分类"}
    )
    private = store.save_prompt(
        member, {"title": "个人方法", "body": "内容", "category": "个人分类"}
    )
    store.save_prompt(
        other, {"title": "其他公司", "body": "内容", "scope": "company", "category": "隐藏公司分类"}
    )
    store.save_prompt(owner, {"title": "他人私有", "body": "内容", "category": "隐藏个人分类"})
    data = store.prompts(member, query="不存在")
    assert not data["items"]
    assert data["categories"] == [*PROMPT_CATEGORIES, "个人分类", "公司分类"]
    assert store.prompts(member, category="个人分类")["items"] == [private]
    assert store.prompts(member, query="方法", scope="company", category="公司分类")["items"] == [
        dict(company, can_edit=False)
    ]
    assert store.prompts(member, scope="public")["categories"] == list(PROMPT_CATEGORIES)
    assert not store.prompts(member, scope="private", category="公司分类")["items"]
    assert store.prompts(member, scope="private")["categories"] == [*PROMPT_CATEGORIES, "个人分类"]
    for invalid in (None, "x" * 31, "\x00"):
        with pytest.raises(ValueError):
            store.prompts(member, category=invalid)


@pytest.mark.asyncio
async def test_prompt_category_api_and_copy_metadata(content_app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=content_app), base_url=ORIGIN
    ) as c:
        headers = await login(c, "member_one")
        data = (
            await c.get(
                "/api/admin/prompts", params={"scope": "public", "category": "Review", "q": "Staff"}
            )
        ).json()
        assert [p["id"] for p in data["items"]] == ["premium-staff-reviewer"]
        assert data["categories"] == list(PROMPT_CATEGORIES)
        source = data["items"][0]
        copy = {key: source[key] for key in ("title", "category", "summary", "body")}
        saved = await c.post(
            "/api/admin/prompts/save", headers=headers, json=dict(copy, scope="private")
        )
        assert saved.status_code == 200
        assert all(saved.json()[key] == value for key, value in copy.items())
        assert saved.json()["scope"] == "private"
        assert (await c.get("/api/admin/prompts", params={"category": "x" * 31})).status_code == 400


def legacy_content(directory):
    # Isolate historical migrations from the explicitly destructive new release.
    with sqlite3.connect(directory / "platform-content.sqlite3") as db:
        db.execute("CREATE TABLE IF NOT EXISTS content_meta(name TEXT PRIMARY KEY)")
        db.execute("INSERT OR IGNORE INTO content_meta VALUES('premium-prompts-20261111-v1')")
    return Content(directory)


def test_premium_replaces_all_scopes_once_and_preserves_todos(tmp_path):
    old = legacy_content(tmp_path)
    owner = dict(ADMIN, username="owner", role="owner", company="第一公司")
    for scope, actor in [("public", ADMIN), ("company", owner), ("private", owner)]:
        old.save_prompt(actor, {"title": scope, "body": "旧正文", "scope": scope})
    todo = old.save_todo("admin_one", {"title": "保留待办"})
    with old.db() as db:
        db.execute("DELETE FROM content_meta WHERE name='premium-prompts-20261111-v1'")
    new = Content(tmp_path)
    with new.db() as db:
        rows = db.execute("SELECT * FROM prompts").fetchall()
    assert len(rows) == 20
    assert {r["id"] for r in rows} == {p[0] for p in PREMIUM_PROMPTS}
    assert all(r["scope"] == "public" and not r["owner"] and not r["company"] for r in rows)
    assert new.todos("admin_one")["items"] == [todo]
    items = new.prompts(ADMIN)["items"]
    edited = new.save_prompt(ADMIN, dict(items[0], body="管理员改写", category="我的分类"))
    new.delete_prompt(ADMIN, items[1])
    private = new.save_prompt(owner, {"title": "新私有", "body": "保留"})
    restarted = Content(tmp_path)
    after = {p["id"]: p for p in restarted.prompts(ADMIN)["items"]}
    assert len(after) == 19 and items[1]["id"] not in after
    assert after[edited["id"]] == edited
    assert restarted.prompts(owner, scope="private")["items"] == [private]


def test_premium_failed_import_rolls_back_all_scopes(tmp_path, monkeypatch):
    import devpilot.platform_content as module

    old = legacy_content(tmp_path)
    before = old.prompts(ADMIN)
    with old.db() as db:
        db.execute("DELETE FROM content_meta WHERE name='premium-prompts-20261111-v1'")
    monkeypatch.setattr(module, "PREMIUM_PROMPTS", [PREMIUM_PROMPTS[0], PREMIUM_PROMPTS[0]])
    with pytest.raises(sqlite3.IntegrityError):
        Content(tmp_path)
    assert old.prompts(ADMIN) == before
    with old.db() as db:
        assert not db.execute(
            "SELECT 1 FROM content_meta WHERE name='premium-prompts-20261111-v1'"
        ).fetchone()


def test_premium_catalog(tmp_path):
    rows = {p["id"]: p for p in Content(tmp_path).prompts(ADMIN)["items"]}
    assert len(PREMIUM_PROMPTS) == len(rows) == 20
    assert {p[2] for p in PREMIUM_PROMPTS} == set(PROMPT_CATEGORIES)
    for ident, title, category, summary, body in PREMIUM_PROMPTS:
        assert tuple(rows[ident][key] for key in ("title", "category", "summary", "body")) == (
            title,
            category,
            summary,
            body,
        )
        assert summary and len(summary) <= 300 and body and len(body) <= 16000
        assert "https://x.com/" not in summary + body
    assert "【第一步：起草】" in rows["premium-draft-and-review"]["body"]
    assert "【第二步：怀疑式审查】" in rows["premium-draft-and-review"]["body"]
