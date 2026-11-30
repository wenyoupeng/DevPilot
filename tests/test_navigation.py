"""Navigation registry and static asset wiring checks.

These tests are intentionally platform-independent (no POSIX-only paths),
so they run on every OS and cannot be silently skipped.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "devpilot" / "web"
ADMIN_PY = ROOT / "src" / "devpilot" / "api" / "admin.py"

EXPECTED_VIEWS = {
    "ai",
    "library",
    "glossary",
    "retrieval",
    "prompts",
    "skills",
    "skill-factory",
    "employees",
    "overview",
    "eval",
    "models",
    "proxy",
    "tools",
    "connection",
    "events",
    "todos",
    "users",
    "settings",
}


def _app_source() -> str:
    return (WEB / "app.js").read_text(encoding="utf-8")


def _nav_items_block() -> str:
    src = _app_source()
    start = src.index("const NAV_ITEMS")
    end = src.index("const NAV_VIEWS")
    return src[start:end]


def test_nav_registry_covers_all_internal_views():
    block = _nav_items_block()
    views = {m for m in re.findall(r"view:'([a-z-]+)'", block)}
    assert views == EXPECTED_VIEWS, "NAV_ITEMS views mismatch: missing %s, extra %s" % (
        EXPECTED_VIEWS - views,
        views - EXPECTED_VIEWS,
    )


def test_nav_registry_has_reviews_external_link():
    block = _nav_items_block()
    assert "id:'reviews'" in block
    assert "kind:'link'" in block
    assert "/admin/reviews?knowledge_path=" in block
    assert "roles:['owner']" in block


def test_nav_registry_ids_unique_and_categorized():
    block = _nav_items_block()
    ids = re.findall(r"id:'([a-z-]+)'", block)
    assert len(ids) == len(set(ids)), "duplicate NAV_ITEMS ids"
    assert len(ids) == 19, "expected 19 navigation entries, got %d" % len(ids)
    cats = set(re.findall(r"id:'([a-z]+)',label", _app_source().split("const NAV_ITEMS")[0]))
    item_cats = set(re.findall(r"cat:'([a-z]+)'", block))
    assert item_cats <= cats | {"account"}, "items reference unknown categories: %s" % (
        item_cats - cats - {"account"}
    )


def test_nav_views_match_page_titles():
    """Every NAV view must have a page title entry in `labels` and vice versa."""
    src = _app_source()
    labels_block = src[src.index("const labels=") : src.index("const toolTitles")]
    label_keys = set(re.findall(r"(?:'([a-z-]+)'|([a-z]+)):\[", labels_block))
    label_keys = {k for pair in label_keys for k in pair if k}
    views = set(re.findall(r"view:'([a-z-]+)'", _nav_items_block()))
    assert views == label_keys, "NAV_ITEMS vs labels mismatch: %s" % (views ^ label_keys)


def test_index_assets_whitelisted_and_existing():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    refs = set(re.findall(r'(?:src|href)="/admin/([\w.-]+)"', html))
    allowed = set(re.findall(r"['\"]([\w.-]+)['\"]", ADMIN_PY.read_text(encoding="utf-8")))
    assert refs <= allowed, "assets missing from whitelist: %s" % (refs - allowed)
    missing = [name for name in refs if not (WEB / name).exists()]
    assert not missing, "referenced assets do not exist: %s" % missing
    assert "nav.js" in refs


def test_legacy_flat_navigation_removed():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    assert 'id="navigation"' not in html
    assert "nav-label" not in html
    assert "sidebar-bottom" not in html
    assert html.count("data-view=") == 0, "hardcoded menu buttons must not remain in index.html"


def test_nav_storage_namespaced_per_user_and_company():
    src = (WEB / "nav.js").read_text(encoding="utf-8")
    assert "devpilot-nav-v1:" in src
    assert "_platform" in src, "admin namespace must be account-scoped, not company-scoped"
    assert "innerHTML" not in src, "nav.js must not build DOM via innerHTML"
    assert ".style." not in src and "style=" not in src.replace(
        "styles", ""
    ), "nav.js must not mutate inline styles"


def test_web_storage_migrates_legacy_wen_keys():
    src = (WEB / "ui.js").read_text(encoding="utf-8")
    assert "const legacy='wen-'+key.slice('devpilot-'.length)" in src
    assert "storage.setItem(key,value);storage.removeItem(legacy)" in src
    assert "wen-view" not in src and "wen-nav-v1:" not in (WEB / "nav.js").read_text(
        encoding="utf-8"
    )
