# 执行逻辑和接口

## 一次问答

账号验证 → 提交任务（保存配置快照和有界历史）→ 遍历允许的知识目录 → 模型按语义选最多8篇 → 阅读有界原文 → 模型整理答案 → 校验引用编号、范围和版本 → 返回最终答案。

来源保留读取时的 SHA256、行号与摘录，生成期间文件变化会提示复核。历史回答只用于理解指代，本轮必须重新检索；日期、成果和工时不能从历史文件或 Git 时间推断。

## 引擎与失败

- Codex：固定二进制版本0.163.0，通过 stdio App Server；私有临时 CODEX_HOME 仅携带登录凭据，刷新后的凭据安全写回原账号，避免影响长期登录。
- Devin：固定 CLI 版本3000.11.92，通过 stdio ACP 的无工具 summarizer 代理；接收原任务、证据和脱敏错误，分析后接管本阶段。
- 临时限流、超时、网络失败：Codex 最多重试2次，默认2秒、8秒；可识别的 Retry-After 最多等30秒。
- 额度、认证、模型不存在等错误：直接转交 Devin。Devin 临时失败最多重试1次。只允许单向转交，不循环切换。单任务15分钟上限。
- 额度错误开启15分钟熔断，期间任务直接走 Devin。此版本未根据供应商重置时间动态改变熔断期。
- 每次尝试保留引擎、模型、阶段、时间、退出状态及脱敏错误；未知原因明确标为未知。

证据等级不是正确率：自动答案无引用时为低；有有效引用时为中。高等级保留给未来人工核验流程，本版本不会仅凭模型自评自动给高。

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
| `GET/POST ai/settings` | 管理员读取／更新 `codex_model`、`devin_model`、`retries` |

SSE 事件包括 snapshot、stage、delta、attempt、retry、reset、fallback、done、failed、cancelled、complete、expired、unavailable。只流出正文和执行状态，不输出隐藏推理或原始协议日志。断线后恢复已有任务，不重新推理；终态以结果接口为准。

每账号最多2条 SSE 连接，全局16条，每条最长5分钟；每15秒心跳，检查登录撤销。每任务最多保留2048条事件，游标过期时用当前草稿快照恢复。

## MCP 与公司隔离

公开工具恰好7个：`kb_list`、`kb_search`、`kb_read`、`kb_preview_save`、`kb_save`、`kb_propose_update`、`kb_sync_status`。网页问答与日报周报使用独立HTTP接口，AI工具不再暴露到MCP。

客户端明确传递 `knowledge_path`；服务器重新检查账号的公司成员关系。HTTP使用URL编码的 `X-Knowledge-Path`，SSE通过查询参数 `knowledge_path` 选择公司。目录、全文索引、收件箱、同步状态与AI会话均按公司隔离；项目别名由管理员登记。

本地SQLite FTS5对中文字符、双字词和英文标识符建索引，先按项目/类型筛选，再进行有界相关性排序。搜索返回原文行号、摘录、SHA256和匹配原因；分数不是答案置信度。客户端必须读取原文验证适用条件。

普通 Markdown 在预览时按目标目录补齐 type/project/updated，并返回完整 content；需求及案例支持子目录，共享知识也可提交。缺少元数据的排查笔记默认是 investigating 的 investigation，正式 bug 仍要求已解决及完整验证章节。随机预览编号绑定账号、公司、路径、规范化内容与原文版本，15分钟有效，每账号每公司最多30个未提交预览；同号重试返回同一结果，跨午夜仍使用预览时的日期。编号不是人类同意证明。客户端展示返回内容并取得一次明确同意，再提交该内容。

修改建议独立入待审稿。管理员在 `/admin/reviews` 查看公司内的新旧差异后通过或退回；只有密码会话、公司成员且管理员角色可审核，写请求校验 Origin 和 CSRF。决定由独立导入器处理，校验原文与建议 SHA256，原文备份、替换及审核记录保留在源库；版本变化保留原文并记冲突。同一建议只接受一次决定，重试不会覆盖后续版本。导入与 Git 同步持有相同仓库锁。普通 MCP Key 不能签发管理员会话或审核决定。Git 推送仍独立执行。

预期的路径、格式、版本及权限错误以 MCP ToolError 返回具体原因；不再把这些错误全部隐藏成无详情的内部错误。存储异常仅返回安全提示，日志不记录工具内容或 Key。

平台接入说明、三客户端规则与下载使用 `clients/catalog.py` 单一版本化来源，安装器独立可下载。详见 [统一工作流与接入](unified-workflow.md)。

## SQLite

认证库保持原位。共享 AI 队列在原表上增加会话、上下文、配置快照和草稿字段；新增 conversations、events、settings、circuit 表。仍使用 root 固定数据库文件和 TRUNCATE 日志，两个服务均无队列目录替换权限。

每账号每分钟3次、全局每天50次、本人最多2个待处理任务；同一会话只允许一个活动任务。最多保留最近12轮且上下文不超过32000字符。30天历史通过 worker 和会话访问清理，原始知识文档不受影响。

## Eval 结果读取

AI 任务和会话的 `source` 默认为 `chat`；评测 Provider 使用管理员专用 `source=eval`，仍走真实问答队列，普通列表和追问上下文仅使用 `chat`。任务结果接口保留账号与公司校验，允许 Provider 轮询评测结果。历史隔离只重分类经本地报告精确核对的任务，完整评测会话移出普通列表；人工消息不按相似标题移除。

本机 Promptfoo 负责执行，平台只读已校验的文件归档，不开启额外模型任务。`evaluation.py` 维护导出契约、有限文件读取、指标聚合和版本对比。`/api/admin/eval/` 路由要求管理员及当前公司成员权限，结果页复用登录会话。

每份运行位于 `/var/lib/kb-eval/runs/<runId>`，新版含 manifest、摘要、cases 和哈希清单；旧归档的逐题补充位于独立 `details/<runId>`，绑定原 manifest 哈希。目录、文件和包体积均有限制，链接和校验失败记录不可读取，原始 HTML 从不作为页面执行。

统计分别保留断言 pass 和 score；不同套件不合并评分，测试集与规则不同不计算整体改善幅度。详情与清单只读缓存最多16份，归档数量最多2000份，超过需运维分期归档。
