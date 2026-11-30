import pytest

from devpilot.auth.store import AuthStore
from devpilot.knowledge.tenants import Tenants


def test_company_membership_is_the_only_knowledge_grant(tmp_path):
    store = AuthStore(tmp_path / "state", tmp_path / "legacy.json")
    admin_id = store.create_user("company_admin", "Synthetic-admin-password-2026", "admin")
    admin = {"id": admin_id, "username": "company_admin", "role": "admin"}
    store.configure_company("company_admin", "第二公司", {"project": "project"})

    member_id = store.create_user(
        "company_member",
        "Synthetic-member-password-2026",
        "viewer",
        "第二公司",
        store.identity(admin_id),
    )
    member = store.identity(member_id)
    with pytest.raises(ValueError, match="无权访问"):
        store.create_key(member, "other company", "acme-travel")
    with pytest.raises(ValueError):
        store.company_membership("company_member", "acme-travel", True)
    key = store.create_key(member, "client", "第二公司")
    assert "role" not in key
    assert store.bearer(key["token"])["company"] == "第二公司"
    assert store.bearer(key["token"])["role"] == "write"
    assert "role" not in store.keys(member_id, company="第二公司")[0]

    with store.db() as db:
        db.execute("UPDATE api_keys SET role='read' WHERE id=?", (key["id"],))
        db.execute(
            "INSERT INTO project_access VALUES('company_member','第二公司','project','read')"
        )
    assert store.bearer(key["token"])["role"] == "write"
    (tmp_path / "第二公司").mkdir()
    tenants = Tenants(store, tmp_path / "notes", tmp_path / "inbox", tmp_path / "state")
    _, _, kb = tenants.scope("company_member", "第二公司")
    assert kb.visible("00-知识库首页.md")
    assert kb.visible("共享知识/通用说明.md")
    assert kb.visible("项目/project/项目说明.md")
    assert not kb.visible("项目/unknown/项目说明.md")
    assert not kb.visible("未登记文档.md")
    assert (
        tenants.authorize_write("company_member", "第二公司", "项目/project/故障案例/case.md")
        == "第二公司"
    )
    with pytest.raises(ValueError, match="已登记项目"):
        tenants.authorize_write("company_member", "第二公司", "项目/unknown/故障案例/case.md")
    assert store.access_scope("company_member", "第二公司")["unrestricted"]

    store.set_user_enabled(store.identity(admin_id), member_id, False)
    assert store.bearer(key["token"]) is None
    with pytest.raises(ValueError, match="无权访问"):
        tenants.authorize_write("company_member", "第二公司", "项目/project/故障案例/case.md")
    with pytest.raises(ValueError):
        store.revoke_key(admin, key["id"])
    assert store.bearer(key["token"]) is None
