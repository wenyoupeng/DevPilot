# 目录与文件说明

由 `python scripts/document_tree.py` 从受版本控制文件生成；`--check` 检查遗漏。

## 目录

| 目录 | 用途 |
| --- | --- |
| `.github/` | 对应模块的实现与资源。 |
| `.github/workflows/` | 对应模块的实现与资源。 |
| `JobWorker/` | 研发组常驻 Worker 的部署资产。 |
| `JobWorker/image-context/` | 对应模块的实现与资源。 |
| `JobWorker/image-context/etc/` | 对应模块的实现与资源。 |
| `config/` | 不包含真实凭据的设置示例。 |
| `docs/` | 架构、运维、安全及验证说明。 |
| `eval/` | 对应模块的实现与资源。 |
| `eval/测试集/` | 对应模块的实现与资源。 |
| `eval/脚本/` | 对应模块的实现与资源。 |
| `eval/脚本/lib/` | 对应模块的实现与资源。 |
| `eval/脚本/providers/` | 对应模块的实现与资源。 |
| `eval/配置/` | 对应模块的实现与资源。 |
| `ops/` | 部署与本地环境工具。 |
| `ops/linux/` | Linux 当前部署和运维模板。 |
| `ops/windows/` | 本机 SSH、CLI 登录与知识库计划任务工具。 |
| `rules/` | 对应模块的实现与资源。 |
| `scripts/` | 开发、打包与验证入口。 |
| `src/` | 应用源码。 |
| `src/wen_ai_workspace/` | 可安装应用包。 |
| `src/wen_ai_workspace/ai/` | HTTP 推理、重试、任务队列与证据校验。 |
| `src/wen_ai_workspace/api/` | MCP、后台 HTTP 与登录验证的 SSE 接口。 |
| `src/wen_ai_workspace/auth/` | SQLite 账号与授权。 |
| `src/wen_ai_workspace/clients/` | 对应模块的实现与资源。 |
| `src/wen_ai_workspace/knowledge/` | 受限文档读写和镜像桥接。 |
| `src/wen_ai_workspace/proxy/` | 对应模块的实现与资源。 |
| `src/wen_ai_workspace/rd/` | 对应模块的实现与资源。 |
| `src/wen_ai_workspace/skills/` | 对应模块的实现与资源。 |
| `src/wen_ai_workspace/sync/` | 独立 Git 知识库协作同步。 |
| `src/wen_ai_workspace/web/` | 随包分发的静态前端。 |
| `tests/` | 隔离临时数据的自动化测试。 |
| `tools/` | 对应模块的实现与资源。 |
| `tools/agent_demo/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/共享知识/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/测试项目/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/测试项目/故障案例/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/测试项目/需求规格/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/邻区项目/` | 对应模块的实现与资源。 |
| `tools/agent_demo/fixtures/项目/邻区项目/需求规格/` | 对应模块的实现与资源。 |

## 文件

| 文件 | 用途 |
| --- | --- |
| [.dockerignore](../.dockerignore) | 运维入口：.dockerignore。 |
| [.env.example](../.env.example) | 运维入口：.env。 |
| [.gitattributes](../.gitattributes) | 统一文本换行和二进制属性。 |
| [.github/workflows/ci.yml](../.github/workflows/ci.yml) | 运维入口：ci。 |
| [.gitignore](../.gitignore) | 排除秘密、运行状态和生成文件。 |
| [.pre-commit-config.yaml](../.pre-commit-config.yaml) | 运维入口：.pre-commit-config。 |
| [AGENTS.md](../AGENTS.md) | 项目协作规范。 |
| [DESIGN.md](../DESIGN.md) | 文序知识工作台 — 设计系统。 |
| [Dockerfile](../Dockerfile) | 运维入口：Dockerfile。 |
| [JobWorker/image-context/Dockerfile](../JobWorker/image-context/Dockerfile) | 运维入口：Dockerfile。 |
| [JobWorker/image-context/etc/group](../JobWorker/image-context/etc/group) | 运维入口：group。 |
| [JobWorker/image-context/etc/passwd](../JobWorker/image-context/etc/passwd) | 运维入口：passwd。 |
| [JobWorker/install-rd-worker.sh](../JobWorker/install-rd-worker.sh) | 运维入口：install-rd-worker。 |
| [JobWorker/kb-rd-proxy.service](../JobWorker/kb-rd-proxy.service) | 运维入口：kb-rd-proxy。 |
| [JobWorker/kb-rd-worker.service](../JobWorker/kb-rd-worker.service) | 运维入口：kb-rd-worker。 |
| [JobWorker/runtime-config.json](../JobWorker/runtime-config.json) | 运维入口：runtime-config。 |
| [LICENSE](../LICENSE) | 运维入口：LICENSE。 |
| [PRODUCT.md](../PRODUCT.md) | Product。 |
| [README.md](../README.md) | 项目入口、模块分工和开发方式。 |
| [config/README.md](../config/README.md) | 配置示例。 |
| [config/ai-settings.example.json](../config/ai-settings.example.json) | 无秘密的引擎、模型与重试设置示例。 |
| [docker-compose.yml](../docker-compose.yml) | 运维入口：docker-compose。 |
| [docs/accounts.md](../docs/accounts.md) | 平台账号与单公司权限。 |
| [docs/architecture.md](../docs/architecture.md) | 执行逻辑和接口。 |
| [docs/directory-guide.md](../docs/directory-guide.md) | 自动维护的逐目录与逐文件用途说明。 |
| [docs/frontend-design.md](../docs/frontend-design.md) | 记录固定版本设计skill、工作台视觉规范与交互验收要求。 |
| [docs/operations.md](../docs/operations.md) | 部署与运维。 |
| [docs/prompt-square-and-todos.md](../docs/prompt-square-and-todos.md) | Prompt 广场与管理员待办。 |
| [docs/security.md](../docs/security.md) | 安全边界。 |
| [docs/skills.md](../docs/skills.md) | Skills 与 Skill Factory。 |
| [docs/unified-workflow.md](../docs/unified-workflow.md) | 统一知识库工作流与客户端接入。 |
| [docs/检索名词速查.md](../docs/检索名词速查.md) | 检索系统名词速查。 |
| [eval/.env.example](../eval/.env.example) | 运维入口：.env。 |
| [eval/README.md](../eval/README.md) | eval/ —— LLM Wiki 本地评测。 |
| [eval/package-lock.json](../eval/package-lock.json) | 运维入口：package-lock。 |
| [eval/package.json](../eval/package.json) | 运维入口：package。 |
| [eval/promptfooconfig.agent.yaml](../eval/promptfooconfig.agent.yaml) | 运维入口：promptfooconfig.agent。 |
| [eval/promptfooconfig.retrieval-v3.yaml](../eval/promptfooconfig.retrieval-v3.yaml) | 运维入口：promptfooconfig.retrieval-v3。 |
| [eval/promptfooconfig.smoke.yaml](../eval/promptfooconfig.smoke.yaml) | 运维入口：promptfooconfig.smoke。 |
| [eval/promptfooconfig.yaml](../eval/promptfooconfig.yaml) | 运维入口：promptfooconfig。 |
| [eval/同步配置.json](../eval/同步配置.json) | 运维入口：同步配置。 |
| [eval/测试集/冒烟.yaml](../eval/测试集/冒烟.yaml) | 运维入口：冒烟。 |
| [eval/测试集/基准集-v3-dev.yaml](../eval/测试集/基准集-v3-dev.yaml) | 运维入口：基准集-v3-dev。 |
| [eval/测试集/基准集-v3-test.yaml](../eval/测试集/基准集-v3-test.yaml) | 运维入口：基准集-v3-test。 |
| [eval/测试集/基准集-问答.yaml](../eval/测试集/基准集-问答.yaml) | 运维入口：基准集-问答。 |
| [eval/测试集/基准集.yaml](../eval/测试集/基准集.yaml) | 运维入口：基准集。 |
| [eval/测试集/无答案补充-v1.json](../eval/测试集/无答案补充-v1.json) | 运维入口：无答案补充-v1。 |
| [eval/测试集/检索基准-v2.json](../eval/测试集/检索基准-v2.json) | 运维入口：检索基准-v2。 |
| [eval/测试集/检索基准-v3-dev.json](../eval/测试集/检索基准-v3-dev.json) | 运维入口：检索基准-v3-dev。 |
| [eval/测试集/检索基准-v3-test.json](../eval/测试集/检索基准-v3-test.json) | 运维入口：检索基准-v3-test。 |
| [eval/测试集/检索基准-v3.json](../eval/测试集/检索基准-v3.json) | 运维入口：检索基准-v3。 |
| [eval/测试集/问答题集-v1.json](../eval/测试集/问答题集-v1.json) | 运维入口：问答题集-v1。 |
| [eval/脚本/lib/eval_archive.py](../eval/脚本/lib/eval_archive.py) | 评测结果服务器端校验归档。部署到 /var/lib/kb-eval/bin/eval_archive.py，仅标准库。 |
| [eval/脚本/lib/run_spike_hybrid.sh](../eval/脚本/lib/run_spike_hybrid.sh) | 运维入口：run_spike_hybrid。 |
| [eval/脚本/lib/run_spike_test.sh](../eval/脚本/lib/run_spike_test.sh) | 运维入口：run_spike_test。 |
| [eval/脚本/lib/spike_milvus_features.py](../eval/脚本/lib/spike_milvus_features.py) | 第 3 阶段 spike 之二：Milvus Lite 功能项验证（不依赖百炼 API）。 |
| [eval/脚本/lib/spike_milvus_hybrid_eval.py](../eval/脚本/lib/spike_milvus_hybrid_eval.py) | 第 3 阶段 spike 之四：真实 embedding × Milvus 内建 BM25 的 hybrid_search 评测。 |
| [eval/脚本/lib/spike_milvus_lite.py](../eval/脚本/lib/spike_milvus_lite.py) | 第 3 阶段隔离 spike：Milvus Lite + Bailian text-embedding-v4 混合检索可行性验证。 |
| [eval/脚本/lib/spike_union_analysis.py](../eval/脚本/lib/spike_union_analysis.py) | 第 3 阶段 spike 之三：dense×BM25 理想融合上限（oracle）分析。 |
| [eval/脚本/lib/verify_e2e.py](../eval/脚本/lib/verify_e2e.py) | 端到端验证：生产链路 retrieve() 的 hybrid / hybrid_rerank 效果与降级行为。 |
| [eval/脚本/lib/合并改写候选v3.py](../eval/脚本/lib/合并改写候选v3.py) | 把人工 approved 的 v3 改写候选合并进 检索基准-v3.json。 |
| [eval/脚本/lib/拆分检索基准v3.py](../eval/脚本/lib/拆分检索基准v3.py) | 把 v3 基准集按文档分层拆分为校准集(dev)与留出测试集(test)。 |
| [eval/脚本/lib/检索离线评测.py](../eval/脚本/lib/检索离线评测.py) | 离线检索评测：在知识库副本上直接调用检索函数，输出 Recall@k、MRR、nDCG@5、 |
| [eval/脚本/lib/清洗检索基准v2.py](../eval/脚本/lib/清洗检索基准v2.py) | 清洗检索基准 v2 噪声题 → v3 基础集，并把 gold 回标到“路径＋行号范围”。 |
| [eval/脚本/lib/生成候选题.py](../eval/脚本/lib/生成候选题.py) | 从本地知识库 Markdown 生成候选测试题（JSONL），以及把已审核候选合并进基准集。 |
| [eval/脚本/lib/生成检索基准v2.py](../eval/脚本/lib/生成检索基准v2.py) | 从知识库副本规则化生成检索基准 v2：原文摘录症状题、高频标识符题、标题题与无答案题。 |
| [eval/脚本/lib/生成检索改写题v3.py](../eval/脚本/lib/生成检索改写题v3.py) | v3 改写题生成：抽样文档段落 → LLM 用户语言改写 → Jaccard 重合过滤 → 候选集。 |
| [eval/脚本/lib/补充详情.py](../eval/脚本/lib/补充详情.py) | 从已有 result.json 生成与原始清单绑定的逐题详情；不采集当前版本、不执行评测。 |
| [eval/脚本/lib/转换检索基准v3.py](../eval/脚本/lib/转换检索基准v3.py) | 把 v3 检索基准 JSON 转成 promptfoo 测试 YAML（沿用 mcp_tool.js provider 与现有断言约定）。 |
| [eval/脚本/lib/运行清单.py](../eval/脚本/lib/运行清单.py) | 评测运行清单：收集版本信息、聚合指标、生成中文摘要.md 与 清单.json。 |
| [eval/脚本/lib/预筛改写候选v3.py](../eval/脚本/lib/预筛改写候选v3.py) | v3 改写候选自动预筛：在人工审核前先标出硬伤，降低审核量。 |
| [eval/脚本/providers/agent_ask.js](../eval/脚本/providers/agent_ask.js) | 运维入口：agent_ask。 |
| [eval/脚本/providers/mcp_tool.js](../eval/脚本/providers/mcp_tool.js) | 运维入口：mcp_tool。 |
| [eval/脚本/同步.ps1](../eval/脚本/同步.ps1) | 同步。 |
| [eval/脚本/打开界面.ps1](../eval/脚本/打开界面.ps1) | 打开界面。 |
| [eval/脚本/检索调参实验.sh](../eval/脚本/检索调参实验.sh) | 运维入口：检索调参实验。 |
| [eval/脚本/测评.ps1](../eval/脚本/测评.ps1) | 测评。 |
| [eval/脚本/生成测试题.ps1](../eval/脚本/生成测试题.ps1) | 生成测试题。 |
| [eval/脚本/置信度离线分析.py](../eval/脚本/置信度离线分析.py) | 第4课：置信度离线分析（不调用大模型）。 |
| [eval/脚本/补充详情.ps1](../eval/脚本/补充详情.ps1) | 补充详情。 |
| [eval/脚本/问答端到端评测.py](../eval/脚本/问答端到端评测.py) | 问答端到端评测：直接调用生产问答函数 worker.process_job()，而不是自己拼上下文。 |
| [eval/配置/hybrid-rrf-k10.json](../eval/配置/hybrid-rrf-k10.json) | 运维入口：hybrid-rrf-k10。 |
| [eval/配置/hybrid-rrf-k200.json](../eval/配置/hybrid-rrf-k200.json) | 运维入口：hybrid-rrf-k200。 |
| [eval/配置/hybrid-rrf-k60.json](../eval/配置/hybrid-rrf-k60.json) | 运维入口：hybrid-rrf-k60。 |
| [ops/linux/Caddyfile](../ops/linux/Caddyfile) | 可信 IP HTTPS 反向代理示例。 |
| [ops/linux/fix-certificate-network.sh](../ops/linux/fix-certificate-network.sh) | 为证书续期配置专用代理，不修改全局联网方式。 |
| [ops/linux/grant-agentops-sudo.sh](../ops/linux/grant-agentops-sudo.sh) | 按所有者明确选择安装完整免密sudo，校验策略并在失败时回滚。 |
| [ops/linux/install-proxy-control.sh](../ops/linux/install-proxy-control.sh) | 运维入口：install-proxy-control。 |
| [ops/linux/install-server-cron.py](../ops/linux/install-server-cron.py) | 只更新当前用户的知识库同步计划，保留其他定时任务。 |
| [ops/linux/install-server.sh](../ops/linux/install-server.sh) | 安装独立知识库仓库并运行首次同步。 |
| [ops/linux/install-skills.sh](../ops/linux/install-skills.sh) | 运维入口：install-skills。 |
| [ops/linux/kb-ai.service](../ops/linux/kb-ai.service) | 隔离 AI worker；推理走同机 magpie 网关的回环 HTTP 接口。 |
| [ops/linux/kb-https.service](../ops/linux/kb-https.service) | HTTPS 和证书续期服务模板。 |
| [ops/linux/kb-mcp-ai.conf](../ops/linux/kb-mcp-ai.conf) | 让公共服务与worker使用同一受保护队列，并禁用旧Bearer。 |
| [ops/linux/kb-mcp-indexing.conf](../ops/linux/kb-mcp-indexing.conf) | 运维入口：kb-mcp-indexing。 |
| [ops/linux/kb-mcp.service](../ops/linux/kb-mcp.service) | 隔离公共 MCP 后端的 systemd 模板。 |
| [ops/linux/kb-skills-sync.service](../ops/linux/kb-skills-sync.service) | 运维入口：kb-skills-sync。 |
| [ops/linux/server-bootstrap.sh](../ops/linux/server-bootstrap.sh) | 初始创建非root SSH账号、追加公钥和检查知识目录权限。 |
| [ops/linux/upgrade-workspace.sh](../ops/linux/upgrade-workspace.sh) | 备份、迁移并升级现有服务；检查失败时恢复旧版本。 |
| [ops/linux/wen-proxy-control.service](../ops/linux/wen-proxy-control.service) | 运维入口：wen-proxy-control。 |
| [ops/linux/wen-proxy-control.socket](../ops/linux/wen-proxy-control.socket) | 运维入口：wen-proxy-control。 |
| [ops/windows/configure-skills-gitee.py](../ops/windows/configure-skills-gitee.py) | Provision the existing local Git credential to the isolated skill sync account. |
| [ops/windows/install-windows-task.ps1](../ops/windows/install-windows-task.ps1) | 显式指定知识库路径后安装同步计划任务。 |
| [ops/windows/login-codex.ps1](../ops/windows/login-codex.ps1) | 维护 magpie 网关上游 Codex 账号的登录状态，worker 推理不再直接调用 CLI。 |
| [ops/windows/login-devin-diagnostic.ps1](../ops/windows/login-devin-diagnostic.ps1) | Devin 上游登录的重新授权入口，不记录认证调试日志。 |
| [ops/windows/login-devin.ps1](../ops/windows/login-devin.ps1) | 维护 magpie 网关上游 Devin 账号的登录状态，worker 推理不再直接调用 CLI。 |
| [ops/windows/run-windows-sync.ps1](../ops/windows/run-windows-sync.ps1) | 隐藏窗口运行同步并写入本机私有状态。 |
| [ops/windows/setup-aliyun-ssh.ps1](../ops/windows/setup-aliyun-ssh.ps1) | 保留既有配置的 Windows SSH 初始化工具。 |
| [pyproject.toml](../pyproject.toml) | Python 包、依赖版本与测试配置。 |
| [rules/no-bare-except.yml](../rules/no-bare-except.yml) | 运维入口：no-bare-except。 |
| [rules/no-print-in-src.yml](../rules/no-print-in-src.yml) | 运维入口：no-print-in-src。 |
| [scripts/build_release.py](../scripts/build_release.py) | 构建源码白名单发布包与带独立SHA256校验的管理员启动器。 |
| [scripts/check_oss.py](../scripts/check_oss.py) | Scan the public DevPilot source candidate or an exported snapshot. |
| [scripts/check_repository.py](../scripts/check_repository.py) | 扫描暂存区，阻止运行数据和常见凭据进入Git。 |
| [scripts/configure_password_client.py](../scripts/configure_password_client.py) | 只更新本机wen_kb客户端配置，交互输入密码并保留其他MCP。 |
| [scripts/demo.py](../scripts/demo.py) | Run a disposable, offline DevPilot demo using the real API and SQLite queues. |
| [scripts/demo_smoke.py](../scripts/demo_smoke.py) | Exercise the running demo over HTTP without exposing its generated secrets. |
| [scripts/document_tree.py](../scripts/document_tree.py) | 生成并检查本目录文件说明，防止新增文件遗漏文档。 |
| [scripts/export_oss.py](../scripts/export_oss.py) | Export the staged public source tree, audit it, then publish it to a clean directory. |
| [scripts/preview.py](../scripts/preview.py) | 启动仅环回可见的临时测试后台，使用虚构账号和回答。 |
| [scripts/provider_probe.py](../scripts/provider_probe.py) | 显式调用真实 HTTP 引擎，验证接口、协议和文本增量。 |
| [scripts/refresh_rd_catalog.py](../scripts/refresh_rd_catalog.py) | Build a read-only R&D catalog from installed CLIs and trusted Git checkouts. |
| [scripts/smoke_ai.py](../scripts/smoke_ai.py) | 使用合成文档显式触发真实推理，验证已配置引擎的查询、追问和日报。 |
| [scripts/verify_ai_public.py](../scripts/verify_ai_public.py) | 使用本机私有环境凭据验证公网AI工具，不打印授权头。 |
| [scripts/verify_chat_public.py](../scripts/verify_chat_public.py) | 在生产验证账号登录、SSE正文增量、持续追问与请求幂等。 |
| [scripts/verify_eval_public.py](../scripts/verify_eval_public.py) | Read-only HTTPS acceptance. Credentials remain in memory; no model jobs submitted. |
| [scripts/verify_public.py](../scripts/verify_public.py) | 验证公网TLS、MCP工具和认证，保持凭据不输出。 |
| [scripts/verify_rd_uat.py](../scripts/verify_rd_uat.py) | Run a disposable real-Docker RD trace against an explicitly isolated UAT daemon. |
| [scripts/verify_skills_live.py](../scripts/verify_skills_live.py) | Explicit live acceptance: one real model task and one labelled private Gitee release. |
| [sgconfig.yml](../sgconfig.yml) | 运维入口：sgconfig。 |
| [skills-lock.json](../skills-lock.json) | 运维入口：skills-lock。 |
| [src/wen_ai_workspace/__init__.py](../src/wen_ai_workspace/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/ai/__init__.py](../src/wen_ai_workspace/ai/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/ai/agent.py](../src/wen_ai_workspace/ai/agent.py) | Hand-written bounded agent loop for ask_agent jobs. |
| [src/wen_ai_workspace/ai/catalog.py](../src/wen_ai_workspace/ai/catalog.py) | Read-only model discovery while the inference worker is idle; no prompt turns. |
| [src/wen_ai_workspace/ai/chat_completions.py](../src/wen_ai_workspace/ai/chat_completions.py) | Official DeepSeek / Zhipu / custom / magpie Chat Completions, bounded SSE, no tool execution or redirects. |
| [src/wen_ai_workspace/ai/connection_test.py](../src/wen_ai_workspace/ai/connection_test.py) | Bounded, non-persistent checks using the administrator's current inputs. |
| [src/wen_ai_workspace/ai/credentials.py](../src/wen_ai_workspace/ai/credentials.py) | Encrypted API credentials. Master key stays outside SQLite and job snapshots. |
| [src/wen_ai_workspace/ai/custom_endpoint.py](../src/wen_ai_workspace/ai/custom_endpoint.py) | HTTPS endpoints for administrator-configured OpenAI-compatible services. |
| [src/wen_ai_workspace/ai/deepseek.py](../src/wen_ai_workspace/ai/deepseek.py) | Compatibility entry point for the bounded official DeepSeek transport. |
| [src/wen_ai_workspace/ai/evidence.py](../src/wen_ai_workspace/ai/evidence.py) | 根据证据与缺失信息生成保守的置信度说明。 |
| [src/wen_ai_workspace/ai/inbox.py](../src/wen_ai_workspace/ai/inbox.py) | 推理请求收件箱：员工（生产者）和 AI 服务（消费者）之间唯一共享的东西。 |
| [src/wen_ai_workspace/ai/jobs.py](../src/wen_ai_workspace/ai/jobs.py) | 管理固定SQLite队列、私有会话、事件、配置和任务生命周期。 |
| [src/wen_ai_workspace/ai/magpie.py](../src/wen_ai_workspace/ai/magpie.py) | Loopback-only endpoint for the co-located magpie inference gateway. |
| [src/wen_ai_workspace/ai/providers.py](../src/wen_ai_workspace/ai/providers.py) | 校验各引擎配置与历史兼容，绑定凭据版本并控制同引擎重试。 |
| [src/wen_ai_workspace/ai/worker.py](../src/wen_ai_workspace/ai/worker.py) | 通过统一检索获取章节证据、调用模型并验证原始行号引用。 |
| [src/wen_ai_workspace/ai/zhipu.py](../src/wen_ai_workspace/ai/zhipu.py) | Official documented text model candidates; this is not an account entitlement list. |
| [src/wen_ai_workspace/api/__init__.py](../src/wen_ai_workspace/api/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/api/accounts.py](../src/wen_ai_workspace/api/accounts.py) | Control-plane routes and company-scoped account administration. |
| [src/wen_ai_workspace/api/admin.py](../src/wen_ai_workspace/api/admin.py) | 处理登录、账号管理、AI会话、模型设置和SSE鉴权。 |
| [src/wen_ai_workspace/api/mcp_transport.py](../src/wen_ai_workspace/api/mcp_transport.py) | Authenticated interactive MCP sessions, alongside legacy stateless calls. |
| [src/wen_ai_workspace/api/proxy.py](../src/wen_ai_workspace/api/proxy.py) | Admin-only, narrowly scoped access to the local proxy bridge. |
| [src/wen_ai_workspace/api/rd.py](../src/wen_ai_workspace/api/rd.py) | Session-only endpoints for the personal workspace's development team. |
| [src/wen_ai_workspace/api/reviews.py](../src/wen_ai_workspace/api/reviews.py) | Session-only administration for reviewing knowledge changes; Keys cannot approve. |
| [src/wen_ai_workspace/api/server.py](../src/wen_ai_workspace/api/server.py) | 注册10个MCP工具、校验连接身份并装配后台服务。 |
| [src/wen_ai_workspace/api/stream.py](../src/wen_ai_workspace/api/stream.py) | 发送可撤销、可恢复且仅本人可见的流式事件。 |
| [src/wen_ai_workspace/auth/__init__.py](../src/wen_ai_workspace/auth/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/auth/migrate.py](../src/wen_ai_workspace/auth/migrate.py) | Offline, explicit single-company identity migration. Never run inside the web service. |
| [src/wen_ai_workspace/auth/store.py](../src/wen_ai_workspace/auth/store.py) | 存储密码哈希、账号、会话及操作审计，立即执行停用和撤销。 |
| [src/wen_ai_workspace/clients/__init__.py](../src/wen_ai_workspace/clients/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/clients/catalog.py](../src/wen_ai_workspace/clients/catalog.py) | 客户端接入页面、下载规则与版本的唯一内容来源。 |
| [src/wen_ai_workspace/clients/install.py](../src/wen_ai_workspace/clients/install.py) | 独立本地安装器、公司项目检查与不落盘凭据的HTTPS桥接。 |
| [src/wen_ai_workspace/evaluation.py](../src/wen_ai_workspace/evaluation.py) | Bounded, read-only evaluation archives and a shared export contract (stdlib only). |
| [src/wen_ai_workspace/knowledge/__init__.py](../src/wen_ai_workspace/knowledge/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/knowledge/bridge.py](../src/wen_ai_workspace/knowledge/bridge.py) | 在MCP进程提供按任务租约授权的本机Unix socket检索入口。 |
| [src/wen_ai_workspace/knowledge/chunking.py](../src/wen_ai_workspace/knowledge/chunking.py) | Markdown chunking strategies for the hybrid index (retrieval plan section 6). |
| [src/wen_ai_workspace/knowledge/context.py](../src/wen_ai_workspace/knowledge/context.py) | 将统一检索命中扩展为有界原文章节，保留行号和版本。 |
| [src/wen_ai_workspace/knowledge/core.py](../src/wen_ai_workspace/knowledge/core.py) | 限制知识库路径和读写范围，防止链接穿越和覆盖原文。 |
| [src/wen_ai_workspace/knowledge/export.py](../src/wen_ai_workspace/knowledge/export.py) | 导入已确认收件箱并导出供公共服务读取的只读镜像。 |
| [src/wen_ai_workspace/knowledge/git_identity.py](../src/wen_ai_workspace/knowledge/git_identity.py) | Conservative, offline normalization of Git remote identities. |
| [src/wen_ai_workspace/knowledge/index_tasks.py](../src/wen_ai_workspace/knowledge/index_tasks.py) | 增量索引任务队列：agentops 入队、kb-mcp 消费的共享 SQLite 状态。 |
| [src/wen_ai_workspace/knowledge/index_worker.py](../src/wen_ai_workspace/knowledge/index_worker.py) | 索引队列常驻消费者：kb-mcp 进程内唯一索引执行者。 |
| [src/wen_ai_workspace/knowledge/provision.py](../src/wen_ai_workspace/knowledge/provision.py) | Root-only, fixed personal-company provisioning. Repository is prepared separately. |
| [src/wen_ai_workspace/knowledge/retrieval.py](../src/wen_ai_workspace/knowledge/retrieval.py) | Unified retrieval entry: one algorithm behind MCP, web and review search. |
| [src/wen_ai_workspace/knowledge/reviews.py](../src/wen_ai_workspace/knowledge/reviews.py) | Version-bound review commands; source replacement runs only in the import bridge. |
| [src/wen_ai_workspace/knowledge/search.py](../src/wen_ai_workspace/knowledge/search.py) | 按公司隔离的SQLite全文索引、中文切词与有来源的排序结果。 |
| [src/wen_ai_workspace/knowledge/status.py](../src/wen_ai_workspace/knowledge/status.py) | 生成不联网拉取的Git状态快照。 |
| [src/wen_ai_workspace/knowledge/storage.py](../src/wen_ai_workspace/knowledge/storage.py) | Root-managed company repository registry; never supplied by web clients. |
| [src/wen_ai_workspace/knowledge/tenants.py](../src/wen_ai_workspace/knowledge/tenants.py) | 公司授权、固定写入结构、预览收据与幂等提交。 |
| [src/wen_ai_workspace/knowledge/vectors.py](../src/wen_ai_workspace/knowledge/vectors.py) | Milvus Lite per-company hybrid index plus Bailian embed/rerank clients. |
| [src/wen_ai_workspace/platform_content.py](../src/wen_ai_workspace/platform_content.py) | Shared prompt catalog and account-private platform administrator todos. |
| [src/wen_ai_workspace/premium_prompts.py](../src/wen_ai_workspace/premium_prompts.py) | Curated public prompt content, imported as data rather than instructions. |
| [src/wen_ai_workspace/prompts.py](../src/wen_ai_workspace/prompts.py) | Built-in, editable public prompts for the prompt square. |
| [src/wen_ai_workspace/proxy/__init__.py](../src/wen_ai_workspace/proxy/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/proxy/control.py](../src/wen_ai_workspace/proxy/control.py) | Privileged-by-identity local Mihomo bridge; the web service never reads proxy credentials. |
| [src/wen_ai_workspace/rd/__init__.py](../src/wen_ai_workspace/rd/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/rd/artifacts.py](../src/wen_ai_workspace/rd/artifacts.py) | 任务级产物文件与 ``rd_artifacts`` 索引。 |
| [src/wen_ai_workspace/rd/catalog.py](../src/wen_ai_workspace/rd/catalog.py) | Read-only discovery for options shown by the R&D configuration forms. |
| [src/wen_ai_workspace/rd/cli_runtime.py](../src/wen_ai_workspace/rd/cli_runtime.py) | Run local CLI sessions over a caller-owned, isolated process transport. |
| [src/wen_ai_workspace/rd/delivery.py](../src/wen_ai_workspace/rd/delivery.py) | Fixed-check evidence and a task-branch delivery guard. |
| [src/wen_ai_workspace/rd/docker_host.py](../src/wen_ai_workspace/rd/docker_host.py) | Safe, host-side Docker adapter for the configured UAT execution host. |
| [src/wen_ai_workspace/rd/docker_worker.py](../src/wen_ai_workspace/rd/docker_worker.py) | Run configured R&D projects through the normal Worker entry point. |
| [src/wen_ai_workspace/rd/executors.py](../src/wen_ai_workspace/rd/executors.py) | Protocol adapters for task-local Codex and Devin sessions. |
| [src/wen_ai_workspace/rd/images.py](../src/wen_ai_workspace/rd/images.py) | Image identity and guarded build coordination for a configured execution host. |
| [src/wen_ai_workspace/rd/local_worker.py](../src/wen_ai_workspace/rd/local_worker.py) | Worker entry point for an explicitly mapped project and execution host. |
| [src/wen_ai_workspace/rd/queue.py](../src/wen_ai_workspace/rd/queue.py) | 阶段 C：研发任务的 SQLite 调度、租约和 fencing。 |
| [src/wen_ai_workspace/rd/sources.py](../src/wen_ai_workspace/rd/sources.py) | Server-side clones of registered project remotes. |
| [src/wen_ai_workspace/rd/storage.py](../src/wen_ai_workspace/rd/storage.py) | 研发组阶段 B 的 SQLite 存储与协议状态机。 |
| [src/wen_ai_workspace/rd/worker.py](../src/wen_ai_workspace/rd/worker.py) | Background task coordination. Execution capabilities are supplied by the host. |
| [src/wen_ai_workspace/rd/workspace.py](../src/wen_ai_workspace/rd/workspace.py) | Safe local Git workspaces for研发组 tasks. |
| [src/wen_ai_workspace/settings.py](../src/wen_ai_workspace/settings.py) | Deployment defaults used by the application and legacy data migrations. |
| [src/wen_ai_workspace/skills/__init__.py](../src/wen_ai_workspace/skills/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/skills/factory.py](../src/wen_ai_workspace/skills/factory.py) | Data-only AI authoring: proposed text changes, never execution or publication. |
| [src/wen_ai_workspace/skills/http.py](../src/wen_ai_workspace/skills/http.py) | HTTP adapters; callers must establish a current password session or company Key. |
| [src/wen_ai_workspace/skills/maintenance.py](../src/wen_ai_workspace/skills/maintenance.py) | Archive obsolete review bodies, retaining decisions and hashes. Dry-run by default. |
| [src/wen_ai_workspace/skills/packages.py](../src/wen_ai_workspace/skills/packages.py) | Bounded data-only skill packages. Nothing in a package is executed. |
| [src/wen_ai_workspace/skills/store.py](../src/wen_ai_workspace/skills/store.py) | Company-scoped drafts and immutable reviewed release snapshots. |
| [src/wen_ai_workspace/skills/sync.py](../src/wen_ai_workspace/skills/sync.py) | Single-writer, fast-forward-only publication to a dedicated bare Git repository. |
| [src/wen_ai_workspace/skills/traffic.py](../src/wen_ai_workspace/skills/traffic.py) | Bound peak package memory, including slow response transmission. |
| [src/wen_ai_workspace/sync/__init__.py](../src/wen_ai_workspace/sync/__init__.py) | 声明对应 Python 包，保持包初始化无副作用。 |
| [src/wen_ai_workspace/sync/engine.py](../src/wen_ai_workspace/sync/engine.py) | 检查敏感资料、处理Git同步和冲突，保留原始知识文档。 |
| [src/wen_ai_workspace/sync/personal.py](../src/wen_ai_workspace/sync/personal.py) | Personal repository sync, serialized with its inbox importer and isolated from work. |
| [src/wen_ai_workspace/web/accounts.js](../src/wen_ai_workspace/web/accounts.js) | 运维入口：accounts。 |
| [src/wen_ai_workspace/web/ai.js](../src/wen_ai_workspace/web/ai.js) | 持续问答、真实 SSE、证据来源和模型设置界面。 |
| [src/wen_ai_workspace/web/app.js](../src/wen_ai_workspace/web/app.js) | 管理台导航、账号、知识库与工具交互。 |
| [src/wen_ai_workspace/web/connection.js](../src/wen_ai_workspace/web/connection.js) | 接入指南、版本规则下载及公司项目权限管理界面。 |
| [src/wen_ai_workspace/web/content.css](../src/wen_ai_workspace/web/content.css) | 运维入口：content。 |
| [src/wen_ai_workspace/web/content.js](../src/wen_ai_workspace/web/content.js) | 运维入口：content。 |
| [src/wen_ai_workspace/web/eval.js](../src/wen_ai_workspace/web/eval.js) | 运维入口：eval。 |
| [src/wen_ai_workspace/web/glossary.js](../src/wen_ai_workspace/web/glossary.js) | 运维入口：glossary。 |
| [src/wen_ai_workspace/web/index.html](../src/wen_ai_workspace/web/index.html) | 管理台登录和主页面结构。 |
| [src/wen_ai_workspace/web/models.js](../src/wen_ai_workspace/web/models.js) | 运维入口：models。 |
| [src/wen_ai_workspace/web/nav.js](../src/wen_ai_workspace/web/nav.js) | 双层分类导航、面板折叠、收藏与最近访问、Ctrl+K 全局功能搜索。 |
| [src/wen_ai_workspace/web/proxy.js](../src/wen_ai_workspace/web/proxy.js) | 运维入口：proxy。 |
| [src/wen_ai_workspace/web/rd.css](../src/wen_ai_workspace/web/rd.css) | 运维入口：rd。 |
| [src/wen_ai_workspace/web/rd.js](../src/wen_ai_workspace/web/rd.js) | 运维入口：rd。 |
| [src/wen_ai_workspace/web/retrieval.js](../src/wen_ai_workspace/web/retrieval.js) | 运维入口：retrieval。 |
| [src/wen_ai_workspace/web/reviews.css](../src/wen_ai_workspace/web/reviews.css) | 运维入口：reviews。 |
| [src/wen_ai_workspace/web/reviews.html](../src/wen_ai_workspace/web/reviews.html) | 运维入口：reviews。 |
| [src/wen_ai_workspace/web/reviews.js](../src/wen_ai_workspace/web/reviews.js) | 运维入口：reviews。 |
| [src/wen_ai_workspace/web/skills.css](../src/wen_ai_workspace/web/skills.css) | 运维入口：skills。 |
| [src/wen_ai_workspace/web/skills.js](../src/wen_ai_workspace/web/skills.js) | 运维入口：skills。 |
| [src/wen_ai_workspace/web/studio.js](../src/wen_ai_workspace/web/studio.js) | 运维入口：studio。 |
| [src/wen_ai_workspace/web/style.css](../src/wen_ai_workspace/web/style.css) | 管理台与会话页面的响应式样式。 |
| [src/wen_ai_workspace/web/ui.js](../src/wen_ai_workspace/web/ui.js) | 提供静态SVG图标和仅用安全DOM节点渲染的Markdown排版。 |
| [tests/conftest.py](../tests/conftest.py) | 验证 conftest 的行为和异常边界。 |
| [tests/test_account_identity.py](../tests/test_account_identity.py) | 验证 account / identity 的行为和异常边界。 |
| [tests/test_admin.py](../tests/test_admin.py) | 验证 admin 的行为和异常边界。 |
| [tests/test_agent.py](../tests/test_agent.py) | 验证 agent 的行为和异常边界。 |
| [tests/test_ai.py](../tests/test_ai.py) | 验证 ai 的行为和异常边界。 |
| [tests/test_chunking.py](../tests/test_chunking.py) | 验证 chunking 的行为和异常边界。 |
| [tests/test_client_hooks.py](../tests/test_client_hooks.py) | 验证 client / hooks 的行为和异常边界。 |
| [tests/test_company_key_pipeline.py](../tests/test_company_key_pipeline.py) | 验证 company / key / pipeline 的行为和异常边界。 |
| [tests/test_company_only_access.py](../tests/test_company_only_access.py) | 验证 company / only / access 的行为和异常边界。 |
| [tests/test_company_project_management.py](../tests/test_company_project_management.py) | 验证 company / project / management 的行为和异常边界。 |
| [tests/test_company_spaces.py](../tests/test_company_spaces.py) | 验证 company / spaces 的行为和异常边界。 |
| [tests/test_custom_api.py](../tests/test_custom_api.py) | 验证 custom / api 的行为和异常边界。 |
| [tests/test_eval_conversations.py](../tests/test_eval_conversations.py) | 验证 eval / conversations 的行为和异常边界。 |
| [tests/test_eval_key_provider.cjs](../tests/test_eval_key_provider.cjs) | 验证 eval / key / provider 的行为和异常边界。 |
| [tests/test_evaluation.py](../tests/test_evaluation.py) | 验证 evaluation 的行为和异常边界。 |
| [tests/test_export.py](../tests/test_export.py) | 验证 export 的行为和异常边界。 |
| [tests/test_git_identity.py](../tests/test_git_identity.py) | 验证 git / identity 的行为和异常边界。 |
| [tests/test_http.py](../tests/test_http.py) | 验证 http 的行为和异常边界。 |
| [tests/test_inbox.py](../tests/test_inbox.py) | 验证 inbox 的行为和异常边界。 |
| [tests/test_index_milvus_live.py](../tests/test_index_milvus_live.py) | 验证 index / milvus / live 的行为和异常边界。 |
| [tests/test_index_tasks.py](../tests/test_index_tasks.py) | 验证 index / tasks 的行为和异常边界。 |
| [tests/test_interactive_mcp.py](../tests/test_interactive_mcp.py) | 验证 interactive / mcp 的行为和异常边界。 |
| [tests/test_kb.py](../tests/test_kb.py) | 验证 kb 的行为和异常边界。 |
| [tests/test_knowledge_onboarding.py](../tests/test_knowledge_onboarding.py) | 验证 knowledge / onboarding 的行为和异常边界。 |
| [tests/test_login_context.cjs](../tests/test_login_context.cjs) | 验证 login / context 的行为和异常边界。 |
| [tests/test_magpie.py](../tests/test_magpie.py) | 验证 magpie 的行为和异常边界。 |
| [tests/test_models.py](../tests/test_models.py) | 验证 models 的行为和异常边界。 |
| [tests/test_native_confirmation.py](../tests/test_native_confirmation.py) | 验证 native / confirmation 的行为和异常边界。 |
| [tests/test_navigation.py](../tests/test_navigation.py) | 验证 navigation 的行为和异常边界。 |
| [tests/test_platform_content.py](../tests/test_platform_content.py) | 验证 platform / content 的行为和异常边界。 |
| [tests/test_project_keys.py](../tests/test_project_keys.py) | 验证 project / keys 的行为和异常边界。 |
| [tests/test_proxy_control.py](../tests/test_proxy_control.py) | 验证 proxy / control 的行为和异常边界。 |
| [tests/test_rd_artifacts.py](../tests/test_rd_artifacts.py) | 验证 rd / artifacts 的行为和异常边界。 |
| [tests/test_rd_catalog.py](../tests/test_rd_catalog.py) | 验证 rd / catalog 的行为和异常边界。 |
| [tests/test_rd_cli_runtime.py](../tests/test_rd_cli_runtime.py) | 验证 rd / cli / runtime 的行为和异常边界。 |
| [tests/test_rd_docker_host.py](../tests/test_rd_docker_host.py) | 验证 rd / docker / host 的行为和异常边界。 |
| [tests/test_rd_execution_protocol.py](../tests/test_rd_execution_protocol.py) | 验证 rd / execution / protocol 的行为和异常边界。 |
| [tests/test_rd_http.py](../tests/test_rd_http.py) | 验证 rd / http 的行为和异常边界。 |
| [tests/test_rd_protocol.py](../tests/test_rd_protocol.py) | 验证 rd / protocol 的行为和异常边界。 |
| [tests/test_rd_queue.py](../tests/test_rd_queue.py) | 验证 rd / queue 的行为和异常边界。 |
| [tests/test_rd_sources.py](../tests/test_rd_sources.py) | 验证 rd / sources 的行为和异常边界。 |
| [tests/test_rd_worker.py](../tests/test_rd_worker.py) | 验证 rd / worker 的行为和异常边界。 |
| [tests/test_rd_workspace.py](../tests/test_rd_workspace.py) | 验证 rd / workspace 的行为和异常边界。 |
| [tests/test_retired_personas.py](../tests/test_retired_personas.py) | 验证 retired / personas 的行为和异常边界。 |
| [tests/test_retrieval_bridge.py](../tests/test_retrieval_bridge.py) | 验证 retrieval / bridge 的行为和异常边界。 |
| [tests/test_search_audit.py](../tests/test_search_audit.py) | 验证 search / audit 的行为和异常边界。 |
| [tests/test_skills.py](../tests/test_skills.py) | 验证 skills 的行为和异常边界。 |
| [tests/test_skills_http.py](../tests/test_skills_http.py) | 验证 skills / http 的行为和异常边界。 |
| [tests/test_sync_integration.py](../tests/test_sync_integration.py) | 验证 sync / integration 的行为和异常边界。 |
| [tests/test_upgrade.py](../tests/test_upgrade.py) | 验证 upgrade 的行为和异常边界。 |
| [tests/test_whitelist.py](../tests/test_whitelist.py) | 验证 whitelist 的行为和异常边界。 |
| [tests/test_workflow.py](../tests/test_workflow.py) | 验证 workflow 的行为和异常边界。 |
| [tests/test_zhipu.py](../tests/test_zhipu.py) | 验证 zhipu 的行为和异常边界。 |
| [tools/agent_demo/fixtures/共享知识/值班排班表.md](../tools/agent_demo/fixtures/共享知识/值班排班表.md) | 值班排班表。 |
| [tools/agent_demo/fixtures/项目/测试项目/故障案例/BUG-2026-0701-缓存击穿导致订单库过载.md](../tools/agent_demo/fixtures/项目/测试项目/故障案例/BUG-2026-0701-缓存击穿导致订单库过载.md) | ---。 |
| [tools/agent_demo/fixtures/项目/测试项目/需求规格/缓存设计规范.md](../tools/agent_demo/fixtures/项目/测试项目/需求规格/缓存设计规范.md) | ---。 |
| [tools/agent_demo/fixtures/项目/测试项目/需求规格/网关限流配置.md](../tools/agent_demo/fixtures/项目/测试项目/需求规格/网关限流配置.md) | ---。 |
| [tools/agent_demo/fixtures/项目/测试项目/项目说明.md](../tools/agent_demo/fixtures/项目/测试项目/项目说明.md) | ---。 |
| [tools/agent_demo/fixtures/项目/邻区项目/需求规格/门禁改造方案.md](../tools/agent_demo/fixtures/项目/邻区项目/需求规格/门禁改造方案.md) | ---。 |
| [tools/agent_demo/local_kb.py](../tools/agent_demo/local_kb.py) | Windows 可运行的只读 Knowledge 兼容层，仅供本目录的固定演示夹具使用。 |
| [tools/agent_demo/questions.json](../tools/agent_demo/questions.json) | 运维入口：questions。 |
| [tools/agent_demo/run_demo.py](../tools/agent_demo/run_demo.py) | 手写 Agent 问答循环 —— 本地隔离对比演示。 |
