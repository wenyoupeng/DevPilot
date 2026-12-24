import json
from types import SimpleNamespace

from devpilot.auth.store import AuthStore
from devpilot.knowledge.export import _submission_destination
from devpilot.knowledge.reviews import parse_draft
from devpilot.rd.docker_worker import DockerExecution
from devpilot.rd.knowledge_drafts import KnowledgeDraftSubmitter

COMPANY = "personal"


def auth_fixture(tmp_path):
    state = tmp_path / "state"
    auth = AuthStore(state, tmp_path / "auth.json")
    admin = auth.create_user("platform_admin", "Synthetic-Password-2026", "admin")
    auth.configure_company_with_git(
        "platform_admin",
        COMPANY,
        {"sample": "demo"},
        {"demo": ["ssh://git@example.com/acme/demo.git"]},
    )
    auth.create_user("owner", "Synthetic-Password-2026", "owner", COMPANY, {"id": admin})
    project_id = auth.registered_git_projects("owner", COMPANY)[0]["id"]
    inbox = tmp_path / "inbox"
    (inbox / COMPANY).mkdir(parents=True)
    return auth, project_id, inbox, state


def candidate(task_id="a" * 32):
    return {
        "task_id": task_id,
        "code_sha": "b" * 40,
        "content": "# 研发任务交付经验\n\n## 任务\n实现库存回补。\n\n## 来源\nDevPilot 研发任务流水自动生成。\n",
    }


def test_rd_draft_enters_existing_review_inbox_format(tmp_path):
    auth, project_id, inbox, state = auth_fixture(tmp_path)
    submitter = KnowledgeDraftSubmitter(auth, inbox, state)
    task = {"id": "a" * 32, "company": COMPANY, "actor": "owner"}

    result = submitter.submit(task, candidate(), project_id)

    assert result["path"] == "项目/demo/研发经验/研发任务-" + "a" * 32 + ".md"
    packet = (inbox / COMPANY / "MCP收件箱/提交" / (result["review_id"] + ".md")).read_text()
    meta = json.loads(packet.split("<!-- WEN_KB_SUBMISSION ", 1)[1].split(" -->", 1)[0])
    body = packet.split(" -->\n", 1)[1]
    converted, destination = _submission_destination(meta, body, result["review_id"])
    assert destination == "MCP收件箱/待审稿/" + result["review_id"] + ".md"
    draft = parse_draft(converted.encode())
    assert draft["original_path"] == result["path"]
    assert draft["mode"] == "create"
    assert "type: experience" in draft["content"]
    assert "project: demo" in draft["content"]


def test_rd_draft_submission_is_idempotent_and_conflict_safe(tmp_path):
    auth, project_id, inbox, state = auth_fixture(tmp_path)
    submitter = KnowledgeDraftSubmitter(auth, inbox, state)
    task = {"id": "a" * 32, "company": COMPANY, "actor": "owner"}

    first = submitter.submit(task, candidate(), project_id)
    second = submitter.submit(task, candidate(), project_id)
    assert first == second

    changed = candidate()
    changed["content"] += "\n不同内容。\n"
    try:
        submitter.submit(task, changed, project_id)
        raise AssertionError("expected conflict")
    except ValueError as error:
        assert "不同的任务草稿" in str(error)


def test_knowledge_node_completes_after_review_ingest(monkeypatch):
    worker = object.__new__(DockerExecution)
    task = {
        "id": "a" * 32,
        "company": COMPANY,
        "actor": "owner",
        "requirements": "实现库存回补",
        "acceptance": "固定检查通过",
    }
    published = []

    class Artifacts:
        def publish_bytes(self, company, task_id, kind, content, lease_token):
            published.append((kind, content.decode(), lease_token))
            return {"id": "artifact-1"}

    submissions = []

    class Drafts:
        def submit(self, task_value, candidate_value, project_id):
            submissions.append((task_value, candidate_value, project_id))
            return {
                "path": "项目/demo/研发经验/研发任务-" + task_value["id"] + ".md",
                "review_id": "c" * 48,
                "content": candidate_value["content"] + "\n<!-- prepared -->\n",
            }

    worker.local = SimpleNamespace(
        artifacts=Artifacts(), knowledge_drafts=Drafts(), project_id="project-1"
    )
    worker.requirements = SimpleNamespace(order=lambda task_id: {"id": task_id})
    worker.store = SimpleNamespace(task=lambda company, task_id: {"human_tasks": []})
    monkeypatch.setattr(
        DockerExecution,
        "_artifact",
        lambda self, task_value, kind: (
            {"status": "pushed", "reason": "ok", "remote_sha": "b" * 40},
            "delivery-artifact",
        ),
    )
    monkeypatch.setattr(
        DockerExecution,
        "_check_evidence",
        lambda self, task_value: (
            SimpleNamespace(
                passed=True,
                identity=SimpleNamespace(sha="b" * 40, image_digest="sha256:" + "d" * 64),
            ),
            "report-1",
        ),
    )
    context = SimpleNamespace(
        task=task,
        lease={"fencing_token": 7},
        attempt={"config": {"effective": {"project_id": "project-1"}}},
    )

    result = worker.knowledge(context)

    assert result.pause_kind is None
    assert result.status == "succeeded"
    assert result.evidence["review_id"] == "c" * 48
    assert result.evidence["knowledge_path"].startswith("项目/demo/研发经验/")
    assert submissions and published[0][2] == 7
    assert "<!-- prepared -->" in published[0][1]


def test_rd_draft_submit_supports_full_access_platform_admin(tmp_path, monkeypatch):
    auth, project_id, inbox, state = auth_fixture(tmp_path)
    submitter = KnowledgeDraftSubmitter(auth, inbox, state)
    task = {"id": "c" * 32, "company": COMPANY, "actor": "platform_admin"}

    # 默认职责分离:管理员不具公司成员资格,提交被拒
    try:
        submitter.submit(task, candidate("c" * 32), project_id)
        raise AssertionError("应当拒绝平台管理员")
    except ValueError:
        pass

    monkeypatch.setenv("DEVPILOT_ADMIN_FULL_ACCESS", "1")
    result = submitter.submit(task, candidate("c" * 32), project_id)
    assert result["path"].startswith("项目/demo/研发经验/")
