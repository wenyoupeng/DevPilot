"""Generate or check one-line documentation for every tracked file and directory."""

import argparse
import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs/directory-guide.md"
PURPOSE = {
    "src/devpilot/clients/catalog.py": "客户端接入页面、下载规则与版本的唯一内容来源。",
    "src/devpilot/clients/install.py": "独立本地安装器、公司项目检查与不落盘凭据的HTTPS桥接。",
    "src/devpilot/knowledge/tenants.py": "公司授权、固定写入结构、预览收据与幂等提交。",
    "src/devpilot/knowledge/search.py": "按公司隔离的SQLite全文索引、中文切词与有来源的排序结果。",
    "src/devpilot/web/connection.js": "接入指南、版本规则下载及公司项目权限管理界面。",
    "src/devpilot/web/ui.js": "提供静态SVG图标和仅用安全DOM节点渲染的Markdown排版。",
    "src/devpilot/web/nav.js": "双层分类导航、面板折叠、收藏与最近访问、Ctrl+K 全局功能搜索。",
    "docs/frontend-design.md": "记录固定版本设计skill、工作台视觉规范与交互验收要求。",
    "ops/linux/grant-agentops-sudo.sh": "按所有者明确选择安装完整免密sudo，校验策略并在失败时回滚。",
    "scripts/verify_chat_public.py": "在生产验证账号登录、SSE正文增量、持续追问与请求幂等。",
    "src/devpilot/api/server.py": "注册10个MCP工具、校验连接身份并装配后台服务。",
    "src/devpilot/api/admin.py": "处理登录、账号管理、AI会话、模型设置和SSE鉴权。",
    "src/devpilot/api/stream.py": "发送可撤销、可恢复且仅本人可见的流式事件。",
    "src/devpilot/auth/store.py": "存储密码哈希、账号、会话及操作审计，立即执行停用和撤销。",
    "src/devpilot/ai/providers.py": "校验各引擎配置与历史兼容，绑定凭据版本并控制同引擎重试。",
    "src/devpilot/ai/jobs.py": "管理固定SQLite队列、私有会话、事件、配置和任务生命周期。",
    "src/devpilot/ai/worker.py": "通过统一检索获取章节证据、调用模型并验证原始行号引用。",
    "src/devpilot/knowledge/bridge.py": "在MCP进程提供按任务租约授权的本机Unix socket检索入口。",
    "src/devpilot/knowledge/context.py": "将统一检索命中扩展为有界原文章节，保留行号和版本。",
    "src/devpilot/ai/evidence.py": "根据证据与缺失信息生成保守的置信度说明。",
    "src/devpilot/knowledge/core.py": "限制知识库路径和读写范围，防止链接穿越和覆盖原文。",
    "src/devpilot/knowledge/export.py": "导入已确认收件箱并导出供公共服务读取的只读镜像。",
    "src/devpilot/knowledge/status.py": "生成不联网拉取的Git状态快照。",
    "src/devpilot/sync/engine.py": "检查敏感资料、处理Git同步和冲突，保留原始知识文档。",
    "scripts/build_release.py": "构建源码白名单发布包与带独立SHA256校验的管理员启动器。",
    "scripts/check_repository.py": "扫描暂存区，阻止运行数据和常见凭据进入Git。",
    "scripts/document_tree.py": "生成并检查本目录文件说明，防止新增文件遗漏文档。",
    "scripts/preview.py": "启动仅环回可见的临时测试后台，使用虚构账号和回答。",
    "scripts/provider_probe.py": "显式调用真实 HTTP 引擎，验证接口、协议和文本增量。",
    "scripts/smoke_ai.py": "使用合成文档显式触发真实推理，验证已配置引擎的查询、追问和日报。",
    "scripts/verify_ai_public.py": "使用本机私有环境凭据验证公网AI工具，不打印授权头。",
    "scripts/verify_public.py": "验证公网TLS、MCP工具和认证，保持凭据不输出。",
    "scripts/configure_password_client.py": "只更新本机devpilot_kb客户端配置，交互输入密码并保留其他MCP。",
    "ops/linux/upgrade-workspace.sh": "备份、迁移并升级现有服务；检查失败时恢复旧版本。",
    "ops/linux/devpilot-ai.conf": "让公共服务与worker使用同一受保护队列，并禁用旧Bearer。",
    "ops/linux/fix-certificate-network.sh": "为证书续期配置专用代理，不修改全局联网方式。",
    "ops/linux/install-server-cron.py": "只更新当前用户的知识库同步计划，保留其他定时任务。",
    "ops/linux/install-server.sh": "安装独立知识库仓库并运行首次同步。",
    "ops/linux/server-bootstrap.sh": "初始创建非root SSH账号、追加公钥和检查知识目录权限。",
    "ops/linux/legacy/bootstrap-root.sh": "历史HTTPS/MCP首次引导记录，依赖旧发布布局。",
    "ops/linux/legacy/group-organization.py": "历史知识目录提升至acme-travel层级的迁移记录。",
    "ops/linux/legacy/upgrade-admin.sh": "历史SQLite账号后台升级记录，不作为当前升级入口。",
    "ops/linux/legacy/upgrade-ai.sh": "历史初版AI队列部署记录，不作为当前升级入口。",
    ".gitattributes": "统一文本换行和二进制属性。",
    ".gitignore": "排除秘密、运行状态和生成文件。",
    "README.md": "项目入口、模块分工和开发方式。",
    "pyproject.toml": "Python 包、依赖版本与测试配置。",
    "docs/directory-guide.md": "自动维护的逐目录与逐文件用途说明。",
    "config/ai-settings.example.json": "无秘密的引擎、模型与重试设置示例。",
    "ops/linux/devpilot-ai.service": "隔离 AI worker；推理走同机 magpie 网关的回环 HTTP 接口。",
    "ops/linux/devpilot.service": "隔离公共 DevPilot 后端的 systemd 模板。",
    "ops/linux/devpilot-https.service": "HTTPS 和证书续期服务模板。",
    "ops/linux/Caddyfile": "可信 IP HTTPS 反向代理示例。",
    "src/devpilot/web/ai.js": "持续问答、真实 SSE、证据来源和模型设置界面。",
    "src/devpilot/web/app.js": "管理台导航、账号、知识库与工具交互。",
    "src/devpilot/web/index.html": "管理台登录和主页面结构。",
    "src/devpilot/web/style.css": "管理台与会话页面的响应式样式。",
}
DIRS = {
    "src": "应用源码。",
    "src/devpilot": "可安装应用包。",
    "src/devpilot/ai": "HTTP 推理、重试、任务队列与证据校验。",
    "src/devpilot/api": "MCP、后台 HTTP 与登录验证的 SSE 接口。",
    "src/devpilot/auth": "SQLite 账号与授权。",
    "src/devpilot/knowledge": "受限文档读写和镜像桥接。",
    "src/devpilot/sync": "独立 Git 知识库协作同步。",
    "src/devpilot/web": "随包分发的静态前端。",
    "tests": "隔离临时数据的自动化测试。",
    "scripts": "开发、打包与验证入口。",
    "ops": "部署与本地环境工具。",
    "ops/linux": "Linux 当前部署和运维模板。",
    "ops/linux/legacy": "历史一次性引导脚本，仅供追溯，禁止直接用于当前发布。",
    "ops/windows": "本机 SSH、CLI 登录与知识库计划任务工具。",
    "config": "不包含真实凭据的设置示例。",
    "docs": "架构、运维、安全及验证说明。",
    "JobWorker": "研发组常驻 Worker 的部署资产。",
}


def purpose(name):
    if name in PURPOSE:
        return PURPOSE[name]
    path = ROOT / name
    if path.name == "__init__.py":
        return "声明对应 Python 包，保持包初始化无副作用。"
    if name.startswith("tests/"):
        return "验证 " + path.stem.removeprefix("test_").replace("_", " / ") + " 的行为和异常边界。"
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix == ".py":
        doc = ast.get_docstring(ast.parse(text))
        if doc:
            return doc.splitlines()[0]
    if path.suffix == ".md":
        return text.splitlines()[0].lstrip("# ") + "。"
    if path.suffix == ".ps1":
        return {
            "setup-aliyun-ssh": "保留既有配置的 Windows SSH 初始化工具",
            "login-codex": "维护 magpie 网关上游 Codex 账号的登录状态，worker 推理不再直接调用 CLI",
            "login-devin": "维护 magpie 网关上游 Devin 账号的登录状态，worker 推理不再直接调用 CLI",
            "login-devin-diagnostic": "Devin 上游登录的重新授权入口，不记录认证调试日志",
            "install-windows-task": "显式指定知识库路径后安装同步计划任务",
            "run-windows-sync": "隐藏窗口运行同步并写入本机私有状态",
        }.get(path.stem, path.stem) + "。"
    return ("历史脚本，仅供追溯：" if "/legacy/" in name else "运维入口：") + path.stem + "。"


def content():
    files = sorted(
        filter(
            None,
            subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=ROOT)
            .decode()
            .split("\0"),
        )
    )
    if "docs/directory-guide.md" not in files:
        files.append("docs/directory-guide.md")
        files.sort()
    dirs = sorted(
        {str(p).replace("\\", "/") for name in files for p in Path(name).parents if str(p) != "."}
    )
    lines = [
        "# 目录与文件说明",
        "",
        "由 `python scripts/document_tree.py` 从受版本控制文件生成；`--check` 检查遗漏。",
        "",
        "## 目录",
        "",
        "| 目录 | 用途 |",
        "| --- | --- |",
    ]
    lines += [f"| `{name}/` | {DIRS.get(name, '对应模块的实现与资源。')} |" for name in dirs]
    lines += ["", "## 文件", "", "| 文件 | 用途 |", "| --- | --- |"]
    lines += [f"| [{name}](../{name}) | {purpose(name).replace('|', '／')} |" for name in files]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = content()
    if args.check:
        if not GUIDE.exists() or GUIDE.read_text(encoding="utf-8") != expected:
            raise SystemExit("Directory guide is stale")
        print("Directory/file guide is complete.")
    else:
        GUIDE.write_bytes(expected.encode("utf-8"))
        print("Directory/file guide generated.")
