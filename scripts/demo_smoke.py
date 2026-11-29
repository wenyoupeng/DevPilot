"""Exercise the running demo over HTTP without exposing its generated secrets."""

import json
import time
from urllib.parse import urlsplit

import httpx
from demo import DOCUMENT, PORT, PRIMARY, QUERY, RD_ACCEPTANCE, RD_REQUIREMENTS, REPORT, SECONDARY, SESSION_FILE


def checked(response: httpx.Response, expected: int = 200) -> httpx.Response:
    if response.status_code != expected:
        raise RuntimeError(f"{response.request.method} {response.request.url.path} returned {response.status_code}")
    return response


def poll(client: httpx.Client, path: str, field: str, accepted: str, **kwargs) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        payload = checked(client.get(path, **kwargs)).json()
        if not isinstance(payload, dict):
            raise RuntimeError(f"{path} returned an unexpected response")
        state = payload[field] if field == "status" else payload[field]["status"]
        if state == accepted:
            return payload
        if state in {"failed", "cancelled", "waiting_info", "waiting_approval", "waiting_user"}:
            raise RuntimeError(f"{path} entered {state}")
        time.sleep(0.25)
    raise TimeoutError(f"{path} did not reach {accepted}")


def mcp_search(client: httpx.Client, company_id: str, headers: dict[str, str], expected: int = 200):
    return checked(
        client.post(
            f"/mcp/{company_id}",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "kb_search", "arguments": {"query": QUERY, "limit": 3}},
            },
        ),
        expected,
    )


def main() -> None:
    credentials = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    direct = f"http://127.0.0.1:{credentials.get('server_port', PORT)}"
    origin = credentials["origin"]
    host = {"Host": urlsplit(origin).netloc}
    with httpx.Client(base_url=direct, headers=host, trust_env=False, timeout=10) as client:
        checked(client.get("/healthz"))
        checked(client.get("/admin/"))
        response = checked(
            client.post(
                "/api/admin/login",
                headers={"Origin": origin},
                json={"username": credentials["username"], "password": credentials["password"]},
            )
        )
        assert response.json()["user"]["company"] == PRIMARY
        web = {"Origin": origin, "X-CSRF-Token": response.json()["csrf"]}
        mcp = {
            "Authorization": "Bearer " + credentials["mcp_token"],
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        }
        result = mcp_search(client, credentials["primary_id"], mcp).json()["result"]
        assert not result["isError"]
        search = result.get("structuredContent")
        if search is None:
            text = next(item["text"] for item in result["content"] if item["type"] == "text")
            search = json.loads(text)
        assert any(match["path"] == DOCUMENT for match in search["matches"]), search
        mcp_search(client, credentials["secondary_id"], mcp, expected=403)
        print("Web login, lexical MCP search and cross-tenant HTTP 403")
        answer = checked(client.post("/api/admin/ai/jobs", headers=web, json={"kind": "ask", "question": QUERY})).json()
        answer = poll(client, "/api/admin/ai/result", "status", "done", params={"id": answer["job_id"]})["result"]
        assert answer["citations"][0]["path"] == DOCUMENT and "TTL" in answer["markdown"]
        assert isinstance(answer["confidence"]["reasons"], list) and answer["confidence"]["meaning"]
        print("Mock AI answer contains a verified document reference")
        employee = credentials["employee"]
        task = checked(
            client.post(
                f"/api/admin/rd/employees/{employee}/tasks",
                headers=web,
                json={"requirements": RD_REQUIREMENTS, "acceptance": RD_ACCEPTANCE},
            )
        ).json()["task"]
        task_path = "/api/admin/rd/tasks/" + task["id"]
        detail = poll(client, task_path, "task", "succeeded")
        artifact = next(record for record in detail["artifacts"] if record["kind"] == "test_report")
        report = checked(client.get(f"{task_path}/artifacts/{artifact['id']}"))
        assert report.content == REPORT.encode("utf-8")
        print("RD queue finished and served its simulated artifact")

    with httpx.Client(base_url=direct, headers=host, trust_env=False, timeout=10) as guest:
        user = checked(
            guest.post(
                "/api/admin/login",
                headers={"Origin": origin},
                json={"username": credentials["guest_username"], "password": credentials["guest_password"]},
            )
        ).json()["user"]
        assert user["company"] == SECONDARY
        checked(guest.get("/api/admin/rd/employees"), 403)
        print("Guest account sees a separate tenant and cannot open the RD queue")


if __name__ == "__main__":
    main()
