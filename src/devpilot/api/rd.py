"""Session-only endpoints for the personal workspace's development team."""

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

from anyio import CancelScope
from jsonschema import ValidationError
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.responses import JSONResponse, StreamingResponse

from devpilot.ai.providers import InferenceError
from devpilot.config import data_path, personal_company
from devpilot.rd import ConflictError, RdStore
from devpilot.rd.artifacts import (
    PUBLIC_ARTIFACT_KINDS,
    ArtifactConflict,
    ArtifactError,
    ArtifactForbidden,
    ArtifactNotFound,
    ArtifactStore,
)
from devpilot.rd.catalog import discover_catalog
from devpilot.rd.memory_projection import employee_memory_projection
from devpilot.rd.profiles import ProfileStore
from devpilot.rd.requirement_git import RequirementGit
from devpilot.rd.requirement_worker import RequirementRoles
from devpilot.rd.requirements import RequirementStore
from devpilot.rd.sources import clone_branch_info, ensure_clone, fetch_clone, ssh_remote
from devpilot.rd.workspace import WorkspaceError, WorkspaceManager

PERSONAL_COMPANY = personal_company()
_RUNTIME_CONFIG = Path(
    data_path(
        "RD_RUNTIME_CONFIG",
        "/var/lib/devpilot/rd-runtime/runtime-config.json",
        "/var/lib/kb-rd/runtime-config.json",
    )
)


def _delivery_config():
    try:
        remote = json.loads(_RUNTIME_CONFIG.read_text(encoding="utf-8")).get("delivery_remote")
        return remote if isinstance(remote, dict) else None
    except (OSError, ValueError):
        return None


def _delivery_info():
    """Surface the worker's delivery identity; the private key never leaves the host."""
    try:
        remote = _delivery_config()
        if not isinstance(remote, dict):
            return {"configured": False}
        key = Path(remote.get("ssh_key", ""))
        public_key_path = Path(str(key) + ".pub")
        if not public_key_path.is_file() or public_key_path.is_symlink():
            return {"configured": False}
        text = public_key_path.read_text(encoding="ascii", errors="strict").strip()
        parts = text.split()
        if len(parts) < 2 or not parts[0].startswith("ssh-"):
            return {"configured": False}
        blob = base64.b64decode(parts[1], validate=True)
        digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
        return {
            "configured": True,
            "url": remote.get("url"),
            "public_key": text,
            "fingerprint": f"SHA256:{digest}",
        }
    except (OSError, ValueError, KeyError):
        return {"configured": False}


class ArtifactDownload(StreamingResponse):
    """Keep the shared artifact pinned for the entire HTTP transfer."""

    def __init__(self, open_source, artifact_id):
        self.open_source = open_source
        super().__init__(
            iter(()),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="artifact-{artifact_id}.bin"',
            },
        )

    async def __call__(self, scope, receive, send):
        def open_file():
            source = self.open_source()
            return source, source.__enter__()

        try:
            with CancelScope(shield=True):
                source, stream = await run_in_threadpool(open_file)
        except (ArtifactNotFound, ArtifactForbidden, ArtifactConflict, KeyError, FileNotFoundError):
            return await JSONResponse({"error": "产物不存在、已清理或不可下载"}, 404)(
                scope, receive, send
            )
        except (ArtifactError, OSError, sqlite3.Error):
            return await JSONResponse({"error": "产物暂不可用"}, 503)(scope, receive, send)
        try:
            self.body_iterator = iterate_in_threadpool(iter(lambda: stream.read(64 * 1024), b""))
            await super().__call__(scope, receive, send)
        finally:
            with CancelScope(shield=True):
                await run_in_threadpool(source.__exit__, None, None, None)


def _existing_project_url(name, url, aliases):
    """Resolve the SSH remote of an already-registered project, validating any given URL."""
    from devpilot.knowledge.git_identity import normalize_git_remote

    known = set()
    for item in aliases.get(name, []):
        try:
            known.add(normalize_git_remote(item))
        except ValueError:
            continue
    if url is not None:
        if not isinstance(url, str):
            raise ValueError("Git 地址无效")
        if normalize_git_remote(url.strip()) not in known:
            raise ConflictError("项目已登记在其他 Git 地址下")
    resolved = ssh_remote(aliases.get(name))
    if resolved is None:
        raise ValueError("项目没有 SSH 形式的 Git 地址，请在 Git 别名里补一条 git@… 地址")
    return resolved


def _register_new_project(auth, company, actor, name, url, aliases):
    """Validate the SSH URL and register a brand-new project with its Git alias."""
    from devpilot.knowledge.git_identity import normalize_git_remote

    if (
        not isinstance(url, str)
        or url.startswith("-")
        or not url.strip().startswith(("git@", "ssh://"))
    ):
        raise ValueError("请填写 SSH 形式的 Git 地址，例如 git@gitee.com:org/repo.git")
    url = url.strip()
    normalize_git_remote(url)
    if name in aliases and url not in aliases[name]:
        raise ConflictError("项目名称已登记在其他 Git 地址下")
    projects = dict(auth.company(actor, company)["projects"])
    projects[name] = name
    auth.configure_company(actor, company, projects)
    aliases.setdefault(name, [])
    if url not in aliases[name]:
        aliases[name].append(url)
    auth.configure_git_aliases(actor, company, aliases)
    return url


def _register_project(auth, store, company, actor, body):
    """Register a project by SSH URL, then clone it for branch/check discovery."""
    name = body.get("name")
    url = body.get("url")
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 60 or "\x00" in name:
        raise ValueError("项目名称无效")
    name = name.strip()
    registered = {item["name"]: item for item in auth.registered_git_projects(actor, company)}
    aliases = auth.git_project_aliases(company)
    if name in registered:
        url = _existing_project_url(name, url, aliases)
    else:
        url = _register_new_project(auth, company, actor, name, url, aliases)
        registered = {item["name"]: item for item in auth.registered_git_projects(actor, company)}
    project = registered.get(name)
    if project is None:
        raise ValueError("项目登记未生效")
    try:
        ensure_clone(store.root / "sources", project["id"], url, _delivery_config())
    except RuntimeError as error:
        raise ValueError(str(error) + "，请核对地址与本机交付公钥是否已登记") from error
    return {"project": project}


def _source_row(project, url, root, error="", info=None):
    target = root / project["id"]
    if info is None:
        info = clone_branch_info(target)
    status = "failed" if error else "no_ssh_remote" if not url else info["status"]
    return {
        "id": project["id"],
        "name": project["name"],
        "remote": url or "",
        "status": status,
        "empty": bool(info.get("empty")),
        "branches": info.get("branches", []),
        "default_branch": info.get("default_branch"),
        "current_branch": info.get("current_branch"),
        "error": (error or info.get("error", ""))[:500],
    }


def _sync_project(root, remote, project, url):
    target = root / project["id"]
    if not url:
        return _source_row(project, url, root)
    try:
        if (target / ".git").is_dir():
            fetch_clone(target, remote)
        else:
            ensure_clone(root, project["id"], url, remote)
        return _source_row(project, url, root)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        return _source_row(project, url, root, error=str(error))


def _refresh_source(auth, store, company, actor, project_id):
    root = store.root / "sources"
    remote = _delivery_config()
    aliases = auth.git_project_aliases(company)
    project = next(
        (item for item in auth.registered_git_projects(actor, company) if item["id"] == project_id),
        None,
    )
    if project is None:
        raise KeyError(project_id)
    return {
        "project": _sync_project(root, remote, project, ssh_remote(aliases.get(project["name"])))
    }


def _refresh_sources(auth, store, company, actor):
    """Sync every registered project: clone missing, fetch existing, drop removed."""
    root = store.root / "sources"
    remote = _delivery_config()
    aliases = auth.git_project_aliases(company)
    known = set()
    updated, failed, skipped, rows = [], [], [], []
    for project in auth.registered_git_projects(actor, company):
        known.add(project["id"])
        row = _sync_project(root, remote, project, ssh_remote(aliases.get(project["name"])))
        rows.append(row)
        if row["status"] == "no_ssh_remote":
            skipped.append(project["name"])
        elif row["status"] in {"failed", "error", "missing"}:
            failed.append(project["name"])
        else:
            updated.append(project["name"])
    if root.is_dir():
        for child in root.iterdir():
            if child.is_dir() and not child.name.endswith(".tmp-clone") and child.name not in known:
                shutil.rmtree(child, ignore_errors=True)
    return {"updated": updated, "failed": failed, "skipped": skipped, "projects": rows}


def authorize_rd_project(auth, company, actor, project_id):
    """Check the current owner role and repository registration at execution time."""
    return company == PERSONAL_COMPANY and any(
        project["id"] == project_id for project in auth.registered_git_projects(actor, company)
    )


def rd_api(auth, request, company, user, action, body, post, skills=None):
    from devpilot.config import admin_full_access

    full_admin = admin_full_access() and user["role"] == "admin"
    if company != PERSONAL_COMPANY or (
        not full_admin and (user["company"] != PERSONAL_COMPANY or user["role"] != "owner")
    ):
        return JSONResponse({"error": "研发组目前仅对「personal」负责人开放"}, 403)
    actor = user["username"]
    try:
        root = os.environ.get("KB_RD_ROOT") or auth.path.parent / "rd"
        store = RdStore(Path(root))
        result = _dispatch(
            auth, store, request, company, actor, action.split("/")[1:], body, post, skills
        )
        if post and result.status_code < 300:
            parts = action.split("/")
            if len(parts) == 2:
                audit = parts[1]
            elif len(parts) >= 4 and parts[1] == "tasks" and parts[3] == "human":
                audit = "human"
            elif len(parts) >= 4:
                audit = parts[3]
            else:
                audit = parts[-1]
            auth.audit(actor, "rd_" + audit, True)
        return result
    except KeyError:
        return JSONResponse({"error": "研发员工、任务或人工单不存在"}, 404)
    except ConflictError as error:
        return JSONResponse({"error": str(error)}, 409)
    except PermissionError:
        return JSONResponse({"error": "当前账号没有执行此仓库操作的授权"}, 403)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, 400)
    except (WorkspaceError, subprocess.TimeoutExpired):
        return JSONResponse({"error": "仓库操作未完成，请核对仓库状态和连接"}, 409)
    except (ArtifactError, OSError, sqlite3.Error):
        return JSONResponse({"error": "研发组存储暂不可用"}, 503)


def _with_project(employee, projects):
    project_id = employee["project_id"]
    return {
        **employee,
        "project_name": projects.get(project_id, ""),
        "project_authorized": project_id in projects,
    }


def _options(auth, company, actor, skills=None, store=None):
    aliases = auth.git_project_aliases(company)
    projects = [
        {**project, "remotes": aliases.get(project["name"], [])}
        for project in auth.registered_git_projects(actor, company)
    ]
    published = (
        skills.listing(company, actor, scope="published", kind="skill")["items"] if skills else ()
    )
    paths = {}
    if store is not None:
        for project in projects:
            source = store.root / "sources" / project["id"]
            if (source / ".git").is_dir():
                paths[project["id"]] = source
    options = discover_catalog(projects, skills=published, project_paths=paths)
    executors = options["executors"]
    models = ["default"] if executors else []
    options["defaults"] = {
        "settings": {
            "global_concurrency": 1,
            "idle_timeout_seconds": 300,
            "retry_limit": 1,
            "retention_days": 1,
            "lease_duration_seconds": 60,
            "lease_grace_seconds": 15,
            "node_retry_limits": {},
            "allowed_executors": [item["id"] for item in executors],
            "allowed_models": models,
            "allowed_tools": [],
            "allowed_skills": [],
        },
        "employee": {
            "memory": "",
            "prompt": "",
            "executor": executors[0]["id"] if executors else None,
            "model": executors[0]["models"][0]["id"] if executors else None,
            "tools": [],
            "skills": [],
            "rework_limit": 1,
            "concurrency_limit": 1,
        },
    }
    if store is not None:
        settings = _effective_settings(store, company, options["defaults"]["settings"])
        options["settings"] = settings
        permitted = next(
            (
                (item, model)
                for item in executors
                if item["id"] in settings["allowed_executors"]
                for model in item["models"]
                if model["id"] in settings["allowed_models"]
            ),
            None,
        )
        options["defaults"]["employee"].update(
            executor=permitted[0]["id"] if permitted else None,
            model=permitted[1]["id"] if permitted else None,
        )
    return options


def _effective_settings(store, company, defaults):
    try:
        return defaults | {
            key: value for key, value in store.settings(company).items() if value is not None
        }
    except KeyError:
        return dict(defaults)


def _profile_api(auth, store, requirements, company, actor, path, body, post, authorized):
    from devpilot.rd.storage import _identifier

    profiles = ProfileStore(requirements)
    names = {item["id"]: item["name"] for item in auth.registered_git_projects(actor, company)}

    def named(profile):
        return {**profile, "project_name": names.get(profile["project_id"], "")}

    if path == ["profiles"] and not post:
        return JSONResponse(
            {
                "enabled": True,
                "profiles": [
                    named(item)
                    for item in profiles.list_profiles(company)
                    if authorized(item["project_id"])
                ],
            }
        )
    if path == ["profile-changes"] and not post:
        return JSONResponse(
            {
                "enabled": True,
                "changes": [
                    {**item, "project_name": names.get(item["project_id"], "")}
                    for item in profiles.list_changes(company)
                    if authorized(item["project_id"])
                ],
            }
        )
    if len(path) == 2 and path[0] == "profile-changes" and post:
        return _decide_profile_change(profiles, names, authorized, company, actor, path, body)
    if not post or len(path) not in {2, 3} or path[0] != "profiles":
        return JSONResponse({"error": "画像入口不存在"}, 404)
    project_id = _identifier(path[1], "项目编号")
    if not authorized(project_id):
        raise PermissionError
    if len(path) == 2:
        return JSONResponse({"profile": named(profiles.save(company, project_id, actor, body))})
    if path[2] != "draft":
        return JSONResponse({"error": "画像操作不存在"}, 404)
    try:
        draft = _roles(auth, store, requirements).profile_draft(company, actor, project_id)
    except InferenceError as error:
        return JSONResponse({"error": "画像草稿生成失败：" + str(error)}, 502)
    except (ValueError, OSError, ValidationError) as error:
        return JSONResponse({"error": "画像草稿生成未通过校验：" + str(error)}, 502)
    return JSONResponse({"draft": draft, "version": profiles.current_version(company, project_id)})


def _decide_profile_change(profiles, names, authorized, company, actor, path, body):
    from devpilot.rd.storage import _identifier

    change = profiles.get_change(company, _identifier(path[1], "变更编号"))
    if not authorized(change["project_id"]):
        raise PermissionError
    action = body.get("action") if isinstance(body, dict) else None
    if action not in {"accept", "reject"}:
        raise ValueError("变更处置方式无效")
    decided = profiles.decide(company, change["id"], actor, action == "accept")
    return JSONResponse(
        {"change": {**decided, "project_name": names.get(decided["project_id"], "")}}
    )


def _roles(auth, store, requirements):
    return RequirementRoles(
        requirements,
        RequirementGit(requirements, WorkspaceManager(store.root / "workspaces")),
        lambda company_name, username, project: authorize_rd_project(
            auth, company_name, username, project
        ),
    )


def _intake_api(auth, store, requirements, company, actor, body):
    from devpilot.rd.storage import _text

    text = _text(body.get("text") if isinstance(body, dict) else None, "需求描述", limit=4000)
    names = {item["id"]: item["name"] for item in auth.registered_git_projects(actor, company)}
    try:
        result = _roles(auth, store, requirements).intake(company, actor, text, names)
    except InferenceError as error:
        return JSONResponse({"error": "需求归属判断失败：" + str(error)}, 502)
    except (ValueError, OSError, ValidationError) as error:
        return JSONResponse({"error": "需求归属判断未通过校验：" + str(error)}, 502)
    if result is None:
        return JSONResponse(
            {
                "intake": None,
                "message": "尚无已确认的项目画像；项目地图会自动起草画像，确认后即可启用归属判断",
            }
        )
    return JSONResponse(
        {
            "intake": {
                **result,
                "project_name": names.get(result["project_id"], ""),
                "alternative_project_name": names.get(result["alternative_project_id"], ""),
            }
        }
    )


def _requirement_api(auth, store, company, actor, path, body, post):

    enabled = {name.strip() for name in os.environ.get("RD_REQUIREMENT_COMPANIES", "").split(",")}
    listing = not post and path in (["requirements"], ["profiles"])
    if company not in enabled:
        return JSONResponse(
            {"enabled": False} if listing else {"error": "需求协同尚未开放"},
            200 if listing else 404,
        )
    requirements = RequirementStore(store)

    def authorized(project_id):
        return authorize_rd_project(auth, company, actor, project_id)

    if path and path[0] in {"profiles", "profile-changes"}:
        return _profile_api(auth, store, requirements, company, actor, path, body, post, authorized)
    if path == ["verification-runs"]:
        return _verification_runs_response(auth, requirements, company, actor, post, authorized)
    if path == ["requirement-repositories"] and post:
        return JSONResponse(
            {"repository": _bind_repository(auth, store, requirements, company, actor, body)}
        )
    if path == ["requirements"]:
        return _list_or_create_requirement(requirements, company, actor, body, post, authorized)
    if path == ["requirements", "intake"]:
        if not post:
            return JSONResponse({"error": "需求操作不支持此方法"}, 405)
        return _intake_api(auth, store, requirements, company, actor, body)
    if len(path) not in {2, 3} or path[0] != "requirements":
        return JSONResponse({"error": "需求入口不存在"}, 404)
    return _requirement_detail_action(
        store, requirements, company, actor, path, body, post, authorized
    )


def _requirement_detail_action(store, requirements, company, actor, path, body, post, authorized):
    req_id = path[1]
    detail = requirements.detail(company, req_id)
    if not authorized(detail["project_id"]):
        raise PermissionError
    if len(path) == 2 and not post:
        return JSONResponse({"requirement": detail})
    if not post or len(path) != 3:
        return JSONResponse({"error": "需求操作不支持此方法"}, 405)
    action = path[2]
    if action == "approve":
        requirements.approve(company, req_id, body)
    elif action in {"approve-delivery", "retry-delivery"}:
        _decide_delivery_approval(store, detail, company, actor, body, action)
    elif action in {"resume", "cancel", "confirm-merge"}:
        requirements.control(company, req_id, action)
    else:
        return JSONResponse({"error": "需求操作不存在"}, 404)
    return JSONResponse({"requirement": requirements.detail(company, req_id)})


def _verification_runs_response(auth, requirements, company, actor, post, authorized):
    if post:
        return JSONResponse({"error": "验收记录不支持此方法"}, 405)
    names = {item["id"]: item["name"] for item in auth.registered_git_projects(actor, company)}
    return JSONResponse(
        {
            "enabled": True,
            "runs": [
                {**run, "project_name": names.get(run["project_id"], "")}
                for run in requirements.verification_runs(company)
                if authorized(run["project_id"])
            ],
        }
    )


def _list_or_create_requirement(requirements, company, actor, body, post, authorized):
    if post:
        return JSONResponse({"requirement": requirements.create(company, actor, body, authorized)})
    return JSONResponse(
        {
            "enabled": True,
            "requirements": [
                item
                for item in requirements.list_requirements(company)
                if authorized(item["project_id"])
            ],
            "repositories": [
                item
                for item in requirements.repositories(company)
                if authorized(item["project_id"])
            ],
        }
    )


def _bind_repository(auth, store, requirements, company, actor, body):
    from devpilot.knowledge.git_identity import normalize_git_remote
    from devpilot.rd.storage import _identifier, _json, _text

    project_id = _identifier(body.get("project_id"), "项目编号")
    workspace = _text(body.get("workspace"), "业务域", limit=60)
    project = next(
        (item for item in auth.registered_git_projects(actor, company) if item["id"] == project_id),
        None,
    )
    if project is None:
        raise PermissionError
    remote = ssh_remote(auth.git_project_aliases(company).get(project["name"]))
    if remote is None:
        raise ValueError("仓库需要一个登记的 SSH 地址")
    initialize = body.get("initialize", False)
    if type(initialize) is not bool:
        raise ValueError("首次写入确认格式无效")
    branch = (
        _text(body["default_branch"], "默认分支", limit=160) if body.get("default_branch") else None
    )
    git = RequirementGit(requirements, WorkspaceManager(store.root / "workspaces"))
    identity = _json(normalize_git_remote(remote))
    with requirements.initializing(identity):
        branch, sha, summary, initialized = git.inspect(
            remote, _delivery_config(), branch, initialize=initialize
        )
        return requirements.bind(
            company,
            workspace,
            project_id,
            identity,
            remote,
            branch,
            sha,
            summary,
            initialized=initialized,
        )


def _decide_delivery_approval(store, detail, company, actor, body, action):
    approval = detail["delivery_approval"]
    if (
        not approval
        or body.get("approval_id") != approval["id"]
        or ((action == "approve-delivery") != (approval["kind"] == "delivery_review"))
    ):
        raise ConflictError("交付审批已变化，请重新读取")
    store.decide(
        company,
        approval["task_id"],
        approval["id"],
        actor,
        {"decision": "approve" if action == "approve-delivery" else "resume"},
    )


def _dispatch(auth, store, request, company, actor, path, body, post, skills):
    if path and path[0] in {
        "requirements",
        "requirement-repositories",
        "profiles",
        "profile-changes",
        "verification-runs",
    }:
        return _requirement_api(auth, store, company, actor, path, body, post)
    if path == ["options"] and not post:
        return JSONResponse(_options(auth, company, actor, skills, store))
    if path == ["employees"]:
        return _employees_collection(auth, store, company, actor, body, post)
    if path == ["projects"] and post:
        return JSONResponse(_register_project(auth, store, company, actor, body))
    if path == ["projects", "refresh"] and post:
        return JSONResponse(_refresh_sources(auth, store, company, actor))
    if len(path) == 3 and path[0] == "projects" and path[2] == "refresh" and post:
        return JSONResponse(_refresh_source(auth, store, company, actor, path[1]))
    if path == ["settings"]:
        defaults = _options(auth, company, actor)["defaults"]["settings"]
        if post:
            settings = store.save_settings(company, body, defaults=defaults)
        else:
            settings = _effective_settings(store, company, defaults)
        return JSONResponse({"settings": settings, "delivery": _delivery_info()})
    if len(path) >= 2 and path[0] == "employees":
        return _employee_item_action(auth, store, company, actor, path, body, post, skills)
    if len(path) >= 2 and path[0] == "tasks":
        return _task_item_action(store, request, company, actor, path, body, post)
    return JSONResponse({"error": "研发组接口不存在或方法不支持"}, 404)


def _employees_collection(auth, store, company, actor, body, post):
    registered = auth.registered_git_projects(actor, company)
    projects = {project["id"]: project["name"] for project in registered}
    if not post:
        return JSONResponse(
            {
                "employees": [
                    _with_project(row, projects) for row in store.list_employees(company)
                ],
                "projects": registered,
            }
        )
    project_id = body.get("project_id")
    if not isinstance(project_id, str) or not project_id:
        raise ValueError("请选择登记的 Git 项目")
    if project_id not in projects:
        return JSONResponse({"error": "该 Git 项目未登记或当前无执行授权"}, 403)
    options = _options(auth, company, actor, store=store)
    project = next((item for item in options["projects"] if item["id"] == project_id), None)
    if project is None:
        return JSONResponse({"error": "该 Git 项目的执行授权已失效"}, 403)
    defaults = dict(options["defaults"]["employee"], baseline_branch=project["default_branch"])
    if project["checks"]:
        defaults["check_commands"] = project["checks"][0]["commands"]
    employee = store.save_employee(company, project_id, actor, {**defaults, **body})
    store.ensure_settings(company, options["defaults"]["settings"])
    return JSONResponse({"employee": _with_project(employee, projects)})


def _employee_item_action(auth, store, company, actor, path, body, post, skills=None):
    employee_id = path[1]
    if len(path) == 2 and not post:
        detail = store.employee(company, employee_id)
        projects = {row["id"]: row["name"] for row in auth.registered_git_projects(actor, company)}
        employee = _with_project(detail["employee"], projects)
        workflows = []
        workflow_error = ""
        if skills is not None:
            try:
                workflows = skills.listing(company, actor, scope="published", kind="workflow")[
                    "items"
                ]
            except (KeyError, OSError, sqlite3.Error, ValueError):
                workflow_error = "流程记忆索引暂不可用"
        accepted_memory = store.accepted_memory_items(company, employee_id, limit=30)
        memory = employee_memory_projection(
            employee, store.memory_stats(company, employee_id), workflows, accepted_memory
        )
        memory["candidates"] = store.memory_candidates(company, employee_id, status="pending")
        memory["accepted_items"] = accepted_memory
        if workflow_error:
            memory["boundaries"].append(workflow_error)
        return JSONResponse({**detail, "employee": employee, "memory": memory})
    if len(path) == 4 and path[2] == "memory-candidates" and post:
        employee = store.employee(company, employee_id)["employee"]
        if not authorize_rd_project(auth, company, actor, employee["project_id"]):
            return JSONResponse({"error": "该 Git 项目的执行授权已失效"}, 403)
        action = body.get("action")
        if action not in {"accept", "reject", "revoke"}:
            raise ValueError("记忆候选处置无效")
        if action == "revoke":
            candidate = store.revoke_memory_item(company, employee_id, path[3], actor)
        else:
            candidate = store.decide_memory_candidate(
                company,
                employee_id,
                path[3],
                actor,
                action == "accept",
                text=body.get("text") if isinstance(body.get("text"), str) else None,
            )
        return JSONResponse({"candidate": candidate})
    if len(path) == 3 and path[2] == "tasks" and post:
        employee = store.employee(company, employee_id)["employee"]
        if not authorize_rd_project(auth, company, actor, employee["project_id"]):
            return JSONResponse({"error": "该 Git 项目的执行授权已失效"}, 403)
        return JSONResponse({"task": store.create_task(company, employee_id, actor, body)})
    return JSONResponse({"error": "研发组接口不存在或方法不支持"}, 404)


def _task_item_action(store, request, company, actor, path, body, post):
    task_id = path[1]
    if len(path) == 2 and not post:
        detail = store.task(company, task_id)
        for item in detail["artifacts"]:
            item["downloadable"] = (
                item["status"] == "available" and item["kind"] in PUBLIC_ARTIFACT_KINDS
            )
        return JSONResponse(detail)
    if len(path) == 3 and path[2] == "timeline" and not post:
        after, limit = _pagination(request)
        return JSONResponse(store.timeline(company, task_id, after=after, limit=limit))
    if len(path) == 4 and path[2] == "artifacts" and not post:
        artifact_id = path[3]
        if not artifact_id.isascii() or not artifact_id.isalnum() or len(artifact_id) > 64:
            raise KeyError(artifact_id)
        artifacts = ArtifactStore(store)
        return ArtifactDownload(
            lambda: artifacts.open(company, task_id, artifact_id, public=True), artifact_id
        )
    if len(path) == 3 and path[2] == "cancel" and post:
        return JSONResponse({"task": store.cancel(company, task_id, actor)})
    if len(path) == 5 and path[2] == "human" and path[4] == "decision" and post:
        return JSONResponse({"task": store.decide(company, task_id, path[3], actor, body)})
    return JSONResponse({"error": "研发组接口不存在或方法不支持"}, 404)


def _pagination(request):
    try:
        after = int(request.query_params.get("after") or "0")
        limit = int(request.query_params.get("limit") or "50")
    except ValueError:
        raise ValueError("时间线分页参数无效") from None
    if not 0 <= after <= 2**63 - 1 or not 1 <= limit <= 100:
        raise ValueError("时间线分页参数超出范围")
    return after, limit
