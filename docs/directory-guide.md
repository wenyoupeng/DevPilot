# 目录与文件说明

由 `python scripts/document_tree.py` 从受版本控制文件生成；`--check` 检查遗漏。

## 目录

| 目录 | 用途 |
| --- | --- |
| `config/` | 不包含真实凭据的设置示例。 |
| `docs/` | 架构、运维、安全及验证说明。 |
| `ops/` | 部署与本地环境工具。 |
| `ops/linux/` | Linux 当前部署和运维模板。 |
| `ops/linux/legacy/` | 历史一次性引导脚本，仅供追溯，禁止直接用于当前发布。 |
| `ops/windows/` | 本机 SSH、CLI 登录与知识库计划任务工具。 |
| `scripts/` | 开发、打包与验证入口。 |
| `src/` | 应用源码。 |
| `src/wen_ai_workspace/` | 可安装应用包。 |
| `src/wen_ai_workspace/ai/` | 推理、重试接管、任务队列与证据校验。 |
| `src/wen_ai_workspace/api/` | MCP、后台 HTTP 与登录验证的 SSE 接口。 |
| `src/wen_ai_workspace/auth/` | SQLite 账号与授权。 |
| `src/wen_ai_workspace/clients/` | 对应模块的实现与资源。 |
| `src/wen_ai_workspace/knowledge/` | 受限文档读写和镜像桥接。 |
| `src/wen_ai_workspace/sync/` | 独立 Git 知识库协作同步。 |
| `src/wen_ai_workspace/web/` | 随包分发的静态前端。 |
| `tests/` | 隔离临时数据的自动化测试。 |

## 文件

| 文件 | 用途 |
| --- | --- |
| [.gitattributes](../.gitattributes) | 统一文本换行和二进制属性。 |
| [.gitignore](../.gitignore) | 排除秘密、运行状态和生成文件。 |
| [AGENTS.md](../AGENTS.md) | 项目协作规范。 |
| [README.md](../README.md) | 项目入口、模块分工和开发方式。 |
| [config/README.md](../config/README.md) | 配置示例。 |
| [config/ai-settings.example.json](../config/ai-settings.example.json) | 无秘密的主备模型与重试设置示例。 |
| [docs/architecture.md](../docs/architecture.md) | 执行逻辑和接口。 |
| [docs/directory-guide.md](../docs/directory-guide.md) | 自动维护的逐目录与逐文件用途说明。 |
| [docs/frontend-design.md](../docs/frontend-design.md) | 记录固定版本设计skill、工作台视觉规范与交互验收要求。 |
| [docs/operations.md](../docs/operations.md) | 部署与运维。 |
| [docs/security.md](../docs/security.md) | 安全边界。 |
| [docs/unified-workflow.md](../docs/unified-workflow.md) | 统一知识库工作流与客户端接入。 |
| [docs/verification.md](../docs/verification.md) | 验证记录。 |
| [ops/linux/Caddyfile](../ops/linux/Caddyfile) | 可信 IP HTTPS 反向代理示例。 |
| [ops/linux/fix-certificate-network.sh](../ops/linux/fix-certificate-network.sh) | 为证书续期配置专用代理，不修改全局联网方式。 |
| [ops/linux/grant-agentops-sudo.sh](../ops/linux/grant-agentops-sudo.sh) | 按所有者明确选择安装完整免密sudo，校验策略并在失败时回滚。 |
| [ops/linux/install-server-cron.py](../ops/linux/install-server-cron.py) | 只更新当前用户的知识库同步计划，保留其他定时任务。 |
| [ops/linux/install-server.sh](../ops/linux/install-server.sh) | 安装独立知识库仓库并运行首次同步。 |
| [ops/linux/kb-ai.service](../ops/linux/kb-ai.service) | 隔离 AI worker，并挂载两种 CLI 的最小必要登录状态。 |
| [ops/linux/kb-https.service](../ops/linux/kb-https.service) | HTTPS 和证书续期服务模板。 |
| [ops/linux/kb-mcp-ai.conf](../ops/linux/kb-mcp-ai.conf) | 让公共服务与worker使用同一受保护队列，并禁用旧Bearer。 |
| [ops/linux/kb-mcp.service](../ops/linux/kb-mcp.service) | 隔离公共 MCP 后端的 systemd 模板。 |
| [ops/linux/legacy/bootstrap-root.sh](../ops/linux/legacy/bootstrap-root.sh) | 历史HTTPS/MCP首次引导记录，依赖旧发布布局。 |
| [ops/linux/legacy/group-organization.py](../ops/linux/legacy/group-organization.py) | 历史知识目录提升至中国旅游集团层级的迁移记录。 |
| [ops/linux/legacy/upgrade-admin.sh](../ops/linux/legacy/upgrade-admin.sh) | 历史SQLite账号后台升级记录，不作为当前升级入口。 |
| [ops/linux/legacy/upgrade-ai.sh](../ops/linux/legacy/upgrade-ai.sh) | 历史初版AI队列部署记录，不作为当前升级入口。 |
| [ops/linux/server-bootstrap.sh](../ops/linux/server-bootstrap.sh) | 初始创建非root SSH账号、追加公钥和检查知识目录权限。 |
| [ops/linux/upgrade-workspace.sh](../ops/linux/upgrade-workspace.sh) | 备份、迁移并升级现有服务；检查失败时恢复旧版本。 |
| [ops/windows/install-windows-task.ps1](../ops/windows/install-windows-task.ps1) | 显式指定知识库路径后安装同步计划任务。 |
| [ops/windows/login-codex.ps1](../ops/windows/login-codex.ps1) | 交互登录服务器 Codex。 |
| [ops/windows/login-devin-diagnostic.ps1](../ops/windows/login-devin-diagnostic.ps1) | Devin 重新授权入口，不记录认证调试日志。 |
| [ops/windows/login-devin.ps1](../ops/windows/login-devin.ps1) | 交互登录服务器 Devin。 |
| [ops/windows/run-windows-sync.ps1](../ops/windows/run-windows-sync.ps1) | 隐藏窗口运行同步并写入本机私有状态。 |
| [ops/windows/setup-aliyun-ssh.ps1](../ops/windows/setup-aliyun-ssh.ps1) | 保留既有配置的 Windows SSH 初始化工具。 |
| [pyproject.toml](../pyproject.toml) | Python 包、依赖版本与测试配置。 |
| [scripts/build_release.py](../scripts/build_release.py) | 构建源码白名单发布包与带独立SHA256校验的管理员启动器。 |
| [scripts/check_repository.py](../scripts/check_repository.py) | 扫描暂存区，阻止运行数据和常见凭据进入Git。 |
| [scripts/configure_password_client.py](../scripts/configure_password_client.py) | 只更新本机wen_kb客户端配置，交互输入密码并保留其他MCP。 |
| [scripts/document_tree.py](../scripts/document_tree.py) | 生成并检查本目录文件说明，防止新增文件遗漏文档。 |
| [scripts/preview.py](../scripts/preview.py) | 启动仅环回可见的临时测试后台，使用虚构账号和回答。 |
| [scripts/provider_probe.py](../scripts/provider_probe.py) | 显式调用真实模型，验证CLI登录、协议和文本增量。 |
| [scripts/smoke_takeover.py](../scripts/smoke_takeover.py) | 注入额度故障后验证真实Devin查询、追问和日报。 |
| [scripts/verify_ai_public.py](../scripts/verify_ai_public.py) | 使用本机私有环境凭据验证公网AI工具，不打印授权头。 |
| [scripts/verify_chat_public.py](../scripts/verify_chat_public.py) | 在生产验证账号登录、SSE正文增量、持续追问与请求幂等。 |
| [scripts/verify_public.py](../scripts/verify_public.py) | 验证公网TLS、MCP工具和认证，保持凭据不输出。 |
| [src/wen_ai_workspace/__init__.py](../src/wen_ai_workspace/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/ai/__init__.py](../src/wen_ai_workspace/ai/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/ai/evidence.py](../src/wen_ai_workspace/ai/evidence.py) | 根据证据与缺失信息生成保守的置信度说明。 |
| [src/wen_ai_workspace/ai/jobs.py](../src/wen_ai_workspace/ai/jobs.py) | 管理固定SQLite队列、私有会话、事件、配置和任务生命周期。 |
| [src/wen_ai_workspace/ai/providers.py](../src/wen_ai_workspace/ai/providers.py) | 适配两个CLI协议，隔离凭据、脱敏错误并控制重试接管。 |
| [src/wen_ai_workspace/ai/worker.py](../src/wen_ai_workspace/ai/worker.py) | 选择资料、读取原文、调用模型并验证回答引用。 |
| [src/wen_ai_workspace/api/__init__.py](../src/wen_ai_workspace/api/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/api/admin.py](../src/wen_ai_workspace/api/admin.py) | 处理登录、账号管理、AI会话、模型设置和SSE鉴权。 |
| [src/wen_ai_workspace/api/server.py](../src/wen_ai_workspace/api/server.py) | 注册10个MCP工具、校验连接身份并装配后台服务。 |
| [src/wen_ai_workspace/api/stream.py](../src/wen_ai_workspace/api/stream.py) | 发送可撤销、可恢复且仅本人可见的流式事件。 |
| [src/wen_ai_workspace/auth/__init__.py](../src/wen_ai_workspace/auth/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/auth/store.py](../src/wen_ai_workspace/auth/store.py) | 存储密码哈希、账号、会话及操作审计，立即执行停用和撤销。 |
| [src/wen_ai_workspace/clients/__init__.py](../src/wen_ai_workspace/clients/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/clients/catalog.py](../src/wen_ai_workspace/clients/catalog.py) | 客户端接入页面、下载规则与版本的唯一内容来源。 |
| [src/wen_ai_workspace/clients/install.py](../src/wen_ai_workspace/clients/install.py) | 独立本地安装器、公司项目检查与不落盘凭据的HTTPS桥接。 |
| [src/wen_ai_workspace/knowledge/__init__.py](../src/wen_ai_workspace/knowledge/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/knowledge/core.py](../src/wen_ai_workspace/knowledge/core.py) | 限制知识库路径和读写范围，防止链接穿越和覆盖原文。 |
| [src/wen_ai_workspace/knowledge/export.py](../src/wen_ai_workspace/knowledge/export.py) | 导入已确认收件箱并导出供公共服务读取的只读镜像。 |
| [src/wen_ai_workspace/knowledge/search.py](../src/wen_ai_workspace/knowledge/search.py) | 按公司隔离的SQLite全文索引、中文切词与有来源的排序结果。 |
| [src/wen_ai_workspace/knowledge/status.py](../src/wen_ai_workspace/knowledge/status.py) | 生成不联网拉取的Git状态快照。 |
| [src/wen_ai_workspace/knowledge/tenants.py](../src/wen_ai_workspace/knowledge/tenants.py) | 公司授权、固定写入结构、预览收据与幂等提交。 |
| [src/wen_ai_workspace/sync/__init__.py](../src/wen_ai_workspace/sync/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/sync/engine.py](../src/wen_ai_workspace/sync/engine.py) | 检查敏感资料、处理Git同步和冲突，保留原始知识文档。 |
| [src/wen_ai_workspace/web/ai.js](../src/wen_ai_workspace/web/ai.js) | 持续问答、真实 SSE、证据来源和模型设置界面。 |
| [src/wen_ai_workspace/web/app.js](../src/wen_ai_workspace/web/app.js) | 管理台导航、账号、知识库与工具交互。 |
| [src/wen_ai_workspace/web/connection.js](../src/wen_ai_workspace/web/connection.js) | 接入指南、版本规则下载及公司项目权限管理界面。 |
| [src/wen_ai_workspace/web/index.html](../src/wen_ai_workspace/web/index.html) | 管理台登录和主页面结构。 |
| [src/wen_ai_workspace/web/style.css](../src/wen_ai_workspace/web/style.css) | 管理台与会话页面的响应式样式。 |
| [src/wen_ai_workspace/web/ui.js](../src/wen_ai_workspace/web/ui.js) | 提供静态SVG图标和仅用安全DOM节点渲染的Markdown排版。 |
| [tests/test_admin.py](../tests/test_admin.py) | 验证 admin 的行为和异常边界。 |
| [tests/test_ai.py](../tests/test_ai.py) | 验证 ai 的行为和异常边界。 |
| [tests/test_export.py](../tests/test_export.py) | 验证 export 的行为和异常边界。 |
| [tests/test_http.py](../tests/test_http.py) | 验证 http 的行为和异常边界。 |
| [tests/test_kb.py](../tests/test_kb.py) | 验证 kb 的行为和异常边界。 |
| [tests/test_sync_integration.py](../tests/test_sync_integration.py) | 验证 sync / integration 的行为和异常边界。 |
| [tests/test_upgrade.py](../tests/test_upgrade.py) | 验证 upgrade 的行为和异常边界。 |
| [tests/test_workflow.py](../tests/test_workflow.py) | 验证 workflow 的行为和异常边界。 |
