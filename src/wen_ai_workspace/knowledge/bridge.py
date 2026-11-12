"""Bounded Unix-socket retrieval inside kb-mcp, the only Milvus owner process."""
import asyncio
import errno
from contextlib import asynccontextmanager
import hmac
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import time

MAX_REQUEST = 48 * 1024
MAX_RESPONSE = 768 * 1024
TIMEOUT = 45


def job_context(jobs, store, tenants, request):
    """Resolve company and scope from a live queue lease, never from client input."""
    if not isinstance(request, dict) or set(request) not in (
            {'job_id', 'claim_token', 'query'}, {'job_id', 'claim_token', 'sources'}):
        raise ValueError('无效检索请求')
    for key in ('job_id', 'claim_token'):
        if not isinstance(request[key], str) or not re.fullmatch('[a-f0-9]{32}', request[key]):
            raise ValueError('无效检索任务')
    if 'query' in request:
        query = request['query']
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError('检索问题限1–500字')
    else:
        sources = request['sources']
        if not isinstance(sources, list) or len(sources) > 20:
            raise ValueError('来源版本复核参数无效')
        for source in sources:
            if not isinstance(source, dict) or set(source) != {'path', 'sha256'} or not isinstance(source['path'], str) or len(source['path']) > 500 or not isinstance(source['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', source['sha256']):
                raise ValueError('来源版本复核参数无效')
    with jobs.db() as db:
        row = db.execute('SELECT * FROM jobs WHERE id=?', (request['job_id'],)).fetchone()
    if not row or row['status'] != 'running' or row['kind'] not in {'ask', 'daily', 'weekly'} or not hmac.compare_digest(
            row['claim_token'] or '', request['claim_token']):
        raise ValueError('检索任务已失效，请重新提交')
    _, info, kb = tenants.retrieval_scope(row['owner'], row['company'])
    scope = {'projects': sorted(set(info['projects'].values())), 'shared_read': True, 'unrestricted': True}
    jobs.authorize_scope(row['owner'], row['company'], scope, job_id=row['id'])
    with jobs.db() as db:
        jobs._conversation(db, row['owner'], row['conversation_id'], row['company'])
    if 'sources' in request:
        from wen_ai_workspace.knowledge.context import source_versions
        return source_versions(kb, sources)
    from wen_ai_workspace.knowledge.context import retrieve_context
    from wen_ai_workspace.knowledge.retrieval import company_config
    return retrieve_context(kb, query.strip(), company_config(row['company']))


def peer_uid(conn):
    return struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


@asynccontextmanager
async def serve(path, dispatch, worker_uid=None):
    """The runtime directory is service-owned; only worker identity gets a socket ACL."""
    path = Path(path)
    parent = path.parent.stat()
    if path.parent.is_symlink() or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ValueError('检索通信目录权限无效')
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError('检索通信路径无效')
        path.unlink()
    worker_uid = os.getuid() if worker_uid is None else worker_uid
    slots = asyncio.Semaphore(4)
    clients = set()

    async def handle(reader, writer):
        clients.add(writer)
        try:
            if peer_uid(writer.get_extra_info('socket')) != worker_uid:
                return
            async with asyncio.timeout(TIMEOUT):
                size = struct.unpack('!I', await reader.readexactly(4))[0]
                if not 0 < size <= MAX_REQUEST:
                    raise ValueError('检索请求过大')
                request = json.loads(await reader.readexactly(size))
                async with slots:
                    result = await asyncio.to_thread(dispatch, request)
                response = {'result': result}
        except ValueError as exc:
            response = {'error': str(exc)}
        except Exception:
            response = {'error': '统一检索服务暂时不可用，请稍后重试'}
        finally:
            if 'response' in locals():
                raw = json.dumps(response, ensure_ascii=False).encode()
                if len(raw) > MAX_RESPONSE:
                    raw = b'{"error":"retrieval response too large"}'
                try:
                    writer.write(struct.pack('!I', len(raw)) + raw)
                    await writer.drain()
                except (ConnectionError, OSError):
                    pass
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
            clients.discard(writer)

    # Bind before accepting connections so no request can race socket permissions.
    server = await asyncio.start_unix_server(handle, str(path), start_serving=False)
    try:
        path.chmod(0o600)
        if worker_uid != os.getuid():
            subprocess.run(['/usr/bin/setfacl', '-m', f'u:{worker_uid}:rw', str(path)],
                           check=True, capture_output=True)
        await server.start_serving()
        yield
    finally:
        server.close()
        await server.wait_closed()
        for writer in tuple(clients):
            writer.close()
        path.unlink(missing_ok=True)


def install(app, dispatch):
    """Start and stop the local listener with the existing MCP ASGI lifespan."""
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with previous(application) as state:
            path = os.environ.get('KB_RETRIEVAL_SOCKET')
            if path:
                import pwd
                async with serve(path, dispatch, pwd.getpwnam('agentops').pw_uid):
                    yield state
            else:
                yield state

    app.router.lifespan_context = lifespan


def _exchange(job, payload):
    """Retry brief backend startup/restart gaps, never switch retrieval algorithms."""
    path = os.environ.get('KB_RETRIEVAL_SOCKET')
    if not path:
        raise ValueError('统一检索服务未配置，请管理员检查问答服务')

    def read_exact(conn, size):
        parts = bytearray()
        while len(parts) < size:
            block = conn.recv(size - len(parts))
            if not block:
                raise ConnectionResetError(errno.ECONNRESET, 'Retrieval connection closed')
            parts.extend(block)
        return bytes(parts)

    raw = json.dumps(dict(job_id=job['id'], claim_token=job['claim_token'], **payload), ensure_ascii=False).encode()
    if len(raw) > MAX_REQUEST:
        raise ValueError('检索请求过大')
    delays = (0.25, 0.5, 1, 2, 4)
    for attempt in range(len(delays) + 1):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(TIMEOUT + 5)
                conn.connect(path)
                import pwd
                if peer_uid(conn) != pwd.getpwnam('kb-mcp').pw_uid:
                    raise OSError('Invalid retrieval peer')
                conn.sendall(struct.pack('!I', len(raw)) + raw)
                size = struct.unpack('!I', read_exact(conn, 4))[0]
                if not 0 < size <= MAX_RESPONSE:
                    raise OSError('Invalid retrieval response size')
                response = json.loads(read_exact(conn, size))
                if not isinstance(response, dict) or set(response) not in ({'result'}, {'error'}):
                    raise ValueError('Invalid retrieval response')
                if 'error' in response and not isinstance(response['error'], str):
                    raise ValueError('Invalid retrieval error')
            break
        except OSError as exc:
            if exc.errno in {errno.ENOENT, errno.ECONNREFUSED, errno.ECONNRESET, errno.EPIPE} and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise ValueError('统一检索服务暂时不可用，请稍后重试') from None
        except (ValueError, KeyError):
            raise ValueError('统一检索服务暂时不可用，请稍后重试') from None
    if 'error' in response:
        raise ValueError(response['error'] or '统一检索服务暂时不可用，请稍后重试')
    return response['result']


def request_context(job, query):
    result = _exchange(job, {'query': query})
    if not isinstance(result, dict) or not isinstance(result.get('sources'), list) or len(result['sources']) > 20 or not isinstance(result.get('retrieval'), dict) or type(result.get('bounded')) is not bool or type(result.get('scanned_notes')) is not int or not isinstance(result.get('retrieval_mode'), str):
        raise ValueError('统一检索服务返回无效证据')
    fields = {'source_id': int, 'path': str, 'sha256': str, 'text': str,
              'start_line': int, 'end_line': int, 'included_lines': int}
    for source in result['sources']:
        if not isinstance(source, dict) or any(type(source.get(key)) is not kind for key, kind in fields.items()):
            raise ValueError('统一检索服务返回无效证据')
    return result


def request_versions(job, sources):
    result = _exchange(job, {'sources': [{'path': s['path'], 'sha256': s['sha256']} for s in sources]})
    if not isinstance(result, list) or len(result) != len(sources) or any(type(item) is not bool for item in result):
        raise ValueError('统一检索服务返回无效版本复核')
    return result
