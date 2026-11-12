# 验证记录

## 统一读取入口生产发布（2026-11-12）

- 应用提交 `e5a293a996cfd30920923e88261e329cf0dbed46` 已推送 `origin/main`，服务器源码通过 `git pull --ff-only` 同步。发布包由该提交的 `git archive` 构建，本地未暂存的检索调参改动没有进入提交或发布。
- 使用107文件白名单发布包和独立 SHA256 校验启动器，启动器指纹 `1dd744bae2e21d3378bc528c02f4899fa2ffce79bc5af07338d608fffa19524f`。安装器成功，备份 `/var/backups/wen-ai-workspace-20261112-184649`；98个已安装源码、包装入口和服务配置文件哈希与发布包一致。
- 生产 venv 补齐 `pymilvus==2.6.18`、`milvus-lite==3.2.2`、`jieba==0.42.1`，传递依赖采用此前隔离向量环境的已测试版本约束，`pip check` 通过。安装前 venv 完整备份及依赖清单位于 `/var/backups/wen-vectors-20261112-unified`。
- 在 MCP/worker 停止的维护窗口内提升经过授权过滤的公司索引，再以 kb-mcp 身份对当前原文进行增量核对：56篇文档、526块，56篇SHA均未变化，未纳入收件箱、审核记录或未登记项目。索引及SQLite状态另有备份；没有两个进程同时打开生产 Milvus 目录。
- 公网可信 HTTPS 健康接口正常；未认证 MCP 返回401；认证的 `currencyapi` 检索返回 `retrieval_mode=hybrid` 并命中正确项目说明。内部 socket ACL 为所有者读写、`user:agentops:rw-`、`other:---`；worker 生效的 `InaccessiblePaths` 包含知识镜像和MCP状态目录。
- 使用既有公司Key的专用 eval 接口复测此前失败的 A-006、A-011，走真实提交、队列、worker、Unix socket、模型及版本复核链路。两题均 `done`、`hybrid`，分别14与26处引用；现有基准的完成状态、检查点、预期来源和无编造路径断言均通过。MCP搜索与两道问答的检索配置指纹同为 `36dd0a97a902dbb7`，来源未在生成期间变化。不将这两题通过扩大为全量12题同条件对比已完成。
- 发布后 `kb-mcp`、`kb-ai`、`kb-https`、`kb-employee`、`kb-skills-sync` 均 active；观测时 MCP 内存约357MiB、任务数17，低于当前服务配置上限。

## 知识问答统一读取入口实现与隔离验证（2026-11-12，发布前）

- 基线：`3928d295e235244ce83f86d9bc385f88ad6c997d`。Windows 修改源码，Linux `/tmp/wen-reading-XsXvMYKk` 内运行临时副本，自动化使用虚构账号与临时知识目录。
- 相关回归：问答、读取桥接、升级及项目权限四个测试文件 **65 项通过**；后续短文档上下文及异常协议补充后，读取桥接模块 **17 项通过**，问答与上下文相关测试也已验证。覆盖统一公司配置与检索结果、原始行号、命中保留、版本变化、追问改写、改写不进入答案流、租约、权限撤销、短暂连接重试、异常响应、ASGI 启停及词法降级。
- 审查修复后的完整回归：**435 项通过、1 项失败、4 个 subtests 通过**（后续上下文及异常响应新增测试单独验证）。失败为 `test_account_identity.py::test_control_plane_company_roles_and_spoofing` 的400/403状态码断言；单独导出未修改的基线后同一测试仍失败，本次未修改该既有断言或管理员接口行为。
- 真实 Linux 身份验证：临时监听器以 `kb-mcp`（uid 999）运行；socket ACL 为所有者读写、`user:agentops:rw-`、`other:---`；agentops 客户端通过双向 `SO_PEERCRED` 核对并收到结果；监听器退出后 socket 已删除。没有重启生产服务。
- `systemd-analyze verify` 检查 worker 模板通过；`python scripts/build_release.py` 构建107个显式白名单文件；目录说明、暂存区凭据扫描、Python 编译和差异空白检查通过。独立代码审查的 worker 直接读取、启动竞态、旧冒烟脚本及协议响应校验问题已修正。
- 新链路隔离问答实测：先通过当前公司 Key 的 `kb_list` 获取公司及登记项目，最终只使用其项目和共享知识范围内的 **56 篇**文档，独立构建/加载 Milvus 索引。模型为当前公司配置的 Devin `swe-2-flash-max`，检索模式为 `hybrid`。直接调用真实 `process_job` 与推理适配器，未向生产队列提交测试任务；不等同于 HTTP/队列端到端验收。
- 按现有 `基准集-问答.yaml` 的主要 JavaScript 断言复核，**10/12 题通过**，额外核对所有返回来源均在授权目录。A-006 返回 `JSON Schema 格式校验失败：ValidationError`；A-011 约180秒后返回模型响应超时。两项失败未确认根因，不将此结果宣称为回答质量验收通过。`missing_steps` 为信息性指标，本次不以其评分作结论。
- 早期评测副本混入审核目录，已弃用其验收结果；旧链路与最终授权范围下新链路的同条件完整对比尚未完成。真实问答发现的“召回项目说明却只读取局部交付章节”已通过短文档完整读取修正，并补充跨章节自动化测试。
- 按正在运行的 MCP 服务的用户、环境和工作目录只读核实：生产 Python 环境当前无法导入 `pymilvus`、`milvus_lite`。本次实测借用已存在的独立向量依赖环境，没有安装生产依赖，没有重启或切换生产服务。混合检索上线仍需补齐运行环境、公司索引并完成验收。
- 部署准备补充：索引管理接口改用扁平检索配置及登记目录范围，避免局部 `os` 遮蔽错误和审核目录进入索引；平台管理员问答/索引通过独立内部只读 scope 获取登记公司资料，MCP 业务 scope 保持拒绝平台管理员。Linux 问答、读取桥接、管理接口及公司权限回归 **42 项通过**，独立审查通过。

## 公共 Prompt 分类上线验证（2026-11-11）

- 应用提交：`53230a12a7073489fbf73d1b671f20cad8cfe5fc`；使用现有 SHA256 校验及自动回滚安装器发布。备份：`/var/backups/wen-ai-workspace-20261111-175508`。
- 发布前后比较确认，仅 4 个应用文件变化。线上 85 个包文件与发布清单 SHA256 一致；数据库完整性检查通过，原有 Prompt 和全部待办与升级备份一致。
- 线上新增 34 条公共 Prompt，共 35 条；八类数量为：需求 3、规划 4、写代码 5、调试 3、Review 6、重构 3、写测试 4、AGENTS.md 规则 7。全部新增正文及用途说明与导入内容逐条匹配。
- 公网可信 TLS、健康接口、未登录 401、页面脚本和样式哈希通过；临时管理员和普通成员均通过公共列表、分类与关键词组合筛选、权限标记验收。真实 Chrome 验证登录、八类筛选、正文复制及桌面 1440px / 手机 390px 布局，无页面脚本错误。验收账号已删除，会话剩余 0。
- Linux 平台内容及账号测试 24 项通过、1 项失败；失败为既有账号权限测试预期 403、实际 400，在旧提交 `29be98c` 的隔离副本复现相同结果，非本次改动引入。
- 发布后 `kb-mcp`、`kb-ai`、`kb-https`、`kb-employee`、`kb-skills-sync` 均 active，AI 心跳正常。

日期：2026-10-21。以下记录区分测试环境与生产部署，不把模拟故障写成供应商真实额度耗尽。

## 已验证

- Ubuntu 24.04 / Python3.12，使用服务器现有且固定版本的依赖环境进行测试。
- 82项自动测试通过，覆盖旧功能及新增的重试、私有会话、引用、SSE、取消、幂等、30天清理和旧任务迁移。
- Codex `gpt-6-luna` 实际 stdio App Server 探针成功，有真实正文增量。
- Devin `swe-2-high` 实际 ACP 无工具代理成功，有真实正文增量；HOME及XDG路径完全隔离后重复探针仍成功。
- 故障注入模拟 Codex 额度耗尽，接入真正 Devin：知识查询成功，3处引用、330个正文片段。
- 同一会话追问成功，2处引用、325个正文片段；历史包含上一轮。
- 日报草稿成功，2处引用、250个正文片段；历史包含前两轮；未自动保存。
- 浏览器隔离预览验证登录、提交、真实 SSE 页面更新、证据等级、追问和刷新后恢复历史。
- 服务器现有固定数据库／日志的精确 ACL 检查通过，检查未修改生产数据库。
- JavaScript 语法和 Python 编译检查通过；安装脚本语法及 systemd 模板校验通过。
- Git 暂存源码检查通过；目录说明覆盖全部受版本控制文件。

## 发布边界

系统级安装由可信管理员在 Workbench 执行生成并独立校验的命令；安装完成后才进行生产公网端到端验收。源码测试与真实模型探针成功，不等同于生产 systemd 隔离下的完整验收。

## 生产安装后验收

管理员已完成安装；MCP、AI、HTTPS服务和知识镜像定时器均在线。公网可信TLS和账号验证通过，未登录请求返回401，10个MCP工具及知识读取正常。

生产SSE与持续问答额外验证通过：两轮对话收到635个真实正文片段，请求幂等且未保存。

生产AI问答覆盖142篇文档目录、选取8篇资料，返回8处有效引用；公网周报草稿生成成功，均未保存或触发Git推送。独立管理员授权脚本的Bash语法、实际visudo及独立代码审查通过。所有者完成授权后，新的SSH会话执行 `sudo -n id -u` 返回0；全局visudo校验通过，策略为root:root、0440。

Devin在生产worker相同的关键systemd隔离配置（NoNewPrivileges、ProtectHome、ProtectSystem、必要只读挂载和空能力集合）下真实调用成功，返回2个正文增量；临时验证服务已退出并清理，原服务持续在线。

未真实耗尽 Codex 额度，未自动修改知识库正文、同步计划、服务器防火墙或SSH。sudo变更是所有者后续单独明确选择的授权，和服务升级分开执行。模型响应可能变化，引用数量和增量片段数仅描述本次实测。

## 工作台前端改造验收

- 84项自动测试通过，新增会话重命名的所有者隔离、标题边界、CSRF与静态资源测试。
- 隔离预览使用虚构文档、27个会话和12轮长历史；验证日期分组、搜索、重命名、设置弹窗及两轮模拟SSE问答。
- 列表与消息分别滚动，翻阅历史时保留阅读位置并显示“回到最新”，输入区始终可见。
- 1440×960、796×612与390×844视口检查；文档没有横向溢出，手机宽度输入区下沿位于视口内。
- 问答、日报、周报输入切换和新会话初始位置检查通过。浏览器没有警告或脚本错误。
- Markdown通过文本节点渲染，原始HTML作为文字显示，不执行事件；不依赖第三方CDN。
- 独立审查后的修正包括：原始标题无静默截短、拒绝Unicode隐藏控制字符、重命名后恢复新按钮焦点、重连成功清零失败计数；浏览器复验通过。
- 新版已通过带SHA256校验的发布入口安装，备份为 `/var/backups/wen-ai-workspace-20261021-112932`。公网账号登录、私有会话、模型配置及5个前端文件与源码逐一校验通过；三个系统服务在线，10个MCP工具与知识读取正常。

## 会话删除验收

- 原88项完整测试通过；追加旧表结构升级测试单独通过，共89项。覆盖本人权限、CSRF、排队／运行中拒绝、删除后列表与结果／历史／事件／幂等重放不可访问、调用额度保留、其他账号不受影响及SSE退出释放连接。
- 隔离页面验证：取消后27个会话不变；删除当前会话后剩26个并返回新会话，刷新后仍为26个。浏览器无脚本错误。
- 删除采用SQLite逻辑标记，原历史按原30天策略清理，不删除已保存知识文档。正在生成时需先停止，确认弹窗默认焦点为取消。
- 独立审查修正了重命名与删除的事务竞争、异常会话编号导致500的问题；删除与重命名相关7项测试再次通过。


## 统一知识工作流验收（2026-10-21）

- 最终全套125项通过，另4个同步凭据子测试通过；覆盖安装器失败回滚及多公司退出。自动测试使用虚构文档和隔离SQLite，无生产知识写入。
- 覆盖公司ACL、撤销后重启不重授、跨公司AI上下文拒绝、明确命名空间、7工具清单、中文跨段检索和删除刷新、严格格式与秘密拦截、预览内容/所有者/版本绑定、回执重试与导入崩溃重放。
- 独立审查后修复：真正旧Bearer身份隔离、导入器二次校验、全量扫描失败不删镜像、全角/大小写映射冲突、收件箱迁移保护、多公司SSE携带命名空间，以及按账号/公司预览配额。
- Windows原计划任务实际启动验证：2026-10-21 17:11运行，LastTaskResult=0，下一次02:40。服务器已拉取知识库同步脚本更新。
- 隔离浏览器核对接入中心6个说明章节、7个工具、规则版本、复制/下载入口、公司项目与授权表单；测试页面使用qa_admin账号。
- Codex/Devin全局规则及四个现有代码项目Cursor规则已备份安装。Devin官方rules list识别AGENTS always-on；Cursor全局User Rules仍需在官方设置粘贴规则，不能把配置文件存在宣称成三个客户端全部行为验收。
- 本节描述代码及预发布验证；公网发布、真实模型调用结果单独以实际部署检查报告为准。此前章节10工具/142篇等为历史版本记录，当前契约为7工具与现有文档结构。


### 正式部署与客户端复验

- 2026-10-21发布完成；备份 `/var/backups/wen-ai-workspace-20261021-173859`。公网可信TLS、401拒绝未认证访问、恰好7工具、六个前端文件SHA256与平台版本通过验证。
- 本地、服务器Git源码、检索镜像各50篇Markdown逐文件SHA256一致；旧镜像目录残留0，镜像完整扫描、导入0、拒绝0、读取错误0。Windows实际计划任务17:37再次运行成功，LastTaskResult=0。
- 生产两轮持续问答收到733个真实正文增量，来源与置信度存在，重复请求复用原任务，未保存知识，提供方Codex / gpt-6-luna。
- 本机默认旧Codex CLI 0.154.0对当前模型返回unsupported；官方0.163.0隔离复测成功：规则版本、公司、finance项目和kb_search/kb_read均出现。已安装官方用户级0.163.0并保留原程序，用户重启终端后生效。
- Devin原先继承Cursor HTTP定义；现改为官方用户级wen_kb stdio接入桥，未修改其他MCP。实际桥接验证返回7工具及finance搜索结果；补充安装器回归测试后工作流36项通过。
- Cursor按用户最新要求暂不启用全局User Rules，已有项目文件和MCP配置保留；不宣称完成其运行时验收。本平台项目不登记知识库，不产生案例写入。


### Devin 最终运行时验收

本机官方CLI更新至3000.11.92，保留原安装备份；最终只读会话退出码0，未超时，识别规则版本2026.10.21.1，并实际使用kb_search与kb_read；无登录错误或额外权限请求。Codex与Devin的真实检索流程均已通过，Cursor按用户要求暂不启用。2026-10-22复查服务器kb-mcp、kb-ai、kb-https均active，应用部署代码与已发布版本一致。


## Codex MSIX与跨终端路径兼容（2026-10-22）

用户只读验收通过，但发现Git Bash进程APPDATA与Codex打包环境不同，旧helper无法找到client.json。普通Roaming和Codex LocalCache在当前环境经samefile验证映射为同一文件。已将规则升级至2026.10.22.1，Windows用户级WEN_KB_CLIENT登记实际helper路径；安装器备份更新已有管理规则块，helper优先读取自身目录的client.json。实际故意传入错误APPDATA后，tmc33仍识别为中国旅游集团/TMC3.0，无需全局覆盖APPDATA。客户端认证信息不输出、不写入源码。

最终完整测试131项通过，另4个同步凭据子测试通过；实际Git Bash中清空knowledgePath进程变量并调用PowerShell读取HKCU后，context退出码0，返回中国旅游集团/TMC3.0及2026.10.22.1。独立限定代码复审未发现发布阻断问题。


## 检索升级第3阶段 spike 验证（2026-11-10）

环境：服务器 `/var/lib/kb-eval/milvus-spike/venv`（pymilvus 2.6.18 + milvus-lite 3.2.2 + jieba 0.42.1）；语料 70 篇切 623 块；embedding 为百炼 text-embedding-v4 dim=1024；评测集 v3-dev 222 题（210 命中＋12 负例）、v3-test 210 题（202 命中＋8 负例）。脚本 `eval/脚本/lib/spike_milvus_*.py`，结果文件在服务器 spike 目录。

### 功能项（全部通过）

- Jieba 分词器＋BM25 Function 建索引与中文检索通过；分析器在 milvus-lite 内以 Python 实现，需客户端显式安装 `jieba` 包，否则建表报 `JiebaAnalyzer requires the 'jieba' package`。
- 两稀疏＋一稠密 `hybrid_search`＋`RRFRanker` 运行通过；`project`/`doc_type`/`path like 前缀` 标量过滤实测生效；别名切换前后查询无中断且结果随目标 collection 变化。
- 第二进程打开同一数据目录报 `ConnectionConfigException: Open local milvus failed`——单进程文件锁成立，印证 kb-mcp 独占架构。
- 623 块进程 VmRSS 增量约 121MB（1.6G 服务器可行）；Milvus Lite 3.x 数据库为目录形态；跨进程重开后 collection 为 released，必须 `load_collection` 才能检索。
- 本地检索延迟：BM25 路 p50 8.8–18.4ms、p95 25.8–38.8ms；引擎内两路 hybrid_search p50 35.3ms、p95 103ms；query embedding（百炼）p50 141ms。

### 效果（dev 命中题 n=210，R@1/R@3/R@5）

- FTS5 词法（现网）0.276/0.333/0.338；dense 单路 0.581/0.805/0.852；Milvus BM25(Jieba) 单路 0.552/0.810/0.867——仅换词法引擎即接近 dense。
- 应用层 RRF(dense+FTS5) 0.600/0.857/0.910；引擎内 RRF(dense+BM25) 0.590/0.829/0.895；三路＋ident 0.586/0.848/0.910。
- 理想融合上限（逐题取两路最好 rank）：dense×BM25 为 0.752/0.919/0.938，dense×FTS5 为 0.710/0.895/0.929；32/210 题仅一路能命中。
- test 集复跑（命中 n=202）：dense 0.609/0.787/0.856，FTS5 0.366/0.401/0.406，应用层 RRF 0.663/0.832/0.881——dev 结论在 test 上成立；单查询 p50 452.9ms、p95 693.4ms（含 embedding 网络耗时）。
- dense top1 余弦分布：命中且召回 p50 0.728、命中未召回 p50 0.662、负例题 p50 0.609，三者重叠明显——`dense_min_similarity` 只能做宽松过滤，拒答门限依赖第 4 阶段 rerank。
- 分题型：ident 稀疏路对标识符题有补偿（`edab83f2` 单路全漏、三路融合后排第 5）；V3R-0184 单路均出 top-10、融合后到第 3。改写题 dense 优势明显（口语 0.732 vs BM25 0.61），但 RRF 在口语/症状题 R@1 略低于最强单路，top-1 精度需 rerank 兑现。

### 发现的问题与边界

- `共享知识/高危名单排查/高危名单排查.md` 全文 129 字节，按现规则产出 0 块、块级检索不可见——切块规则需「无有效块时整篇入索引」兜底。
- 负例题 `empty` 判定失效（dense、词法均恒返回 top-k），拒答只能按分数阈值；dev 中 V3-S-013、V3-S-045 为 markdown 残片查询，属基准清洗对象而非检索缺陷。
- 期间百炼账户欠费时 DashScope 返回 `400 Arrearage`（embedding/rerank 均不可用），充值后恢复；此类失败应按超时/异常路径降级到 FTS5 兜底。

## 混合检索生产链路端到端验证（2026-11-11，隔离 KB_STATE）

- 环境：`/var/lib/kb-eval/verify`（源码 git archive 同步）、`/tmp/kb-vec` 隔离状态、`/var/lib/kb-eval/verify/venv`（pymilvus 2.6.18 / milvus-lite 3.2.2 / jieba 0.42.1）；`/opt/kb-mcp/venv` 已装同版本 vectors 依赖。
- Linux 全量测试：**405 项通过**（含 10 项 chunking 新增），`KB_STATE=/tmp` pytest 3m23s。
- 索引构建：75 篇 → 802 块，104 秒，0 篇零块（`高危名单排查` 经短文档兜底入索引）。
- 修复的端到端缺陷：milvus-lite `search_leg` 未回填 `chunk_id` 导致 RRF 塌缩为单块（R@1 假低 0.471）——`output_fields` 显式请求后修复；embedding 加单批重试；后处理加分按 `1/(rrf_k+1)` 排名单位归一（原为词法尺度，压塌融合排序）。
- 生产链路实测（`retrieve()` 完整路径，非 spike 近似）：

| 集合 | 模式 | R@1 | R@3 | R@5 | p50/p95 |
|---|---|---|---|---|---|
| dev 210 命中题 | hybrid | 0.657 | 0.910 | 0.957 | 246/391ms |
| dev 210 命中题 | hybrid_rerank | 0.657 | 0.900 | 0.943 | 265/382ms |
| test 202 命中题 | hybrid | 0.738 | 0.881 | 0.916 | 251/385ms |
| test 202 命中题 | hybrid_rerank | **0.772** | **0.941** | **0.960** | 266/355ms |
| test 词法基线 | lexical | 0.366 | 0.401 | 0.406 | — |

- 降级证据：注入 `BailianUnavailable` 后 `retrieve()` 返回 `retrieval_mode=fallback_lexical` 且有结果；集合 `{dense,bm25,ident}` 三路 rank 归属字段正常透出。
- rerank 分分布（top1）：命中 p50=0.406/p10=0.178（dev），p50=0.393/p10=0.172（test）；负例 p50=0.198-0.303、p90=0.393-0.758。建议 `rerank_min_score` 起始 0.30，待线上观察收紧。
- 负例集 8-12 题 rerank top1 分布与命中重叠明显，`dense_min_similarity=0.40` 仅作宽松过滤，拒答门限以 rerank 分为准。

## 发布记录（2026-11-11）

- 推送 9 个提交至 `origin/main`（6dbef5d..4f12059），服务器源码 `/opt/agent-kb/wen-ai-workspace` 已 `git pull --ff-only` 同步。
- 两次升级失败均由环境状态触发自动回滚，非代码缺陷：
  1. `/var/lib/kb-eval` 存在 5 个符号链接（spike venv 内 `bin/python*`、`lib64` 及 `src->/opt/kb-mcp`），命中 `upgrade-workspace.sh` 第 230 行防链接逃逸检查——已将 `/var/lib/kb-eval/milvus-spike` 移至 `/opt/agent-kb/milvus-spike`（venv 经 `venv/bin/python` 直调仍可用），删除 `src` 链接。
  2. `skills` Outbox pinned 模式要求 `/var/lib/kb-skills-outbox/outbox.sqlite3-journal` 存在且 root:kb-skills 660——服务干净关闭时 SQLite 删除了该文件。按 `install-skills.sh` 语义补建空占位文件后 pinned 校验通过。
- 第三次发布成功：`Wen AI Workspace ready`，备份 `/var/backups/wen-ai-workspace-20261111-101536`；kb-mcp/kb-ai/kb-https 均 active，`/healthz` 正常，`glossary.js` 与新检索模块已部署（静态路由返回 421 系 localhost Host 头校验，属预期）。
- **注意**：发布包 `.release/` 内容需平铺到 `/opt/agent-kb/workspace-release/` 根下（root-command.txt 直接引用 `upgrade-verified.py`），scp 时传目录内容而非目录本身。
