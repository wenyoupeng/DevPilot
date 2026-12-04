# PR 自动创建与合并回填架构记录

本文记录 P1-3 的架构设计边界和已落地的第一步：durable PR 跟踪模型。当前版本还没有接真实 Gitee/GitHub API，也没有启用 webhook；这是有意拆分，先把状态模型、幂等契约和失败恢复语义固定下来，再接外部平台。

## 1. 当前要补齐的断点

研发交付链原来只负责把通过检查并获得人工批准的分支推到远端：

```text
固定检查通过 → delivery_review 人工批准 → 推送任务分支 → READY_FOR_MERGE
→ 人工在外部平台合并 → 人工回到 DevPilot 点击 confirm-merge
```

P1-3 的目标是把中间的外部平台生命周期纳入 durable integration state：

```text
推送任务分支 → 创建或复用 PR → 跟踪 open/closed/merged
→ webhook/轮询触发重核对 → Git 祖先校验确认合并事实 → 回填需求状态
```

关键原则：**webhook 只是提醒系统去核对，不是合并事实本身。** 最终仍要以平台 API 与 Git `merge-base --is-ancestor` 的验证结果为准。

## 2. 已落地的第一步

代码位置：`src/devpilot/rd/pull_requests.py`，数据库迁移在 `src/devpilot/rd/storage.py` 的 schema v9。

新增对象：

| 对象 | 作用 |
| --- | --- |
| `PullRequestSpec` | 一次任务交付所需 PR 的不可变身份：仓库、目标分支、来源分支、来源 SHA、标题、正文 |
| `PullRequestHandle` | 平台返回的 PR 状态：number、url、state、head SHA、merged SHA |
| `PullRequestProvider` | 平台适配端口；实现方必须提供 create-or-reuse 幂等语义 |
| `PullRequestStore` | SQLite durable integration state，也就是外部平台交互的 outbox |
| `PullRequestService` | 先落本地 intent，再调用 provider，最后回填平台句柄的应用服务 |
| `rd_pull_requests` | 持久化表，记录 pending/open/closed/merged、错误、同步时间和不可变交付身份 |

### 为什么先写 intent 再调 API

创建外部 PR 不是纯内存操作。平台可能已经创建成功，但响应因为网络故障丢失。如果系统没有先记录本地 intent，Worker 重试时就不知道自己到底要创建什么，容易生成重复 PR 或改用错误分支。

当前顺序是：

```text
1. ensure_intent：把本次交付身份持久化为 pending
2. provider.create_or_reuse：平台适配器先按仓库+来源分支查重，再创建
3. complete：核对返回的 head_sha 与本地交付 SHA 一致后写入 number/url/state
4. 若 provider 明确失败：保留 pending 与 last_error，后续可以安全重试
```

这就是 **outbox/reconciliation** 思想：本地 durable state 先记录“我要做什么”，外部系统状态再通过幂等重核对逐步收敛，而不是假装一次 HTTP 调用一定 exactly-once。

## 3. 幂等边界

`PullRequestProvider.create_or_reuse()` 的契约不是“永远调用创建接口”，而是：

1. 先按 repository + head branch 查是否已有 PR；
2. 有则核对并复用；
3. 没有才创建；
4. 创建响应丢失后的重试仍要能找到平台侧已经创建的 PR。

本地也有第二层防护：同一个 `task_id` 只能绑定同一组交付身份。若同一任务试图换成不同 head SHA、分支或仓库，会抛出 `ConflictError`，不会静默覆盖。

## 4. 当前验证证据

聚焦测试：`tests/test_rd_pull_requests.py`。

覆盖的关键场景：

- 成功创建后持久化为 `open`，记录 number/url/last_sync；
- provider 失败后保留 `pending + last_error`，再次重试沿用同一条 intent；
- 平台侧已创建但响应丢失时，重试通过 create-or-reuse 复用同一个 PR，不产生重复对象；
- 同一任务换成不同交付 SHA 会被 `ConflictError` 拒绝；
- schema v9 是 additive migration，能从既有 v8 数据库升级。

运行命令：

```bash
.venv/bin/python -m pytest -q tests/test_rd_pull_requests.py
```

## 5. 后续两步边界

后续实现仍需保持这个边界：

1. **接入 Worker delivery**：分支推送成功后调用 PR service；PR 创建失败时不能假装整体交付闭环已完成，而应暂停在可重试的 reconcile 状态。
2. **真实 Gitee/GitHub adapter**：按官方文档实现 API 调用、凭据读取和错误转换，密钥只从运行时配置/secret 进入，不进仓库。
3. **webhook + polling 双通道**：webhook 提供低延迟通知，polling/reconcile 提供丢消息兜底；最终合并事实仍用 Git 祖先校验。

## 6. 面试表达

可以这样描述：

> 我把 PR 创建建模成 durable integration state，而不是 Worker 里随手发一次 HTTP。系统先持久化不可变的 PR intent，再由 provider adapter 执行幂等 create-or-reuse；平台响应丢失或 API 失败时保留 pending outbox，可以安全重试。webhook 只触发 reconciliation，不直接作为合并事实，最终通过平台状态与 Git ancestor verification 回填。这解决了外部 SaaS 交互常见的 exactly-once 错觉、重复 PR 和假 webhook 风险。
