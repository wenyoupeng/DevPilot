import pytest

from wen_ai_workspace.knowledge.git_identity import normalize_git_remote


def test_common_transports_match_without_folding_path_case():
    expected = ('example.com', None, 'Team/Repo')
    assert normalize_git_remote('https://EXAMPLE.com/Team/Repo.git/') == expected
    assert normalize_git_remote('ssh://git@example.com:22/Team/Repo.git') == expected
    assert normalize_git_remote('git@example.com:Team/Repo.git') == expected
    assert normalize_git_remote('https://example.com/team/Repo') != expected
    assert normalize_git_remote('ssh://git@example.com:2222/Team/Repo') != expected


@pytest.mark.parametrize('remote', [
    'https://' + 'user:secret@' + 'example.com/team/repo',
    'https://example.com/team/repo?token=secret',
    'file:///tmp/repo', '../repo', 'C:/repo', 'https://example.com/team/../repo',
    'https://example.com/team/%2e%2e/repo',
])
def test_rejects_unsafe_or_ambiguous_addresses(remote):
    with pytest.raises(ValueError):
        normalize_git_remote(remote)


def test_company_scoping_and_stable_ids(tmp_path):
    from wen_ai_workspace.auth.store import AuthStore
    store = AuthStore(tmp_path, tmp_path / 'none.json')
    with store.db() as db:
        db.execute("INSERT INTO users(username,password,role,created,company,identity_version) VALUES('admin','x','admin',0,NULL,1)")
        db.execute("INSERT INTO users(username,password,role,created,company,identity_version) VALUES('member','x','owner',0,'中国旅游集团',1)")
    store.configure_company('admin','中国旅游集团',{'repo':'Project'})
    store.configure_git_aliases('admin','中国旅游集团',{'Project':['git@example.com:Team/Repo.git']})
    result=store.resolve_git_project('member','中国旅游集团','https://example.com/Team/Repo')
    assert result['status']=='matched' and result['project']=='Project'
    store.configure_git_aliases('admin','中国旅游集团',{'Project':['ssh://git@example.com/Team/Repo']})
    assert store.resolve_git_project('member','中国旅游集团','git@example.com:Team/Repo.git')['project_id']==result['project_id']
    assert store.resolve_git_project('member','中国旅游集团','https://example.com/other','repo')['status']=='unknown'
    assert store.resolve_git_project('member','中国旅游集团','','repo')['status']=='matched_legacy'
    with pytest.raises(ValueError):
        store.resolve_git_project('member','other','git@example.com:Team/Repo.git')
    with pytest.raises(ValueError):
        store.configure_company_with_git('admin','中国旅游集团',{'new':'New'},{'Unknown':['https://example.com/Unknown']})
    assert store.company('member','中国旅游集团')['projects']=={'repo':'Project'}
    assert store.git_project_aliases('中国旅游集团')['Project']==['ssh://git@example.com/Team/Repo']
