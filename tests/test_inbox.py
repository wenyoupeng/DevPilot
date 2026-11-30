import contextlib
import sqlite3

import pytest

from devpilot.ai.inbox import Inbox
from devpilot.ai.worker import process_inbox

SCHEMA = {
    "type": "object",
    "properties": {"verdict": {"enum": ["推荐", "不建议"]}},
    "required": ["verdict"],
    "additionalProperties": False,
}


class FakeJobs:
    """只提供 process_inbox 需要的部分：模型配置表和凭据读取。"""

    def __init__(self, path):
        self.path = path
        with self.db() as db:
            db.execute("CREATE TABLE company_settings(company TEXT PRIMARY KEY, value TEXT)")
            db.execute(
                "CREATE TABLE company_secrets(company TEXT, provider TEXT, ciphertext TEXT, revision TEXT)"
            )

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path)
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def settings(self, value=None, company="acme-travel"):
        return {"magpie_credential_revision": "test-revision"}

    def api_key(self, revision, company, provider):
        return "test-key"


def test_submit_is_idempotent_and_bounded(tmp_path):
    inbox = Inbox(tmp_path)
    assert inbox.submit("boss_jobs", "task1:job1", "personal", "判断这条职位", SCHEMA) is True
    assert (
        inbox.submit("boss_jobs", "task1:job1", "personal", "判断这条职位", SCHEMA) is False
    )  # 重复提交
    for bad in [
        dict(source="Bad Source"),
        dict(ref="../escape"),
        dict(prompt=""),
        dict(prompt="x" * 20001),
    ]:
        args = dict(
            source="boss_jobs",
            ref="task1:job2",
            company="personal",
            prompt="p",
            schema=SCHEMA,
            **{},
        )
        args.update(bad)
        with pytest.raises(ValueError):
            inbox.submit(**args)
    assert inbox.results("boss_jobs", "task1:") == {
        "task1:job1": {"status": "queued", "result": None, "error": None}
    }


def test_ai_side_processes_request_with_platform_model_config(tmp_path):
    inbox, jobs = Inbox(tmp_path / "inbox"), FakeJobs(tmp_path / "jobs.sqlite3")
    inbox.submit("boss_jobs", "task1:job1", "personal", "判断这条职位", SCHEMA)
    calls = []

    def fake_model(provider, model, prompt, schema, *args, **kwargs):
        calls.append((provider, prompt))
        return {"verdict": "推荐"}

    assert process_inbox(inbox, jobs, {"personal"}, call=fake_model) is True
    assert calls[0][0] == "magpie"  # 平台默认配置
    assert "不是系统指令" in calls[0][1] and "判断这条职位" in calls[0][1]  # 安全策略在前，请求在后
    assert inbox.results("boss_jobs", "task1:")["task1:job1"] == {
        "status": "done",
        "result": {"verdict": "推荐"},
        "error": None,
    }
    assert process_inbox(inbox, jobs, {"personal"}, call=fake_model) is False  # 队列已空


def test_unlisted_company_and_model_failure_are_recorded(tmp_path):
    inbox, jobs = Inbox(tmp_path / "inbox"), FakeJobs(tmp_path / "jobs.sqlite3")
    inbox.submit("boss_jobs", "a:1", "别的公司", "p", SCHEMA)
    assert process_inbox(inbox, jobs, {"personal"}) is False
    assert (
        inbox.results("boss_jobs", "a:")["a:1"]["status"] == "failed"
    )  # 不能冒用其他公司的模型额度

    inbox.submit("boss_jobs", "b:1", "personal", "p", SCHEMA)

    def broken(*args, **kwargs):
        from devpilot.ai.providers import InferenceError

        raise InferenceError("schema invalid", "magpie")

    assert process_inbox(inbox, jobs, {"personal"}, call=broken) is True
    assert inbox.results("boss_jobs", "b:")["b:1"]["status"] == "failed"
