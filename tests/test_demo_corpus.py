"""End-to-end demo corpus verification: real 55-document corpus, seeded and retrieved.

Runs the actual seed script against the shipped `demo_data/kb` corpus, then exercises
the standard Knowledge retrieval chain (SQLite FTS5 lexical mode, the same fallback the
server uses when vector retrieval is unavailable) to prove identifier recall and
cross-tenant physical isolation. POSIX/Milvus vector indexing is covered separately.
"""

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from devpilot.knowledge.core import Knowledge


def load_seed_module() -> Any:
    file = Path(__file__).resolve().parents[1] / "scripts" / "seed_demo_kb.py"
    spec = importlib.util.spec_from_file_location("seed_demo_kb", file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    base = tmp_path_factory.mktemp("demo-corpus")
    library, state = base / "library", base / "state"
    state.mkdir()
    module = load_seed_module()
    rc = module.main(
        ["--company", "all", "--library-root", str(library), "--state", str(state), "--skip-index"]
    )
    assert rc == 0
    return module, library, state


class FilesystemKnowledge:
    """Plain-filesystem stand-in exposing the exact surface retrieval uses.

    The real Knowledge class enforces POSIX dir_fd/O_NOFOLLOW filesystem safety and
    only instantiates on Linux (CI runs the posix variant below). Retrieval itself —
    tokenization, FTS5 ranking, project/shared filtering — is platform-independent
    and is what this test exercises against the real 55-document corpus.
    """

    def __init__(self, root: Path, state: Path, projects, company: str):
        self.root, self.state, self.company = root, state, company
        self.allowed_projects = set(projects)
        self.shared_read = True

    def _notes(self, scan_state=None):
        for path in sorted(self.root.rglob("*.md")):
            yield path.relative_to(self.root).as_posix()

    def raw(self, name):
        return (self.root / name).read_bytes()

    def search(self, query, limit=None, project="", doc_type="", config=None):
        from devpilot.knowledge.retrieval import retrieve

        return retrieve(self, query, limit, project, doc_type, config)


def knowledge(module, library: Path, state: Path, company: str):
    info = module.demo_company_info(company)
    projects = set(info["projects"].values())
    if os.name != "posix":
        return FilesystemKnowledge(library / company, state, projects, company)
    kb = Knowledge(
        library / company,
        state,
        enforce_quota=False,
        allowed_projects=projects,
        shared_read=True,
    )
    kb.__dict__["company"] = company
    return kb


def search(kb, query, project=""):
    return kb.search(query, 5, project, config={"mode": "lexical"})["matches"]


def paths(matches):
    return [m["path"] for m in matches]


def test_corpus_counts(seeded):
    module, library, _state = seeded
    root = module.CORPUS_ROOT
    travel = list((root / "acme-travel").rglob("*.md"))
    hotel = list((root / "acme-hotel").rglob("*.md"))
    content = [p for p in travel + hotel if p.name not in {"项目说明.md", "00-知识库首页.md"}]
    assert len(content) == 55, f"expected exactly 55 content documents, got {len(content)}"
    breakdown = {}
    for p in content:
        parts = p.relative_to(root).parts
        key = parts[0] + "/" + (parts[2] if parts[1] == "项目" else "共享知识")
        breakdown[key] = breakdown.get(key, 0) + 1
    assert breakdown == {
        "acme-travel/order-core": 12,
        "acme-travel/gateway-infra": 10,
        "acme-travel/共享知识": 8,
        "acme-travel/devpilot-arch": 10,
        "acme-hotel/pms-sync": 8,
        "acme-hotel/settlement": 7,
    }
    # Seeding mirrored everything into the physical per-company libraries.
    assert len(list((library / "acme-travel").rglob("*.md"))) == len(travel)
    assert len(list((library / "acme-hotel").rglob("*.md"))) == len(hotel)


def test_identifier_recall_order_core(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-travel")
    hits = paths(search(kb, "ERR_CREDIT_LOCK_TIMEOUT 占扣超时怎么排查"))
    assert any("BUG-2026-0301" in p for p in hits), hits


def test_identifier_recall_self_architecture(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-travel")
    hits = paths(search(kb, "clone-per-task 为什么不用 git worktree"))
    assert any("clone-per-task" in p for p in hits), hits
    hits = paths(search(kb, "score_kind RRF 三路召回"))
    assert any("devpilot-arch" in p for p in hits), hits


def test_project_filter_includes_shared(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-travel")
    hits = paths(search(kb, "发版检查清单 灰度 停止条件", project="order-core"))
    assert any(p.startswith("共享知识/") for p in hits), hits


def test_cross_tenant_isolation_travel_cannot_see_hotel(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-travel")
    # Hotel identifiers are physically absent from the acme-travel library:
    # no retrieval path can surface them, which is what the guest demo demonstrates.
    hits = paths(search(kb, "RoomInventoryLock ERR_PMS_CHANNEL_DRIFT"))
    assert not any("pms-sync" in p or "settlement" in p for p in hits), hits
    hits = paths(search(kb, "ERR_PMS_CHANNEL_DRIFT 是什么原因"))
    assert not any("pms-sync" in p for p in hits), hits


def test_cross_tenant_isolation_hotel_cannot_see_travel(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-hotel")
    hits = paths(search(kb, "OrderCreditService ERR_CREDIT_LOCK_TIMEOUT"))
    assert not any(
        "order-core" in p or "gateway-infra" in p or "devpilot-arch" in p for p in hits
    ), hits


def test_identifier_recall_hotel(seeded):
    module, library, state = seeded
    kb = knowledge(module, library, state, "acme-hotel")
    hits = paths(search(kb, "ERR_PMS_CHANNEL_DRIFT 房态码漂移"))
    assert any("BUG-2026-0129" in p for p in hits), hits
    hits = paths(search(kb, "NightAuditJob 夜审 关账"))
    assert any("settlement" in p for p in hits), hits
