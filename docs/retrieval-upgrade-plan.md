# 检索升级实施方案（生产级混合检索）

本文是交给执行者（人或 AI）的**定稿实施说明**。所有决策已由项目所有者确认，执行时不得擅自更改；确需偏离时先停下说明原因并征得同意。

## 0. 执行者必读约束

- 遵守仓库根目录 `AGENTS.md`：Git 提交标题与正文用中文；不重写已发布历史。
- 遵守 `docs/operations.md` 的发布流程：`python scripts/build_release.py` → 上传 `.release` 到 `/opt/agent-kb/workspace-release/` → 执行 `.release/root-command.txt`；服务器源码仓库 `/opt/agent-kb/wen-ai-workspace` 先 `git pull --ff-only`。服务器连接 `ssh aliyun`。
- 完整测试只能在 Linux 运行（依赖 `fcntl`）。本机是 Windows，没有 WSL；在服务器临时目录或 `scripts/preview.py` 环回预览中验证，**不得在生产数据或生产账号上做实验**。
- 生产数据库只允许 `mode=ro` 只读查询；任何写生产数据前先用 SQLite backup API 备份到 `/var/backups/`。
- 新增依赖：固定精确版本，选发布超过 7 天的版本；修改 `pyproject.toml` 并确认服务器 venv `/opt/kb-mcp/venv` 安装方式（发布包是源码白名单，依赖需单独安装，安装前征得所有者同意）。
- 密钥（百炼 API Key）只通过平台网页录入，按公司 Fernet 加密存储，复用 DeepSeek/智谱的现有机制；不得出现在代码、日志、提交、聊天中。
- 前端改动遵循 `DESIGN.md`、`PRODUCT.md`（原生 JS/CSS、无构建、中文、键盘可达、`prefers-reduced-motion`）。
- 每个阶段结束：跑相关测试 → 离线评测出前后数字 → 提交 → 发布 → 在 `docs/verification.md` 追加真实验证记录（只写实测事实）。
- 新增或删除受版本控制文件后运行 `python scripts/document_tree.py` 重新生成 `docs/directory-guide.md`，并运行 `python scripts/check_repository.py`。

## 1. 背景与现状（2026-11-09 实测）

### 1.1 当前检索实现

`src/wen_ai_workspace/knowledge/search.py`：

1. 每次查询时遍历全部 Markdown，按 SHA256 增量刷新每公司一个 SQLite（`KB_STATE/search-<hash>.sqlite3`）。
2. `tokens()`：中文切成单字＋相邻二字词；英文整词小写＋驼峰拆分。
3. FTS5 表 `terms(path UNINDEXED,title,body)` 存空格拼接的切词结果；查询把所有词 `OR` 拼成 `MATCH`，`bm25(terms,0,5,1)` 排序取 300。
4. 最终分 = `-bm25` + 标题含查询原文 5 + 状态已解决 0.2。

问题：单字 OR 几乎匹配所有文档，长文档被累加推高；线上实例“出票完成页 乘机人 密文 不回显”返回《TRB-生成账单超过30分钟排查手册》。后台“有结果率”100% 不代表相关。

### 1.2 两条不同的检索链路（必须统一）

| 调用方 | 当前算法 |
| --- | --- |
| MCP `kb_search`（`api/server.py`） | 上述 FTS5 |
| 网页“知识文档”搜索框（`web/app.js` `renderLibrary`） | 调用 MCP `kb_search`，同一算法 |
| 审核页相关知识（`knowledge/reviews.py`、`tenants.py`） | `kb.search()`，同一算法 |
| 网页“知识问答”（`ai/worker.py` `catalog()` + `process_job`） | **完全不同**：为每篇文档生成“路径＋前12个标题＋4行抽样”目录，让大模型选最多 8 篇，再读每篇最多 26000 字作证据 |

### 1.3 评测现状

- 旧基准 `eval/测试集/基准集.yaml` 61 题，其中 43 道命中题基本是“标题查标题”，R@1=1.000，**已饱和、无区分度**。
- 新建 v2：`eval/测试集/检索基准-v2.json`（165 题：symptom 96、identifier 56、title 8、negative 5），生成器 `eval/脚本/lib/生成检索基准v2.py`，离线评测 `eval/脚本/lib/检索离线评测.py`。
- v2 局限：症状题直接摘自原文，偏向关键词检索；含少量垃圾题（frontmatter 行、图片链接、`finance project: finance`）。

### 1.4 基线与方案 A 实验结果（v2，知识库副本 75 个文件、索引 55 篇）

| 指标 | 基线 | 方案 A |
| --- | --- | --- |
| R@1 | 0.800 | 0.812 |
| R@3 | 0.944 | 0.944 |
| R@5 | 0.975 | 0.981 |
| MRR | 0.874 | 0.882 |
| identifier R@1 | 0.714 | 0.714 |
| symptom R@1 | 0.844 | 0.865 |
| 无答案题 | 5 题各返回 10 条 | 3 题 0 条，2 题各 1 条 |

R@1 +0.012 约等于 160 题中多对 2 题，**在统计误差内**；方案 A 的确定收益是无关查询噪声消除。

无效尝试（记录在案）：查询标识符等于路径目录段时加分，指标不变——正确答案与干扰项同目录，同时加分不改变相对顺序。

## 2. 已确认的决策

| # | 决策 |
| --- | --- |
| D1 | MCP、网页文档搜索、审核相关知识、网页知识问答**最终使用同一检索函数、同一配置、同一索引**。知识问答在第 3 阶段混合检索上线、B 类问答评测不退步后才切换。 |
| D2 | 检索配置页**只有平台管理员可见可改**，按公司配置。 |
| D3 | Embedding：阿里云百炼 `text-embedding-v4`，1024 维，L2 归一化。Rerank：百炼 `gte-rerank` 系列（实现前按官方文档确定具体版本、输入长度、批量上限、计费、是否区分 query/document）。 |
| D4 | 切片规则按第 6 节；不开放配置。切片模块按 `source_type` 分派策略，本期只实现 markdown 默认策略。 |
| D5 | 向量与关键词**两路都进 Milvus Lite**（单引擎混合检索）；SQLite FTS5＋方案 A 保留为 Milvus 不可用时的**兜底**。 |
| D6 | 两家公司都开启 embedding/rerank（知识原文会发送到阿里云百炼）；首次全量向量化前对存量文档做秘密扫描。 |
| D7 | 未来上传原始文档走“转换为规范化 Markdown 入库＋原件 Git 外按 SHA 归档＋来源映射”，切片按 `source_type` 分派。本期不实现上传。 |

## 3. 目标架构

```
                 kb-mcp 进程（唯一持有 Milvus Lite 数据目录 /var/lib/kb-mcp/vectors/）
MCP kb_search ─▶┌──────────────────────────────────────────────────────────┐
文档页搜索框 ──▶│ knowledge/retrieval.py: retrieve(company, query, cfg,      │
审核相关知识 ──▶│                         project, doc_type, top_k)          │
                │  ├─ Milvus hybrid_search：dense + BM25(Jieba) + BM25(标识符)│
                │  ├─ 过滤前置：允许项目 / 共享知识 / 文档类型                  │
                │  ├─ RRF 融合 → 应用层方案A后处理 → 百炼 rerank → 阈值拒答    │
                │  ├─ 兜底：Milvus 异常 → FTS5＋方案A（retrieval_mode 标注）   │
                │  └─ 建索引线程：同步/审核导入后增量 upsert（唯一写入者）      │
                └──────────────────▲───────────────────────────────────────┘
kb-ai worker（知识问答）────────────┘ Unix socket 内部检索接口（仅 kb-ai 组可访问）
```

原因：Milvus Lite 每个数据目录只允许一个进程打开（文件锁，见 milvus-lite README Known Limitations 与 issue #264），其 gRPC 服务模式无认证，不能暴露给其他本地用户。由 kb-mcp 独占，worker 走权限受控的 Unix socket（参考现有 `wen-proxy-control` 的 socket 做法），同时天然保证 MCP 与问答算法一致。阻塞的 Milvus/HTTP 调用放进线程池，不阻塞 uvicorn 事件循环。

## 4. 分阶段任务

### 第 1 阶段：方案 A 上线 ＋ 统一检索模块 ＋ 检索配置页

> **状态：已完成并部署（2026-11-10）**。提交 `eeba32a`（方案 A）、`e2a38ec`（统一入口＋配置页）。
> 与计划的差异：检索配置未并入 `company_settings` JSON（会与 `providers.settings()` 白名单冲突），
> 改为独立表 `company_retrieval`；`retrieve()` 签名为 `retrieve(kb, query, limit, project, doc_type, config)`；
> 结果诊断字段为 `retrieval`/`retrieval_mode`（随检索明细记录），未做独立 debug 面板。
> 生产冒烟：`retrieval_mode=lexical`、标识符查询命中第一、无关查询返回 0 条、未登录访问配置接口返回 401。
> 全量测试 392 项通过。备份：`/var/backups/wen-ai-workspace-20261110-124207`。

**1.1 方案 A**（代码已在开发机工作区完成、未提交，差异见附录 A；如工作区不存在则按附录 A 重新实现）

- 只用长度≥2 的词进入 `MATCH`（查询全为单字时回退原逻辑）。
- 覆盖率 = 结果（路径＋正文）包含的有效查询词数 / 有效查询词总数；`< 0.5` 丢弃。阈值依据：v2 中 gold 覆盖率全为 1.00，无答案题全库最高覆盖率 0.20–0.57（中位 0.38）。
- 分数 = `-bm25 + 5·标题命中 + 0.2·已解决 + 3·coverage + 2·min(标识符命中路径数,3)`；输出新增 `coverage`。
- 单元测试（`tests/test_kb.py` 或新文件）：无关查询返回空；精确标识符排第一；单字查询仍可用；返回含 `coverage`。

**1.2 统一检索模块** `src/wen_ai_workspace/knowledge/retrieval.py`

- `retrieve(kb, query, config, project='', doc_type='', top_k=None)`：本阶段内部调用 FTS5＋方案 A，参数全部从 `config` 读取（不再硬编码 5/0.2/3/2/0.5/300 等）。
- 返回块级结构：`path,start_line,end_line,excerpt,sha256,score,status,matched_terms,reason,verified,coverage`，以及 `retrieval_mode`、`config_revision`、各阶段明细 `debug`（仅调试面板请求时返回）。
- `Knowledge.search()` 改为调用 `retrieve()` 并保持现有输出字段兼容（MCP 客户端无需改）。
- MCP `kb_search`、审核相关知识改走 `retrieve()`。知识问答**本阶段不改**。

**1.3 检索配置存储**

- 新表 `retrieval_settings(company TEXT PRIMARY KEY, value TEXT, revision INTEGER, updated REAL, updated_by TEXT)`，放在 kb-mcp 自己的状态库（`KB_STATE` 下，0600），不放 AI 队列库。
- 保存校验 revision，冲突 409；服务端校验每个参数范围；写审计事件 `retrieval_settings_updated`。
- 无记录时使用默认值；默认值与当前方案 A 行为一致。

| 分组 | 键 | 默认 | 范围 | 生效阶段 |
| --- | --- | --- | --- | --- |
| 模式 | `mode` | `lexical` | `lexical` / `hybrid` / `hybrid_rerank` | 1 起；后两者在 3、4 阶段开放 |
| 关键词打分 | `bm25_title_weight` | 5 | 0–20 | 1 |
| | `bm25_body_weight` | 1 | 0–20 | 1 |
| | `coverage_weight` | 3 | 0–20 | 1 |
| | `identifier_weight` | 2 | 0–10 | 1 |
| | `title_hit_bonus` | 5 | 0–20 | 1 |
| | `verified_bonus` | 0.2 | 0–5 | 1 |
| | `bm25_k1` | 1.2 | 0.5–3 | 3（Milvus） |
| | `bm25_b` | 0.75 | 0–1 | 3（Milvus） |
| 召回 | `lexical_candidates` | 50（FTS5 兜底沿用 300） | 10–300 | 1 |
| | `dense_candidates` | 50 | 10–200 | 3 |
| | `fusion` | `rrf` | `rrf` / `weighted` | 3 |
| | `rrf_k` | 60 | 1–200 | 3 |
| | `rerank_candidates` | 30 | 5–100 | 4 |
| 输出 | `default_top_k` | 10 | 1–30 | 1（MCP 未传 limit 时用；传了以调用方为准，上限 30） |
| | `qa_evidence_chunks` | 8 | 1–20 | 3 |
| 拒答 | `coverage_floor` | 0.5 | 0–1 | 1 |
| | `dense_min_similarity` | 待第 3 阶段校准 | 0–1 | 3 |
| | `rerank_min_score` | 待第 4 阶段校准 | 0–1 | 4 |
| 稳定性 | `embedding_timeout_s` | 3 | 1–10 | 3 |
| | `rerank_timeout_s` | 3 | 1–10 | 4 |

只读展示（不可配置，修改需重建索引）：embedding 模型与维度、切片规则版本、向量索引类型。

**1.4 检索配置页**（导航“服务管理”组新增“检索配置”，仅平台管理员）

- 新文件 `web/retrieval.js`（及必要 CSS），在 `api/admin.py` 静态白名单与路由中注册；接口 `GET/POST /api/admin/retrieval/settings`、`POST /api/admin/retrieval/debug`，沿用 Cookie＋Origin＋CSRF。
- 页面元素：按分组的参数表单（显示范围、默认值、恢复默认）；**拒答阈值旁显示最近 7 天实际拒答率**（检索返回空的比例，来自 `search_details`/事件）；最近一次评测在当前阈值下的“无答案题拒答准确率 / 有答案题误拒率”（第 2 阶段后接入）。
- **调试面板**：输入查询，用当前未保存参数试跑，逐条显示 BM25 原始分、覆盖率、标识符加分、（3 阶段起）向量相似度、各路排名、RRF 分、（4 阶段起）rerank 分、最终排名、是否被阈值丢弃。
- 拒答率是观测值而非参数，页面文案需说明“调整阈值，观察拒答率”。

**1.5 可追溯**：每次检索在 `search_details` 记录 `config_revision`、`retrieval_mode`、各阶段耗时、降级原因。

**1.6 验收**：Linux 全量测试通过；v2 离线评测数字与 1.4 节一致（R@1 0.812、MRR 0.882）；配置页在环回预览中验证；发布后公网 MCP 工具与检索正常。

### 第 2 阶段：评测集 v3

1. 清洗 v2：去除 frontmatter、图片、纯链接、过短或无意义题。
2. LLM 改写题约 80 道（用平台已配置的模型），四类：同义说法、口语化、仅症状不含术语、跨文档。gold 标注到“路径＋行号范围”。
3. 字面重合控制：与来源段落的二字词 Jaccard > 0.5 的丢弃。
4. 无答案题扩到 ≥10%（约 20 道）：生成相邻领域问题，全文核对确实无答案。
5. 人工审核：走 `eval/测试集/候选集.jsonl` 既有流程，审核通过才入正式基准；模型失败不得修改答案。
6. 拆分 dev/test：所有阈值、权重、RRF 参数只在 dev 上调；对外数字只报 test。
7. 指标：R@1/3/5、MRR、nDCG@5、无答案题拒答准确率、有答案题误拒率、P50/P95 延迟，**按题型分组**；方案对比用同一题集配对比较并给 bootstrap 置信区间。
8. 接入 Promptfoo：`eval/promptfooconfig.yaml` 断言计算 rank 并聚合；结果页可对比两次运行；配置页显示最近一次评测指标。

验收：v3 入库；FTS5＋方案 A 在 v3 上的基线（预期改写题明显掉分，作为上向量的依据）。

### 第 3 阶段：Milvus Lite 单引擎混合检索

**3.0 技术验证（spike，先做，不写业务代码）**：服务器独立 venv 安装 `milvus-lite` 3.2.x（官方文档限制表与 3.2.0 README 不一致，以实测为准），逐项验证并记录：

| 验证项 | 通过标准 |
| --- | --- |
| Jieba 分词器＋BM25 Function | 可建索引，中文查询结果合理 |
| 两个稀疏字段＋一个稠密字段 `hybrid_search`＋`RRFRanker` | 可运行 |
| 标量过滤（project/doc_type/path 前缀） | 检索时过滤生效，返回数足够 |
| 别名切换 | 新 collection 建好后切别名，查询不中断 |
| 内存 | kb-mcp 进程增量可接受（服务器总内存 1.6G） |
| 延迟 | 单次混合检索 P95 |
| 文件锁 | 第二个进程无法打开同一数据目录（印证架构） |
| 效果 | Milvus BM25(Jieba) 单路 vs FTS5＋方案 A；混合 vs 纯关键词（v3 dev） |

**不通过的退路**：关键词留在 FTS5，向量在 Milvus，应用层 RRF（双写＋对账）。

**3.1 切片**（第 6 节规则）：新模块 `knowledge/chunking.py`，`STRATEGIES = {'markdown': ...}`，按 frontmatter `source_type` 分派，缺省 markdown。

**3.2 Collection 设计**（每公司一个 collection，名称由稳定公司 ID 生成）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `chunk_id` | VARCHAR 主键 | `sha1(path + doc_sha + start_line)`，确定性 |
| `text` | VARCHAR，Jieba analyzer | 标题链＋块正文（去图片/纯链接） |
| `ident_text` | VARCHAR，空格/标准 analyzer | 标识符驼峰拆分词（`GetHotelOrderLog` → `gethotelorderlog get hotel order log`），弥补 Jieba 不拆驼峰 |
| `sparse_text`、`sparse_ident` | SPARSE_FLOAT_VECTOR | 由 BM25 Function 自动生成；`bm25_k1`、`bm25_b` 来自配置 |
| `dense` | FLOAT_VECTOR(1024) | 百炼 v4；索引类型 FLAT（约 500–800 块，精确检索毫秒级；索引类型做成平台参数） |
| `path`,`project`,`doc_type`,`status`,`start_line`,`end_line`,`doc_sha`,`heading` | 标量 | 过滤与引用定位 |

**3.3 检索流程**：`hybrid_search`（三路各取配置的候选数，过滤前置）→ `RRFRanker(rrf_k)` 或 `WeightedRanker` → 应用层后处理（覆盖率、标识符加分，作用于前 50）→ 向量独召回结果低于 `dense_min_similarity` 丢弃 → 截断 → MCP 按文档聚合（每篇取最高分块的行号与摘录，输出字段兼容）/ 问答直接用块并扩展到所属章节。

**3.4 索引生命周期**：建索引从“查询时”改为“镜像同步/审核导入完成后”由 kb-mcp 内部线程执行；文档变化时按 path 删除旧块再 upsert；块 SHA 不变不重算 embedding；整库重建（换模型/分词器）用新 collection＋别名切换；FTS5 兜底索引仍在查询时增量刷新，保证最新文档至少可被关键词命中。

**3.5 Embedding 调用**：DashScope OpenAI 兼容接口；批量与长度上限按官方文档；查询向量 LRU 缓存；超时 `embedding_timeout_s` 后降级。首次全量向量化前对存量文档运行现有秘密检测，命中块跳过并列出。

**3.6 百炼供应商接入**：在模型配置的密钥机制中新增 `bailian` provider（按公司 Fernet 加密，配置页只显示是否已配置）；kb-mcp 需能读取（核对现有 ACL）。

**3.7 降级**：Milvus 或 embedding 异常 → FTS5＋方案 A，结果 `retrieval_mode: fallback_lexical`，写检索明细。

**3.8 知识问答切换**：worker 通过 Unix socket 调用 `retrieve()`（问答可先做一次多轮问题改写，改写前后均记录），取 `qa_evidence_chunks` 块并扩展到章节作证据；保留现有引用校验（行号来自原文）。**用 B 类问答评测（`eval/promptfooconfig.agent.yaml`）对比“大模型选文档”与“统一检索”，不退步才切换**；未达标则保留旧路径并报告数据。

> 2026-11-12：统一读取代码已实现，包含按任务租约授权的 Unix socket、同公司检索配置、短文档完整读取、长文档章节证据、原始行号与版本复核及追问改写。隔离自动化验证见 `docs/verification.md`。正式权限范围内的新链路真实问答实测10/12题通过，另两题遇到模型格式校验失败与超时；同条件旧链路完整对比、运行环境补齐及生产切换尚未完成，不宣称质量验收已通过。

> 发布补充（2026-11-12）：用户明确要求推送并部署后，应用提交 `e5a293a` 已发布，生产向量依赖和当前公司的56篇/526块索引已就绪。公网MCP与真实问答均确认使用 `hybrid` 且检索配置指纹一致；此前失败的A-006/A-011通过专用eval真实队列复测及现有基准主要断言。详细备份与验证见 `docs/verification.md`；同条件全量新旧12题对比仍未完成，不以两题复测代替全量对比。

**3.9 一致性**：块元数据在 SQLite（文档 SHA 记录），向量与 BM25 在同一 Milvus collection（单条原子 upsert）；定时对账两侧块 ID 集合，补缺删多；检索只返回两侧都存在的块。

验收：v3 test 集上关键词 / 向量 / 混合三组分题型对比；降级演练；内存与 P95 记录；配置页开放 `hybrid`。

### 第 4 阶段：Rerank

1. RRF 后前 `rerank_candidates` 块（每块截断约 512 token）批量调用百炼 `gte-rerank`。
2. 分数 < `rerank_min_score` 丢弃，全部丢弃返回空；`rerank_min_score` 在 v3 dev 上按“有答案题 vs 无答案题”分布取 F1 最优点。
3. 剩余按 rerank 分排序取 top K。
4. 超时/异常：用 RRF 原顺序，拒答退回 `dense_min_similarity`，标注 `rerank_skipped`。
5. 记录各段延迟与调用量；配置页开放 `hybrid_rerank` 与阈值，调试面板显示 rerank 分。

验收：Precision@5、MRR 提升与 P95 延迟（v3 test）。

## 5. Reranker 原理（实现与讲解口径）

- Bi-encoder（embedding）：问题与文档分别编码，文档向量可预计算，快但无交互，适合全库召回。
- Cross-encoder（rerank）：问题与文档拼接输入，模型逐字对照输出相关性分数，准但每候选一次计算，只用于几十个候选。
- rerank 分数跨查询基本可比，比 BM25（无绝对尺度）和余弦（区分度窄）更适合做拒答阈值。
- 不用大模型逐个打分：延迟秒级、成本高、输出不稳定。

## 6. 切片规则（markdown 默认策略）

| 规则 | 参数 |
| --- | --- |
| frontmatter | 解析为元数据，不进嵌入文本 |
| 文档标题 | H1 |
| 主切分 | H2 |
| 二次切分 | 超过 800 字按 H3，再按空行段落顺序打包，每块 ≤800 字 |
| 最小块 | <80 字与相邻章节合并 |
| 重叠 | 仅段落切分时，下一块带上一块最后一段，≤120 字（约 15%） |
| 代码块 | 整块保留；>1600 字按行切并补全围栏 |
| 表格 | 整块保留；过大按行切并重复表头 |
| 标题链 | 嵌入文本 = `文档标题 > H2 > H3` ＋换行＋正文 |
| 清洗 | 图片语法、纯链接行不进嵌入文本，展示原文保留 |
| 定位 | 记录原文起止行号与文档 SHA，引用校验仍按原文行号 |
| 增量 | 文档 SHA 不变不重算 |

后续其他 `source_type`（本期不实现）：无标题 pdf 按页再按段；pptx 每页一块；xlsx/csv 按工作表若干行一组并重复表头；代码按函数/类。

## 7. 选型依据（讲解口径）

**Embedding**：中文质量、中英混排与代码标识符、输入长度、可变维度（Matryoshka）、数据在境内、1.6G 内存无法自托管、与 rerank 同供应商。故选百炼 v4、1024 维（约 800 块×1024×4B≈3.2MB）。智谱 embedding-3 为备选；bge-m3 需自托管；OpenAI 数据出境。

**Milvus Lite vs sqlite-vec vs Milvus Standalone**：

| 维度 | sqlite-vec | Milvus Lite 3.x | Milvus Standalone/集群 |
| --- | --- | --- | --- |
| 形态 | SQLite 扩展，进程内 | Python 库嵌入进程（另有无认证 gRPC 模式） | 独立服务（集群依赖 etcd、对象存储、消息队列） |
| 索引 | 暴力精确 KNN | FLAT、HNSW、IVF、稀疏倒排等 | 全量 ANN、DiskANN、GPU |
| 全文/混合 | 需配合 FTS5 自行融合 | 内置 BM25（可选 Jieba）与 hybrid_search | 同左，生产级 |
| 并发 | SQLite 锁模型 | 每数据目录单进程；写入需串行 | 多客户端 |
| 认证 | 无（文件权限） | 无 | 有 RBAC/TLS |
| 运维 | 零 | 零 | 重，单机即需数 GB 内存 |
| 迁移 | 换存储需改代码 | **同一 pymilvus API，换 URI 即迁移到 Standalone** | — |

选择 Milvus Lite：架构与生产部署一致、原生混合检索、迁移路径最短；代价为单进程限制、无认证、3.x 成熟度，均已在架构与降级中处理。扩容触发：块数 >10 万、P95 明显上升或需多实例时迁移 Milvus Standalone。

## 8. 风险清单

| 风险 | 应对 |
| --- | --- |
| Milvus Lite 官方不推荐生产，3.x 于 2026-05 重写 | 固定版本、spike 先验证、FTS5 兜底 |
| SQLite 元数据与 Milvus 双写不一致 | 确定性 ID、单条原子 upsert、只返回两侧都存在的块、定时对账 |
| 1.6G 内存 | spike 与上线前实测 kb-mcp 内存 |
| 建索引改为同步后，最新文档向量延迟几分钟 | FTS5 兜底索引仍在查询时刷新 |
| 知识原文发送至阿里云百炼 | 所有者已确认；首轮全量前秘密扫描；记录到 `docs/security.md` |
| 方案 A 权重为手调启发式 | 第 4 阶段由 rerank 取代主要排序与拒答 |

## 附录 A：方案 A 代码差异（`knowledge/search.py`）

```diff
         terms=tokens(query)[:40]
         if not terms:return {'matches':[],'scanned_notes':len(seen),'bounded_search':True,'incomplete':incomplete}
-        expression=' OR '.join('"'+t.replace('"','""')+'"' for t in terms)
+        # Single characters match almost everything; rank on meaningful terms and
+        # drop candidates sharing too few of them (see coverage floor below).
+        content_terms=[t for t in terms if len(t)>=2]
+        match_terms=content_terms or terms
+        expression=' OR '.join('"'+t.replace('"','""')+'"' for t in match_terms)
@@
-            title_hit=query.casefold() in name.casefold();score=-rank+ (5 if title_hit else 0)+(0.2 if verified else 0)
-            matches.append({'path':name,'line':index+1,...
+            title_hit=query.casefold() in name.casefold()
+            haystack=(name+' '+text).casefold()
+            coverage=sum(1 for t in content_terms if t in haystack)/len(content_terms) if content_terms else 1.0
+            ident_hits=sum(1 for t in content_terms if not re.match('[\u3400-\u9fff]',t) and len(t)>=3 and t in name.casefold())
+            score=-rank+(5 if title_hit else 0)+(0.2 if verified else 0)+3*coverage+2*min(ident_hits,3)
+            matches.append({'coverage':round(coverage,3),'path':name,'line':index+1,...
@@
+        # Unrelated queries must not return noise: keep only candidates covering
+        # at least half of the meaningful query terms.
+        if content_terms:matches=[m for m in matches if m['coverage']>=0.5]
         matches.sort(key=lambda row:(-row['score'],row['path']))
```

## 附录 B：离线评测复现

```sh
# 服务器上（Linux）
mkdir -p /tmp/kb-lab/data
sudo -n cp -a /var/lib/kb-mcp-library/中国旅游集团/. /tmp/kb-lab/data/ && sudo -n chown -R "$USER" /tmp/kb-lab
python3 eval/脚本/lib/检索离线评测.py --src src --kb /tmp/kb-lab/data --state /tmp/kb-lab/state \
  --set eval/测试集/检索基准-v2.json
```

改动检索代码后删除 `--state` 目录再跑，避免旧索引影响结果。实验结束删除 `/tmp/kb-lab`。
