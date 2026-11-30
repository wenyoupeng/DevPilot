---
type: requirement
project: devpilot-arch
title: RD 租约、背压与 monotonic 超时设计
created: 2026-08-02
updated: 2026-08-02
---

# REQ-2026-0802 RD 租约、背压与 monotonic 超时设计

## 背景与目标

RD worker 会领取任务、启动容器、调用 CLI、保存现场并清理资源。worker 崩溃、时钟回拨、Docker 不响应或任务无进展时，系统不能永久占住执行名额，也不能让两个 worker 同时写同一任务。

`src/devpilot/rd/queue.py` 的 `LeaseQueue` 是原子 claimant 和 durable lease 状态机。`src/devpilot/rd/worker.py` 负责节点循环、无进展超时、checkpoint 和释放。架构目标：

1. 队列深度与并发名额形成背压。
2. lease 与 fencing token 阻止旧 worker 写状态。
3. 读取、总执行和无进展超时使用 `time.monotonic()`。
4. 未确认 checkpoint/exit 前不释放执行名额。

## 设计决策与约束

### 平台不提供隐含生产默认值

`LeaseQueue` 类注释明确写着：`this class never supplies production timeout defaults`。租约时长和 grace 必须来自 `rd_platform_settings` 或测试显式传入。`_positive_seconds()` 拒绝 bool、非整数和非正值。

这不是配置便利性问题，而是安全约束：没有显式平台配置时不能领取真实执行任务。

### 背压来自持久状态，不来自内存队列

`claim_next()` 在一个事务中先隔离过期 lease，再根据：

- `rd_platform_settings.global_concurrency`
- employee 的 `concurrency_limit`
- 当前 active/cancelling/quarantined lease
- queued/cancelling cleanup 任务

决定能否领取。注释明确：`Quarantined leases remain counted.` 只有人工或恢复流程确认旧进程、workspace 后，容量才释放。

因此 backlog 的表现是任务留在 `queued`，而不是 worker 内存中堆积无限任务。

### lease 与 fencing token

`rd_leases` 的持久字段包括：

- `holder`
- `fencing_token`
- `heartbeat_at`
- `progress_at`
- `lease_until`
- `grace_until`
- `checkpoint_confirmed`
- `exit_confirmed`
- `quarantine_reason`

`heartbeat()`、`checkpoint()`、`confirm_exit()`、`release()` 都通过 holder + fencing token 验证当前租约。旧 token 不能覆盖新 lease。

`release()` 首先要求调用参数显式 `checkpointed=True, stopped=True`；随后还检查数据库中的 `checkpoint_confirmed` 和 `exit_confirmed`。否则抛出 `ConflictError("释放租约前必须完成checkpoint和进程退出确认")`。

## 关键机制

### 原子领取

`claim_next()` 选择最老 eligible 任务，在同一 SQLite 事务内插入/更新 lease 并推进 fencing token。并发 worker 无法同时获得同一任务的有效 lease。

领取时会先调用 `_quarantine_expired_tx()`。过期但未经核对的 lease 不直接删除，而是进入 quarantine，继续占用容量。这是故意保守：没有确认旧进程退出前，容量不能视为可用。

### 心跳与进展时间分离

`heartbeat()` 更新 `heartbeat_at`，只有 `progress=True` 时才更新 `progress_at`。代码注释说明：liveness write 不等于用户可见 progress。

这避免 keepalive 被误当成任务仍在有效推进。worker 的 idle deadline 只能由真实 progress 重置。

### 三层 monotonic 超时

`README.md` 概括为“三层 `monotonic` 超时”。当前代码中的准确含义是：

1. **检查间隔**：`_Reader.next()` 每次最多 `transport.readline(timeout=min(1.0, remaining))`，周期醒来看 deadline。
2. **总执行死线**：`CliRuntime.run()` 用 `time.monotonic() + timeout_seconds`；`DockerWorker._command()` 同样设置命令 deadline。
3. **无进展超时**：`rd/worker.py` 从平台配置读取 `idle_timeout_seconds`，用 monotonic deadline 判断；`progress()` 才重置该 deadline。

准确性说明：`src/devpilot/rd/queue.py` 的持久 lease 当前使用 `time.time()`（或测试注入 clock）记录 `lease_until/grace_until`，不是 monotonic clock。monotonic 用于进程内执行判断；跨进程 durable lease 需要日历时间。文档和排障不能把这层也说成 monotonic。

### stop 前的保存顺序

暂停或失败路径先调用 `suspend()`。Docker 版本在 `src/devpilot/rd/docker_worker.py` 中：

1. 先保存 workspace/CLI session checkpoint。
2. 检查 `active-container.json`。
3. 如容器仍在运行，调用 `self.host.stop_and_confirm(handle, policy=self.policy)`。
4. 再次保存 checkpoint。
5. 只有 checkpoint 与停止都确认，才清理现场。

`cleanup()` 若任一条件不满足，抛出 `ConflictError("现场保存或退出未确认")`。

## 边界与退化行为

### 系统时间变化

monotonic 不受系统时间回拨影响，因此 CLI deadline、readline 检查和 idle deadline 不会因为 NTP 校时而突然延长或跳过。lease 的 wall-clock 字段用于跨进程恢复；时钟异常仍可能影响 lease 到期判断，所以部署必须监控时钟漂移。

### Docker 不响应

`DockerHost` 操作超时会抛 `DockerHostError`，注释要求旧进程必须先核对停止状态。worker 不能因为调用超时就假设容器已退出。

### worker 崩溃

崩溃后 lease 到期进入 quarantine，任务不会立即被另一个 worker 当作全新任务执行。恢复流程必须确认旧进程停止、workspace 未污染，然后显式 reconcile。

### 取消

`cancelling` 状态会走 cleanup/保存路径，而不是直接 kill 后释放。cleanup 节点不能再因取消跳过最终确认。

## 运维注意事项

1. `global_concurrency` 未配置时 `claim_next()` 返回空，不应当误判为没有任务。
2. quarantine 会占容量；容量满时先查 lease 状态，不要盲目增加 worker。
3. `checkpoint_blocked` 事件表示现场或退出确认缺失，优先级高于新增任务。
4. `progress_at` 与 `heartbeat_at` 分开看：心跳正常不代表任务有进展。
5. 调小 `idle_timeout_seconds` 前必须确认 checkpoint 保存频率，否则长编译可能被误判无进展。

## 验收标准

1. 同一任务同时只能存在一个 active fencing token。
2. 心跳无法重置 idle progress deadline。
3. 系统时间回拨不改变 CLI 总执行 deadline。
4. checkpoint 或 exit 未确认时 release 必然失败。
5. quarantined lease 未 reconcile 前继续占用并发名额。

## 非目标

本设计不保证业务测试本身幂等，也不替业务决定何时重试。它只保证执行器层面的单写者、背压、可恢复和终态确认。
