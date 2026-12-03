import hashlib
import importlib
import json
import os
import sys
import types

import pytest


@pytest.fixture
def service(tmp_path, monkeypatch):
    from test_http import TOKENS

    TOKENS.clear()
    root = tmp_path / "notes"
    root.mkdir()
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "acme-travel").mkdir()
    (root / "00-知识库首页.md").write_text("knowledge example")
    (root / "test.md").write_text("unregistered root note")
    auth = tmp_path / "auth.json"
    auth.write_text(
        json.dumps(
            {
                "credentials": [
                    {"sha256": hashlib.sha256(b"read-token").hexdigest(), "role": "read"},
                    {"sha256": hashlib.sha256(b"write-token").hexdigest(), "role": "write"},
                ]
            }
        )
    )
    monkeypatch.setenv("KB_ROOT", str(root))
    monkeypatch.setenv("KB_INBOX", str(inbox))
    monkeypatch.setenv("KB_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("KB_AI_QUEUE", str(tmp_path / "queue"))
    monkeypatch.setenv("KB_AUTH_FILE", str(auth))
    monkeypatch.setenv("KB_INDEX_TASK_DB", str(tmp_path / "index-tasks.sqlite3"))
    monkeypatch.setenv("KB_INDEX_CONSUMER", "0")
    monkeypatch.setenv("KB_LEGACY_BEARER", "1")
    sys.modules.pop("devpilot.api.server", None)
    return importlib.import_module("devpilot.api.server")


@pytest.fixture
def accounts(service, monkeypatch):
    from test_admin import PASS
    from test_http import TOKENS

    monkeypatch.delenv("KB_LEGACY_BEARER", raising=False)
    pid = service.store.create_user("qa_platform", PASS, "admin")
    actor = service.store.identity(pid)
    a = service.store.create_user("qa_admin", PASS, "owner", "acme-travel", actor)
    b = service.store.create_user("qa_viewer", PASS, "viewer", "acme-travel", actor)
    TOKENS["read-token"] = service.store.create_key(service.store.identity(b), "read")["token"]
    TOKENS["write-token"] = service.store.create_key(service.store.identity(a), "write")["token"]
    return service, a, b


@pytest.fixture(autouse=True)
def ai_credentials(tmp_path_factory, monkeypatch):
    """Every test queue gets a throwaway master key and a saved magpie key.

    All engines are HTTP API providers now and submit() requires an encrypted
    key, so a fresh Jobs database starts with a default magpie configuration —
    matching a migrated production deployment. Tests that exercise a different
    provider still save their own key explicitly.
    """
    from cryptography.fernet import Fernet

    from devpilot.ai.jobs import Jobs

    key = tmp_path_factory.mktemp("ai-credentials") / "master.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(key))
    original = Jobs.__init__

    def patched(self, directory):
        original(self, directory)
        if os.environ.get("KB_AI_REQUIRE_PINNED") == "1":
            return
        with self.db() as db:
            exists = db.execute(
                "SELECT 1 FROM company_settings WHERE company='acme-travel'"
            ).fetchone()
        if not exists:
            self.settings({"provider": "magpie", "magpie_api_key": "test-magpie-key"})

    monkeypatch.setattr(Jobs, "__init__", patched)


@pytest.fixture
def win_registry(monkeypatch):
    """Sandbox the Windows registry so client-install tests never touch the real profile."""

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    fake = types.SimpleNamespace(
        HKEY_CURRENT_USER=0,
        KEY_SET_VALUE=0,
        REG_SZ=0,
        OpenKey=lambda *a, **k: Key(),
        SetValueEx=lambda *a, **k: None,
        DeleteValue=lambda *a, **k: None,
        QueryValueEx=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()),
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    from devpilot.clients import install

    monkeypatch.setattr(install, "user_env", lambda name: "")
    return fake


def _set_missing_attr(obj: object, name: str, value: object) -> None:
    if not hasattr(obj, name):
        setattr(obj, name, value)


if os.name != "posix":
    if "fcntl" not in sys.modules:
        fcntl = types.ModuleType("fcntl")
        _set_missing_attr(fcntl, "LOCK_EX", 0)
        _set_missing_attr(fcntl, "LOCK_NB", 0)
        _set_missing_attr(fcntl, "LOCK_UN", 0)
        _set_missing_attr(fcntl, "flock", lambda *args, **kwargs: None)
        sys.modules["fcntl"] = fcntl
    # Minimal POSIX surface so the queue/store logic also runs on this platform.
    _set_missing_attr(os, "geteuid", lambda: 0)
    _set_missing_attr(os, "O_NOFOLLOW", 0)
    # These modules only run against the POSIX knowledge runtime (dir_fd, O_NOFOLLOW, symlinks).
    # Set DEVPILOT_TEST_POSIX=1 to attempt them anyway (the stubs above cover the AI queue path).
    if not (os.environ.get("DEVPILOT_TEST_POSIX") or os.environ.get("WEN_TEST_POSIX")):
        collect_ignore = [
            "test_admin.py",
            "test_ai.py",
            "test_company_spaces.py",
            "test_eval_conversations.py",
            "test_evaluation.py",
            "test_export.py",
            "test_http.py",
            "test_kb.py",
            "test_models.py",
            "test_project_keys.py",
            "test_upgrade.py",
            "test_workflow.py",
        ]
