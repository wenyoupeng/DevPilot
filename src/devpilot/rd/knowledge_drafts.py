"""Submit accepted R&D execution summaries into the existing knowledge review inbox."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from devpilot.knowledge.core import Knowledge
from devpilot.knowledge.tenants import Tenants

_SUBMISSION = "<!-- WEN_KB_SUBMISSION "


class KnowledgeDraftSubmitter:
    """Create review-only knowledge drafts; publication remains human-reviewed."""

    def __init__(self, auth: Any, inbox_root: str | Path, state_root: str | Path):
        self.auth = auth
        self.inbox_root = Path(inbox_root)
        self.state_root = Path(state_root)
        if not self.inbox_root.is_absolute() or not self.state_root.is_absolute():
            raise ValueError("知识收件箱和状态目录必须是绝对路径")

    @staticmethod
    def _project_name(auth: Any, actor: str, company: str, project_id: str) -> str:
        for project in auth.registered_git_projects(actor, company):
            if project.get("id") == project_id and isinstance(project.get("name"), str):
                return str(project["name"])
        raise ValueError("任务项目未登记到知识库项目映射")

    def submit(
        self, task: dict[str, Any], candidate: dict[str, Any], project_id: str
    ) -> dict[str, str]:
        company = task["company"]
        actor = task["actor"]
        project = self._project_name(self.auth, actor, company, project_id)
        path = f"项目/{project}/研发经验/研发任务-{task['id']}.md"
        try:
            info = self.auth.company(actor, company)
        except ValueError:
            from devpilot.config import admin_full_access

            if not (admin_full_access() and self.auth.platform_admin(actor)):
                raise
            info = self.auth.company_registered(company)
        content = Tenants.prepare(info, path, candidate["content"], time.time())
        Tenants.validate(info, path, content)
        receipt = hashlib.sha256(
            f"rd-knowledge:{company}:{task['id']}:{candidate['code_sha']}".encode()
        ).hexdigest()[:48]
        envelope = {
            "operation": "create",
            "requested_path": path,
            "preview_id": receipt,
            "submitter": "devpilot-rd",
            "original_sha256": "",
            "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
        }
        packet = _SUBMISSION + json.dumps(envelope, ensure_ascii=False) + " -->\n" + content
        incoming = Knowledge(self.inbox_root / company, self.state_root)
        queued = "MCP收件箱/提交/" + receipt + ".md"
        with incoming.locked():
            try:
                existing = incoming.raw(queued)
            except FileNotFoundError:
                incoming.save(queued, packet)
            else:
                if existing != packet.encode():
                    raise ValueError("知识收件箱已有不同的任务草稿，未覆盖")
        return {
            "path": path,
            "review_id": receipt,
            "queued_path": queued,
            "content": content,
        }
