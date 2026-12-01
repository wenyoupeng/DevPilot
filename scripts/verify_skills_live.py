"""Explicit live acceptance: one real model task and one labelled private Gitee release.

Creates an ephemeral personal-company owner, and disables it in finally.
No password, session cookie or Key is written to disk or printed.
"""

import argparse
import base64
import io
import json
import secrets
import subprocess
import time
from contextlib import redirect_stdout, suppress
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

ORIGIN = "https://demo.example.com"
COMPANY = "personal"


def remote(code, data):
    encoded = base64.b64encode(code.encode()).decode()
    command = (
        "sudo -n env PYTHONPATH=/opt/devpilot /opt/devpilot/venv/bin/python -c \"import base64;exec(base64.b64decode('"
        + encoded
        + "'))\""
    )
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "aliyun", command],
        input=json.dumps(data).encode(),
        capture_output=True,
        timeout=40,
    )
    if result.returncode:
        raise RuntimeError("验收账号准备或清理失败；未输出敏感内容")
    return json.loads(result.stdout)


SETUP = """import json,sys
from devpilot.auth.store import AuthStore
from devpilot.ai.jobs import Jobs
data=json.load(sys.stdin)
store=AuthStore('/var/lib/devpilot','/etc/devpilot/auth.json')
settings=Jobs('/var/lib/kb-ai-queue').settings(company='personal')
if not settings['configured']:raise SystemExit('Personal company model is not configured')
actor=next((store.identity(u['id']) for u in store.users() if u['role']=='admin' and u['enabled'] and u['identity_version']==1),None)
if not actor:raise SystemExit('A migrated platform administrator is required')
ident=store.create_user(data['username'],data['password'],'owner','personal',actor)
print(json.dumps({'created':True,'provider':settings['provider'],'model':settings.get(settings['provider']+'_model')}))
"""
CLEANUP = """import json,sys
from devpilot.auth.store import AuthStore
data=json.load(sys.stdin);store=AuthStore('/var/lib/devpilot','/etc/devpilot/auth.json')
with store.db() as db:
    db.execute('UPDATE api_keys SET enabled=0 WHERE user_id IN (SELECT id FROM users WHERE username=?)',(data['username'],))
    db.execute('DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE username=?)',(data['username'],))
    db.execute('UPDATE users SET enabled=0 WHERE username=?',(data['username'],))
print(json.dumps({'disabled':True}))
"""


def _await_job(api, active_job):
    deadline = time.monotonic() + 240
    last_report = 0
    while True:
        result = api("skill-factory/job?id=" + active_job)
        if result["status"] in ("done", "failed", "cancelled"):
            return result
        if time.monotonic() > deadline:
            raise RuntimeError("真实生成验收超时")
        if time.monotonic() - last_report > 15:
            print("真实模型任务：" + result["status"], flush=True)
            last_report = time.monotonic()
        time.sleep(2)


def _await_push(api, draft):
    deadline = time.monotonic() + 120
    while True:
        current = api("skills/draft?id=" + draft["id"])
        release = current["releases"][0]
        if release["status"] == "pushed":
            return
        if release["status"] == "failed":
            raise RuntimeError("Gitee同步失败：" + release["error"])
        if time.monotonic() > deadline:
            raise RuntimeError("Gitee推送确认超时")
        time.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="Non-sensitive acceptance receipt JSON")
    args = parser.parse_args()
    suffix = secrets.token_hex(4)
    username = "skills_acceptance_" + suffix
    password = secrets.token_urlsafe(24)
    active_job = None
    created = False
    client = httpx.Client(base_url=ORIGIN, timeout=40, trust_env=False)
    headers = {"Origin": ORIGIN, "X-Knowledge-Path": quote(COMPANY, safe="")}
    try:
        setup = remote(SETUP, {"username": username, "password": password})
        created = True
        print(
            "验收账号已创建（仅personal）；模型："
            + setup["provider"]
            + " / "
            + str(setup["model"]),
            flush=True,
        )

        def api(path, body=None):
            response = (
                client.get("/api/admin/" + path, headers=headers)
                if body is None
                else client.post("/api/admin/" + path, headers=headers, json=body)
            )
            data = response.json()
            if response.status_code != 200:
                raise RuntimeError(
                    path
                    + "：HTTP "
                    + str(response.status_code)
                    + " "
                    + str(data.get("error", "请求失败"))
                )
            return data

        login = api("login", {"username": username, "password": password})
        headers["X-CSRF-Token"] = login["csrf"]
        slug = "skills-acceptance-20261027-" + suffix
        draft = api(
            "skills/create",
            {
                "kind": "workflow",
                "slug": slug,
                "title": "验收样例：输入清单去重",
                "description": "自动验收样例，用于确认 Skill Factory 与私有 Gitee 发布链路；不处理真实业务数据。",
                "tags": ["验收样例"],
                "dependencies": "本地 AI，无外部服务依赖",
                "files": [
                    {
                        "path": "WORKFLOW.md",
                        "text": "# 输入清单去重（验收样例）\n\n## 输入\n多行纯文本\n\n## 步骤\n待生成\n\n## 输出\n去重列表\n\n## 验收\n核对输入输出对应关系\n",
                    }
                ],
            },
        )
        job = api(
            "skill-factory/generate",
            {
                "id": draft["id"],
                "revision": draft["revision"],
                "request_id": "live-" + suffix,
                "question": "请完整重写 WORKFLOW.md 为输入清单去重流程。使用者是本地AI；输入是用户提供的多行纯文本清单，无个人或机密信息。步骤：去除每行首尾空白、丢弃空行、按首次出现顺序对完全相同的行去重。输出Markdown列表及移除空行数、移除重复行数。请包括一个明确输入输出示例、异常输入处理和人工验收清单。仅修改WORKFLOW.md；不访问网络，不写本地文件，不运行脚本，不声称已执行验证。以上信息已完整，无需再提问。",
            },
        )
        active_job = job["job_id"]
        result = _await_job(api, active_job)
        if result["status"] != "done":
            raise RuntimeError("真实模型任务未完成：" + str(result.get("error"))[:300])
        if not result["result"].get("changes"):
            raise RuntimeError("模型未返回文件变更，需要人工核对生成问题")
        api("skill-factory/apply", {"job_id": active_job})
        active_job = None
        draft = api("skills/draft?id=" + draft["id"])
        if not draft["validation"]["valid"]:
            raise RuntimeError("真实生成文件未通过静态校验")
        review = api("skills/submit", {"id": draft["id"], "revision": draft["revision"]})
        preview = api("skills/review?id=" + review["review_id"])
        # This is an explicitly labelled synthetic deployment acceptance, not a
        # business skill approved without a person reviewing its actual contents.
        published = api(
            "skills/decide",
            {
                "id": review["review_id"],
                "decision": "approve",
                "sha256": preview["sha256"],
                "note": "部署验收样例；仅合成输入，无业务数据。",
            },
        )
        print("真实生成、明确应用与审核通过；等待私有 Gitee 推送确认。", flush=True)
        _await_push(api, draft)
        key = api("keys", {"name": "skills-live-acceptance"})
        machine = ORIGIN + "/client/skills/" + draft["id"] + "/versions/1/manifest"
        response = client.get(machine, headers={"Authorization": "Bearer " + key["token"]})
        if response.status_code != 200:
            raise RuntimeError("版本固定的Key读取失败")
        manifest = response.json()
        raw = client.get(
            ORIGIN + "/client/skills/" + draft["id"] + "/versions/1/files/WORKFLOW.md",
            headers={"Authorization": "Bearer " + key["token"]},
        )
        if raw.status_code != 200:
            raise RuntimeError("入口文件读取失败")
        api("skills/retry", {"publish_id": published["publish_id"]})
        if api("skills/published?id=" + draft["id"])["git_commit"] != manifest["git_commit"]:
            raise RuntimeError("幂等重试改变了已发布版本")
        from argparse import Namespace
        from unittest.mock import patch

        from devpilot.clients import install

        destination = Path(args.output).absolute().with_suffix(".zip")
        # Exercise the real helper with this test account's in-memory Key. Never
        # overwrite the person's installed company profiles or registry secrets.
        with (
            patch.object(
                install,
                "profile",
                return_value={
                    "knowledge_path": COMPANY,
                    "credential_env": "DEVPILOT_SKILLS_ACCEPTANCE_KEY",
                },
            ),
            patch.object(install, "user_env", return_value="Bearer " + key["token"]),
            redirect_stdout(io.StringIO()),
        ):
            install.skills(
                Namespace(
                    skill_action="download",
                    url=machine,
                    id=None,
                    version=None,
                    company=COMPANY,
                    output=str(destination),
                )
            )
        report = {
            "id": draft["id"],
            "slug": slug,
            "version": 1,
            "git_commit": manifest["git_commit"],
            "url": ORIGIN
            + "/admin/?"
            + urlencode({"view": "skills", "company": COMPANY, "skill": draft["id"], "version": 1}),
            "machine_url": machine,
            "download": str(destination),
            "real_model": True,
            "gitee_pushed": True,
            "local_helper_verified": True,
        }
        Path(args.output).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=False), flush=True)
    finally:
        if active_job:
            with suppress(httpx.HTTPError):
                client.post(
                    "/api/admin/skill-factory/cancel", headers=headers, json={"job_id": active_job}
                )
        client.close()
        if created:
            remote(CLEANUP, {"username": username})
            print("临时验收账号和Key已停用，登录会话已清理。", flush=True)


if __name__ == "__main__":
    main()
