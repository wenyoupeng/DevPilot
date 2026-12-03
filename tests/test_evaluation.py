import hashlib
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from devpilot.evaluation import (
    EvalStore,
    aggregate,
    clean,
    commit_folder,
    export_cases,
    verified_bundle,
)
from test_admin import ORIGIN, login

COMPANY = "acme-travel"
RUN = "20261022-113039-a5b06d"


def raw_case(ident="A-001", passed=True, score=0, error=None):
    return {
        "testCase": {
            "id": ident,
            "vars": {"question": "如何检查？"},
            "metadata": {
                "expected_sources": ["项目/demo/故障案例/test.md"],
                "checkpoints": ["检查"],
            },
        },
        "provider": {"id": "devpilot-agent"},
        "success": passed,
        "score": 0.8,
        "response": {
            "output": {
                "markdown": "# 检查\n\n<script>alert(1)</script>",
                "model": "test-model",
                "latency_ms": 150,
                "citations": [
                    {"path": "项目/demo/故障案例/test.md", "start_line": 3, "end_line": 8}
                ],
                "error": error,
                "isError": bool(error),
            }
        },
        "gradingResult": {
            "componentResults": [
                {
                    "assertion": {"metric": "missing_steps"},
                    "pass": True,
                    "score": score,
                    "reason": "需要补充证据",
                }
            ]
        },
    }


def bundle(
    root,
    run_id=RUN,
    company=COMPANY,
    rows=None,
    legacy=False,
    test_hash="a" * 64,
    rules_hash="b" * 64,
):
    cases = export_cases(
        {"results": {"results": rows if rows is not None else [raw_case()]}}, run_id, company
    )
    manifest = {
        "run_id": run_id,
        "suite": "端到端",
        "finished_at": "2026-10-22T11:32:38+08:00",
        "test_set_sha256": test_hash,
        "eval_rules_sha256": rules_hash,
        "knowledge_base": {
            "vault_path": "C:/Users/private/file",
            "server_index": {"knowledge_path": company},
        },
        "metrics": aggregate(cases["cases"]),
        "sanitized": True,
    }
    if not legacy:
        manifest.update(schema_version=2, knowledge_path=company)
    folder = root / "runs" / run_id
    folder.mkdir(parents=True)
    payload = {
        "manifest.json": json.dumps(manifest, ensure_ascii=False).encode(),
        "summary.md": b"# summary",
    }
    if not legacy:
        payload["cases.json"] = json.dumps(cases, ensure_ascii=False).encode()
    write_bundle(folder, payload)
    return folder, cases


def write_bundle(folder, payload):
    for name, content in payload.items():
        (folder / name).write_bytes(content)
    (folder / "payload_sha256.json").write_text(
        json.dumps(
            {
                "files": {
                    name: hashlib.sha256(content).hexdigest() for name, content in payload.items()
                }
            }
        )
    )


def test_scores_keep_boolean_and_numeric_separate():
    data = export_cases({"results": {"results": [raw_case()]}}, RUN, COMPANY)
    metrics = aggregate(data["cases"])
    assert metrics["passed"] == 1
    assert metrics["assertions"]["missing_steps"] == {"total": 1, "passed": 1, "score": 0}
    assert metrics["hit_at_1"] is None
    assert data["cases"][0]["citations"][0]["start_line"] == 3
    assert "config" not in data


def test_redaction_and_truncation(monkeypatch):
    monkeypatch.setenv("DEVPILOT_MCP_AUTH", "SyntheticExactCredential")
    text = clean(
        "SyntheticExactCredential Basic QUJDRA== token=private-value C:\\Users\\test\\secret.txt sk-abcdefghijklmnop"
    )
    assert not any(
        x in text
        for x in (
            "SyntheticExactCredential",
            "QUJDRA",
            "private-value",
            "Users",
            "abcdefghijklmnop",
        )
    )
    assert clean("a" * 100, 10).endswith("[内容已截断]")
    assert clean("https://example.org/path") == "https://example.org/path"
    assert "private" not in clean('{"password":"private"}')


def test_transport_errors_are_not_assertion_failures():
    data = export_cases(
        {
            "results": {
                "results": [raw_case(passed=False, error="请求超时"), raw_case("A-002", False)]
            }
        },
        RUN,
        COMPANY,
    )
    assert [c["outcome"] for c in data["cases"]] == ["timeout", "assertion_failed"]


def test_listing_legacy_corrupt_and_other_company(tmp_path):
    bundle(tmp_path, legacy=True)
    bundle(tmp_path, RUN + "-other", "另一公司")
    bad, _ = bundle(tmp_path, RUN + "-bad")
    (bad / "summary.md").write_text("tampered")
    store = EvalStore(tmp_path)
    result = store.listing(COMPANY, {})
    assert result["total"] == 1 and result["invalid_archives"] == 1
    assert not result["runs"][0]["details_available"]
    assert "vault_path" not in json.dumps(store.get(RUN, COMPANY))
    with pytest.raises(FileNotFoundError):
        store.get(RUN + "-other", COMPANY)
    with pytest.raises(ValueError):
        store.get("../outside", COMPANY)
    with pytest.raises(ValueError):
        store.listing(COMPANY, {"page_size": "10000"})


def test_supplement_is_bound_to_original_and_keeps_manifest(tmp_path):
    folder, cases = bundle(tmp_path, legacy=True)
    before = (folder / "manifest.json").read_bytes()
    cases["source_manifest_sha256"] = hashlib.sha256(before).hexdigest()
    extra = tmp_path / "details" / RUN
    extra.mkdir(parents=True)
    write_bundle(extra, {"cases.json": json.dumps(cases).encode()})
    store = EvalStore(tmp_path)
    assert store.get(RUN, COMPANY)["details_available"]
    cases["source_manifest_sha256"] = "f" * 64
    write_bundle(extra, {"cases.json": json.dumps(cases).encode()})
    assert store.get(RUN, COMPANY)["details_error"]
    assert (folder / "manifest.json").read_bytes() == before


def test_atomic_commit_rejects_external_empty_destination(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    (source / "data").write_text("preserve")
    with pytest.raises(FileExistsError):
        commit_folder(source, dest)
    assert (source / "data").read_text() == "preserve" and not list(dest.iterdir())


@pytest.mark.skipif(sys.platform == "win32", reason="Linux ctime行为")
def test_cache_detects_same_size_same_mtime_tampering(tmp_path):
    import os

    folder, _ = bundle(tmp_path)
    store = EvalStore(tmp_path)
    store.get(RUN, COMPANY)
    path = folder / "summary.md"
    before = path.stat()
    import time

    deadline = time.monotonic() + 2
    while True:
        path.write_bytes(b"# changed")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        if path.stat().st_ctime_ns != before.st_ctime_ns:
            break
        if time.monotonic() >= deadline:
            pytest.fail("文件系统未在 2 秒内更新 ctime，无法验证篡改检测")
        time.sleep(0.003)
    with pytest.raises(ValueError):
        store.get(RUN, COMPANY)


def test_compare_versions_and_missing_cases(tmp_path):
    bundle(tmp_path)
    bundle(tmp_path, RUN + "-next", rows=[raw_case(passed=False), raw_case("A-002")])
    store = EvalStore(tmp_path)
    diff = store.compare(RUN, RUN + "-next", COMPANY)
    assert diff["comparable"] and diff["deltas"]["pass_rate"] == -0.5
    assert {c["change"] for c in diff["changes"]} == {"regression", "added"}
    bundle(tmp_path, RUN + "-v3", test_hash="c" * 64)
    diff = store.compare(RUN, RUN + "-v3", COMPANY)
    assert not diff["comparable"] and diff["deltas"] == {}


def test_no_links_and_oversized_payload(tmp_path):
    folder, _ = bundle(tmp_path)
    with (folder / "summary.md").open("wb") as f:
        f.truncate(5 * 1024 * 1024 + 1)
    with pytest.raises(ValueError):
        verified_bundle(folder)


@pytest.mark.parametrize(
    "field,value", [("knowledge_base", "bad"), ("metrics", []), ("schema_version", 99)]
)
def test_malformed_archive_is_isolated(tmp_path, field, value):
    folder, _ = bundle(tmp_path)
    manifest = json.loads((folder / "manifest.json").read_bytes())
    manifest[field] = value
    write_bundle(folder, {"manifest.json": json.dumps(manifest).encode(), "summary.md": b"summary"})
    result = EvalStore(tmp_path).listing(COMPANY, {})
    assert result["total"] == 0 and result["invalid_archives"] == 1


@pytest.mark.parametrize("field", ["test_id", "score", "latency_ms"])
def test_missing_case_contract_field_is_rejected(tmp_path, field):
    folder, cases = bundle(tmp_path)
    del cases["cases"][0][field]
    write_bundle(
        folder,
        {
            "manifest.json": (folder / "manifest.json").read_bytes(),
            "summary.md": b"summary",
            "cases.json": json.dumps(cases).encode(),
        },
    )
    result = EvalStore(tmp_path).listing(COMPANY, {})
    assert result["total"] == 0 and result["invalid_archives"] == 1


@pytest.mark.skipif(sys.platform == "win32", reason="生产Linux符号链接校验")
def test_symlink_and_cached_tampering_rejected(tmp_path):
    folder, _ = bundle(tmp_path)
    store = EvalStore(tmp_path)
    assert store.get(RUN, COMPANY)["details_available"]
    target = folder / "summary.md"
    target.unlink()
    target.symlink_to(folder / "manifest.json")
    with pytest.raises(ValueError):
        store.get(RUN, COMPANY)


def test_details_archive_cli_preserves_original(tmp_path):
    folder, cases = bundle(tmp_path, legacy=True)
    raw = (folder / "manifest.json").read_bytes()
    cases["source_manifest_sha256"] = hashlib.sha256(raw).hexdigest()
    extra = tmp_path / "details-inbox" / RUN
    extra.mkdir(parents=True)
    write_bundle(extra, {"cases.json": json.dumps(cases).encode()})
    script = Path(__file__).resolve().parents[1] / "eval/脚本/lib/eval_archive.py"
    cmd = [sys.executable, str(script), "--base", str(tmp_path), "--run", RUN, "--details"]
    result = subprocess.run(cmd, capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert (folder / "manifest.json").read_bytes() == raw
    assert EvalStore(tmp_path).get(RUN, COMPANY)["details_available"]


@pytest.mark.skipif(sys.platform == "win32", reason="生产Linux进程锁")
def test_concurrent_archive_has_single_winner(tmp_path):
    folder, _ = bundle(tmp_path)
    incoming = tmp_path / "inbox" / RUN
    incoming.parent.mkdir()
    original = (folder / "manifest.json").read_bytes()
    folder.rename(incoming)
    script = Path(__file__).resolve().parents[1] / "eval/脚本/lib/eval_archive.py"
    cmd = [sys.executable, str(script), "--base", str(tmp_path), "--run", RUN]
    processes = [
        subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)
    ]
    codes = []
    for process in processes:
        process.communicate(timeout=15)
        codes.append(process.returncode)
    assert sorted(codes) == [0, 3]
    assert (tmp_path / "runs" / RUN / "manifest.json").read_bytes() == original
    assert len((tmp_path / "runs" / "index.jsonl").read_text().splitlines()) == 1


@pytest.mark.asyncio
async def test_admin_company_acl_and_pagination(accounts, tmp_path):
    server, _, _ = accounts
    bundle(tmp_path)
    bundle(tmp_path, RUN + "-other", company="另一公司")
    server.app.evaluations = EvalStore(tmp_path)
    # app is AdminWeb wrapped directly by server.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=server.app), base_url=ORIGIN
    ) as client:
        assert (await client.get("/api/admin/eval/runs")).status_code == 401
        await login(client, "qa_viewer")
        assert (await client.get("/api/admin/eval/runs")).status_code == 403
        await login(client)
        response = await client.get("/api/admin/eval/runs")
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 1
        assert (await client.get("/api/admin/eval/runs/" + RUN + "-other")).status_code == 404
        assert (
            await client.get(
                "/api/admin/eval/runs",
                headers={"X-Knowledge-Path": "%E5%8F%A6%E4%B8%80%E5%85%AC%E5%8F%B8"},
            )
        ).status_code == 403
        details = await client.get("/api/admin/eval/runs/" + RUN + "/cases")
        case = details.json()["cases"][0]
        assert "answer" not in case
        r = await client.get("/api/admin/eval/runs/" + RUN + "/cases/" + case["case_id"])
        assert r.json()["assertions"][0]["score"] == 0
        assert (await client.get("/api/admin/eval/runs?page=-1")).status_code == 400


def test_archive_command_checks_corruption_and_duplicates(tmp_path):
    folder, _ = bundle(tmp_path)
    incoming = tmp_path / "inbox" / RUN
    incoming.parent.mkdir()
    folder.rename(incoming)
    script = Path(__file__).resolve().parents[1] / "eval/脚本/lib/eval_archive.py"
    command = [sys.executable, str(script), "--base", str(tmp_path), "--run", RUN]
    result = subprocess.run(command, capture_output=True)
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    incoming.mkdir()
    assert subprocess.run(command, capture_output=True).returncode == 3
