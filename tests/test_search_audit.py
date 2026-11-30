import json

from devpilot.auth.store import AuthStore


def test_search_details_are_scoped_and_credentials_are_not_saved(tmp_path):
    store = AuthStore(tmp_path, tmp_path / "auth.json")
    arguments = {"query": "故障案例", "limit": 10}
    result = {"result": {"matches": [{"path": "项目/A/案例.md"}]}}
    store.record_search_detail("alice", "company-a", arguments, result)
    store.record_search_detail("alice", "company-a", {"query": "Bearer sensitive-value"}, result)
    rows = store.search_details("alice", "company-a")
    assert rows[0]["result"]["recording_status"] == "contains_sensitive_data"
    assert rows[1]["arguments"] == arguments
    assert rows[1]["result"] == result
    key = "kbm_" + "A" * 43
    store.record_search_detail("alice", "company-a", {"query": key}, result)
    store.record_search_detail("alice", "company-a", arguments, {"text": key})
    store.record_search_detail("alice", "company-a", arguments, {"text": "x" * 140000})
    rows = store.search_details("alice", "company-a")
    assert [r["result"]["recording_status"] for r in rows[:3]] == [
        "too_large",
        "contains_sensitive_data",
        "contains_sensitive_data",
    ]
    assert key not in json.dumps(rows)
    assert key.encode() not in store.path.read_bytes()
    assert store.search_details("bob", "company-a") == []
    assert store.search_details("alice", "company-b") == []
    store.audit("alice", "kb_search", True, 5, 1)
    store.audit("alice", "kb_search", True, 5, 0)
    store.audit("alice", "kb_search", False, 5)
    assert [r["search_matches"] for r in store.statistics("alice")] == [1, 0, None]
