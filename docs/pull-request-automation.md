# PR 自动创建与合并回填架构记录

本文记录 P1-3 的架构设计边界和当前已落地能力：durable PR 跟踪模型、delivery Worker 的创建/复用闭环、Gitee OpenAPI v5 adapter、状态 reconciliation、严格合并回填、Worker 内嵌 polling 触发器，以及带签名校验的 Gitee webhook durable inbox。当前生产已配置 Gitee API token、webhook secret 和仓库级 Merge Request webhook；剩余验收是让一次真实研发需求走完创建 PR、合并、webhook/polling 回填的完整业务链。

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

代码位置：`src/devpilot/rd/pull_requests.py`，数据库迁移在 `src/devpilot/rd/storage.py` 的 schema v9/v10。

新增对象：

| 对象 | 作用 |
| --- | --- |
| `PullRequestSpec` | 一次任务交付所需 PR 的不可变身份：仓库、目标分支、来源分支、来源 SHA、标题、正文 |
| `PullRequestHandle` | 平台返回的 PR 状态：number、url、state、head SHA、merged SHA |
| `PullRequestProvider` | 平台适配端口；实现方必须提供 create-or-reuse 幂等语义 |
| `PullRequestStore` | SQLite durable integration state，也就是外部平台交互的 outbox |
| `PullRequestService` | 先落本地 intent，再调用 provider，最后回填平台句柄的应用服务 |
| `rd_pull_requests` | 持久化表，记录 pending/open/closed/merged、错误、同步时间和不可变交付身份 |
| `PullRequestEventStore` / `rd_pull_request_events` | webhook durable inbox，只保存事件元数据和去重摘要，不把 payload 当事实 |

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

## 4. delivery Worker 如何接入

代码位置：`src/devpilot/rd/docker_worker.py` 的 `_create_delivery_pull_request()`。

Worker 只有在显式注入 `pull_request_provider` 时才启用该能力；未配置 provider 的生产行为保持不变。启用后，分支推送被远端核对为 `pushed` 或 `already_present` 时，Worker 会：

1. 从需求工单取目标分支，从交付结果取远端 head SHA；
2. 生成与 `deliver_task_branch()` 一致的 `rd/requirement/<id>` 或 `rd/<task>` 来源分支；
3. 先写本地 pending intent，再执行 provider 的幂等 create-or-reuse；
4. 成功后把 provider、number、url、state、head branch/SHA 写入节点 evidence，然后才推进需求到 `READY_FOR_MERGE`；
5. provider 明确失败时抛出受控 `delivery_reconcile` 暂停，不推进需求状态；重新核对交付时分支推送本身幂等，PR 创建也幂等。

这个顺序很重要：代码“推到远端”只说明 Git 交付完成，不代表评审闭环已经建立。启用 PR 自动化后，`READY_FOR_MERGE` 的语义才应该出现，因为此时系统已经知道应该跟踪哪一个 PR。

## 5. 当前验证证据

聚焦测试：`tests/test_rd_pull_requests.py`、`tests/test_rd_requirements.py` 和 `tests/test_gitee_pull_requests.py`。

覆盖的关键场景：

- 成功创建后持久化为 `open`，记录 number/url/last_sync；
- provider 失败后保留 `pending + last_error`，再次重试沿用同一条 intent；
- 平台侧已创建但响应丢失时，重试通过 create-or-reuse 复用同一个 PR，不产生重复对象；
- 同一任务换成不同交付 SHA 会被 `ConflictError` 拒绝；
- schema v9/v10 是 additive migration，能从既有 v8 数据库升级；
- 完整需求交付链中，fake provider 会在分支推送后创建 open PR，并与最终工单 task/head SHA/branch 对齐；
- provider 首次失败时 Worker 进入可重试的 `delivery_reconcile`，保留同一个 pending intent，第二次成功复用并变成 open；
- Gitee adapter 的 hermetic HTTP 测试覆盖空列表后创建、已有 PR 复用、创建失败后的二次重核对、head SHA 不匹配拒绝、错误脱敏，以及 merged 响应不要求平台未提供的 merge SHA 字段；
- token 文件必须是 0600 私有文件，非 Gitee provider 或未审计 API 地址会被配置校验拒绝；
- open PR 可通过 provider `get()` 重核对为 open/closed/merged，成功时更新 durable state，失败时保留原状态与脱敏错误；
- polling trigger 首次立即执行、间隔内跳过、异常后不 hot-loop，Worker 核对入口异常会被隔离为下轮重试；
- polling 间隔只接受 10 到 3600 秒整数，避免配置成高频外部 API 循环；
- 合法签名的 webhook 会写入 durable inbox 并在下一个 Worker 唤醒点触发 reconciliation，重复 payload 会被 digest 去重；生产已用 Gitee 仓库 webhook test 验证真实请求能写入 inbox 并被 Worker 标记 processed；
- 错误签名、过期 timestamp、非 PR Hook、未配置 secret 的 endpoint 都会 fail-closed；
- 公司分区键允许是配置中的中文显示名（例如生产租户），不能因为测试里一直使用 ASCII 标识就把真实租户键误判为非法。

运行命令：

```bash
.venv/bin/python -m pytest -q tests/test_rd_pull_requests.py tests/test_rd_requirements.py tests/test_gitee_pull_requests.py
```

## 6. Gitee adapter 与凭据边界

代码位置：`src/devpilot/rd/gitee_pull_requests.py`。

adapter 按 Gitee OpenAPI v5 实现：

- 创建前调用 `GET /repos/{owner}/{repo}/pulls`，用 `head=<owner>:<branch>`、`base` 和 `state=all` 做 create-or-reuse 重核对；
- 只在本地确认没有同仓库、同来源分支、同目标分支的 PR 后才调用 `POST /repos/{owner}/{repo}/pulls`；
- 响应中必须包含 `head.sha`，并与本次 delivery 核对的远端 SHA 完全一致；不一致时拒绝复用；
- 创建请求失败后会再次重核对，因为平台可能已经创建成功但响应丢失；
- API 错误只映射为脱敏的 `PullRequestProviderError`，不把响应正文、token 或内部细节写入错误；
- 认证使用 `Authorization: Bearer <token>`，避免把 token 放进 URL query。

运行时配置入口在 `runtime-config.json`：

```json
{
  "pull_request_provider": {
    "type": "gitee",
    "token_file": "/var/lib/kb-rd/gitee-api-token"
  },
  "pull_request_poll_seconds": 60,
  "pull_request_webhook_secret_file": "/var/lib/kb-rd/gitee-webhook-secret"
}
```

`pull_request_poll_seconds` 可省略，默认 60 秒，允许范围是 10 到 3600 秒。token 文件必须是 Worker 用户拥有的普通文件且权限为 0600；最小版本只允许官方 `https://gitee.com/api/v5`，防止把 token 配置到未审计域名。注意：Git SSH deploy key 只能推送/拉取代码，不能替代 Gitee OpenAPI token。`pull_request_webhook_secret_file` 可省略；省略时 webhook endpoint fail-closed 返回 404。配置后，secret 文件必须是 Web 服务用户拥有的普通文件且权限为 0600。

## 7. 状态 reconciliation

`PullRequestService.reconcile_open(company)` 只处理本地已经绑定 number 的 open PR。它不是直接相信 webhook，而是主动读取 provider 当前状态，再把结果写回 durable store：

```text
本地 open PR
→ 根据不可变 intent 重建 PullRequestSpec
→ provider.get(spec, number)
→ 核对返回 head_sha 仍等于交付 SHA
→ complete() 更新 open/closed/merged 和 last_sync
```

如果平台暂时不可用或 PR 读取失败，本条记录保持 open，并写入 `last_error`；其他 PR 继续核对，不会因为单条失败中断整个批次。这就是 reconciliation 的关键：**webhook/polling 只是触发器，平台当前状态和 Git 祖先校验才是事实来源**。

当前这一步实现了状态重核对服务与 fake/Gitee adapter 契约，并新增 `archive_verified_merge()` 作为严格自动归档入口：只有 `verify_merge_ancestor()` 证明交付 SHA 已进入目标分支，需求才能从 `READY_FOR_MERGE` 变为 `ARCHIVED`；网络失败、远端不可读或 SHA 不在祖先链上都不会归档。验证过程中还修复了 merge-check 缓存分支不会随远端更新的问题：fetch 现在显式更新目标分支 refspec，避免第一次核对失败污染后续判断。真实端到端验收还暴露了凭证边界问题：merge verification 不能隐式依赖宿主 SSH 环境。现在 Worker 会把 delivery 使用的同一把 deploy key 和 pinned known_hosts 显式传入 merge-check Git 命令；没有该配置时保持 fail-closed，而不是退化为全局 SSH 信任。需求详情接口和页面现在会展示 PR provider、number/url、状态、来源/目标分支、head SHA、最近同步时间和脱敏同步错误，让控制面状态对操作者可见。`PullRequestAutomation.reconcile()` 已把两个动作串成统一入口：先重核对 open PR，再扫描仍处于 `READY_FOR_MERGE` 的 merged PR 并执行严格归档；polling 和 webhook 都调用这个同一入口。

### polling 触发器

研发 Worker 的主循环会长时间执行单个研发任务，不能把外部 PR 核对绑在任务循环或 maintenance 里，否则长任务会造成饥饿；也不能每次队列空转都调用外部 API，否则空闲时会把 Gitee 请求放大成固定噪音。Worker 因此启动独立的 polling 线程触发 `PullRequestPoller`，默认每 60 秒允许真正执行一次 `PullRequestAutomation.reconcile()`；其余唤醒只检查本地时钟后直接跳过。

关键语义：

- polling 线程启动后会立即核对一次，避免服务重启后必须白等一个周期；
- 即使某轮数据库或平台异常，也不会在下一个 5 秒队列循环里 hot-loop 重试，而是等到下一个 polling 周期；
- reconciliation 本身是只补账式、幂等的：没有 open PR 时只读本地数据库，不调用外部 API；有 open PR 时逐条查询平台，单条失败不影响其他记录；
- webhook 后续只作为低延迟触发器，不替代 polling。polling 是丢 webhook、服务重启或平台临时不可用后的兜底收敛机制。

这就是 **polling reconciliation loop**：它不追求实时，但保证系统状态最终向真实外部状态收敛。

### webhook durable inbox

代码位置：`src/devpilot/api/admin.py` 的 `/api/webhooks/gitee/pull-request` 与 `src/devpilot/rd/webhooks.py`。

webhook endpoint 不做登录会话，也不直接修改 PR/需求状态。它只做四件事：

1. 校验 `Content-Type: application/json`、固定 Host 和请求体大小；
2. 按 Gitee 文档用 `timestamp + "\n" + secret` 计算 HmacSHA256，Base64 后按 URL encode 形式与 `X-Gitee-Token` 做常量时间比较，并要求 `X-Gitee-Timestamp` 与服务器时间误差不超过 1 小时；
3. 只接受 `X-Gitee-Event: Merge Request Hook` 且 payload `hook_name=merge_request_hooks` 的事件，提取 PR number、仓库标识和 canonical payload digest；
4. 把事件写入 `rd_pull_request_events` durable inbox，立即返回 202。

Worker 的 polling 线程每 5 秒醒来时先读本地 inbox。只有存在未处理事件，才绕过 60 秒间隔提前调用 `PullRequestAutomation.reconcile()`；真正查询的仍是 Gitee API，归档仍要 Git 祖先验证。换句话说，webhook 只改变“什么时候核对”，不改变“什么叫事实”。

Gitee 的签名算法不直接覆盖完整 payload，这是平台能力边界；因此本系统特意不把 webhook payload 当事实。即使签名被重放或 payload 被篡改，最坏结果也只是多触发一次 reconciliation，而不能直接伪造 merged 状态或归档需求。

### 租户键校验边界

生产首次启动 polling 时暴露过一个真实问题：测试 fixture 一直使用 `personal` 这种 ASCII 公司键，而生产配置的公司分区键是中文显示名。`rd_pull_requests` 最初错误复用了面向机器标识的 `_identifier` 校验，导致真实租户无法 reconciliation。修复后的边界是：任务、需求、provider 这类机器生成标识仍使用严格 identifier；`company` 是部署配置的内部租户分区键，只要求是非空、受长度和控制字符约束的文本，不能假设它是 ASCII slug。

这个教训属于 **production-shaped fixtures**：测试数据不一定要和生产完全一样，但关键输入域（字符集、长度、空值、权限、路径形态）必须覆盖生产真实形态，否则 CI 全绿也可能在第一秒运行失败。


## 8. 真实端到端验收记录

2026-12-05 已用一个低风险文档需求完成真实验收：研发任务只新增 `docs/pr-automation-e2e.md`，不修改运行代码；系统经过工具审批、QA 和 delivery 审批后推送分支并自动创建 [Gitee PR #1](https://gitee.com/wen155/DevPilot/pulls/1)。PR 经 Gitee 正常 review/test 门禁后合并，webhook durable inbox 收到合并相关事件并提前触发 reconciliation，最终 `verify_merge_ancestor()` 使用 delivery 同一把 scoped deploy key 证明交付 SHA `ea465467dd44f70704c8057cb693d51dce4441b2` 已进入 `main`，需求自动从 `READY_FOR_MERGE` 变为 `ARCHIVED`。

这次验收同时证明人工门禁没有被绕过：`cat`、`git` 等本地研发能力仍按白名单边界审批，Gitee 仓库保护禁止直接合并时系统拒绝 force bypass，必须通过正常 review/test 后才能合并。它不是“全自动无人值守”，而是 **bounded autonomy**：低风险机械动作自动执行，外部发布和合规边界由人显式批准。

验收暴露并已修复的关键边界包括：

- 执行器 `ask` 是只回答问题的能力模式，不是权限提示模式；研发 Runtime 必须明确使用 `bypass`，并把安全边界放在容器、快照、保护路径、Tool Gateway 审计和受控交付上。
- 人工批准后任务游标恢复不等于需求/工单状态恢复；控制面必须显式支持 operator-approved state re-entry。
- 纯 shell 内建不构成 executable capability，但混合未知命令仍 fail-closed；通用 `execute` 只是解析占位，不能成为持久授权。
- polling/webhook 能快速发现 merged 状态，但不能证明交付提交已经进入目标分支；merge verification 必须使用显式 scoped credential，不能隐式依赖宿主 SSH 信任。

## 9. 后续边界

后续实现仍需保持这个边界：

1. **真实 token 配置与最小权限**：生产配置只应具备完成 PR 查询、创建、review/test 和 merge 所需的最小权限；不要在验收阶段随意制造无关 PR。
2. **webhook + polling 双通道**：webhook 提供低延迟通知，polling/reconcile 提供丢消息兜底；最终合并事实仍用 Git 祖先校验。生产 HTTPS 反代必须显式转发 `/api/webhooks` 路径，否则外部 webhook 会落到默认站点而不是 DevPilot。
3. **合规门禁不可绕过**：平台 review/test 保护命中时，系统只能走正常授权流程或转人工，不允许默认使用 force bypass。

## 10. 面试表达

可以这样描述：

> 我把 PR 创建建模成 durable integration state，而不是 Worker 里随手发一次 HTTP。系统先持久化不可变的 PR intent，再由 provider adapter 执行幂等 create-or-reuse；平台响应丢失或 API 失败时保留 pending outbox，可以安全重试。webhook 只触发 reconciliation，不直接作为合并事实，最终通过平台状态与 Git ancestor verification 回填。后台 polling 作为独立触发器限频调用同一 reconciliation 入口，webhook 只写入 durable inbox 来提前触发同一路径，避免 webhook 丢失、伪造 payload 或长任务阻塞导致状态错误。这解决了外部 SaaS 交互常见的 exactly-once 错觉、重复 PR、假 webhook 和状态最终一致性风险。
