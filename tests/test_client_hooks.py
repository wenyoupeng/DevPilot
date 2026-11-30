from devpilot.clients.install import hook_response


def test_cursor_start_uses_cursor_protocol():
    assert "additional_context" in hook_response("cursor", "start", {}, {})


def test_new_turn_gets_stage_check_without_continuation_loop():
    state = {}
    hook_response("codex", "prompt", {"prompt": "排查第一个问题"}, state)
    assert hook_response("codex", "stop", {"last_assistant_message": "已定位原因，验证通过"}, state)
    assert not hook_response("codex", "stop", {"last_assistant_message": "已修复，测试通过"}, state)
    assert not hook_response("codex", "stop", {"stop_hook_active": True}, state)
    hook_response("codex", "prompt", {"prompt": "排查另一个问题"}, state)
    assert hook_response("codex", "stop", {"last_assistant_message": "已定位原因，验证通过"}, state)
    assert not hook_response(
        "codex", "stop", {"last_assistant_message": "是否提交本次排查记录？"}, state
    )


def test_hooks_never_loop_and_do_not_upload():
    for client in ("codex", "claude", "cursor", "codebuddy"):
        state = {}
        assert hook_response(client, "start", {}, state)
        assert not hook_response(client, "start", {}, state)
        assert hook_response(client, "stop", {}, state)
        assert not hook_response(client, "stop", {}, state)
        assert not hook_response(client, "stop", {"stop_hook_active": True}, {})
        assert not hook_response(client, "stop", {"loop_count": 1}, {})


def test_installer_preserves_foreign_hooks(tmp_path, monkeypatch):
    import json

    from devpilot.clients import install

    target = tmp_path / ".codex/hooks.json"
    target.parent.mkdir()
    target.write_text(
        json.dumps(
            {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "my-other-hook"}]}]}}
        )
    )
    backup = tmp_path / "backup"
    backup.mkdir()
    install.install_hooks(tmp_path, tmp_path / "devpilot-client.py", backup)
    install.install_hooks(tmp_path, tmp_path / "devpilot-client.py", backup)
    entries = json.loads(target.read_text())["hooks"]["Stop"]
    assert len(entries) == 2 and entries[0]["hooks"][0]["command"] == "my-other-hook"


def test_lightweight_search_rules_apply_to_all_clients():
    from devpilot.clients.catalog import catalog
    from devpilot.clients.install import SEARCH_REMINDER

    data = catalog("https://example.test", "Example", {})
    for rule in data["rules"].values():
        assert "每次任务最多调用一次 kb_search" in rule
        assert "limit 不超过 3" in rule
        assert "服务失败" in rule
        assert "不额外搜索" in rule
        assert "用户明确要求深入检索时除外" in rule
    assert "最多一次 kb_search" in SEARCH_REMINDER
    assert "不反复搜索" in SEARCH_REMINDER
