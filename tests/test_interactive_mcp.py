import asyncio
import hashlib
import json
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
import httpx2
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import ElicitResult

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX knowledge runtime")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice,expected",
    [("accept", "queued"), ("decline", "not_submitted"), ("cancel", "not_submitted")],
)
@pytest.mark.parametrize("connection", ["http", "stdio"])
async def test_real_http_session_elicits_and_binds_key(
    accounts, unused_tcp_port, choice, expected, connection, tmp_path
):
    s, owner, _ = accounts
    identity = s.store.identity(owner)
    token = s.store.create_key(identity, "interactive")["token"]
    other = s.store.create_key(identity, "other")["token"]
    address = f"127.0.0.1:{unused_tcp_port}"
    s.security.allowed_hosts.append(address)
    server = uvicorn.Server(
        uvicorn.Config(
            s.app, host="127.0.0.1", port=unused_tcp_port, log_level="error", access_log=False
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            if task.done():
                await task
            await asyncio.sleep(0.01)
        assert server.started
        calls = []

        async def consent(context, params):
            assert "隔离验收" in params.message
            calls.append(params.message)
            # A pending user confirmation is active, even if its start time is
            # older than the idle timeout. The response must still be accepted.
            bound = s.transport.bindings[session_id]
            s.transport.bindings[session_id] = (bound[0], time.monotonic() - 2000)
            return ElicitResult(
                action=choice, content={"submit": True} if choice == "accept" else None
            )

        async with AsyncExitStack() as stack:
            if connection == "http":
                http = await stack.enter_async_context(
                    httpx2.AsyncClient(headers={"Authorization": "Bearer " + token})
                )
                read, write = await stack.enter_async_context(
                    streamable_http_client("http://" + address + "/mcp", http_client=http)
                )
            else:
                origin = "http://" + address
                source = Path(__file__).parents[1] / "src/devpilot/clients/install.py"
                helper = tmp_path / "devpilot-client.py"
                helper.write_text(
                    source.read_text().replace(
                        'ORIGIN = "https://demo.example.com"', "ORIGIN = " + repr(origin)
                    )
                )
                company = "acme-travel"
                company_id = hashlib.sha256(company.encode()).hexdigest()[:16]
                helper.with_name("client.json").write_text(
                    json.dumps(
                        {
                            "profiles": {
                                company: {
                                    "knowledge_path": company,
                                    "mcp_url": origin + "/mcp/" + company_id,
                                }
                            }
                        }
                    )
                )
                env = dict(os.environ, DEVPILOT_MCP_AUTH="Bearer " + token)
                read, write = await stack.enter_async_context(
                    stdio_client(
                        StdioServerParameters(
                            command=sys.executable,
                            args=[str(helper), "bridge", "--company", company],
                            env=env,
                        )
                    )
                )
            if True:
                async with ClientSession(
                    read, write, elicitation_callback=consent, read_timeout_seconds=15
                ) as client:
                    await client.initialize()
                    assert len(s.transport.bindings) == 1
                    session_id = next(iter(s.transport.bindings))
                    async with httpx.AsyncClient() as attacker:
                        stolen = await attacker.get(
                            "http://" + address + "/mcp",
                            headers={
                                "Authorization": "Bearer " + other,
                                "MCP-Session-Id": session_id,
                                "Accept": "text/event-stream",
                            },
                        )
                        assert stolen.status_code == 403
                    arguments = {
                        "knowledge_path": "acme-travel",
                        "path": "项目/finance/故障案例/interactive-test.md",
                        "content": "## 现象\n隔离验收请求超时。\n## 排查结果\n测试数据，尚未确认原因。",
                    }
                    preview = await client.call_tool("kb_preview_save", arguments)
                    assert not preview.is_error
                    body = preview.structured_content or json.loads(preview.content[0].text)
                    arguments.update(content=body["content"], preview_id=body["preview_id"])
                    result = await client.call_tool("kb_confirm_save", arguments)
                    assert not result.is_error
                    response = result.structured_content or json.loads(result.content[0].text)
                    assert response["status"] == expected and len(calls) == 1
                    if choice == "accept":
                        again = await client.call_tool("kb_confirm_save", arguments)
                        assert not again.is_error and len(calls) == 1
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
