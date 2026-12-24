# DevPilot

DevPilot 是一个自托管的多租户知识库、数字员工与 Coding Agent 控制面。它不是把大模型直接接到仓库和生产系统上，而是把知识沉淀、项目上下文、工具执行、人工审核、自动交付和经验回放连成一条可审计闭环。

## 它解决什么问题

1. **经验做完就散，知识库靠人手工整理。** AI 排查过一次的问题、完成过的研发任务和 review 结论，往往留在聊天记录里；下次换人、换会话又从头开始。DevPilot 把执行证据、知识草稿和长期记忆候选纳入审核链，而不是让模型直接改正式知识库。
2. **AI 不理解项目上下文和历史决策。** 通用问答只能看到当前 prompt，不知道项目定位、边界、仓库结构、已完成需求和已经被接受的工程经验。DevPilot 用项目画像、需求 revision、分层 memory 和来源投影，把“当前任务发生了什么”和“长期应该记住什么”分开。
3. **过去的经验不能被可靠复用。** 故障号、表名、类名、错误码在普通语义向量里很容易被相似文本淹没。DevPilot 用 dense + BM25 + 标识符 BM25 混合检索，并把检索结果、引用和已接受记忆变成可追溯上下文。
4. **AI 会说但不会安全做事。** 直接给 Agent 仓库、SSH Key 和 shell，相当于交出生产系统钥匙。DevPilot 把工具调用放进 Tool Gateway、独立工作区、非 root 容器、资源/时间预算和审批边界中，外部副作用由控制面收口。
5. **执行结果无法形成闭环。** 很多 Agent 系统跑完只剩一段回答，无法知道做过什么、为什么失败、哪些经验值得保留。DevPilot 把 events、artifacts、checkpoint、QA、PR 状态、画像变更和 memory 候选串成统一运行证据，执行结果可以再次进入知识和记忆审核链。
6. **自动改代码不等于能交付。** 生成补丁只是开始，还需要验收、保护路径检查、推送、PR、合并状态回填和归档验证。DevPilot 把交付建模为 durable 状态机，不把“模型说完成”当成事实。
7. **演示能力不该要求真实账号。** 想给客户或社区展示多租户问答和数字员工归档，又不能开放真实公司数据、正式账号、无限制模型额度或任何写操作。

## 它能做到什么效果

- **自动整理和更新知识**：AI 生成的知识先成为草稿或收件箱提交，经版本绑定审核后进入正式镜像库和索引；既能自动整理，又不会让未验证内容污染知识库。
- **理解项目上下文和历史决策**：项目地图维护项目定位、能力边界和项目关系；需求归属和产品规格会读取已确认画像与仓库摘要，研发执行再叠加当前 revision 与人工接受的 memory。
- **从过去经验中寻找解决方案**：故障和设计知识通过混合检索命中精确标识符；已完成研发任务会被提炼成 episodic/semantic/procedural memory 候选，人工接受后才注入后续执行。
- **调用工具完成实际任务**：研发 Agent 可以在隔离容器中读写代码、运行受白名单约束的命令、接受工具审批、产生 artifacts，并在 checkpoint/lease/fencing 保护下恢复长任务。
- **把执行结果反馈到知识库**：任务证据、人工反馈、QA 结果和 PR 归档结果会形成知识草稿、画像变更建议或记忆候选，经审核后进入下一轮项目上下文，形成经验闭环。
- **完成受控交付而不是只生成 diff**：研发结果经过独立 QA、保护路径检查、人工交付审批、幂等 PR 创建/跟踪、webhook/polling 回填和 Git 祖先验证后，需求才会自动归档。
- **可观察、可恢复、可审计**：Run Explorer、事件流、产物、checkpoint、工具审计和 Runtime 状态机让操作者能看到 Agent 做到哪一步、为什么暂停、能否安全继续。
- **为多 Agent 打基础**：复杂需求已能由 Planner 生成经验证的子任务 DAG，并按拓扑顺序串行降低执行；并行写入范围、真实变更路径检查和 durable merge arbitration 已建立，真正并行派发会在这些边界内开放。

## 它怎么解决

1. **用受控写入链沉淀经验。** `kb_preview_save` 不写入知识库，返回规范化内容、diff、相关候选和 15 分钟预览回执；提交必须与预览内容 hash 一致。`kb_confirm_save` 优先走客户端原生确认；客户端不支持时服务端返回 `confirmation_required`，调用方必须在聊天中取得明确同意，回执本身不被当作真人同意证明。无论经 `kb_save` 还是 `kb_propose_update`，新建和修改建议都只作为提交进入公司收件箱。`knowledge/reviews.py` 做版本绑定审核，`knowledge/export.py` 把已审核决定应用到源库、导出镜像，并由 `index_tasks.apply_manifest()` 事务性写入 `expected_state`/`index_tasks`。因此 AI 生成的内容最多成为待审稿，不能跳过审核和导出链直接进入正式知识库或 Git。
2. **用公司/项目/收件箱/进程四层隔离数据。** 公司与收件箱落在独立目录，项目由固定路径和登记 allowlist 限定：`Tenants.scope()` 先绑定公司再构造该公司镜像根，`Knowledge.visible()` 按登记项目和受控共享知识口径放行，`Tenants.incoming()` 使用独立收件箱；`knowledge/bridge.py` 让 AI worker 只能通过带 peer UID 校验的 Unix socket 请求检索，Milvus 由后端进程独占写入。
3. **为精确标识符补足向量检索。** `knowledge/vectors.py` 同时维护 dense 向量、正文 BM25 稀疏向量和由 `ident_tokens()` 预分词的标识符 BM25 稀疏向量；`knowledge/retrieval.py` 的 `_rrf_merge()` 在 Python 侧做带路归因的 RRF 融合，dense-only 命中受 `dense_min_similarity` 下限约束，`score_kind` 防止 rerank 分与 RRF 分混用量纲。混合检索不可用时降级到查询时懒构建、增量刷新的 SQLite FTS5。
4. **把 Coding Agent 放进一次性工作区和零特权容器。** `WorkspaceManager` 对每个任务独立 clone，拒绝 Git worktree，重写本地 config、将 hooksPath 指向空目录，且不继承宿主机凭据；`TaskContainer`/`DockerHost` 使用显式非 root、`cap-drop=ALL`、`no-new-privileges`、受限网络和受控挂载。RD 队列用并发额度背压，执行空转、CLI 会话和容器命令 deadline 使用 `time.monotonic()`，lease+fencing 防止并发写；停止必须经 `stop_and_confirm()` 等待并 inspect 确认，未确认前不释放 lease。`_WireTap` 将有界 JSONL 字节流审计与 checkpoint、白名单 artifacts 一起用于续作和事后核查。
5. **把执行经验分层，而不是把聊天记录直接当长期记忆。** 研发执行 prompt 区分 episodic、semantic 和 procedural memory，并保留来源与独立预算；后台整理器只生成 pending 候选，人工接受后才注入后续任务，拒绝或撤销都不会改写历史证据。这样系统既能从经验中学习，又不会把一次偶然对话放大成永久事实。
6. **把需求交付建模为可恢复状态机。** 需求先经产品负责人澄清和规格确认，再生成执行计划与工单；研发任务有节点、checkpoint、QA、delivery、PR reconciliation 和 merge verification。webhook/polling 只是触发器，真正归档必须证明交付 SHA 已进入目标分支。
7. **把多 Agent 拆开成可验证合同。** Planner 只能提出子任务 DAG，控制面校验依赖、验收覆盖、保护路径和并行写入边界；当前先按拓扑顺序串行执行，合并侧用真实 Git diff 验证 write_scope，成功后 pin durable integration commit。这样并行能力是在 merge arbitration 之内开放，而不是让多个 Agent 无约束同时写仓库。
8. **把演示做成默认关闭的 guest 模式。** `DEMO_GUEST_MODE` 未启用时 guest 入口不可见；启用后访客也不进 `users` 表，只绑定单一演示公司，白名单开放知识读取和受限聊天。`GuestStore.consume()` 原子执行每日 IP/全局双阀，`DEMO_GUEST_DAILY_TOKEN_LIMIT` 可再加全局限额；RD 演示使用静态归档而不是真实任务账号。

## 系统架构

```mermaid
flowchart LR
    subgraph Clients[客户端入口]
        MCP[MCP / Streamable HTTP]
        Web[Web 管理台与问答界面]
        AgentCLI[AI Agent CLI]
    end

    subgraph Edge[服务边界]
        Caddy[Caddy TLS / 反向代理]
        Auth[账号、Session、Bearer Key\nadmin / owner / viewer / guest*]
        Gate[公司授权与项目 allowlist\nTenants.scope + Knowledge]
    end

    subgraph Knowledge[受控知识平面]
        Inbox[MCP 收件箱\n预览回执 / 审核队列]
        Export[agentops export\n事务性 expected_state + index_tasks]
        Mirror[(公司镜像库\n按公司物理分目录)]
        Indexer[devpilot 后端进程内 index worker\nMilvus 单进程写入]
        Vector[(Milvus Lite\ndense + BM25 + identifier)]
        FTS[(SQLite FTS5\n懒构建降级)]
    end

    subgraph AI[问答运行时]
        Jobs[AI Jobs 有界队列\n背压 / 有界历史]
        Worker[AI worker\nUnix socket 内网检索]
        RRF[Python 侧归因 RRF\nscore_kind 量纲分流]
        LLM[外部模型 API]
    end

    subgraph RD[Coding Agent 运行时]
        RDAPI[RD 编排 API]
        Lease[worker lease + fencing]
        Clone[clone-per-task\n拒绝 worktree / 空 hooks / 不继承凭据]
        Docker[零特权 Docker 沙箱\n非 root / 受控 bind]
        WireTap[_WireTap JSONL 审计\n断点续作 / artifacts]
    end

    Clients --> Caddy --> Auth --> Gate
    MCP --> Gate --> Inbox --> Export --> Mirror --> Indexer
    Indexer --> Vector
    Mirror --> FTS
    Web --> Jobs --> Worker
    Worker --> Gate
    Worker --> RRF --> LLM
    Vector --> RRF
    FTS --> RRF
    Web --> RDAPI --> Lease --> Clone --> Docker --> WireTap
```

`* guest 仅演示模式可选，默认关闭；不进入 users 表，且严格绑定单一公司。`

## 核心工程决策

### 多租户受控 RAG

- **公司边界先行**：`Tenants.scope()` 先解析 Key/账号绑定的公司，再按公司构造独立镜像根；公司不明确或 Key 不匹配时直接拒绝，不存在跨公司 fallback 或通配检索。
- **项目 allowlist**：`Knowledge.visible()` 只放行 `00-知识库首页.md`、受控 `共享知识/` 和已登记的 `项目/<项目>/`；写入路径还必须在 `Tenants.document_kind()` 的固定 schema 内。
- **三路召回**：Milvus 同时保存 Bailian `text-embedding-v4` dense 向量、Jieba/BM25 正文稀疏向量和由 `ident_tokens()` 预分词的标识符 BM25 稀疏向量。
- **Python 侧归因 RRF**：三路召回在 Python 侧融合，保留每条结果的来源路归因；dense-only 结果应用 `dense_min_similarity` 下限，避免低质量向量结果挤掉精确标识符命中。
- **`score_kind` 量纲分流**：rerank 分数与 RRF 分数不混排、不直接比较；低置信度判断只看同一量纲内的统计信号。
- **新鲜度与降级**：chunk 元数据记录 `doc_sha` 和已发布 `chunk_id`，读取时丢弃过期命中；向量索引不可用或尚未覆盖时，查询时增量维护的 SQLite FTS5 提供中文单字/二字与 camel/snake/ASCII 标识符召回。
- **知识写入必经审核**：预览回执只校验内容一致性，不代表用户同意；正式修改需要版本绑定审核，export 事务性写入期望状态和索引任务，索引消费者按 revision/manifest 幂等执行。

### Coding Agent 安全沙箱

- **clone-per-task**：每个任务独立 clone，拒绝 worktree；本地 Git config 被重写为最小内容，hooksPath 指向空目录，环境不继承宿主机 Git 凭据，且移除 origin，避免任务间写穿和凭据泄漏。
- **零特权容器**：DockerHost 不暴露 shell，不做隐式 root；容器显式非 root，`cap-drop=ALL`、`no-new-privileges`，禁止调用方传入 privileged、host/default network、设备和任意 volume 参数；挂载必须由策略校验，attached CLI 只允许任务专用根内的独立 session，以及只读 `.git`、CA、临时凭据等白名单挂载。
- **容器即隔离边界**：在受限容器内 `bwrap`/user namespace 经常不可用，因此 Codex CLI 固定使用 `--sandbox danger-full-access`；安全边界由容器、挂载和网络策略承担，而不是依赖容器内再次套娃隔离。
- **有界队列与超时/恢复**：AI 队列限制全局待处理、单用户待处理、提交频率和历史总量；RD 队列按公司和员工并发额度提供背压。执行空转、CLI 会话和容器命令的本地 deadline 使用 `time.monotonic()`，避免系统时间回拨影响超时；持久化 lease 用 fencing token 与 quarantine/recover 协议防止过期 worker 再写。
- **`AttachedContainer.stop_and_confirm`**：先执行 checkpoint-before-stop，再 stop、wait、inspect；不能确认保存现场和退出前，worker 继续持有 lease，防止两个 worker 同时写同一任务。
- **`_WireTap` 审计**：CLI transport 字节流写入有界 JSONL trace（32 MiB 截断），配合 checkpoint 与 artifact 白名单支持断点续作和事后审计。
- **Agent Runtime 关键机制**：共享运行时契约、checkpoint/recovery contract 与有界工具调用的实现及验证证据集中记录在 [docs/agent-runtime.md](docs/agent-runtime.md)。
- **CI 评测质量门禁**：确定性 smoke 用合成夹具验证检索、工具白名单、有界循环和引用校验，设计边界记录在 [docs/evaluation-quality-gate.md](docs/evaluation-quality-gate.md)。
- **PR 自动化闭环**：PR 创建被建模为 durable integration state/outbox，平台适配器必须幂等 create-or-reuse；设计边界记录在 [docs/pull-request-automation.md](docs/pull-request-automation.md)。

## 仓库结构

```text
src/devpilot/          Python 服务源码
  api/                 MCP、Web Admin、RD HTTP API
  auth/                账号、Session、Bearer Key、公司授权
  knowledge/           知识路径、export、索引、检索、FTS5/Milvus
  ai/                  有界问答任务队列与 worker
  rd/                  Coding Agent 编排、DockerHost、CLI runtime
  web/                 无构建步骤的原生 Web UI
tests/                 pytest 回归测试
scripts/               运维、验证与演示脚本
ops/                   Linux/Windows 部署示例
eval/                  Promptfoo 检索与 Agent 评测
demo_data/             演示知识库语料（演示模式使用）
```

## 本地开发

要求 Python 3.12+。Windows 上部分 POSIX 知识写入测试会按设计跳过；Linux 是完整部署目标。

```bash
python -m venv .venv
# Windows: .venv/Scripts/python.exe -m pip install -e '.[test,dev,vectors]'
# Linux:   .venv/bin/python -m pip install -e '.[test,dev,vectors]'
```

运行检查：

```bash
ruff check .
ruff format --check .
mypy .
sg scan
python scripts/check_repository.py
pytest -q
```

针对本次修改文件做快速门禁时，将文件列表传给同一组工具即可，例如：

```bash
ruff check --fix src/devpilot/config.py
ruff format src/devpilot/config.py
mypy src/devpilot/config.py
sg scan src/devpilot/config.py
```

## 正常模式启动

1. 复制并编辑配置：

   ```bash
   cp .env.example .env
   ```

2. 至少配置：

   - `DEVPILOT_ROOT`：默认公司镜像库根目录；
   - `DEVPILOT_INBOX` / `DEVPILOT_STATE`：收件箱与状态目录；
   - `DEVPILOT_AUTH_FILE`：认证数据库文件；
   - `DEVPILOT_PUBLIC_HOST` 或 `DEVPILOT_PUBLIC_ORIGIN`；
   - `BAILIAN_API_KEY` 等模型/嵌入凭据。

3. 初始化和启动方式参考 `ops/linux/` 中的 systemd 示例。开源默认值均为 example 公司、example 域名和 example Git remote；私有部署必须显式配置自己的公司名、仓库路径与远端。

`KB_*` 环境变量仍作为兼容别名生效；新配置优先使用 `DEVPILOT_*`。进程启动时 `DEVPILOT_FOO` 会映射到内部的 `KB_FOO` 读取路径，便于逐步迁移而不破坏现有部署。

## 访客演示模式与演示知识库

访客模式默认关闭：

```bash
DEMO_GUEST_MODE=true
DEMO_GUEST_DAILY_IP_LIMIT=10
DEMO_GUEST_DAILY_GLOBAL_LIMIT=200
# 可选：DEMO_GUEST_DAILY_TOKEN_LIMIT=0
```

## 平台管理员全权限模式（开发期）

默认职责分离：平台管理员（`role=admin`）只能管理账户、公司与密钥，不能访问任何公司业务数据，业务操作必须使用独立公司账号。单人开发或自托管场景下可显式放开：

```bash
DEVPILOT_ADMIN_FULL_ACCESS=true
```

启用后平台管理员可通过顶栏公司切换器进入任意公司工作区，拥有该公司全部业务权限（含研发任务、技能、知识库）；关闭后立即恢复职责分离。该开关按请求实时读取，重启即生效，生产多租户部署请勿开启。**必须写入所有服务共享的 `devpilot.env`**：web、ai-worker、rd-worker 是独立进程，执行期授权在 worker 内复核，只有部分进程加载开关会导致管理员任务在 worker 侧卡住。

演示语料入库使用幂等脚本：

```bash
python scripts/seed_demo_kb.py --company acme-travel
python scripts/seed_demo_kb.py --company acme-hotel
```

脚本先完整校验源语料，再按公司物理根幂等镜像 Markdown，并用演示清单防止覆盖非演示文件；索引阶段复用知识库向量索引实现，Windows 等不支持 POSIX 知识库运行时的环境可用 `--skip-index` 只验证复制。重复执行会按内容 SHA256 幂等跳过未变化文件。语料分布为：`acme-travel/order-core` 12 篇、`gateway-infra` 10 篇、共享知识 8 篇、`devpilot-arch` 10 篇；`acme-hotel/pms-sync` 8 篇、`settlement` 7 篇，共 55 篇内容文档。

> 访客模式已实现但默认关闭：`DEMO_GUEST_MODE` 未启用时所有 guest 路由返回 404/401，前端入口不出现，现有角色行为完全不变。`DEMO_GUEST_DAILY_TOKEN_LIMIT` 依赖 AI 任务结果中记录的 token 用量，对当日全部访客任务求和后进行全局封顶。

## 评测

`eval/` 使用 Promptfoo 对检索命中、跨租户拒答和 Agent 取证路径做离线评测。先阅读 `eval/README.md`，再按具体配置运行，例如：

```bash
cd eval
npm ci
npx promptfoo eval -c promptfooconfig.retrieval-v3.yaml
```

评测数据中的公司、项目、表名和地址均已中性化；不要把真实生产凭据或原始生产数据加入评测集。

## 安全边界

- 不在仓库保存真实 API Key、Token、SSH 私钥、生产数据或个人信息。
- `scripts/check_repository.py` 会扫描常见私钥、`kbm_` token、云厂商 key、带密码 URL、历史私有标识和部署 IP。
- 安全检查只能降低泄漏概率，不能替代代码审查；提交前仍应检查 `git diff`。
- 发现安全问题时请优先私下联系维护者，不要在公开 issue 中粘贴秘密或生产数据。

## License

MIT，见 [LICENSE](LICENSE)。
