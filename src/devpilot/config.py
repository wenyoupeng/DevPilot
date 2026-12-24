"""Deployment configuration with open-source defaults and legacy environment aliases."""

import json
import os
import re

PREFIX = "DEVPILOT_"
LEGACY_PREFIX = "KB_"


def install_env_aliases():
    """Map process-start DEVPILOT_* settings onto the legacy KB_* names used internally."""
    for key, value in list(os.environ.items()):
        if key.startswith(PREFIX):
            os.environ[LEGACY_PREFIX + key[len(PREFIX) :]] = value


def setting(name, default=""):
    return os.environ.get(PREFIX + name, os.environ.get(LEGACY_PREFIX + name, default))


def data_path(name, modern_default, legacy_default):
    configured = setting(name)
    if configured:
        return configured
    from pathlib import Path

    legacy = Path(legacy_default)
    modern = Path(modern_default)
    return legacy_default if legacy.exists() and not modern.exists() else modern_default


def legacy_company():
    return setting("LEGACY_COMPANY", "acme-travel")


def personal_company():
    return setting("PERSONAL_COMPANY", "personal")


def default_repository():
    return setting("LEGACY_REPOSITORY", "knowledge-base")


def personal_repository():
    return setting("PERSONAL_REPOSITORY", "personal-knowledge-base")


def personal_owner():
    return setting("PERSONAL_OWNER", "demo_admin")


def storage_file():
    return setting("STORAGE_FILE", "/etc/devpilot-storage.json")


def public_host():
    value = setting("PUBLIC_HOST", "demo.example.com").strip()
    if not value or len(value) > 253 or any(c in value for c in "/\\ \t\r\n"):
        raise ValueError("Invalid public host")
    return value


def public_origin():
    explicit = setting("PUBLIC_ORIGIN").strip()
    if explicit:
        return explicit.rstrip("/")
    return "https://" + public_host()


def knowledge_remote(repository):
    """Return the explicitly allowed remote for a repository, or the neutral example remote."""
    configured = setting("KNOWLEDGE_REMOTE_" + re.sub(r"[^A-Za-z0-9]", "_", repository).upper())
    if configured:
        return configured
    return "git@example.com:acme/" + repository + ".git"


def knowledge_remotes(repository):
    """Allowed remotes for the isolated synchronizer; JSON mapping may override all entries."""
    raw = setting("KNOWLEDGE_REMOTES")
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("KNOWLEDGE_REMOTES must be a JSON object")
        values = data.get(repository, [])
        if not isinstance(values, list) or not all(
            isinstance(item, str) and item for item in values
        ):
            raise ValueError("Invalid remote allowlist for " + repository)
        return set(values)
    primary = knowledge_remote(repository)
    if primary.startswith("git@example.com:"):
        return {
            primary,
            primary.replace("git@example.com:", "https://example.com/").replace(".git", "")
            + ".git",
        }
    return {primary}


def guest_mode():
    """Guest demo mode is off unless explicitly enabled; read live so deploys can toggle."""
    return os.environ.get("DEMO_GUEST_MODE", "").strip().lower() in {"1", "true", "yes"}


def admin_full_access():
    """Platform admins enter company workspaces only when explicitly enabled; read live."""
    return os.environ.get("DEVPILOT_ADMIN_FULL_ACCESS", "").strip().lower() in {"1", "true", "yes"}


def _positive_int(name, default):
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


def guest_daily_ip_limit():
    return _positive_int("DEMO_GUEST_DAILY_IP_LIMIT", 10)


def guest_daily_global_limit():
    return _positive_int("DEMO_GUEST_DAILY_GLOBAL_LIMIT", 200)


def guest_daily_token_limit():
    """Global daily token cap over guest jobs; 0 or unset disables the valve."""
    try:
        value = int(os.environ.get("DEMO_GUEST_DAILY_TOKEN_LIMIT", "0"))
    except ValueError:
        return 0
    return value if value > 0 else 0


def guest_companies():
    raw = os.environ.get("DEMO_GUEST_COMPANIES", "acme-travel,acme-hotel")
    companies = [item.strip() for item in raw.split(",") if item.strip()]
    return companies or ["acme-travel"]


def guest_rd_archives_dir():
    configured = os.environ.get("DEMO_GUEST_RD_ARCHIVES", "").strip()
    if configured:
        return configured
    from pathlib import Path

    return str(Path(__file__).resolve().parents[2] / "demo_data" / "rd_archives")
