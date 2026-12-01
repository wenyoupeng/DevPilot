"""HTTP adapters; callers must establish a current password session or company Key."""

import base64
import contextlib
import hashlib
from urllib.parse import quote

from starlette.responses import JSONResponse, Response

from . import packages
from .factory import context


def version_number(value):
    if value in (None, ""):
        return None
    if (
        not isinstance(value, str)
        or not value.isascii()
        or not value.isdigit()
        or not 1 <= int(value) <= 1000000
    ):
        raise ValueError("无效的发布版本")
    return int(value)


def published_response(store, company, ident, version, operation="manifest", path=""):
    pub = store.published(company, ident, version)
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Referrer-Policy": "no-referrer",
    }
    if operation == "manifest":
        base = "/client/skills/" + ident + "/versions/" + str(pub["version"])
        return JSONResponse(
            dict(
                pub["manifest"],
                files=[
                    dict(f, url=base + "/files/" + quote(f["path"], safe="/"))
                    for f in pub["manifest"]["files"]
                ],
                download_url=base + "/download",
            ),
            headers=headers,
        )
    if operation == "download":
        headers["Content-Disposition"] = (
            'attachment; filename="'
            + pub["snapshot"]["slug"]
            + "-v"
            + str(pub["version"])
            + '.zip"'
        )
        return Response(
            packages.download(pub["snapshot"]), media_type="application/zip", headers=headers
        )
    if operation == "file":
        raw = packages.read_file(pub["snapshot"]["files"], packages.file_path(path))
        if raw is None:
            raise ValueError("包内文件不存在")
        headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(
            path.split("/")[-1], safe=""
        )
        return Response(raw, media_type="application/octet-stream", headers=headers)
    raise ValueError("读取接口不存在")


def _decide_review(web, store, company, owner, body, admin):
    result = store.decide(
        company,
        owner,
        body.get("id"),
        body.get("decision"),
        body.get("sha256"),
        body.get("note", ""),
        admin,
    )
    web.store.audit(owner, "skill_reviewed", True)
    return result


def _delete_draft(web, store, company, owner, body):
    for job_id in store.deletion_jobs(company, owner, body.get("id")):
        with contextlib.suppress(ValueError):
            web.jobs().cancel(owner, job_id, company)
    result = store.delete_draft(company, owner, body.get("id"))
    web.store.audit(owner, "skill_draft_deleted", True)
    return result


def _file_response(store, company, owner, query, action, admin):
    raw = store.file(
        company,
        owner,
        query.get("id"),
        query.get("path"),
        action == "skills/review-file",
        admin,
    )
    return Response(
        raw,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(query.get("path").split("/")[-1], safe=""),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _published_detail(store, company, query):
    pub = store.published(company, query.get("id"), version_number(query.get("version")))
    from urllib.parse import urlencode

    files = packages.previews(
        pub["snapshot"]["files"],
        lambda p: (
            "/api/admin/skills/file?"
            + urlencode(
                {
                    "id": pub["id"],
                    "version": pub["version"],
                    "path": p,
                    "knowledge_path": company,
                }
            )
        ),
    )
    return dict(
        pub["manifest"],
        files=files,
        versions=[r for r in store.releases(company, pub["id"]) if r["status"] == "pushed"],
    )


def _factory_action(web, store, company, owner, action, body, post, query):
    job_id = body.get("job_id") if post else query.get("id")
    store.factory_binding(company, owner, job_id)
    jobs = web.jobs()
    jobs.authorize_scope(owner, company, web.store.access_scope(owner, company), job_id=job_id)
    job = jobs.result(owner, job_id, company=company)
    if job["source"] != "skill_factory":
        raise ValueError("不是工厂任务")
    if action == "skill-factory/job" and not post:
        return JSONResponse(
            {k: v for k, v in job.items() if k not in ("work_notes", "access_scope")}
        )
    if action == "skill-factory/cancel" and post:
        return JSONResponse(jobs.cancel(owner, job_id, company))
    if action == "skill-factory/apply" and post:
        if job["status"] != "done" or not job["result"]:
            raise ValueError("生成尚未完成")
        return JSONResponse(store.apply_factory(company, owner, job_id, job["result"]))
    return JSONResponse({"error": "技能接口不存在或请求方法不支持"}, 404)


def _factory_generate(web, store, company, owner, body):
    draft = store.draft(company, owner, body.get("id"))
    question = body.get("question", "")
    if not isinstance(question, str):
        raise ValueError("制作需求必须是文字")
    problems = packages.credential_errors(draft, question)
    if problems:
        raise ValueError("；".join(problems)[:180])
    if body.get("revision") != draft["revision"]:
        raise ValueError("草稿已变化，请刷新后生成")
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not 8 <= len(request_id) <= 80:
        raise ValueError("需要有效的请求编号")
    request_id = hashlib.sha256(
        (company + "\0" + draft["id"] + "\0" + request_id).encode()
    ).hexdigest()
    job = web.jobs().submit(
        owner,
        "skill_factory",
        body.get("question", ""),
        work_notes=context(draft),
        conversation_id=body.get("conversation_id", ""),
        request_id=request_id,
        company=company,
        source="skill_factory",
        access_scope=web.store.access_scope(owner, company),
    )
    try:
        store.bind_factory(company, owner, draft["id"], draft["revision"], job["job_id"])
        web.jobs().activate_factory(owner, job["job_id"], company)
    except (ValueError, OSError):
        web.jobs().cancel(owner, job["job_id"], company)
        raise
    web.store.audit(owner, "skill_factory_submitted", True)
    return job


def _import_value(body):
    value = dict(body)
    if body.get("format") == "zip":
        encoded = body.get("data")
        if not isinstance(encoded, str) or len(encoded) > packages.MAX_ZIP * 4 // 3 + 4:
            raise ValueError("ZIP 不能超过10 MiB")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("ZIP 编码无效") from None
        value["files"] = packages.import_zip(raw)
    elif body.get("format") == "markdown":
        value["files"] = [
            {
                "path": "SKILL.md" if body.get("kind") == "skill" else "WORKFLOW.md",
                "text": body.get("text"),
            }
        ]
    else:
        raise ValueError("请选择 ZIP 或 Markdown 导入")
    return value


def web_api(web, request, company, user, action, body, post):
    store, owner, admin = web.skills, user["username"], user["role"] == "owner"
    query = request.query_params
    if action.startswith("skill-factory/"):
        return _factory_api(web, store, company, owner, action, body, post, query)
    return _skills_api(web, store, owner, admin, company, action, body, post, query)


def _skills_review_api(web, store, owner, admin, company, action, body, post, query):
    if action == "skills/review" and not post:
        return JSONResponse(store.review(company, query.get("id"), admin))
    if action == "skills/decide" and post:
        return JSONResponse(_decide_review(web, store, company, owner, body, admin))
    if action == "skills/retry" and post:
        return JSONResponse(store.retry(company, owner, body.get("publish_id"), admin))
    if action == "skills/published" and not post:
        return JSONResponse(_published_detail(store, company, query))
    if action == "skills/file" and not post:
        return published_response(
            store,
            company,
            query.get("id"),
            version_number(query.get("version")),
            "file",
            query.get("path"),
        )
    if action == "skills/download" and not post:
        return published_response(
            store, company, query.get("id"), version_number(query.get("version")), "download"
        )
    if action == "skills/clone" and post:
        return JSONResponse(
            store.clone(
                company,
                owner,
                body.get("id"),
                body.get("slug"),
                version_number(str(body["version"])) if body.get("version") else None,
            )
        )
    return JSONResponse({"error": "技能接口不存在或请求方法不支持"}, 404)


def _skills_api(web, store, owner, admin, company, action, body, post, query):
    if action == "skills/catalog" and not post:
        return JSONResponse(
            store.listing(
                company,
                owner,
                query.get("scope", "published"),
                admin,
                query.get("q", "")[:200],
                query.get("kind", ""),
                query.get("tag", "")[:30],
            )
        )
    if action == "skills/create" and post:
        return JSONResponse(store.create(company, owner, body))
    if action == "skills/import" and post:
        return JSONResponse(store.create(company, owner, _import_value(body)))
    if action == "skills/draft" and not post:
        return JSONResponse(store.draft(company, owner, query.get("id")))
    if action in ("skills/draft-file", "skills/review-file") and not post:
        return _file_response(store, company, owner, query, action, admin)
    if action == "skills/delete" and post:
        return JSONResponse(_delete_draft(web, store, company, owner, body))
    if action == "skills/repair-name" and post:
        return JSONResponse(store.repair_name(company, owner, body.get("id"), body.get("revision")))
    if action == "skills/save" and post:
        return JSONResponse(store.save(company, owner, body.get("id"), body.get("revision"), body))
    if action == "skills/submit" and post:
        result = store.submit(company, owner, body.get("id"), body.get("revision"))
        web.store.audit(owner, "skill_submitted", True)
        return JSONResponse(result)
    return _skills_review_api(web, store, owner, admin, company, action, body, post, query)


def _factory_api(web, store, company, owner, action, body, post, query):
    if action == "skill-factory/generate" and post:
        return JSONResponse(_factory_generate(web, store, company, owner, body))
    if action in ("skill-factory/job", "skill-factory/apply", "skill-factory/cancel"):
        return _factory_action(web, store, company, owner, action, body, post, query)
    return JSONResponse({"error": "技能接口不存在或请求方法不支持"}, 404)
