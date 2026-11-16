# 向量索引任务队列方案审核说明

> 本文审核用户提供的方案，未实施业务代码。依据为本地仓库及明确列出的本地实验；不代表生产环境复核或新功能验收。未部署、未推送、未修改服务器或知识库。

## 审核结论

用持久化任务替代脏标记的方向成立，可以解决导出成功但索引更新通知丢失、索引依赖下一次检索触发、失败不可追踪的问题。原计划还不能直接按字面实施：需要先补齐进程归属、版本去重、跨存储发布、导出完整性、重试状态机和共享目录权限。

**建议采用方案 (a)：kb-mcp 独占 Milvus Lite，在该进程的 ASGI 生命周期内启动一个常驻队列消费者线程，全进程一次处理一个文档任务。** 独立命令仅负责初始化、入队和查询状态，不打开 Milvus。部署交付物相应改为 `kb-mcp` 的 systemd drop-in，而非另一个打开同一数据库的 `kb-index-worker.service`。

本次不改变正常混合检索的三路结构：dense、Jieba/BM25 sparse_text、sparse_ident 仍由 Milvus 提供，再做 RRF；FTS5 继续承担降级。

## 一、实施前必须修订的设计

### 1. Milvus 限制是单进程打开，不能只约束写入

当前 `VectorStore.client()` 使用普通 `MilvusClient(str(index.db))` 打开本地数据库，没有只读连接参数。模块说明明确要求只有 kb-mcp 打开数据目录。仓库已有验证记录显示第二进程打开同一目录失败；这是历史验证记录，本次没有重跑真实 Milvus。

证据：

- [vectors.py:1](../src/wen_ai_workspace/knowledge/vectors.py:1)：单进程约束说明。
- [vectors.py:202](../src/wen_ai_workspace/knowledge/vectors.py:202)：实际打开方式。
- [verification.md:127](verification.md:127)：第二进程打开失败的历史记录；下一行说明 Milvus Lite 3.x 的数据库本身为目录。
- [spike_milvus_features.py:250](../eval/脚本/lib/spike_milvus_features.py:250)：第二进程文件锁验证脚本。

因此，方案 (b) 中“kb-mcp 只读”不能仅理解为不调用 insert/delete；当前代码和现有证据不支持两个进程同时打开该库。

方案 (a) 应满足：

- 在 ASGI lifespan 启动消费者，退出时停止领取并等待当前任务结束；启动不能依赖是否配置检索 socket。
- 一个进程只有一个消费者，跨公司也串行消费，禁止 Uvicorn 多 worker、reload 或额外手工消费者进程。
- 不在模块 import 时启动线程，不在检索请求中启动索引线程。
- 管理端增量构建、重建、删除和 `reconcile()` 同样要服从唯一执行器或同一写入锁；仅移除 `maybe_reindex()` 不足以串行化所有写入口。
- 重建入口应在本次低内存方案中明确限制；不能由任务失败自动触发全量重建。

相关入口：[retrieval.py:174](../src/wen_ai_workspace/knowledge/retrieval.py:174)、[admin.py:210](../src/wen_ai_workspace/api/admin.py:210)、[vectors.py:373](../src/wen_ai_workspace/knowledge/vectors.py:373)、[vectors.py:430](../src/wen_ai_workspace/knowledge/vectors.py:430)。已有 lifespan 包装见 [bridge.py:129](../src/wen_ai_workspace/knowledge/bridge.py:129)，注册点见 [server.py:348](../src/wen_ai_workspace/api/server.py:348)。

### 2. 永久的内容 SHA 唯一约束会漏掉合法的再次更新

假设同一路径依次发生：

1. 内容 A 入队并完成。
2. 修改为 B，B 入队并完成。
3. 恢复为 A，再次入队。

如果保留历史 done 行，原定 `(company, doc_path, content_sha256, op)` 唯一约束会忽略第 3 步，向量仍停留在 B。delete 后以相同内容重新创建，或第二次删除同一内容，也存在类似问题。delete 的 SHA 还必须明确含义，不能使用 NULL 依赖 SQLite UNIQUE 去重。

**应区分内容相同与变更事件相同。** 推荐增加每个公司、文档的期望状态记录，包含单调递增的 revision、目标 SHA、是否删除和可见性；只有目标状态发生变化才递增 revision。任务对 `(company, doc_path, revision, op)` 去重。重复导出同一个 revision 不重复入队，A→B→A 则产生新的 revision。

这是对原计划唯一约束的必要修订。只对 pending/running 做部分唯一索引可以缓解历史去重问题，但不能单独解决旧任务晚执行和删除重建竞态。

### 3. 任务必须绑定版本，不能拿旧任务处理最新文件

镜像每分钟更新，而任务可能排队或退避。如果任务保存 SHA=A，执行时直接读取已经变成 B 的文件，再按 A 标记完成，就会造成任务、账本和向量版本不一致。旧 delete 晚于新 upsert 执行，还可能删掉重建后的文档。

应采用“最终收敛到最新期望状态”的语义：

- 消费时检查任务 revision 是否仍为该路径的最新期望版本。
- 读取原始 bytes 一次计算 SHA；入队与执行都使用相同的字节哈希口径，不单独规范化换行或 BOM。
- embedding 完成、发布之前再次检查期望 revision 和当前文件 SHA。
- 已被新版本取代的任务不再发布，也不能删除较新版本；记录为 done，并附带 superseded 等结果原因，或显式增加终结状态。
- 对 delete 检查最新期望状态仍为删除。文档因权限/登记范围变化退出可见集合，也应按完整期望清单撤回索引，不能只检查物理文件是否存在。
- 不通过长期持有 SQLite 写事务来覆盖读取、embedding 和 Milvus 操作。

### 4. 现有 index_document 不能直接满足安全替换

[index_document():472](../src/wen_ai_workspace/knowledge/vectors.py:472) 当前在第 487 行先 `delete_path()`，第 499 行才调用 embedding。如果模型超时，旧切片已经被删除；多批插入中途失败也会留下不完整的新版本。

仅改成“先插入、再删除”仍不充分：

- 不能在插入后调用当前按路径删除的 `delete_path()`，否则新旧都会被删。
- Milvus 与 SQLite 账本之间没有一个共同的 ACID 事务。
- [retrieval.py:187](../src/wen_ai_workspace/knowledge/retrieval.py:187) 的过滤表达式对账本不存在的路径使用命中自身的 SHA 作为默认值，因而会放行首次建库时尚未发布的部分切片。
- `fresh_doc_shas()` 读取账本失败返回空字典，也会触发相同的放行行为。
- 三路检索分开调用，索引切换可能发生在两路之间；不能只给 writer 加锁，而不定义读侧版本快照。

建议将单文档处理拆为准备、发布、清理：

1. 在锁外读取、切块、秘密扫描、执行有界 embedding，校验返回数量、维度和数值有效性。
2. 获取本公司发布锁，复核任务租约、期望 revision 与文件 SHA。
3. 写入完整目标版本切片；使用可安全重复执行的版本写入方法，确保必要的持久化和查询可见性条件满足后，才发布账本。
4. 在 SQLite 单文档事务中更新 active SHA/revision 和 chunks 清单。账本成为已发布版本的依据。
5. 仅清理该路径不再 active 的版本；任务 done 必须晚于规定的完成条件。清理失败与发布失败要区分，重试已发布任务不重复 embedding。

读侧必须严格要求账本存在且 SHA 匹配；账本读取失败走明确降级。读侧对三路召回与 active 清单读取采用一致的锁/快照边界，写侧的插入、激活与清理不能穿插其中。embedding 网络调用不占用发布锁。若单文档写入锁太长，应先限制单文档块数，再讨论更复杂的版本发布机制。

还要核对原文版本：[retrieval.py:254](../src/wen_ai_workspace/knowledge/retrieval.py:254) 当前按旧向量的行号读取当前镜像，并在第 264 行重新读取文件计算 SHA。更新等待期间可能出现“旧切片排序、新正文引用”。应复用一次 raw 读取，比较 `sha256(raw) == hit.doc_sha` 后再生成摘要和行号；不匹配时丢弃并按已定义策略降级，不能把新原文 SHA 贴给旧命中。

上述协议提供可重试的应用层发布，不应在说明里宣称 SQLite 事务能原子覆盖 Milvus。故障注入测试必须覆盖写入前、部分写入、账本提交前后、清理前后和任务确认之前。

### 5. 队列可访问不代表向量账本也可访问

账本当前固定在 `KB_STATE/vectors-meta.sqlite3`，不是 `KB_STATE/vectors/` 内，见 [vectors.py:39](../src/wen_ai_workspace/knowledge/vectors.py:39)。原权限问题并不会因为只新增共享任务库就自动解决。`_meta_db()` 还是会建表的可写连接，不能作为 exporter 的只读比较接口。

建议：

- 队列使用独立配置 `KB_INDEX_TASK_DB`，例如 `/var/lib/kb-mcp-status/indexing/index-tasks.sqlite3`。
- 为向量账本增加独立配置 `KB_VECTOR_META_DB`，或提供由唯一 writer 发布的只读摘要；不要通过移动整个 `KB_STATE` 或放开 vectors 目录解决权限。
- 如直接共享账本，exporter 必须用真正的只读连接；账本不存在、首次初始化、损坏、无权限应分别处理。只有确认未初始化时才能按空账本处理；未知错误必须失败。
- 明确初始化与旧账本迁移步骤，不在普通只读 status 命令中创建数据库或运行 schema 迁移。
- SQLite WAL 的主文件、`-wal`、`-shm` 以及父目录都要满足双方实际访问需求，不能只 chmod 主文件。

[bootstrap-root.sh:97](../ops/linux/legacy/bootstrap-root.sh:97) 将 status 目录设为 agentops:kb-mcp、2750，默认并未给 kb-mcp 目录写权限；export 的用户级 unit 又使用 UMask=0027。[kb-mcp.service:18](../ops/linux/kb-mcp.service:18) 使用 `UMask=0077`、`ProtectSystem=strict`，ReadWritePaths 也没有 status 目录。因此需要在专用 indexing 子目录上设置双方权限、精确可写路径、共享组或默认 ACL，并验证由两个用户分别首次创建、关闭、重开 WAL 的情况。仅设置 setgid 不会自动修正 0077/0027 创建文件的跨用户权限。

### 6. 重试状态机与租约还不完整

原领取条件只匹配 `pending`；如果失败后写 `failed`，即使 next_run_at 到期，也不会再被领取。

建议明确状态转移：`pending → running → done`；可重试失败为 `running → failed`，到期维护阶段把 `failed → pending`，之后原子领取；达到上限进入 `dead`。或者把可重试失败直接放回 pending 并保存 last_error，但二者只能选择一种确定语义。

同时补充：

- 用短事务的条件 UPDATE 配合 RETURNING，或 BEGIN IMMEDIATE 内的选择与条件更新；检查影响行数，不能先查后无条件更新。仅有 UPDATE 的 WHERE 条件，还需要定义如何一次只领一条以及公平顺序。
- attempts 在成功领取时增加，max_attempts 包含首试还是仅重试要写清；建议包含首试，且必须大于 0。
- 指数退避增加上限和抖动；人工重试 dead 是显式操作，不能每分钟导出就重置失败次数。
- 10 分钟应为租约失效阈值，配合心跳更新；大文档的处理确实可能超过 10 分钟，不能仅按最初 locked_at 判断崩溃。
- 每次领取使用唯一 claim token，续租、失败、完成均检查 token，防止旧任务回写覆盖新租约。原 locked_by 如果只是固定 worker 名或 PID，不足以区分领取代次。
- 回收 running 时尊重 attempts 上限，清空旧锁信息；防止反复崩溃无限回收。
- 所有时间持久化用统一 UTC 时间基准，耗时测量使用单调时钟。测试通过注入时钟推进，不真实等待 10 分钟。

### 7. SIGTERM 与资源上限必须落到生命周期

方案 (a) 由 Uvicorn 管理主线程信号，消费者通过 lifespan 的停止事件退出，不应在工作线程里安装信号处理器。停机后不再领取，当前任务完成或按超时规则交回，再关闭 Milvus。消费者不能使用现有的 daemon 临时线程退出方式。

需要配置单任务最大执行时间、embedding 请求超时、租约心跳以及 systemd TimeoutStopSec 的关系；否则 systemd 可能在“做完当前任务”之前强制终止。强制终止仍要能通过租约和幂等执行恢复。

当前 embedding 虽然每批 10 条请求，但 `index_document()` 仍一次为整篇构建 rows 并收集全部向量，`VectorStore` 还缓存已打开的公司 client。服务器总内存 1.6G 不等于服务可用 1.6G：[kb-mcp.service:31](../ops/linux/kb-mcp.service:31) 的仓库配置为 MemoryMax=512M，实际运行配置本次未核查。

应提供批大小、速率、最大文档/块数、重试等待、客户端/collection 驻留边界，并为在线查询保留资源。首次为个人项目建立 collection 可以逐文档 bootstrap；这与删除已有索引后全量重建不同。

### 8. 空目录、空 collection、不可用状态必须分开

`exists()` 只检查 index.db 路径存在；`available()` 只要 client 打开成功就返回 True，可能在没有 collection 时创建空库；`maybe_reindex()` 又用 exists 判断是否允许消费脏标记。

证据：[vectors.py:190](../src/wen_ai_workspace/knowledge/vectors.py:190)、[vectors.py:202](../src/wen_ai_workspace/knowledge/vectors.py:202)、[vectors.py:343](../src/wen_ai_workspace/knowledge/vectors.py:343)。

Milvus Lite 3.x 的正常数据库就是目录，因此不能改成 `index.db.is_file()`。应由唯一 owner 查询别名/collection 是否存在、schema/维度是否兼容、是否已加载，再标识 ready、uninitialized、unavailable、needs_migration。

CLI 的入队与 status 不打开 Milvus，只读取共享状态。首次建库由消费者显式 ensure_collection，使用公司检索配置中的 BM25 参数，不能取决于检索是否发生。还需检查本公司的 embedding 配置和固定版本的 vectors 依赖；缺少配置时明确记录失败，不能借用其他公司的配置或标记为完成。若账本仍在但实际 collection 丢失，不能仅凭 SHA 相同报告已同步；至少应显式报出不一致并阻止假成功。

### 9. 多公司账本主键与跳过文档也要覆盖

当前 chunks 的主键只有 chunk_id，而 chunk_id 由 path、doc_sha 和起始行生成，没有 company。两家公司恰好同路径同内容会产生相同 ID，在共享 chunks 账本里冲突，虽然 Milvus collection 是分公司的。

证据：[vectors.py:53](../src/wen_ai_workspace/knowledge/vectors.py:53)、[vectors.py:493](../src/wen_ai_workspace/knowledge/vectors.py:493)。建议账本采用 `(company, chunk_id)` 主键，并纳入迁移与测试。

另外，`zero_chunks`、`sensitive_only` 目前存入 skipped 表，未保留源 SHA。按 docs 账本直接比较，它们会反复表现为“未索引”。需要保存已处理 SHA 和明确 outcome，避免每轮重新排队；从正常文档变成这些内容时，要撤回旧 active 版本并清理旧切片，不能继续显示旧知识。日志只记录安全原因码和数量。

### 10. 导出必须产生完整、可重试的期望清单

已经核对的当前行为：

- [export.py:81](../src/wen_ai_workspace/knowledge/export.py:81) 有每公司 bridge.lock；[export.py:255](../src/wen_ai_workspace/knowledge/export.py:255) 在外层还持有同步器的仓库锁。应复用这些边界，而不是另造相互不协调的导出锁。
- [export.py:164](../src/wen_ai_workspace/knowledge/export.py:164) 遍历并逐文件原子替换镜像，未先比较旧 SHA；每个成功复制的文档都会计入 copied。因此 copied 是成功导出数量，不是变更数量，也没有整个目录树的原子快照。
- [export.py:188](../src/wen_ai_workspace/knowledge/export.py:188) 已经在扫描不完整或读取失败时禁止删除旧镜像；这项保护应保留并扩展到 delete 任务，不能在新差异比较中绕过。
- [export.py:199](../src/wen_ai_workspace/knowledge/export.py:199) 将 complete 写入状态并返回；[export.py:258](../src/wen_ai_workspace/knowledge/export.py:258) 的 main 没有检查该返回值，还在 mark_dirty 外层直接 `except Exception: pass`。只修改 mark_dirty 的内部 warning 不够。
- [bootstrap-root.sh:105](../ops/linux/legacy/bootstrap-root.sh:105) 定义的是 agentops 的 systemd 用户级 oneshot 服务，两个 ExecStart 依次运行 status_snapshot 和 export_library。发布包装由 [build_release.py:18](../scripts/build_release.py:18) 生成，并使用 runpy 执行 export 模块，不吞掉模块异常。以上是仓库定义，未核查线上有效配置。

入队错误返回非 0 是必要条件：应移除原调用点吞错，确保 CLI 异常/退出码传到该用户级 unit，并决定多公司中一家公司失败时是否继续处理其他公司、最终如何汇总非 0。库函数 run 是否保留 incomplete 报告返回值，与 CLI 如何将不完整状态映射成失败，需要分开定义；不能继续把不完整导出视为完整同步。

还要保证下一次导出即使镜像 bytes 没变化，也会重试比较和入队。新代码不能把 copied 当变更数，不能只在本轮检测到镜像变化时补任务。

导出、镜像文件树和 SQLite 任务库之间没有共同事务。应在完整导出后构建经过检索可见性筛选的清单，事务性写入本轮期望状态和任务；导出中断、读取失败、扫描截断不能解释成文档删除。已更新镜像但队列未提交时，下一轮必须自动补上。library 状态已经先写出的情况下，还必须明确记录入队失败，不能留下只有 exported 成功的整体健康信号。

镜像导出当前使用未限制 allowed_projects 的 Knowledge，company_info 主要参与入库审核逻辑，并不等于输出的每篇 Markdown 都可检索。任务的可见集合应沿用登记公司/项目规则，排除待审资料、运行元数据和不应检索的目录；不要为了索引过滤而破坏审核系统仍需要的镜像内容。消费者使用公司完整登记范围，不继承触发某次检索的个人 scope。`Knowledge._notes()` 默认有 2000 个条目的预算，且通过 scan_state 标记 incomplete，见 [core.py:157](../src/wen_ai_workspace/knowledge/core.py:157)。不应在忽略 incomplete 的情况下执行“账本减去扫描集合”的删除对账。

现有 [test_export.py:51](../tests/test_export.py:51) 已覆盖读取错误时保留旧镜像，应继续通过；还需新增 CLI/子进程返回码测试，因为仅测试 run 抛错不能证明 systemd 入口最终得到非 0。

## 二、建议的修订版实施边界

| 部分 | 建议职责 | 必须避免 |
| --- | --- | --- |
| index_tasks.py | 任务库、期望 revision、原子领取、续租、重试、状态与 CLI | 导入 server 或打开 Milvus 的命令副作用 |
| export.py | 导出完整镜像清单，按账本/期望状态入队，失败传播 | 仅 warning、仅在 copied>0 时补任务、将扫描错误当删除 |
| index_worker.py | lifespan 内常驻循环，单任务执行与安全退出 | 独立进程打开 index.db、每任务调用整库 index_pass |
| vectors.py | 集合状态、单文档版本准备/发布/清理、删除与账本接口 | 先删旧再 embedding、按路径误删新版本、错误被当成空库 |
| retrieval.py | 移除请求触发索引，严格 active 过滤、读写一致性、原文 SHA 校验 | 放行无账本的部分切片、旧行号配新原文 |
| server.py / bridge.py | 生命周期组合、恰好一个消费者、关闭顺序 | 仅配置 socket 时才启动索引、import 时启动线程 |
| admin.py | 所有索引管理进入唯一 writer 边界 | 后台任务与人工 build/reconcile 并行写 |
| systemd drop-in | 共享目录可写、消费者开关/轮询、停止超时 | 增加第二个 Milvus owner |
| operations.md / tests | 初始化、迁移、补数、观测、回滚与故障注入 | 把假实现测试当成真实 Milvus 验收 |

队列表还应补充状态/操作 CHECK、NOT NULL、attempts 范围、`(status, next_run_at, id)` 等领取索引，以及 schema version。所有连接配置 busy_timeout，明确 WAL checkpoint 和历史 done 保留期限。队列需明确已提交任务的持久性要求；不能仅开启 WAL 就宣称具备完整掉电保障。

## 三、补数与可观测性的修订

`enqueue-missing` 应支持 `--dry-run`，输出按公司隔离的路径、操作、原因和数量；第二次执行输出新增任务 0。差异计算复用 exporter 的可见性和 SHA 口径，不额外打开 Milvus，也不自动运行重建。

本次用户提供的预期补数路径为：

- `项目/TMC3.0/需求规格/Net8接口登录鉴权补齐-20261111.md`
- `项目/TMC3.0/故障案例/tmcapi-net8-迁移prod行为差分修复.md`
- `项目/TMC3.0/故障案例/INV-20261124-Net8-WebApi全量功能一致性差分.md`

这三篇是此次期望补数集合，不应写成“线上一定只差 3 篇”的程序断言。本次未访问服务器运行环境，无法确认该集合是否仍是当前完整差异。正确验收应是 dry-run 清单与预期核对一致；出现额外差异时展示原因，而不是强行裁剪成三篇。

status 至少输出：

- company 维度及全局的 pending/running/done/failed/dead 数。
- 最老 pending 的总等待时长、已经到期的最老任务等待时长；不要将退避中的任务误报为卡死。
- running 的 worker、租约年龄/心跳、attempts；消费者最近轮询与成功时间。
- 最近失败的安全原因摘要、下次重试时间和 dead 数量。
- 已导出、已入队、已发布索引是不同阶段；不能将“入队成功”显示成“已进入向量库”。

对账可以暂不自动修复，但接口应定义输入、只读 dry-run 结果和 owner 边界，至少区分镜像与期望状态、期望状态与账本、账本与实际向量三类差异。现有 `reconcile()` 会删除 extra，不能当作无副作用的状态查询。

## 四、测试补充与本次实际验证

原计划中的六项应保留，并补充以下场景：

| 场景 | 核心断言 |
| --- | --- |
| A→B→A、删除后同 SHA 重建、重复删除 | 合法的新 revision 不被历史唯一约束吞掉 |
| 旧 upsert/delete 延迟执行 | 不覆盖或删除较新期望版本 |
| 两个连接/进程同时领取 | 一个 task 只有一个有效 claim；生产 Milvus 仍仅一个 owner |
| failed 到期与 dead 上限 | 确实能再次领取，次数包含首试，人工重试明确 |
| 活跃长任务与过期租约 | 有心跳的不回收；旧 token 不能续租或 ack |
| embedding 失败、数量/维度错误、部分插入失败 | 旧 active 向量不丢失，新版本不部分发布；按原文版本策略返回或降级 |
| 账本提交后、任务 done 前崩溃 | 再次消费收敛，不重复生成或误删 active 切片 |
| 三路检索期间发生发布 | 不混用版本；缺账本切片不会放行 |
| 原文先于索引变化 | 不把旧切片行号、匹配理由和新正文拼成一个命中 |
| delete 完成、重复 delete、旧 delete 遇到新建 | 向量与账本正确清理，重试幂等，新版本保留 |
| 空库目录、无 collection、账本残留 | 首次创建正常；不存在与损坏不混淆 |
| 两公司同路径同内容 | 任务与 chunks 账本均不串扰、不主键冲突 |
| zero_chunks/sensitive_only | 不反复排队，旧知识撤回，摘要无敏感内容 |
| 镜像完成后入队失败 | export 非 0，下一轮无文件变化仍补入队 |
| 扫描不完整、文件读取失败 | 不产生错误 delete，不上报整体成功 |
| lifespan 启停与 SIGTERM | 无查询仍消费；停止后不再领取，当前任务安全收尾 |

测试应使用临时 SQLite、假 embedding 和假 VectorStore，禁止真实模型与真实 Milvus 连接。故障注入用于证明应用协议，不能证明真实引擎的文件锁、持久化、查询可见性或 Linux 内存上限。

**本次实际执行的是审核实验，没有运行新功能 pytest，也没有声称现有相关测试全部通过：**

- 内存 SQLite 按原定唯一键依次插入 A、B、A，新增行数为 `1、1、0`，复现历史去重漏掉恢复版本。
- 执行当前 fresh 过滤表达式，账本缺项时结果为 True；改用严格匹配时为 False。
- failed 行 next_run_at 已到期，只查 pending 的领取条件仍返回 0 行。
- 共享 chunks 表按当前主键插入两家公司相同 chunk_id，产生 IntegrityError。

另需注意本机为 Windows：[tests/conftest.py:51](../tests/conftest.py:51) 对 fcntl 等提供占位实现，且默认忽略 export、kb、admin 等 POSIX 相关测试；[test_retrieval_bridge.py:17](../tests/test_retrieval_bridge.py:17) 整模块在非 POSIX 下跳过。未来实施时，“pytest 绿色”必须报告跳过项；完整运行时验收需要本地 Linux/WSL 环境，仍使用 fake Milvus/embedding，不借生产验证。

## 五、部署材料应如何修改（仅说明，不执行）

采用方案 (a) 后，部署材料应包含：

1. `kb-mcp` 的 drop-in，配置消费者开关、10 秒轮询、队列/账本路径、精确 ReadWritePaths、共享权限策略及 TimeoutStopSec。
2. 由两个用户共享的专用 indexing 子目录权限命令，覆盖 WAL/SHM；不要给其他服务开放整个 KB_STATE。
3. 有版本号的本地数据库初始化/迁移命令；旧 chunks 复合主键和账本路径变更需有迁移前检查。
4. 更新代码及依赖的既有流程，明确只启动一个 owner；不启用独立 Milvus writer 服务。
5. 补数 dry-run、核对清单、入队、status 和最终 SHA/检索验收命令。
6. 回滚时停消费者、保留队列及期望状态、恢复兼容代码和配置；不要依赖恢复旧脏标记机制解决原权限问题。

建议上线顺序为：暂停导出调度并等待当前导出结束；让 owner 优雅停止；备份镜像、SQLite 一致性快照和关闭状态下的 Milvus 数据目录；设置权限并迁移；启动新 owner；执行补数 dry-run 并核对；入队和观察任务收敛；恢复导出调度。不得用在线普通复制单个 SQLite 主文件代替一致性备份，也不得在 Milvus 仍打开时将普通目录复制宣称为一致性备份。

回滚优先只回退应用与消费者配置、保留已成功发布的增量数据和队列。若需要恢复数据库，必须在 owner 停止后按一致备份恢复 Milvus 与账本，并重新按当前镜像计算差异；回滚代码不应默默丢弃未完成任务。旧版本若完全不识别新队列，应明确索引会暂时停止更新。

实际运行配置、安装路径、timer/service 名称、权限命令和 CLI 参数要在实施后按真实产物写入 operations.md。本说明不是已可执行的上线手册，尚未创建 index_tasks/index_worker 模块、systemd 单元或迁移工具。

## 六、本次文件与验证边界

本次仅新增 `docs/index-tasks-plan-review.md`，记录审核结论、代码证据、修订建议、测试矩阵与部署边界。业务代码、现有部署材料及工作区原有未跟踪文件均未修改；未提交、未推送、未部署。

知识库定位已使用脱敏 origin；当前授权公司返回本仓库项目 unknown，未猜测为 TMC3.0，也未访问其他公司。共享知识原文 `共享知识/开发规范/数据库通用规范.md:33–36` 仅作为迁移、回滚与日志约束的参考；本方案的具体结论来自本地代码与上述实验。当前没有适用项目历史案例被核实；这不代表没有历史知识。遵守本次不修改服务器的要求，没有发起知识入库或保存。
