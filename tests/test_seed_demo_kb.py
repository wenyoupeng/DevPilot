"""Tests for the demo knowledge-base seeding utility."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, cast

from devpilot.auth.store import AuthStore

PASSWORD = "correct-horse-demo-password"


def load_seed_module() -> Any:
    file = Path(__file__).resolve().parents[1] / "scripts" / "seed_demo_kb.py"
    spec = importlib.util.spec_from_file_location("seed_demo_kb", file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def valid_bug() -> str:
    return """---
type: bug
project: order-core
title: 测试案例
status: resolved
created: 2026-01-05
updated: 2026-01-06
---

# 测试案例

## 现象

订单组在测试环境观察到一次可复现的告警。

## 根因

测试数据确认是演示用的单例根因。

## 排查步骤

1. 查询 `order_credit_occupy`。
2. 对比应用日志。

## 解决方案

执行演示修复并补充回归用例。

## 验证结果

同一用例连续执行三次均通过。

## 适用范围

仅适用于 order-core 演示语料。

## 来源

订单组 2026-01-06 复盘记录。
"""


def write_case(
    corpus: Path, name: str = "BUG-2026-0105-测试案例.md", content: str | None = None
) -> Path:
    target = corpus / "acme-travel" / "项目" / "order-core" / "故障案例" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content or valid_bug(), encoding="utf-8", newline="\n")
    return target


def run_seed(
    module: Any, monkeypatch, corpus: Path, library_parent: Path, state: Path, *extra: str
) -> int:
    monkeypatch.setattr(module, "CORPUS_ROOT", corpus)
    return cast(
        int,
        module.main(
            [
                "--company",
                "acme-travel",
                "--library-root",
                str(library_parent),
                "--state",
                str(state),
                *extra,
            ]
        ),
    )


def test_seed_is_idempotent(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    source = write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"

    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 0
    first = capsys.readouterr().out
    assert "validated=1 written=1 skipped=0 removed=0" in first

    target = library_parent / "acme-travel" / "项目" / "order-core" / "故障案例" / source.name
    assert target.read_text(encoding="utf-8") == valid_bug()

    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 0
    second = capsys.readouterr().out
    assert "validated=1 written=0 skipped=1 removed=0" in second


def test_seed_removes_stale_demo_file(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    source = write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"

    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 0
    capsys.readouterr()
    source.unlink()
    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 0
    second = capsys.readouterr().out
    assert "validated=0 written=0 skipped=0 removed=1" in second

    target = library_parent / "acme-travel" / "项目" / "order-core" / "故障案例" / source.name
    assert not target.exists()
    manifest = json.loads(
        (library_parent / "acme-travel" / ".demo-seed-manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["files"] == {}


def test_seed_rejects_invalid_corpus_before_copying(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    invalid = valid_bug().replace("## 根因\n\n测试数据确认是演示用的单例根因。\n\n", "")
    write_case(corpus, content=invalid)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"

    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 2
    captured = capsys.readouterr()
    assert "缺少有效章节：根因" in captured.err
    assert not (library_parent / "acme-travel").exists()


def test_seed_refuses_to_overwrite_unmanaged_file(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    source = write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"
    target = library_parent / "acme-travel" / "项目" / "order-core" / "故障案例" / source.name
    target.parent.mkdir(parents=True)
    target.write_text(
        "这是管理员手工维护的知识，不属于演示语料。\n", encoding="utf-8", newline="\n"
    )

    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index") == 2
    captured = capsys.readouterr()
    assert "拒绝覆盖非演示文件" in captured.err
    assert target.read_text(encoding="utf-8") == "这是管理员手工维护的知识，不属于演示语料。\n"
    assert not (library_parent / "acme-travel" / ".demo-seed-manifest.json").exists()


def test_register_demo_companies_with_default_admin(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"
    store = AuthStore(state, state / "legacy-auth.json")
    store.create_user("platform_admin", PASSWORD, "admin")

    assert (
        run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index", "--register")
        == 0
    )
    out = capsys.readouterr().out
    assert "registration: companies=acme-travel,acme-hotel admin=platform_admin" in out

    companies = {row["name"]: row["projects"] for row in store.companies()}
    assert companies["acme-travel"] == {
        "order-core": "order-core",
        "gateway-infra": "gateway-infra",
        "devpilot-arch": "devpilot-arch",
    }
    assert companies["acme-hotel"] == {"pms-sync": "pms-sync", "settlement": "settlement"}


def test_register_fails_clearly_without_enabled_admin(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"

    assert (
        run_seed(module, monkeypatch, corpus, library_parent, state, "--skip-index", "--register")
        == 2
    )
    captured = capsys.readouterr()
    assert "没有已启用的平台管理员" in captured.err
    assert not (library_parent / "acme-travel").exists()


def test_force_rebuild_is_passed_to_indexing_chain(tmp_path, monkeypatch, capsys):
    module = load_seed_module()
    corpus = tmp_path / "corpus"
    write_case(corpus)
    library_parent = tmp_path / "library"
    state = tmp_path / "state"
    calls = []

    def fake_index(default_root, index_state, company, rebuild):
        calls.append((default_root, index_state, company, rebuild))
        return {"indexed": 1, "skipped": 0, "unchanged": 0, "chunks": 3}

    monkeypatch.setattr(module, "build_company_index", fake_index)
    assert run_seed(module, monkeypatch, corpus, library_parent, state, "--force") == 0
    out = capsys.readouterr().out
    assert calls == [
        (library_parent.resolve() / "acme-travel", state.resolve(), "acme-travel", True)
    ]
    assert "index=rebuilt stats={'indexed': 1, 'skipped': 0, 'unchanged': 0, 'chunks': 3}" in out
