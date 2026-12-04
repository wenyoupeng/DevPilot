# DevPilot

DevPilot 是一个自托管的多租户受控 RAG 知识库与 Coding Agent 沙箱运行时。它解决两类具体的工程问题：让 AI 在正确授权边界内复用已经验证的排障和设计知识；让 AI 执行研发任务时，不把仓库、凭据和知识库写入权直接交出去。

## 它解决什么问题

1. **同样的故障被反复排查。** 团队已经用 AI 助手查过一次线上问题，换个新人或换个会话又从第一条日志开始；排查结论散落在无法检索的聊天记录里，下一次 AI 仍在“重新发明”答案。
2. **通用 RAG 没有公司/项目级隔离。** 把故障库、架构文档直接喂给模型，客户 A 的排障记录可能进入客户 B 的上下文；写入侧如果任何人都能直接改库，未验证甚至错误的答案会以讹传讹。
3. **让 AI 自动改代码近似交出生产仓库钥匙。** 没有独立工作区、最小权限容器和审计轨迹时，任务可能写穿共享 checkout、继承宿主机 Git 凭据；即使点了停止，也无法确认容器和进程真的退出。
4. **排障最依赖的标识符恰恰是传统向量检索的弱项。** `OrderSyncService`、错误码、表名、驼峰类名在语义向量里容易被相似文本淹没；工程排障往往需要精确命中这些 token。
5. **演示能力不该要求真实账号。** 想给客户或社区展示多租户问答和数字员工归档，又不能开放真实公司数据、正式账号、无限制模型额度或任何写操作。

## 它怎么解决

1. **用受控写入链沉淀经验。** `kb_preview_save` 不写入知识库，返回规范化内容、diff、相关候选和 15 分钟预览回执；提交必须与预览内容 hash 一致。`kb_confirm_save` 优先走客户端原生确认；客户端不支持时服务端返回 `confirmation_required`，调用方必须在聊天中取得明确同意，回执本身不被当作真人同意证明。无论经 `kb_save` 还是 `kb_propose_update`，新建和修改建议都只作为提交进入公司收件箱。`knowledge/reviews.py` 做版本绑定审核，`knowledge/export.py` 把已审核决定应用到源库、导出镜像，并由 `index_tasks.apply_manifest()` 事务性写入 `expected_state`/`index_tasks`。因此 AI 生成的内容最多成为待审稿，不能跳过审核和导出链直接进入正式知识库或 Git。
2. **用公司/项目/收件箱/进程四层隔离数据。** 公司与收件箱落在独立目录，项目由固定路径和登记 allowlist 限定：`Tenants.scope()` 先绑定公司再构造该公司镜像根，`Knowledge.visible()` 按登记项目和受控共享知识口径放行，`Tenants.incoming()` 使用独立收件箱；`knowledge/bridge.py` 让 AI worker 只能通过带 peer UID 校验的 Unix socket 请求检索，Milvus 由后端进程独占写入。
3. **为精确标识符补足向量检索。** `knowledge/vectors.py` 同时维护 dense 向量、正文 BM25 稀疏向量和由 `ident_tokens()` 预分词的标识符 BM25 稀疏向量；`knowledge/retrieval.py` 的 `_rrf_merge()` 在 Python 侧做带路归因的 RRF 融合，dense-only 命中受 `dense_min_similarity` 下限约束，`score_kind` 防止 rerank 分与 RRF 分混用量纲。混合检索不可用时降级到查询时懒构建、增量刷新的 SQLite FTS5。
4. **把 Coding Agent 放进一次性工作区和零特权容器。** `WorkspaceManager` 对每个任务独立 clone，拒绝 Git worktree，重写本地 config、将 hooksPath 指向空目录，且不继承宿主机凭据；`TaskContainer`/`DockerHost` 使用显式非 root、`cap-drop=ALL`、`no-new-privileges`、受限网络和受控挂载。RD 队列用并发额度背压，执行空转、CLI 会话和容器命令 deadline 使用 `time.monotonic()`，lease+fencing 防止并发写；停止必须经 `stop_and_confirm()` 等待并 inspect 确认，未确认前不释放 lease。`_WireTap` 将有界 JSONL 字节流审计与 checkpoint、白名单 artifacts 一起用于续作和事后核查。
5. **把演示做成默认关闭的 guest 模式。** `DEMO_GUEST_MODE` 未启用时 guest 入口不可见；启用后访客也不进 `users` 表，只绑定单一演示公司，白名单开放知识读取和受限聊天。`GuestStore.consume()` 原子执行每日 IP/全局双阀，`DEMO_GUEST_DAILY_TOKEN_LIMIT` 可再加全局限额；RD 演示使用静态归档而不是真实任务账号。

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
