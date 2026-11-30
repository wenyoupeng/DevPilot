import os
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX knowledge runtime")


def test_form_root_matches_codex_typed_schema(accounts):
    s, _, _ = accounts
    schema = s.KnowledgeConsent.model_json_schema()
    assert set(schema) <= {"$schema", "type", "properties", "required"}
    assert schema["properties"]["submit"]["type"] == "boolean"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "supported,action,submit,expected",
    [
        (False, "accept", True, "confirmation_required"),
        (True, "decline", False, "not_submitted"),
        (True, "cancel", False, "not_submitted"),
        (True, "accept", False, "not_submitted"),
        (True, "accept", True, "queued"),
    ],
)
async def test_explicit_native_consent_only(accounts, supported, action, submit, expected):
    s, _, _ = accounts
    owner = "qa_admin"
    company = "acme-travel"
    path = "项目/finance/故障案例/native.md"
    draft = "## 现象\n隔离测试发现请求超时。\n## 排查结果\n尚未确认原因。"
    preview = s.tenants.preview(owner, company, path, draft)

    class Context:
        session = SimpleNamespace(check_client_capability=lambda _: supported)

        async def elicit(self, message, schema):
            assert preview["content"] in message
            return SimpleNamespace(action=action, data=SimpleNamespace(submit=submit))

    principal = s.principal.set(owner)
    role = s.role.set("write")
    try:
        result = await s.kb_confirm_save(
            Context(), path, preview["content"], preview["preview_id"], company
        )
        assert result["status"] == expected
        if expected == "queued":
            again = await s.kb_confirm_save(
                Context(), path, preview["content"], preview["preview_id"], company
            )
            assert again == result
        else:
            assert not list((s.inbox.root / company / "MCP收件箱/提交").glob("*.md"))
    finally:
        s.principal.reset(principal)
        s.role.reset(role)
