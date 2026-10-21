"""Revocable, owner-scoped SSE with bounded replay and connection lifetime."""
import asyncio
import json
import time
from starlette.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool


def response(jobs, owner, ident, after, session_check, released):
    async def events():
        cursor=after
        deadline=time.monotonic()+300
        heartbeat=0
        try:
            while time.monotonic()<deadline:
                if not await run_in_threadpool(session_check):
                    yield 'event: expired\ndata: {}\n\n'
                    return
                rows=await run_in_threadpool(jobs.events,owner,ident,cursor)
                for row in rows:
                    cursor=max(cursor,row['seq'])
                    yield f"id: {row['seq']}\nevent: {row['kind']}\ndata: {json.dumps(row['payload'],ensure_ascii=False)}\n\n"
                job=await run_in_threadpool(jobs.result,owner,ident)
                if job['status'] in {'done','failed','cancelled'}:
                    yield 'event: complete\ndata: '+json.dumps({'status':job['status']})+'\n\n'
                    return
                if time.monotonic()-heartbeat>15:
                    yield ': keepalive\n\n'; heartbeat=time.monotonic()
                await asyncio.sleep(.3)
        finally:
            released()
    return StreamingResponse(events(),media_type='text/event-stream',headers={
        'Cache-Control':'no-store','X-Accel-Buffering':'no','Connection':'keep-alive'})
