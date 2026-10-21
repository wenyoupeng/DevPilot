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

## MCP 兼容

现有10个工具保留。`kb_ai_ask` 和 `kb_ai_report` 增加可选会话与请求编号；客户端继续用 `kb_ai_result` 获取异步结果。页面 SSE 与 MCP Streamable HTTP 是不同用途的连接。

## SQLite

认证库保持原位。共享 AI 队列在原表上增加会话、上下文、配置快照和草稿字段；新增 conversations、events、settings、circuit 表。仍使用 root 固定数据库文件和 TRUNCATE 日志，两个服务均无队列目录替换权限。

每账号每分钟3次、全局每天50次、本人最多2个待处理任务；同一会话只允许一个活动任务。最多保留最近12轮且上下文不超过32000字符。30天历史通过 worker 和会话访问清理，原始知识文档不受影响。
