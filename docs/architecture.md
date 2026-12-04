# 执行逻辑和接口

## 一次问答

账号验证 → 提交任务（保存配置快照和有界历史）→ 追问或长问题改写为独立检索问题 → worker 通过本机 Unix socket 请求 MCP 进程 → 校验任务租约和当前公司权限 → 同一 `Knowledge.search()` / `retrieve()` 与公司检索配置 → 将命中扩展为有界 Markdown 章节 → 模型整理答案 → 校验引用编号、原始行号范围和版本 → 返回最终答案。

MCP 搜索、网页文档搜索、审核相关知识和知识问答共用检索算法与索引；问答用同一公司配置的 `qa_evidence_chunks` 控制证据数量。短文档完整读取，长文档扩展命中章节，防止只提供一个局部段落而丢失文档上下文。Milvus Lite 仅由 MCP 进程持有，worker 不直接打开向量目录，也不再用全库目录让模型挑选文档。混合检索异常沿用统一入口的词法降级，内部通信失败则明确报错，不启用另一套资料选择算法。

`knowledge/bridge.py` 的 Unix socket 随 MCP ASGI lifespan 启停。检索请求只包含任务编号、租约和检索问题；公司、权限和配置从服务端任务及账号登记中读取。生成后的版本复核携带相同租约及有界来源指纹，由 MCP 再次鉴权并读取原文，worker 不直接访问知识镜像。客户端对短暂启动/重启窗口做有限重试。每个章节最多26000字符，总证据最多120000字符，长章节优先保留命中位置；返回截断、检索模式、配置指纹及实际检索问题。章节行号保持原 MD 编号，引用范围校验不允许越过本轮提供的行号。

来源保留读取时的 SHA256、行号与摘录，生成期间文件变化会提示复核。历史回答只用于理解指代，本轮必须重新检索；日期、成果和工时不能从历史文件或 Git 时间推断。

## 引擎与失败

- Magpie：默认引擎，通过 HTTP 调用与 worker 同机部署的 magpie 网关（默认 `http://127.0.0.1:3425`，仅允许回环地址），支持 OpenAI 兼容（`/v1/chat/completions`）与 Anthropic 兼容（`/v1/messages`）两种接口风格；Key 在后台加密保存。网关地址、接口风格与 Key 是部署级全局配置，所有公司共用；每家公司单独维护启用模型白名单与默认模型，用户在问答页只能从本公司白名单中选择。
- DeepSeek / 智谱 / 自定义 API：OpenAI 兼容 HTTPS 接口；自定义引擎要求公网 HTTPS 域名并钉扎解析 IP，防 SSRF。
- 临时限流、超时、网络失败：同一引擎最多重试 `retries` 次（0–2，默认2秒、8秒退避）；可识别的 Retry-After 最多等30秒。
- 认证、模型不存在、配置错误等不可重试错误直接失败，不做跨引擎接管；管理员开启自动回退时，仅“模型不存在”的明确错误会在同一引擎内回退到默认模型一次；单任务15分钟上限。
- 每次尝试保留引擎、模型、阶段、时间、退出状态及脱敏错误；未知原因明确标为未知。

证据等级不是正确率：自动答案无引用时为低；有有效引用时为中。高等级保留给未来人工核验流程，本版本不会仅凭模型自评自动给高。

## Agent Runtime

研发 Worker 与知识问答 Agent 正在收敛到共享运行时契约；checkpoint/recovery contract、有界工具调用、验证命令与当前边界集中记录在 [Agent Runtime 关键机制](agent-runtime.md)。CI 确定性评测 smoke 与 live evaluation 的分层记录在 [评测质量门禁](evaluation-quality-gate.md)。研发交付后的 PR 创建、跟踪与合并回填按 durable integration state/outbox 建模，当前边界记录在 [PR 自动创建与合并回填](pull-request-automation.md)。

## HTTP

所有路径以 `/api/admin/` 开头；沿用安全 Cookie、Origin 与 POST CSRF 校验。

| 方法和路径 | 用途 |
| --- | --- |
| `POST ai/jobs` | 原任务字段，增加可选 `conversation_id`、`request_id`；返回任务与会话编号 |
| `GET ai/jobs` | 本人近期任务及 worker 状态 |
| `GET ai/result?id=` | 本人任务结果，增加 `provider`、`attempts`、`confidence` 和引用摘录 |
| `GET ai/conversations` | 本人近期会话 |
| `POST ai/conversations/title` | 本人会话重命名，`{id, title}`，名称1–60字符，沿用CSRF与所有者校验 |
| `POST ai/conversations/delete` | `{id}`，仅本人可删除；排队／生成中需先停止。逻辑删除后列表、历史、结果、SSE及追问均不可访问，原记录继续参与额度统计并按原30天规则清理 |
| `GET ai/history?id=` | 本人会话历史，最近100条任务 |
| `POST ai/cancel` | `{id: job_id}`，取消排队或执行中的任务 |
| `GET ai/events?id=` | SSE；支持 `Last-Event-ID`，或无敏感信息的 `after` 游标 |
| `GET/POST ai/settings` | 管理员读取／更新 `provider`、各引擎 `*_model`、`retries`；公司级字段含 `magpie_models`（启用白名单）与 `magpie_model`（默认模型）；`magpie_base_url`、`magpie_api_style` 与 Magpie Key 写入全局存储 |
| `GET ai/enabled-models` | 当前公司的 Magpie 白名单、默认模型及与最近模型目录核对的可用状态；不含任何凭据 |
| `POST ai/jobs` | 可附带 `model`；服务端校验必须在当前公司白名单内，缺省用默认模型，快照随任务固定 |

SSE 事件包括 snapshot、stage、delta、attempt、retry、reset、done、failed、cancelled、complete、expired、unavailable。只流出正文和执行状态，不输出隐藏推理或原始协议日志。断线后恢复已有任务，不重新推理；终态以结果接口为准。

每账号最多2条 SSE 连接，全局16条，每条最长5分钟；每15秒心跳，检查登录撤销。每任务最多保留2048条事件，游标过期时用当前草稿快照恢复。

## MCP 与公司隔离

公开工具恰好7个：`kb_list`、`kb_search`、`kb_read`、`kb_preview_save`、`kb_save`、`kb_propose_update`、`kb_sync_status`。网页问答与日报周报使用独立HTTP接口，AI工具不再暴露到MCP。

客户端明确传递 `knowledge_path`；服务器重新检查账号的公司成员关系。HTTP使用URL编码的 `X-Knowledge-Path`，SSE通过查询参数 `knowledge_path` 选择公司。目录、全文索引、收件箱、同步状态与AI会话均按公司隔离；项目别名由管理员登记。

检索按公司配置选择词法、Milvus 三路混合或混合加重排；混合入口包含 dense、正文 BM25 和标识符 BM25，异常时降级到 SQLite FTS5。先按授权项目、共享知识及文档类型筛选，返回原文行号、摘录、SHA256和匹配原因；分数不是答案置信度。客户端必须读取原文验证适用条件。

普通 Markdown 在预览时按目标目录补齐 type/project/updated，并返回完整 content；需求及案例支持子目录，共享知识也可提交。缺少元数据的排查笔记默认是 investigating 的 investigation，正式 bug 仍要求已解决及完整验证章节。随机预览编号绑定账号、公司、路径、规范化内容与原文版本，15分钟有效，每账号每公司最多30个未提交预览；同号重试返回同一结果，跨午夜仍使用预览时的日期。编号不是人类同意证明。客户端展示返回内容并取得一次明确同意，再提交该内容。

新建和修改建议均进入待审稿，公司负责人在 `/admin/reviews` 查看完整内容、差异及相关知识后通过或退回；写请求校验 Origin 和 CSRF。决定由独立导入器处理，校验原文与建议 SHA256，新建采用不覆盖创建，修改保留原文备份；版本变化保留原文并记冲突。审核记录保留在源库，同一建议只接受一次决定，重试不会覆盖后续版本。导入与 Git 同步持有相同仓库锁。普通 MCP Key 不能签发审核会话或审核决定。Git 推送仍独立执行。相关知识为关键词检索结果，不代表 AI 审核或事实验证。

预期的路径、格式、版本及权限错误以 MCP ToolError 返回具体原因；不再把这些错误全部隐藏成无详情的内部错误。存储异常仅返回安全提示，日志不记录工具内容或 Key。

平台接入说明、三客户端规则与下载使用 `clients/catalog.py` 单一版本化来源，安装器独立可下载。详见 [统一工作流与接入](unified-workflow.md)。

## SQLite

认证库保持原位。共享 AI 队列在原表上增加会话、上下文、配置快照和草稿字段；新增 conversations、events、settings、circuit 表（circuit 为历史遗留，跨引擎熔断已移除，仅保留兼容读）。公司级模型配置存 `company_settings`（含 `magpie_models` 白名单与 `magpie_model` 默认模型），其余引擎 Key 存 `company_secrets`；遗留的全局 `settings`/`ai_secrets`/`model_catalog` 表改为部署级用途，保存所有公司共用的 Magpie 网关连接、加密 Key 与最近一次 `/v1/models` 目录。仍使用 root 固定数据库文件和 TRUNCATE 日志，两个服务均无队列目录替换权限。

每账号每分钟3次、全局每天50次、本人最多2个待处理任务；同一会话只允许一个活动任务。最多保留最近12轮且上下文不超过32000字符。30天历史通过 worker 和会话访问清理，原始知识文档不受影响。

## Eval 结果读取

AI 任务和会话的 `source` 默认为 `chat`；评测 Provider 使用管理员专用 `source=eval`，仍走真实问答队列，普通列表和追问上下文仅使用 `chat`。任务结果接口保留账号与公司校验，允许 Provider 轮询评测结果。历史隔离只重分类经本地报告精确核对的任务，完整评测会话移出普通列表；人工消息不按相似标题移除。

本机 Promptfoo 负责执行，平台只读已校验的文件归档，不开启额外模型任务。`evaluation.py` 维护导出契约、有限文件读取、指标聚合和版本对比。`/api/admin/eval/` 路由要求管理员及当前公司成员权限，结果页复用登录会话。

每份运行位于 `/var/lib/kb-eval/runs/<runId>`，新版含 manifest、摘要、cases 和哈希清单；旧归档的逐题补充位于独立 `details/<runId>`，绑定原 manifest 哈希。目录、文件和包体积均有限制，链接和校验失败记录不可读取，原始 HTML 从不作为页面执行。

统计分别保留断言 pass 和 score；不同套件不合并评分，测试集与规则不同不计算整体改善幅度。详情与清单只读缓存最多16份，归档数量最多2000份，超过需运维分期归档。
