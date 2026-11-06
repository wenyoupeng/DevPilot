import pytest

from wen_ai_workspace.auth.project_policy import ProjectPolicy
from wen_ai_workspace.auth.store import AuthStore


def test_project_policy_grants_are_explicit_and_revocable(tmp_path):
    store = AuthStore(tmp_path / 'state', tmp_path / 'legacy')
    admin_id = store.create_user('platform_admin', 'Synthetic-admin-password-2026', 'admin')
    admin = store.identity(admin_id)
    store.configure_company('platform_admin', 'Example', {'one': 'one', 'two': 'two'})
    store.create_user('member', 'Synthetic-member-password-2026', 'viewer', 'Example', admin)
    policy = ProjectPolicy(store)

    assert policy.evaluate('member', 'Example', 'one')['allowed']
    assert not policy.evaluate('member', 'Example', 'one', 'graph_builder')['allowed']
    policy.set_mode('platform_admin', 'Example', 'one', 'restricted')
    assert not policy.evaluate('member', 'Example', 'one')['allowed']
    assert policy.evaluate('member', 'Example', 'two')['allowed']
    policy.set_grant('platform_admin', 'Example', 'one', 'member', 'graph_reader', True)
    granted = policy.evaluate('member', 'Example', 'one')
    assert granted['allowed']
    policy.set_grant('platform_admin', 'Example', 'one', 'member', 'graph_reader', False)
    revoked = policy.evaluate('member', 'Example', 'one')
    assert not revoked['allowed'] and revoked['revision'] > granted['revision']
    with pytest.raises(ValueError):
        policy.set_grant('member', 'Example', 'one', 'member', 'graph_admin', True)
    with pytest.raises(ValueError):
        policy.evaluate('member', 'Example', 'missing')
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM project_policy_audit_v1').fetchone()[0] == 3


def test_legacy_grants_and_cross_company_accounts_do_not_grant_access(tmp_path):
    store = AuthStore(tmp_path / 'state', tmp_path / 'legacy')
    admin_id = store.create_user('platform_admin', 'Synthetic-admin-password-2026', 'admin')
    admin = store.identity(admin_id)
    store.configure_company('platform_admin', 'Example', {'one': 'one'})
    store.configure_company('platform_admin', 'Other', {'two': 'two'})
    store.create_user('member', 'Synthetic-member-password-2026', 'viewer', 'Example', admin)
    store.create_user('outsider', 'Synthetic-other-password-2026', 'viewer', 'Other', admin)
    with store.db() as db:
        db.execute("INSERT INTO project_access VALUES('member','Example','one','write')")
    policy = ProjectPolicy(store)
    policy.set_mode('platform_admin', 'Example', 'one', 'restricted')
    assert not policy.evaluate('member', 'Example', 'one', 'graph_admin')['allowed']
    with pytest.raises(ValueError):
        policy.set_grant('platform_admin', 'Example', 'one', 'outsider', 'graph_reader', True)
    with pytest.raises(ValueError):
        policy.evaluate('outsider', 'Example', 'one')


def test_disabled_account_cannot_use_an_existing_grant(tmp_path):
    store = AuthStore(tmp_path / 'state', tmp_path / 'legacy')
    admin_id = store.create_user('platform_admin', 'Synthetic-admin-password-2026', 'admin')
    admin = store.identity(admin_id)
    store.configure_company('platform_admin', 'Example', {'one': 'one'})
    member_id = store.create_user('member', 'Synthetic-member-password-2026', 'viewer', 'Example', admin)
    policy = ProjectPolicy(store)
    policy.set_mode('platform_admin', 'Example', 'one', 'restricted')
    policy.set_grant('platform_admin', 'Example', 'one', 'member', 'graph_reader', True)
    assert policy.evaluate('member', 'Example', 'one')['allowed']
    store.set_user_enabled(admin, member_id, False)
    with pytest.raises(ValueError, match='无权访问'):
        policy.evaluate('member', 'Example', 'one')
