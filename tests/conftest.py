import os
import sys
import types

import pytest


@pytest.fixture(autouse=True)
def ai_credentials(tmp_path, monkeypatch):
    """Every test queue gets a throwaway master key and a saved magpie key.

    All engines are HTTP API providers now and submit() requires an encrypted
    key, so a fresh Jobs database starts with a default magpie configuration —
    matching a migrated production deployment. Tests that exercise a different
    provider still save their own key explicitly.
    """
    from cryptography.fernet import Fernet

    from devpilot.ai.jobs import Jobs

    key = tmp_path / "master.key"
    key.write_bytes(Fernet.generate_key())
    key.chmod(0o600)
    monkeypatch.setenv("KB_AI_KEY_FILE", str(key))
    original = Jobs.__init__

    def patched(self, directory):
        original(self, directory)
        if os.environ.get("KB_AI_REQUIRE_PINNED") == "1":
            return
        with self.db() as db:
            exists = db.execute("SELECT 1 FROM company_settings WHERE company='acme-travel'").fetchone()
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


if os.name != "posix":
    if "fcntl" not in sys.modules:
        fcntl = types.ModuleType("fcntl")
        setattr(fcntl, "LOCK_EX", 0)
        setattr(fcntl, "LOCK_NB", 0)
        setattr(fcntl, "LOCK_UN", 0)
        setattr(fcntl, "flock", lambda *args, **kwargs: None)
        sys.modules["fcntl"] = fcntl
    # Minimal POSIX surface so the queue/store logic also runs on this platform.
    if not hasattr(os, "geteuid"):
        setattr(os, "geteuid", lambda: 0)
    if not hasattr(os, "O_NOFOLLOW"):
        setattr(os, "O_NOFOLLOW", 0)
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
