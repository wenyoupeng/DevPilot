from devpilot.config import data_path, setting


def test_setting_prefers_devpilot_over_legacy_alias(monkeypatch):
    monkeypatch.setenv("KB_SERVICE_USER", "kb-mcp")
    assert setting("SERVICE_USER", "devpilot") == "kb-mcp"
    monkeypatch.setenv("DEVPILOT_SERVICE_USER", "devpilot")
    assert setting("SERVICE_USER", "other") == "devpilot"


def test_data_path_preserves_existing_legacy_tree(tmp_path, monkeypatch):
    legacy = tmp_path / "kb-ai-queue"
    modern = tmp_path / "devpilot-ai-queue"
    monkeypatch.delenv("DEVPILOT_AI_QUEUE", raising=False)
    monkeypatch.delenv("KB_AI_QUEUE", raising=False)
    assert data_path("AI_QUEUE", str(modern), str(legacy)) == str(modern)
    legacy.mkdir()
    assert data_path("AI_QUEUE", str(modern), str(legacy)) == str(legacy)
    modern.mkdir()
    assert data_path("AI_QUEUE", str(modern), str(legacy)) == str(modern)
    explicit = tmp_path / "explicit"
    monkeypatch.setenv("DEVPILOT_AI_QUEUE", str(explicit))
    assert data_path("AI_QUEUE", str(modern), str(legacy)) == str(explicit)
