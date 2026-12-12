# Agent Runtime 关键机制

本文记录 DevPilot 中已经形成代码和测试证据的 Agent Runtime 关键节点。P1-1 的统一方式不是让所有 Worker 长成一个样子，而是把相同语义收进共享 Runtime，同时把不同执行边界显式建模，避免把不可恢复的流程伪装成 durable workflow。

## 1. 共享运行时契约

代码位置：`src/devpilot/agents/runtime.py` 和 `src/devpilot/agents/node_worker.py`。

当前共享契约包括：

| 契约 | 含义 | 关键约束 |
| --- | --- | --- |
| `ExecutionContext` | 节点执行上下文 | 携带任务、attempt、lease、进度上报、授权复核和停止信号 |
| `NodeResult` | 单个节点执行结果 | `pause_kind` 不是普通结果，而是进入人工门前必须先 checkpoint 的语义 |
| `SavedExecution` | 执行现场保存证明 | 只有 `checkpointed=True` 且 `stopped=True` 才允许释放执行租约 |
| `NodePause` | 受控人工暂停信号 | Handler 用它表达“需要人工门”，不是普通业务异常 |
| `ToolDispatcher` | 工具执行端口 | 知识问答 `ToolExecutor` 已显式实现；未来研发工具执行也应通过适配器接入 |
| `ToolExecutionResult` | 工具执行结果 | 类型化返回 payload、status、sanitized arguments 和 error_code，替代松散元组 |
| `NodeWorker` | 节点生命周期编排器 | 统一负责领取 lease、heartbeat、授权复核、调用 Handler、checkpoint 后释放、隔离重协调 |
| `RuntimeTaskStore` / `RuntimeLeaseQueue` | 控制面存储/租约端口 | RD 的 `RdStore` 与 `LeaseQueue` 是首批适配器；Worker 不直接绑定 RD SQLite 实现 |
| `ConflictError` | 控制面状态冲突契约 | 表示 durable state 已变化；RD 存储继续使用同一个共享异常类型 |
| `RuntimeProfile` | 执行语义分层契约 | 区分 durable node workflow、single-process job worker 和 serial browser worker，防止错误承诺恢复能力 |

用 .NET 架构类比：`ToolDispatcher` 类似接口 `IToolDispatcher`，`NodePause` 类似受控领域异常，`NodeWorker` 类似 `BackgroundService + Saga/Workflow` 编排器，`RuntimeTaskStore` / `RuntimeLeaseQueue` 类似持久化与租约仓储接口。Handler 只负责节点业务动作，租约、授权、checkpoint、恢复、审计由 Runtime 统一托管。

当前 `src/devpilot/rd/worker.py` 不再实现生命周期细节，只把 RD 的 `RdStore` 和 `LeaseQueue` 注入共享 `NodeWorker`。这意味着 P1-1 已有第一个真正跨 Agent 可复用的执行宿主；但“可复用”不等于所有 Worker 都应该使用它，是否能使用取决于执行语义是否满足 durable workflow 前提。

## 2. Runtime 分层与执行边界

`RuntimeProfile` 是轻量代码契约，用来明确不同 Worker 能诚实提供什么语义：

| Profile | 当前实现 | 适用原因 | 明确不做的事 |
| --- | --- | --- | --- |
| `durable_node_workflow` | 研发 `Worker` / 共享 `NodeWorker` | 任务有明确节点，Git 工作区可 snapshot，恢复契约可 digest 校验，旧执行者可停止确认 | 不承诺恢复模型脑内状态或撤销已经发生的远端副作用 |
| `single_process_job_worker` | 知识问答/日报周报/Skill Factory 的 AI Worker | 任务是短生命周期推理 job；单进程锁、claim token、超时清理和事件流已足够 | 不把一次推理 job 拆成伪节点，也不承诺跨重启续跑同一次模型调用 |
| `serial_browser_worker` | 浏览器员工 Worker | 浏览器登录态、验证码、站点页面和远端状态不可完整 checkpoint；串行执行能降低账号与会话风险 | 不使用多实例 lease 交接，不伪装成可恢复的 Saga/Workflow |

这就是 P1-1 的架构边界：**统一 Runtime 是统一相同语义，不是统一所有外形。** 浏览器员工如果未来拆出明确节点，并且能把恢复所需状态收敛到可验证的显式契约，才可以评估接入 `NodeWorker`；在那之前，硬套 checkpoint 只会制造“以为能恢复、实际不能恢复”的假安全感。

## 3. checkpoint 的实现方式

代码位置：`src/devpilot/rd/workspace.py`、`src/devpilot/rd/local_worker.py`、`src/devpilot/rd/docker_worker.py`、`src/devpilot/rd/queue.py`。

checkpoint 不是“随便保存状态”，而是分两段证明：

1. **现场持久化**：`WorkspaceManager.snapshot()` 捕获任务工作区的显式恢复契约，包括任务、仓库、clone、基线分支/SHA、任务分支、HEAD、提交身份，以及完整工作树文件状态。文件状态覆盖普通文件、symlink、删除、unstaged、staged、untracked 和 staged index 内容。
2. **退出确认**：Docker 执行先停止并确认容器退出，再移除容器；`SavedExecution` 只有两个布尔值都为真才表示安全交接。

随后租约层显式记录两个确认位：

```text
checkpoint_confirmed = 1
exit_confirmed = 1
```

`release()` 在确认两个标记且不存在 running attempt 前拒绝释放租约。不能证明保存或退出时，worker 保留并发名额或进入隔离恢复，不允许另一个 worker 同时写同一任务。

### 恢复如何验证完整

snapshot 是带版本和 digest 的 recovery contract。恢复时先验证 digest、版本和任务/仓库/分支身份，再在临时 clone 中 checkout、恢复文件和 index，然后重新生成 snapshot 并比较 digest。只有 staged restore 的 digest 与原 snapshot 完全一致，才原子替换正式工作区。

因此系统验证的是“恢复所需显式状态完整”，不是宣称保存了模型内存或整个外部环境。模型未持久化的想法、已经发生的远端副作用和未纳入契约的临时内存都不能靠 checkpoint 恢复。

## 4. 有界工具调用的实现方式

代码位置：`src/devpilot/agents/tool_loop.py` 是共享预算执行器，`src/devpilot/ai/agent.py` 是知识问答 Agent 的领域适配层，前端展示在 `src/devpilot/web/ai.js`。

`AgentBudget` 把预算定义成类型化 Runtime 契约，而不是散落在某个 Agent 里的松散字典。`BoundedToolSession` 拥有 rounds、tool_calls、sequence、deadline 和 timeline；知识问答 Agent 只提供模型对话消息、证据登记回调和工具结果的人类可读描述，不能直接绕过 Runtime 计数器。

知识问答 Agent 的预算包括：

```python
DEFAULT_BUDGET = {
    "max_rounds": 8,
    "max_tool_calls": 12,
    "timeout_s": 600,
    "tool_result_chars": 12000,
    "max_calls_per_turn": 4,
}
```

实现边界位于共享 Runtime 代码而不是提示词：

1. 每轮开始前递增并检查轮数、总工具调用数和单调时钟 deadline。
2. 预算耗尽后，最终请求不再携带工具描述，只要求模型输出 JSON；即使模型仍伪造 `tool_calls`，也不会派发执行。
3. 每个工具真正执行前再次检查总调用数和 deadline；超限调用收到结构化 `budget` 错误，不会触达后端工具。
4. 单轮最多执行 `max_calls_per_turn` 个调用，溢出的调用只配对预算错误响应。
5. 工具结果在进入模型前按 `tool_result_chars` 截断，并标记 `truncated`。

前端结果保留 `rounds`、`tool_calls`、`stop_reason`、`budget` 和 timeline，页面显示“正常结束 / 轮数用尽 / 调用数用尽 / 超时收尾”，使用户能区分正常完成与预算收尾。

这层抽象的意义是：知识问答 Agent 已经复用同一预算闸，后续研发 Agent 或浏览器员工 Agent 接入 function calling 时，不需要各自复制一套轮数、调用数、deadline、timeline 和预算错误逻辑，只需要实现自己的 `ToolDispatcher` 与领域证据适配。

## 5. 研发执行器模式与 Tool Gateway 边界

代码位置：`src/devpilot/rd/cli_runtime.py`、`src/devpilot/rd/tool_gateway.py` 和 `tests/test_rd_cli_runtime.py`。

Devin ACP 的 `ask` / `plan` 是**会话能力模式**，语义是不修改代码或先规划；它们不是“每次工具调用前询问权限”的安全模式。研发任务把执行器切进 `ask` 会导致 Agent 能分析但不能写工作区，最终任务因没有代码变更而转人工。研发 Runtime 因此明确要求 `bypass` 模式；如果执行器声明的模式列表中没有 `bypass`，任务 fail-closed 为执行不可用，而不是静默降级到不能写代码的模式。

这不表示安全边界消失，而是边界被放回正确的位置：

1. **容器隔离**：研发 Agent 只在任务容器和独立工作区内写代码，没有宿主数据库、生产服务或其他项目的直接权限。
2. **工作区快照与恢复契约**：即使执行错误，也能用 digest 校验的 checkpoint 审计和恢复工作区。
3. **保护路径**：CI、workflow 和需求声明的 protected paths 在提交前由控制面检查，模型不能直接改交付门禁。
4. **Tool Gateway 审计与命令裁决**：协议仍请求权限或暴露命令活动时，Gateway 继续按白名单、危险外部副作用和审批操作做决策；它不再被误认为能依靠 `ask` 模式提供逐次前置审批。
5. **受控交付收口**：Agent 不能直接 push；最终提交、推送、PR 创建和合并验证由 delivery / reconciliation 节点统一执行。

常用只读命令（如 `cat/ls/grep/find/head/tail/wc/sort/uniq`）可以进入受支持工具目录，但仍必须同时出现在平台授权和研发员工/任务授权中才允许执行；它们不是默认放行，也不授权隐藏在同一命令里的 `npm install`、Git 网络操作或其他写副作用。面试表达：这是 **capability catalog + platform allowlist + task grant** 三层授权，而不是“命令名看起来像只读就信任”。

纯安全 shell 内建（如 `echo/pwd/cd/printf`）不构成新的 executable capability，Gateway 可直接允许；但只要同一命令混入未授权 executable、动态替换或无法解析片段，仍按 fail-closed 转人工。这避免把“没有外部命令”误判为“无法识别”。

`execute` 是解析失败时的通用占位，不是可授予能力。恢复这类人工单不会写入持久工具授权；修复解析策略后可以继续，仍未识别的命令会在下一次评估中再次 fail-closed。

面试表达：这是把 **permission prompt** 和 **capability mode** 分开建模。前者是授权交互，后者决定 Agent 是否能写代码；混用会造成 capability-mode mismatch。选择 `bypass` 后，安全模型不能再宣称“每个动作都由 ACP 前置审批”，只能诚实声明为容器边界 + 控制面交付收口 + 可审计活动追踪。

## 6. 人工恢复后的需求状态重入

真实端到端验收还暴露了一个状态机边界：研发任务因 `execution_unavailable`、工具审批或基础设施重试耗尽进入人工单后，需求状态会升为 `ESCALATED_TO_HUMAN`；用户选择继续执行只恢复任务游标，不会自动把需求/工单恢复为可执行状态。若 `mark_running()` 仍按普通在途工单校验，恢复后的 Worker 会在写任何证据前抛出状态冲突，租约随后过期并被误判为基础设施故障。

现在的契约是：只有最新已接受人工单属于 `execution_unavailable`、`retry_exhausted` 或 `tool_approval`，且需求 revision 未变化、工单仍处于 `DEV_RUNNING` / `BLOCKED` 时，`mark_running()` 才允许把需求从 `ESCALATED_TO_HUMAN` 重入为 `DEV_IN_PROGRESS`，并恢复工单、重置基础设施重试预算。规范冲突、保护路径阻断等其他人工升级不能通过这条路径静默恢复。面试表达：这是 **operator-approved state re-entry**；人工决策是恢复边界的一部分，但重入必须由控制面显式建模，不能靠 Worker 遮罩状态冲突。

## 7. memory 分层合同

代码位置：`src/devpilot/agents/memory.py`、`src/devpilot/rd/docker_worker.py` 和 `tests/test_agent_memory.py`。

memory 分层不是“给模型多塞一些历史文本”，而是把不同寿命和可信级别的上下文分开：

| 层 | 当前权威来源 | 语义 | 不能做什么 |
| --- | --- | --- | --- |
| episodic | 当前工单、QA 复现、负责人/工具审批反馈、固定检查返工信号 | 描述本次任务或运行中发生过什么 | 不能升格为长期事实，不能覆盖当前验收条件 |
| semantic | 员工 `memory` 中人工维护的稳定事实，以及人工接受的 semantic 记忆条目 | 描述项目或环境相对稳定的知识 | 不能当作权限授予，也不能替代实时授权检查 |
| procedural | 员工 `prompt` 中人工维护的方法约束，以及人工接受的 procedural 记忆条目 | 描述应该怎样开展这类工作 | 不能覆盖平台安全边界、Tool Gateway 或当前需求 |

`MemoryItem` 要求每条记忆都有类型化 layer、内容和 source provenance。`render_memory_context()` 用固定顺序和每层独立字符预算渲染提示词；超长条目显式标记截断，放不下的条目显式记录数量，不允许静默丢上下文。合同文本还明确说明：记忆只是上下文，不是授权。这样可以防止“某次审批过 git”被模型误解成“以后永远可以执行 git”。

第一小步只把研发执行 prompt 中已经存在的内容显式分层，并保留人工维护来源标记。第二小步新增 `src/devpilot/rd/memory_projection.py`：员工详情接口把 rd_events、rd_artifacts、rd_human_tasks、知识草稿状态、PR 状态、员工 memory/prompt、固定检查和已发布 workflow 投影成三层 memory 来源。投影是 read model，不复制或改写权威数据；页面新增「记忆」标签，明确显示每类来源的数量、用途和尚未接入的边界。这样能防止控制面把“已有证据”“已审核知识”和“已注入执行”混为一谈。

第三小步新增 `src/devpilot/rd/memory_consolidation.py`：后台维护循环扫描已成功完成的研发任务，把需求、验收、节点结果、人工反馈摘要和产物类型作为 episodic 证据交给记忆整理器。模型只生成候选；本地 write gate 会校验层类型、长度、敏感信息、重复内容和来源引用，然后写入 `rd_memory_items` 的 pending 状态。员工详情「记忆」页由人接受或拒绝；只有 accepted 条目会在后续研发执行 prompt 中按层注入，且可再次撤销。拒绝、pending 或 revoked 条目都不会静默改写手工 memory/prompt。

这条链路把“提炼”和“写入”分离：模型负责理解和总结，控制面负责校验、去重、审计和人工门禁。失败提炼记录在 `rd_memory_extractions`，最多重试 3 次，避免 silent failure 或无限重试。Skills/workflow 仍未注入执行环境，已发布流程目前只在 procedural 来源投影中可见。面试表达：这是 **layered memory contract + provenance-aware prompt compilation + memory consolidation pipeline + human-reviewed memory write gate**，不是聊天记录拼接，也不是 autonomous memory agent。

## 8. 多 Agent 执行计划合同（P2-1 第一刀）

代码位置：`src/devpilot/rd/execution_plans.py`、`src/devpilot/rd/requirements.py` 和 `tests/test_rd_execution_plans.py`。

多 Agent 的第一步不是让更多模型同时写代码，而是把“怎么拆任务”变成可校验、可审计的 durable contract。执行计划是一个有向无环图（DAG）：每个子任务必须声明 key、标题、目标、执行角色、依赖、写入范围和验收 SPEC-ID。当前执行角色分为 `implementation`、`verification`、`documentation`、`research`；计划文本只是资料，不直接授权任何工具或交付动作。

本地 write gate 会拒绝这些计划：未知字段、重复 key、未知依赖、自依赖或依赖环、未知 SPEC-ID、覆盖保护路径，以及可并行写入但未声明或重叠 `write_scope` 的子任务。空 `write_scope` 表示该串行/兼容计划尚未提供精细写入边界，不表示拥有额外权限；一旦两个写入子任务可以并行，就必须给出互不重叠的范围。这样 Planner 可以提出拆分，但控制面仍决定计划是否安全。

计划按需求规格 revision 持久化到 `rd_execution_plans` / `rd_execution_plan_items`，内容 hash 幂等；同一 revision 不允许被不同计划覆盖，因为 spec 一旦确认，执行结构也必须可回放。

第二小步已把规格确认后的固定工单生成改为 **plan-driven serial lowering**：产品负责人输出 spec 后，独立执行 Planner 只根据公开 spec、验收编号/公开期望、仓库摘要和保护路径生成 DAG，不能看到隐藏输入或判分规则；本地合同要求所有 SPEC-ID 都被覆盖，且当前可执行计划只允许 implementation/documentation。随后调度器按拓扑顺序把 DAG 降低为串行工单链：这仍然不是并行执行，但每个工单都有 `plan_item_key`、executor、明确依赖和按子任务裁剪的 holdout 验收；研发任务 prompt 会追加当前子任务目标、写入范围和主要验收，避免每个子任务都只看到整份规格后重复实现。串行链最后一棒重新跑完整验收，避免后续修改让前面子任务的验收悄悄失效。GREENFIELD 计划仍强制以 bootstrap 开始，动态规划不能绕过项目骨架质量门。当前 `write_scope` 是调度与合并合同，不是文件系统沙箱；真正并行前还必须接上合并仲裁和范围执行 enforcement。Planner 推理失败时不静默伪成功，而是显式记录 `legacy-fallback` 和错误，退回原有固定链路保证可用性。面试表达：这是 **plan-driven scheduling + serial lowering + explicit graceful degradation**；并行派发必须等 merge arbitration 就位后再开放。

第三小步新增 `src/devpilot/rd/merge_arbitration.py`，先把并行后的 Git 合并裁决做成独立控制面能力，但仍不开放并行派发。仲裁器要求每个写入贡献提供子任务 key、交付提交、独立工作区和声明的 `write_scope`；它先验证交付提交必须是同一基线的后代，再用 Git diff 还原真实变更路径。真实路径超出声明范围、未声明范围却产生变更，或多个分支改动同一路径时，都在执行 Git merge 前 fail-closed。通过后，仲裁器在临时 integration clone 中按顺序合并各分支；成功结果不是临时目录里的悬空 SHA，而是再 pin 到 workspace 控制面下的 `merge-results/<sha>.git` 裸仓库，保证后续 QA、交付和审计可以回放。Git merge 失败只返回结构化 conflict/error，不让模型自由改冲突。这样先把 **scope-verified merge arbitration + durable integration commit** 建成可信边界，下一步才值得把拓扑同级子任务并行派发。

第四小步新增 `src/devpilot/rd/integration.py` 和 schema v14 的 `rd_merge_arbitrations`：多上游子任务的合并结果现在是 durable control-plane state，而不是一次性的临时 Git 操作。控制面会读取下游 plan item 的 `depends_on`，要求每个上游工单已经 `VERIFIED` 且有交付 SHA，再把上游 key、SHA 和声明写入范围 canonicalize 成指纹。同一需求 revision、同一组输入只会复用同一条仲裁记录；`merged`、`scope_violation`、`write_overlap` 和 `conflict` 都可回放，`error` 不持久化为终态，避免把临时 Git/基础设施失败误判成永久冲突。当前调度仍未开放并行派发；这一步只把“多个上游验收后如何得到可审计集成输入”做成可靠端口。面试表达：这是 **durable merge arbitration state + canonical input fingerprinting + first-write-wins idempotence**。
第五小步开放 **DAG 就绪调度与真正并行派发**：工单创建不再使用线性 dependency 链，根子任务携带需求冻结基线、即时就绪，无依赖关系的子任务因此真正同时派发；下游子任务的基线在派发前才物化——单上游继承父交付提交，多上游先经 merge arbitration 产出 durable integration commit 并 pin 进 requirement Git 存储，再冻结为该工单的 base。关键正确性修正：**集成基线是计算出来的，不是传进来的**——仲裁器用 `git merge-base` 求输入分支的真实共同祖先并据此 diff 归因，否则菱形结构里父任务的工作会被错误计进每个分支的写入范围，产生假越界和假重叠。执行计划因此新增单叶子收敛约束：并行分支必须由依赖全部上游的收尾子任务汇总，保证交付物永远有唯一集成来源；收敛叶子跑全量回归，并行分支只验收自己的 SPEC-ID。merge 仲裁失败（越界/重叠/冲突）不再让任何 Agent 自由处置，而是结构化升级人工。面试表达：**DAG-ready scheduling + computed integration base + diamond convergence invariant + acceptance-scoped branch verification**。

## 9. 验证方式

完整回归中必须包含共享契约、checkpoint 与有界工具调用测试。聚焦验证命令：

```bash
.venv/bin/python -m pytest -q tests/test_agent_runtime.py tests/test_rd_workspace.py tests/test_rd_worker.py tests/test_agent_memory.py
.venv/bin/python -m pytest -q tests/test_agent.py -k 'budget or finalize_turn_tool_calls or timeout_budget or per_turn_call_overflow or tool_result_bounded'
```

关键测试证据：

- `test_tool_call_budget_finalizes_without_tools`：第 4 次工具调用不执行，收到结构化预算错误；
- `test_finalize_turn_tool_calls_not_dispatched`：收尾轮模型仍输出工具调用时绝不派发；
- `test_timeout_budget_stops_with_tools_down`：时间预算耗尽后以 timeout 收尾；
- `test_per_turn_call_overflow_paired_with_stub`：单轮溢出调用只收到 budget stub；
- `test_bounded_tool_session_counts_rounds_before_exhaustion`：共享 Runtime 自己拥有轮数计数与耗尽判断；
- `test_bounded_tool_session_blocks_over_budget_call_without_dispatching`：共享预算闸拦截超限调用且不会触达 dispatcher；
- `test_restore_is_verified_staged_publication_and_removes_extra_files`：恢复后重新计算 digest，一致才发布；
- `test_restore_failure_leaves_original_clone_and_cleans_staging`：恢复失败保留原工作区并清理 staging；
- `test_rd_adapters_satisfy_shared_node_worker_ports`：RD 存储与租约实现满足共享 NodeWorker 端口，且共享同一 `ConflictError` 契约；
- `test_runtime_profiles_make_execution_boundaries_explicit`：研发、AI 推理和浏览器员工分别声明自己的 RuntimeProfile，防止把不同执行语义混为一谈；
- `test_render_memory_context_budget_is_explicit_and_deterministic`：memory 每层独立预算，截断和省略必须显式可见；
- `test_rd_execute_prompt_separates_episodic_semantic_and_procedural_memory`：研发执行 prompt 明确区分三类记忆及其来源，不再混写为一段“记忆”；
- `test_memory_projection_maps_authoritative_sources_without_copying_memory`：memory 来源投影只读权威数据，并明确区分已注入、审核中和尚未接入执行；
- `test_consolidation_creates_pending_review_gated_candidates_once`：完成任务只生成 pending 记忆候选，去重且不会重复提炼；
- `test_memory_candidate_acceptance_is_durable_and_deduplicated`：人工接受后才进入 accepted memory，重复内容不会形成多条长期记忆；
- `test_rd_execute_prompt_includes_only_accepted_memory_items`：执行 prompt 只注入 accepted memory，pending/rejected/revoked 不会影响 Agent；
- `test_execution_plan_accepts_parallel_dag_with_disjoint_write_scopes`：执行计划 DAG 支持无冲突并行分支并计算拓扑顺序和并行宽度；
- `test_execution_plan_rejects_unsafe_or_invalid_dags`：依赖环、未知验收、缺失/重叠写入范围都会被 fail-closed 拒绝；
- `test_execution_plan_is_durable_idempotent_and_immutable_per_revision`：执行计划按规格 revision 持久化、幂等且不可变；
- `test_plan_driven_publish_lowers_dag_to_serial_orders_and_scoped_holdout`：DAG 被拓扑降低为串行工单链，中间子任务裁剪验收，最后一棒执行完整回归；
- `test_disjoint_scopes_merge_into_one_audited_commit`：无重叠写入范围的分支能合并，并把集成提交 pin 成可回放裸仓库；
- `test_scope_violation_is_rejected_before_merge` / `test_parallel_overlap_is_rejected_before_git_conflict_resolution`：越界写入和并行路径重叠都在 Git merge 前被拒绝；
- `test_multi_parent_dependencies_merge_into_durable_idempotent_result`：多上游验收提交能合并为 durable integration commit，重复调用复用同一仲裁记录；
- `test_parallel_roots_are_ready_together_and_convergent_leaf_waits` / `test_multi_parent_base_materializes_through_merge_arbitration`：并行根同时就绪、收敛叶子等待，多上游基线经合并仲裁物化为可回放的集成提交；
- `test_integration_base_is_computed_common_ancestor_not_supplied_floor`：菱形结构里集成基线取真实共同祖先，父任务工作不会被错误归因；
- `test_scope_violation_escalates_requirement_instead_of_dispatching`：仲裁失败结构化升级人工，升级期间不再派发；
- `test_dependency_merge_requires_verified_upstream` / `test_scope_violation_is_persisted_as_deterministic_arbitration_result`：未验收上游不能合并，范围违规会成为可回放的确定性仲裁结果；
- `test_execution_planner_prompt_uses_public_acceptance_refs_without_hidden_inputs`：Planner 只看到公开验收引用，看不到隐藏输入；
- `test_planner_failure_falls_back_to_explicit_legacy_plan`：规划失败显式记录 legacy fallback，不伪装成动态规划成功。

## 10. 面试表达

可以这样描述：

> DevPilot 的 Agent Runtime 采用分层统一，而不是形式统一：可恢复的研发任务使用 durable node workflow，节点 Handler 只表达业务动作，共享 NodeWorker 统一处理 lease、fencing、checkpoint、human gate、quarantine/recover 和审计；checkpoint 是带版本和 digest 的 recovery contract，恢复通过 staged restore verification 验证。工具调用采用 runtime-enforced budget：共享 `BoundedToolSession` 统一拥有轮数、调用数、deadline 和 timeline，预算耗尽后不再向模型提供工具描述，因此模型即使在收尾轮继续输出 tool_calls 也无法执行。对于短生命周期推理 job 和串行浏览器员工，系统用 RuntimeProfile 显式声明它们不是 checkpointable Saga，避免错误的恢复承诺。memory 上下文采用分层合同：episodic 只描述本次运行，semantic/procedural 是人工维护或人工审核后的长期记忆；渲染时保留 source provenance 和独立预算，明确记忆不是授权。控制面把事件、产物、人工反馈、知识草稿和已发布流程投影成三层记忆来源，并把任务证据提炼为待审核候选，人工接受后才注入执行，使“证据存在”“候选生成”和“已经注入执行”不混淆。多 Agent 规划采用 plan-execute separation：Planner 只能提出经验证的子任务 DAG，控制面校验依赖、验收映射和并行写入边界后按规格 revision 持久化；执行按 DAG 就绪计算并行派发，合并侧再用 scope-verified merge arbitration 把真实变更路径、写入合同和 durable integration commit 绑定起来，并用 canonical fingerprint 持久化仲裁结果，避免 Worker 重启或并发重试产生不可解释的第二份集成事实。
