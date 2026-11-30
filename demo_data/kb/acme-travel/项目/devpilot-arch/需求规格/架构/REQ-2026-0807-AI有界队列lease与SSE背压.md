---
type: requirement
project: devpilot-arch
title: AI 有界队列、claim_token fencing 与 SSE 背压设计
created: 2026-08-07
updated: 2026-08-07
---

# REQ-2026-0807 AI 有界队列、claim_token fencing 与 SSE 背压设计
## 背景与目标

知识问答、日报周报、Agent 工具循环和技能工厂都调用外部模型。外部服务可能慢、失败或输出过长；用户也可能连续提交大量任务。DevPilot 不能用无限内存队列或后台线程硬扛，必须用 SQLite 持久队列、配额、单 worker 和有界事件流控制压力。

相关真实文件：

- `src/devpilot/ai/jobs.py`
- `src/devpilot/ai/worker.py`
- `src/devpilot/ai/agent.py`
- `src/devpilot/api/stream.py`

目标：

1. 提交侧有明确背压和输入边界。
2. claim/finish 使用 token 防旧 worker 覆盖。
3. worker 只处理有权检索的 job，输出引用可校验。
4. SSE 连接、事件 replay 和 draft 文本都有上限。
## 设计决策与约束

### SQLite 是队列事实源

`Jobs` 数据目录由：

```python
data_path("AI_QUEUE", "/var/lib/devpilot/ai-queue", "/var/lib/kb-ai-queue")
```

决定。queue 文件 ACL 在 Linux 下会校验 service group 与 POSIX ACL；不是任意本机进程都可写。

worker loop 用 `fcntl.flock(..., LOCK_EX | LOCK_NB)` 抢 `worker.lock`，因此同一运行目录只有一个 active worker。Windows 没有 `fcntl` 时 worker 直接报 `Worker requires Linux`。

### 任务类型与来源强绑定

合法 kind：

```text
ask, ask_agent, daily, weekly, skill_factory
```

合法 source：

```text
chat, eval, skill_factory
```

`skill_factory` kind 与 source 必须同时匹配，普通会话与评测会话不能混用。模型配置版本 `expected_config_revision` 若提供，必须是 64 位 hex；不一致时明确失败，避免同一评测混用引擎。

### 输入边界

真实校验包括：

- question 最长 2000 字。
- 普通 work_notes 最长 12000 字。
- skill_factory work_notes 最长 120000 字。
- 会话编号是 32 位 hex。
- job id 是 `secrets.token_hex(16)`，即 32 位 hex。
- request id 允许 8–80 位 `[a-zA-Z0-9_-]`。
- daily 必须同一天；weekly 范围最多 7 天。

上下文最多保留最近 12 条完成回答，并把 JSON 总长度压到 32000 字符以内。历史回答标注为不可信背景，不是事实来源。
## 关键机制

### 提交侧背压

`Jobs.submit()` 在 `BEGIN IMMEDIATE` 中检查：

1. 全部 jobs 数达到 1500：`任务历史已满`。
2. 全系统 24 小时任务达到 50。
3. 每账号每分钟最多 3 个任务。
4. 全局 `queued/running` 达到 10：`任务队列已满`。
5. 每账号 `queued/running` 达到 2。
6. SQLite 非空闲页面体积超过 320 MiB：拒绝新增。

`KB_AI_UNLIMITED_OWNERS` 可以按逗号分隔账号豁免第 2–5 项，但注释明确：输入校验与 1500 条历史硬上限仍然生效。Linux 示例 `ops/linux/devpilot-ai.conf` 使用 `DEVPILOT_AI_UNLIMITED_OWNERS`；进程启动时 `install_env_aliases()` 会把它映射到代码读取的 legacy `KB_` 名。该变量是真实存在的评测/内部账号豁免，不是通用公开配置。

### request_id 幂等

带 `request_id` 重试时，如果已有同 owner/request_id 任务，不创建新任务，而返回原 job/conversation。若 source 或 access scope 不匹配则报错。这是提交幂等，不表示模型可安全重复执行副作用；模型任务本身仍是生成草稿。

### claim_token fencing

`claim()` 在 `BEGIN IMMEDIATE` 中选择最老 eligible queued job，写入：

```python
secrets.token_hex(16)
```

该随机值写入 `claim_token` 列，然后返回 `dict(row, claim_token=token)`。

`finish()` 只有满足以下条件才更新：

```sql
id=? AND status='running'
AND (? IS NULL OR claim_token=?)
```

这就是 AI 队列的 fencing：旧 worker 不知道新 token，不能覆盖新执行结果。注意它与 RD queue 的整数 `fencing_token` 不是同一实现；文档不能混称字段。

`result()` 会显式删除 `claim_token`，API 不把 token 泄露给普通调用者。
### running 超时恢复

每次 `claim()` 前会把超过 960 秒仍 running 的任务标成 failed，错误为“处理超时或服务重启，请重新提交”。这不是细粒度 lease 续期协议，而是单 worker 崩溃后的粗粒度恢复。不要把 960 秒当成模型 SLA。
### worker 与引用校验

`ai/worker.py` 的 `process_job()` 使用受限 `POLICY` 和 JSON schema。答案引用必须来自提供给模型的 sources，行号必须在原文范围内；`validate` 会核对引用路径、sha/行号等。不能满足 schema 或引用无效时不会静默当成事实。

`ask_agent` 走 `ai/agent.py`。真实默认预算：

```python
DEFAULT_BUDGET = {
    "max_rounds": 8,
    "max_tool_calls": 12,
    "timeout_s": 600,
    "tool_result_chars": 12000,
    "max_calls_per_turn": 4,
}
```

deadline 用 `time.monotonic()`。工具参数逐字段校验，身份与公司由 server-side tool backend 决定，不接受模型参数伪造。
### 事件表与 draft 上限

模型流式 delta 写入 `events`，同时更新 `jobs.draft_text`：

```sql
substr(draft_text || ?, 1, 32000)
```

事件保留有界：只保留每 job 最新约 2048 条；`events()` 一次最多返回 100 条。若客户端 after seq 已落后到 retention gap，服务端返回一条 `snapshot` 事件，而不是假装增量完整。

### SSE 连接上限

`api/stream.py` 的真实参数：

- 单连接 deadline：`time.monotonic() + 300`，即 300 秒。
- 每 0.3 秒轮询一次。
- 超过 15 秒无事件发送 `: keepalive`。
- session 失效发送 `event: expired`。
- job 无权或不存在发送 `event: unavailable`。
- done/failed/cancelled 发送 `event: complete` 后结束。
- header 含 `Cache-Control: no-store` 与 `X-Accel-Buffering: no`。

因此浏览器或代理必须能处理重连；300 秒 cap 不是故障。

## 边界与退化行为

1. 队列满时用户收到明确错误，任务不会进入内存等待。
2. worker 崩溃后 running job 最多等到 960 秒粗粒度失败；用户可能需要重新提交。
3. draft 超过 32000 字符被截断，最终以 finish 的完整 result 为准。
4. 结果 JSON 超过 180000 bytes 时 `finish()` 拒绝写入。
5. 若模型配置在评测中途变化，携带旧 revision 的后续提交失败，不自动换引擎。
6. SSE 断开后客户端可用 after seq 重连；若事件已被保留窗口淘汰，则依赖 snapshot。

## 运维注意事项

- 看到“任务队列已满”先查全局 queued/running=10 的背压，不是模型服务必然故障。
- `KB_AI_UNLIMITED_OWNERS` 只放受控评测账号；豁免账号仍会占 worker。
- 不要从 API 响应寻找 `claim_token`；它被有意移除。
- 排查 SSE 时区分 expired、unavailable、complete 和代理断连。
- 对长 answer 的判断以最终 result 为事实源，draft_text 只是流式中间态。

## 验收标准

1. 两个并发 claim 不能获得同一 job。
2. 使用旧 claim_token finish 不能覆盖新 worker 结果。
3. 全局第 10 个 queued/running 之后的新提交明确失败。
4. SSE 300 秒后连接关闭且可重连。
5. Agent 达到 timeout/max_rounds/max_tool_calls 时进入 finalize，而不是无限调用工具。

## 非目标

AI queue 不保证模型答案正确，也不把草稿自动保存进知识库。知识写入仍必须经过 preview、用户确认和 export/index 链路。
