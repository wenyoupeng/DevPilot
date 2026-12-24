"""Bounded Unix-socket retrieval inside the DevPilot backend, the only Milvus owner process."""

import asyncio
import errno
import hmac
import json
import os
import re
import socket
import stat
import struct
import subprocess
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from devpilot.config import setting

MAX_REQUEST = 48 * 1024
MAX_RESPONSE = 768 * 1024
TIMEOUT = 45


def _validate_sources_arg(sources):
    if not isinstance(sources, list) or len(sources) > 20:
        raise ValueError("来源版本复核参数无效")
    for source in sources:
        if (
            not isinstance(source, dict)
            or set(source) != {"path", "sha256"}
            or not isinstance(source["path"], str)
            or len(source["path"]) > 500
            or not isinstance(source["sha256"], str)
            or not re.fullmatch("[a-f0-9]{64}", source["sha256"])
        ):
            raise ValueError("来源版本复核参数无效")


def _validate_search_arg(args):
    if not isinstance(args, dict) or set(args) - {"query", "limit", "project", "doc_type"}:
        raise ValueError("检索参数无效")
    query = args.get("query")
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
        raise ValueError("检索问题限1–500字")
    limit = args.get("limit")
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 30
    ):
        raise ValueError("返回数量限1–30")
    project = args.get("project", "")
    if not isinstance(project, str) or len(project) > 60:
        raise ValueError("项目参数无效")
    if args.get("doc_type", "") not in {"", "case", "project", "requirement", "shared"}:
        raise ValueError("无效文档类型")


def _validate_read_arg(args):
    if not isinstance(args, dict) or set(args) - {"path", "start_line", "line_count"}:
        raise ValueError("读取参数无效")
    if not isinstance(args.get("path"), str) or not args["path"] or len(args["path"]) > 500:
        raise ValueError("读取路径无效")
    for field in ("start_line", "line_count"):
        value = args.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("读取行范围无效")


def _live_job(jobs, request):
    with jobs.db() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (request["job_id"],)).fetchone()
    if (
        not row
        or row["status"] != "running"
        or row["kind"] not in {"ask", "ask_agent", "daily", "weekly"}
        or not hmac.compare_digest(row["claim_token"] or "", request["claim_token"])
    ):
        raise ValueError("检索任务已失效，请重新提交")
    return row


def job_context(jobs, store, tenants, request):
    """Resolve company and scope from a live queue lease, never from client input."""
    if not isinstance(request, dict) or set(request) not in (
        {"job_id", "claim_token", "query"},
        {"job_id", "claim_token", "sources"},
        {"job_id", "claim_token", "search"},
        {"job_id", "claim_token", "read"},
    ):
        raise ValueError("无效检索请求")
    for key in ("job_id", "claim_token"):
        if not isinstance(request[key], str) or not re.fullmatch("[a-f0-9]{32}", request[key]):
            raise ValueError("无效检索任务")
    if "query" in request:
        query = request["query"]
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 500:
            raise ValueError("检索问题限1–500字")
    elif "sources" in request:
        _validate_sources_arg(request["sources"])
    elif "search" in request:
        _validate_search_arg(request["search"])
    else:
        _validate_read_arg(request["read"])
    row = _live_job(jobs, request)
    _, info, kb = tenants.retrieval_scope(row["owner"], row["company"])
    scope = {
        "projects": sorted(set(info["projects"].values())),
        "shared_read": True,
        "unrestricted": True,
    }
    jobs.authorize_scope(row["owner"], row["company"], scope, job_id=row["id"])
    with jobs.db() as db:
        jobs._conversation(db, row["owner"], row["conversation_id"], row["company"])
    if "sources" in request:
        from devpilot.knowledge.context import source_versions

        return source_versions(kb, request["sources"])
    from devpilot.knowledge.retrieval import company_config

    if "search" in request:
        args = request["search"]
        project = args.get("project", "")
        if project and project not in info["projects"].values():
            raise ValueError("Unknown project")
        return dict(
            kb.search(
                query.strip(),
                args.get("limit"),
                project,
                args.get("doc_type", ""),
                config=company_config(row["company"]),
            ),
            knowledge_path=row["company"],
        )
    if "read" in request:
        args = request["read"]
        return dict(
            kb.read(args["path"], args.get("start_line", 1), args.get("line_count", 120)),
            knowledge_path=row["company"],
        )
    from devpilot.knowledge.context import retrieve_context

    query = request["query"]
    return retrieve_context(kb, query.strip(), company_config(row["company"]))


def peer_uid(conn):
    return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


async def _respond(writer, response):
    raw = json.dumps(response, ensure_ascii=False).encode()
    if len(raw) > MAX_RESPONSE:
        raw = b'{"error":"retrieval response too large"}'
    try:
        writer.write(struct.pack("!I", len(raw)) + raw)
        await writer.drain()
    except (ConnectionError, OSError):
        pass


@asynccontextmanager
async def serve(path, dispatch, worker_uid=None):
    """The runtime directory is service-owned; only worker identity gets a socket ACL."""
    path = Path(path)
    parent = path.parent.stat()
    if path.parent.is_symlink() or parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        raise ValueError("检索通信目录权限无效")
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("检索通信路径无效")
        path.unlink()
    worker_uid = os.getuid() if worker_uid is None else worker_uid
    slots = asyncio.Semaphore(4)
    clients = set()

    async def handle(reader, writer):
        clients.add(writer)
        try:
            if peer_uid(writer.get_extra_info("socket")) != worker_uid:
                return
            async with asyncio.timeout(TIMEOUT):
                size = struct.unpack("!I", await reader.readexactly(4))[0]
                if not 0 < size <= MAX_REQUEST:
                    raise ValueError("检索请求过大")
                request = json.loads(await reader.readexactly(size))
                async with slots:
                    result = await asyncio.to_thread(dispatch, request)
                response = {"result": result}
        except ValueError as exc:
            response = {"error": str(exc)}
        except Exception:
            response = {"error": "统一检索服务暂时不可用，请稍后重试"}
        finally:
            if "response" in locals():
                await _respond(writer, response)
            writer.close()
            with suppress(ConnectionError, OSError):
                await writer.wait_closed()
            clients.discard(writer)

    # Bind before accepting connections so no request can race socket permissions.
    server = await asyncio.start_unix_server(handle, str(path), start_serving=False)
    try:
        path.chmod(0o600)
        if worker_uid != os.getuid():
            subprocess.run(
                ["/usr/bin/setfacl", "-m", f"u:{worker_uid}:rw", str(path)],
                check=True,
                capture_output=True,
            )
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
            path = os.environ.get("KB_RETRIEVAL_SOCKET")
            if path:
                import pwd

                try:
                    worker_uid = pwd.getpwnam("agentops").pw_uid
                except KeyError:
                    # 容器部署没有 agentops 账户:uid 分离是裸机共享主机的隔离
                    # 手段,容器世界的等价物是 compose 网络与卷边界——socket 只在
                    # 挂载 kb-ai-run 的容器间可见,回落为同 uid 自检。
                    worker_uid = os.getuid()
                async with serve(path, dispatch, worker_uid):
                    yield state
            else:
                yield state

    app.router.lifespan_context = lifespan


def _read_exact(conn, size):
    parts = bytearray()
    while len(parts) < size:
        block = conn.recv(size - len(parts))
        if not block:
            raise ConnectionResetError(errno.ECONNRESET, "Retrieval connection closed")
        parts.extend(block)
    return bytes(parts)


def _attempt_exchange(path, raw):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(TIMEOUT + 5)
        conn.connect(path)
        import pwd

        try:
            expected_uid = pwd.getpwnam(setting("SERVICE_USER", "devpilot")).pw_uid
        except KeyError:
            # 容器内服务账户不存在时,信任锚改为 socket 文件属主:
            # 谁能创建这个 socket,谁就是合法服务端。
            expected_uid = os.stat(path).st_uid
        if peer_uid(conn) != expected_uid:
            raise OSError("Invalid retrieval peer")
        conn.sendall(struct.pack("!I", len(raw)) + raw)
        size = struct.unpack("!I", _read_exact(conn, 4))[0]
        if not 0 < size <= MAX_RESPONSE:
            raise OSError("Invalid retrieval response size")
        response = json.loads(_read_exact(conn, size))
        if not isinstance(response, dict) or set(response) not in ({"result"}, {"error"}):
            raise ValueError("Invalid retrieval response")
        if "error" in response and not isinstance(response["error"], str):
            raise ValueError("Invalid retrieval error")
    return response


def _exchange(job, payload):
    """Retry brief backend startup/restart gaps, never switch retrieval algorithms."""
    path = os.environ.get("KB_RETRIEVAL_SOCKET")
    if not path:
        raise ValueError("统一检索服务未配置，请管理员检查问答服务")

    raw = json.dumps(
        dict(job_id=job["id"], claim_token=job["claim_token"], **payload), ensure_ascii=False
    ).encode()
    if len(raw) > MAX_REQUEST:
        raise ValueError("检索请求过大")
    delays = (0.25, 0.5, 1, 2, 4)
    for attempt in range(len(delays) + 1):
        try:
            response = _attempt_exchange(path, raw)
            break
        except OSError as exc:
            if exc.errno in {
                errno.ENOENT,
                errno.ECONNREFUSED,
                errno.ECONNRESET,
                errno.EPIPE,
            } and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise ValueError("统一检索服务暂时不可用，请稍后重试") from None
        except (ValueError, KeyError):
            raise ValueError("统一检索服务暂时不可用，请稍后重试") from None
    if "error" in response:
        raise ValueError(response["error"] or "统一检索服务暂时不可用，请稍后重试")
    return response["result"]


def request_context(job, query):
    result = _exchange(job, {"query": query})
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("sources"), list)
        or len(result["sources"]) > 20
        or not isinstance(result.get("retrieval"), dict)
        or type(result.get("bounded")) is not bool
        or type(result.get("scanned_notes")) is not int
        or not isinstance(result.get("retrieval_mode"), str)
    ):
        raise ValueError("统一检索服务返回无效证据")
    fields = {
        "source_id": int,
        "path": str,
        "sha256": str,
        "text": str,
        "start_line": int,
        "end_line": int,
        "included_lines": int,
    }
    for source in result["sources"]:
        if not isinstance(source, dict) or any(
            type(source.get(key)) is not kind for key, kind in fields.items()
        ):
            raise ValueError("统一检索服务返回无效证据")
    return result


def request_versions(job, sources):
    result = _exchange(
        job, {"sources": [{"path": s["path"], "sha256": s["sha256"]} for s in sources]}
    )
    if (
        not isinstance(result, list)
        or len(result) != len(sources)
        or any(type(item) is not bool for item in result)
    ):
        raise ValueError("统一检索服务返回无效版本复核")
    return result


def request_search(job, query, limit=None, project="", doc_type=""):
    """Agent loop kb_search backend; scope still comes from the job lease."""
    args = {"query": query}
    if limit is not None:
        args["limit"] = limit
    if project:
        args["project"] = project
    if doc_type:
        args["doc_type"] = doc_type
    result = _exchange(job, {"search": args})
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("matches"), list)
        or len(result["matches"]) > 30
        or not isinstance(result.get("scanned_notes"), int)
    ):
        raise ValueError("统一检索服务返回无效检索结果")
    return result


def request_read(job, path, start_line=1, line_count=120):
    """Agent loop kb_read backend; path validation happens in the backend process."""
    result = _exchange(
        job, {"read": {"path": path, "start_line": start_line, "line_count": line_count}}
    )
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("path"), str)
        or not isinstance(result.get("sha256"), str)
        or not re.fullmatch("[a-f0-9]{64}", result["sha256"])
        or not isinstance(result.get("content"), str)
        or not isinstance(result.get("total_lines"), int)
        or result["path"] != path
    ):
        raise ValueError("统一检索服务返回无效文档")
    return result
