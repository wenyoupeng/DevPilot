from wen_ai_workspace.clients.install import hook_response


def test_cursor_start_uses_cursor_protocol():
    assert 'additional_context' in hook_response('cursor','start',{}, {})


def test_new_turn_gets_stage_check_without_continuation_loop():
    state={}
    hook_response('codex','prompt',{'prompt':'排查第一个问题'},state)
    assert hook_response('codex','stop',{'last_assistant_message':'已定位原因，验证通过'},state)
    assert not hook_response('codex','stop',{'last_assistant_message':'已修复，测试通过'},state)
    assert not hook_response('codex','stop',{'stop_hook_active':True},state)
    hook_response('codex','prompt',{'prompt':'排查另一个问题'},state)
    assert hook_response('codex','stop',{'last_assistant_message':'已定位原因，验证通过'},state)
    assert not hook_response('codex','stop',{'last_assistant_message':'是否提交本次排查记录？'},state)


def test_hooks_never_loop_and_do_not_upload():
    for client in ('codex','claude','cursor','codebuddy'):
        state={}
        assert hook_response(client,'start',{},state)
        assert not hook_response(client,'start',{},state)
        assert hook_response(client,'stop',{},state)
        assert not hook_response(client,'stop',{},state)
        assert not hook_response(client,'stop',{'stop_hook_active':True},{})
        assert not hook_response(client,'stop',{'loop_count':1},{})


def test_installer_preserves_foreign_hooks(tmp_path,monkeypatch):
    import json
    from wen_ai_workspace.clients import install
    target=tmp_path/'.codex/hooks.json';target.parent.mkdir()
    target.write_text(json.dumps({'hooks':{'Stop':[{'hooks':[{'type':'command','command':'my-other-hook'}]}]}}))
    backup=tmp_path/'backup';backup.mkdir()
    install.install_hooks(tmp_path,tmp_path/'wen-kb-client.py',backup)
    install.install_hooks(tmp_path,tmp_path/'wen-kb-client.py',backup)
    entries=json.loads(target.read_text())['hooks']['Stop']
    assert len(entries)==2 and entries[0]['hooks'][0]['command']=='my-other-hook'
