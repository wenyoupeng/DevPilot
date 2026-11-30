"""Revocable, owner-scoped SSE with bounded replay and connection lifetime."""

import asyncio
import json
import time

from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse


def response(jobs, owner, ident, after, session_check, released):
    async def events():
        cursor = after
        deadline = time.monotonic() + 300
        heartbeat = 0
        try:
            while time.monotonic() < deadline:
                if not await run_in_threadpool(session_check):
                    yield "event: expired\ndata: {}\n\n"
                    return
                try:
                    rows = await run_in_threadpool(jobs.events, owner, ident, cursor)
                    job = await run_in_threadpool(jobs.result, owner, ident)
                except ValueError:
                    yield "event: unavailable\ndata: {}\n\n"
                    return
                for row in rows:
                    cursor = max(cursor, row["seq"])
                    yield f"id: {row['seq']}\nevent: {row['kind']}\ndata: {json.dumps(row['payload'], ensure_ascii=False)}\n\n"
                if job["status"] in {"done", "failed", "cancelled"}:
                    yield "event: complete\ndata: " + json.dumps({"status": job["status"]}) + "\n\n"
                    return
                if time.monotonic() - heartbeat > 15:
                    yield ": keepalive\n\n"
                    heartbeat = time.monotonic()
                await asyncio.sleep(0.3)
        finally:
            released()

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
