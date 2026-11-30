---
type: requirement
project: devpilot-arch
title: _WireTap 审计 trace 与断点续作设计
created: 2026-08-03
updated: 2026-08-03
---

# REQ-2026-0803 `_WireTap` 审计 trace 与断点续作设计

## 背景与目标

RD 任务的主要执行者是外部 CLI。平台必须知道 CLI 收到了什么输入、返回了什么事件、会话标识何时建立、进程何时退出，以及中断前是否来得及保存现场。仅靠最终 stdout 或数据库状态无法重建执行过程。

`src/devpilot/rd/docker_worker.py` 定义了 `_WireTap`。它的 docstring 是：`Record every byte crossing the CLI transport into the task trace file.` 设计目标：

1. 审计 CLI transport 的双向字节流。
2. 把 trace 作为 artifact 保存，支持事后复核。
3. 保存 CLI session id，使中断后可按同一会话恢复。
4. trace 必须有界，不能因 CLI 输出失控打爆磁盘。

## 设计决策与约束

### 记录 transport，而不是记录终端显示

`_WireTap` 包装 transport 对象，并代理：

- `write(data)`
- `readline(timeout)`
- `close_input()`
- `wait(timeout)`
- `stop_and_confirm()`

因此它记录的是进入/离开 CLI 进程边界的字节，而不是网页终端渲染结果。network proxy、模型 API 或 Docker daemon 的内部细节不属于这个 trace。

### JSONL 格式

每条记录是一行 JSON。初始记录带有：

- `task`
- `attempt`
- `node`
- `name`
- `argv`
- `container`
- `image`
- CLI 会话还会带 `provider`、`model`

数据事件形式为：

```json
{"t": 1710000000.0, "dir": "in", "data": "..."}
```

`dir` 包括 `in`、`out`、`ctrl`、`meta`。控制事件记录 `close_input`、`exit`、`stop_and_confirm`。文本用 UTF-8 decoding，无法解码处使用 replacement character。

### 有界截断的真实语义

模块常量是：

```python
_TRACE_LIMIT = 32 * 1024 * 1024
```

当 `_recorded >= _TRACE_LIMIT` 时，写入一条 `{"dir":"meta","truncated":true}`，之后不再记录数据。注意实现是先写当前记录再累计长度，因此 32 MiB 是截断阈值，不是精确到字节的硬上限。CLI 输出 readline 侧约有 256 KiB 边界，但 stdin 单次 write 的大小取决于上游 prompt；最后一次记录和 JSON escaping 都可能造成 overshoot。运维分析时不能假设文件长度恰好小于 32 MiB。

### 不做自动脱敏

当前 `_WireTap` 没有通用 secret redaction。凭据文件通过受控 session mount 进入容器，不作为 CLI stdin 字节写入；但需求文本、代码片段或 CLI 输出仍可能包含敏感业务内容。因此 trace artifact 必须按任务artifact权限管理，不能复制到公开日志或工单。

## 关键机制

### CLI 会话 trace

执行节点启动 CLI 时，`_trace(context, "cli")` 创建：

```text
<task-state>/traces/<attempt-id>-cli.jsonl
```

随后 `_WireTap` 包装 `_start()` 返回的容器 transport。运行结束或异常时关闭 stream；文件非空则 `_publish_trace(context, "cli_transcript", trace_path)`。

`CliRuntime.run()` 的 `on_session=save_session` 在首次确认 session id 后发布 `cli_session` artifact，字段包括：

- `id`
- `provider`
- `model`
- `image`
- `version`

### Codex session 识别

Codex 模式下，runtime 必须观察到 `thread.started` 并提取 `thread_id`。如果恢复时传入旧 session id，而观察到的 session id 不同，立即报 `CliRuntimeError("CLI 会话标识发生变化")`。这避免把新会话误认为旧现场。

### Devin ACP permission

Devin ACP 的 `session/request_permission` 会转成 `CliPermissionRequired`。runtime 对该 request 回复 cancelled，然后让任务进入人工处理，而不是自动批准高风险操作。

### check trace

固定检查命令也经过 `_command()`，trace 名是 `check-<n>`，artifact kind 是 `check_transcript`。检查容器使用 `network="none"` 的 policy replacement，且输入命令通过 stdin 传给 `/bin/busybox sh`。这提供与 CLI 执行分离但同样可审计的证据。

### artifact 发布点

trace 文件本地写完后才发布 artifact。artifact 记录不证明业务结论正确，只证明这次 transport 交互存在。`cli_session` 则是恢复输入之一；若 provider/model/image 与保存值不一致，执行节点返回 `execution_unavailable`，要求先核对旧会话。

## 边界与退化行为

1. trace 只覆盖包装后的 transport；绕过 `_WireTap` 的临时命令不会留下同类证据。
2. 达到截断阈值后，后半段交互缺失，必须结合事件时间线和 checkpoint 判断。
3. trace 中的 `t` 是 wall-clock `time.time()`，用于审计排序，不应用于执行超时判断。
4. CLI 输出单行超过 256 KiB 会被 runtime 判为格式无效；trace 只能证明已收到的字节。
5. session 恢复依赖 CLI 能力；不支持 resume 时会进入 `execution_unavailable`，不能强行继续。

## 运维注意事项

- 排查先定位 artifact kind：`cli_transcript`、`check_transcript`、`cli_session`、`test_report`。
- 不要凭最后一条 `in` 推断进程已正常退出；必须找 `ctrl`/`exit` 记录。
- 看到 `truncated=true` 时，应在报告中明确“trace 不完整”。
- 不要把完整 trace 粘贴到群聊或知识库；摘取必要事实并隐去业务敏感内容。
- 镜像 digest、provider、model 任一变化时不要复用旧 session。

## 验收标准

1. 每一次 CLI 执行都有 attempt 维度隔离的 JSONL trace 文件名。
2. session id 只能从 CLI 协议事件获得，不能由平台臆造。
3. session id 变化会导致恢复失败而不是静默新建。
4. trace 达到阈值后出现 `truncated` meta 记录。
5. 固定检查与 CLI 主会话的 artifact kind 可区分。

## 非目标

`_WireTap` 不是完整 SIEM，不记录宿主机系统调用、网络流量或 Docker daemon 事件。它也不替代 checkpoint；trace 解释执行过程，snapshot/session artifact 才用于恢复现场。
