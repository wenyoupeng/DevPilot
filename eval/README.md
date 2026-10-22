# eval/ —— LLM Wiki 本地评测

独立的评测子模块：**本地 Windows 运行 Promptfoo**，对 Ubuntu 服务器上的现有 MCP 检索服务与 Agent 问答接口做真实调用评测，并把**脱敏结构化结果**经 SFTP 同步回服务器归档（`/var/lib/kb-eval`，与知识库 `/var/lib/kb-mcp-library` 完全隔离）。

## 目录

```
eval/
├── promptfooconfig.yaml        # A类：MCP 检索评测（并发4，只读工具白名单）
├── promptfooconfig.agent.yaml  # B类：Agent 端到端问答（真实 ai/jobs 接口，评测账号已豁免配额）
├── promptfooconfig.smoke.yaml  # 3 题连通性冒烟
├── 测试集/
│   ├── 基准集.yaml             # 检索基准（题数以文件为准）（人工审核，含稳定 id）
│   ├── 基准集-问答.yaml        # 问答基准（checkpoints/expected_sources 在 metadata）
│   ├── 候选集.jsonl            # 生成测试题产出的待审核候选
│   └── 冒烟.yaml
├── 脚本/
│   ├── 测评.ps1                # 一键评测：-Smoke / -Agent / -AutoSync / -UseCache / -NoRemote
│   ├── 生成测试题.ps1          # 从本地 Markdown 增量生成候选题（去重、待审核）
│   ├── 同步.ps1                # SFTP 同步结构化结果：-RunId / -All / -Retry / -InitServer / -IncludeFull
│   ├── 打开界面.ps1            # Promptfoo Web UI（默认 http://localhost:15500）
│   ├── providers/mcp_tool.js   # MCP 只读 provider（白名单+瞬时 busy 重试+延迟记录）
│   ├── providers/agent_ask.js  # Agent provider（login→ai/jobs→轮询 ai/result）
│   └── lib/                    # 生成候选题.py / 运行清单.py / eval_archive.py（部署到服务器）
├── 同步配置.json               # SSH 目标与远端目录（无密钥，密钥走 ~/.ssh/config）
├── 报告/runs/<runId>/          # 每次运行：result.json + report.html + 清单.json + 摘要.md + cases.json + 同步状态.json
└── .promptfoo/                 # Promptfoo 独立数据目录（PROMPTFOO_CONFIG_DIR，历史评测库）
```

## 快速开始

```powershell
# 前置：本机已配置用户环境变量 WEN_KB_MCP_AUTH（账号绑定的 Bearer Key，运行问答评测需管理员及完整公司项目/共享权限、可写 Key）与 knowledgePath（公司命名空间）
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1            # A类检索
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Smoke     # 3题冒烟
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Agent     # B类问答（ai/jobs 接口，评测账号不限额）
powershell -ExecutionPolicy Bypass -File 脚本\打开界面.ps1        # 打开可视化界面
powershell -ExecutionPolicy Bypass -File 脚本\同步.ps1 -All       # 同步全部待同步运行
```

## 关键约束

- **凭据**：`WEN_KB_MCP_AUTH` / `knowledgePath` 只从 Windows 用户级环境变量注入进程环境，不落盘、不入库。SSH 密钥由 `~/.ssh/config` 的 `aliyun` 别名管理，仓库内不保存。
- **只读**：`mcp_tool.js` 硬编码白名单 `{kb_list, kb_search, kb_read, kb_sync_status}`，写工具一律拒绝。
- **Agent 评测账号不限额**：`agent_ask.js` 走真实接口 `POST /api/admin/login` → `POST /api/admin/ai/jobs` → 轮询 `GET /api/admin/ai/result`；服务端 `kb-mcp.service` 通过 `KB_AI_UNLIMITED_OWNERS` 对评测账号豁免配额（`ops/linux/kb-mcp-ai.conf`，随 release 部署），其余账号配额不变。
- **脱敏**：默认上传 `清单.json`（manifest.json）+ `摘要.md`（summary.md）+ `cases.json` + 校验文件；`result.json`/`report.html` 含原文摘录，仅 `-IncludeFull` 显式上传。
- **幂等**：服务器端 `eval_archive.py` 校验 runId/文件清单/sha256/manifest 字段后原子归档 `runs/<runId>`；已存在则拒绝覆盖并返回重复状态。
- **退出码**：`测评.ps1` 返回 0=全过、100=有断言失败（报告正常）、1/2=环境或引擎错误。
- **基准集纪律**：测试题人工审核入基准集；模型失败不得自动修改标准答案。

## 依赖

Node.js（实测 v24）+ `npm ci`（锁定 promptfoo 0.124.1）+ OpenSSH 客户端（ssh/sftp/scp）+ Python 3（stdlib only）。

## 平台评测结果页面

管理员登录知识工作台后打开「评测结果」。检索与端到端问答分别展示通过率、耗时、历史趋势、逐题问题/回答/来源和断言评分；可选两次同类运行进行对比。第一版只读，不在网页启动评测，不增加 MCP 工具。

问答 Provider 提交任务时携带 `source: eval`（仅管理员可用），使用同一真实队列和引擎，但评测任务、会话不会进入日常知识问答列表或普通追问上下文。未传来源的旧客户端默认 `chat`；运行新评测前应更新本地 Provider。评测来源不改变配额。已有评测会话仅按报告内的任务编号、会话编号、公司与问题哈希核对后重分类，不按问题标题猜测，不删除结果；混有人工追问的会话保留人工消息。

## 数据流与权限

本机 Promptfoo → `运行清单.py` → SFTP → 服务器校验归档 → 管理员页面。新运行默认同步 `manifest.json`、`summary.md`、`cases.json` 和 `payload_sha256.json`。`cases.json` 是白名单导出的问题、回答、引用、命中路径和断言，不包含配置、授权头、完整原文摘录。原始 `result.json`/`report.html` 仍只有显式 `-IncludeFull` 才上传，网页不会执行或嵌入这些文件。

逐题数据属于公司私有资料，只能由有该公司权限的管理员访问。导出会过滤已知凭据格式、授权信息和本机路径；它不能替代人工检查，测试问题和预期答案本身也不应包含秘密、个人或生产明细数据。长文本截断会明确标记。

页面使用现有登录会话，不需要额外令牌。未同步到服务器的本机报告不会自动出现在页面；同步失败请先重试，不必重新调用模型。`duplicate` 表示同一运行已归档，不会覆盖原记录。

## 指标含义

- **通过率**：通过全部所需断言的题目占比，不等于人工确认的事实正确率。
- **断言通过与数值评分**分别保存。例如 `missing_steps` 可以 pass=true、score=0，页面显示「通过 / 0」，不抹掉扣分。
- **Hit@1 / Hit@3**：各自按包含对应断言的题目计算；不适用时显示「未记录」。
- **耗时**：Provider 记录的调用耗时；问答包含排队和轮询，不能等同于模型纯生成时间。历史重试次数缺失时不填 0。
- **请求错误、超时、断言未通过**分别标记。现有测试主要检查关键词、引用和来源约束，不宣称完成全面事实核验；模型置信度另列。
- **对比**：只有同类型、相同测试集与规则 SHA256 才展示整体变化量。版本不同仅辅助比较共同题目，新题/缺题分别列出。还应核对知识库和模型版本。

## 历史详情补充

原归档保持不变。使用 `脚本/补充详情.ps1 -RunId <编号>` 从服务器下载原清单，再利用本机同编号 `result.json` 生成补充包；校验后写入独立 `details/<runId>`。补充包绑定服务器原清单 SHA256，不采集当前代码、测试集或知识库版本，不执行模型。

服务器需先部署含 `wen_ai_workspace.evaluation` 的平台版本，再运行 `脚本/同步.ps1 -InitServer` 更新归档入口。目录默认 `/var/lib/kb-eval`，后台只有读取权限，上传仍走原 SSH 账号。缺少明确公司标识的旧记录不展示、不猜测公司。

损坏归档被跳过；补充详情损坏只使该运行回退到原摘要。请核对 payload 哈希、文件体积限制（单文件5MiB、每包16MiB）和同步状态。不要手工修改已归档文件或校验值，修复应重新生成并验证独立补充包。

## 当前边界

问答评测通过真实网页队列执行。当前 `KB_AI_UNLIMITED_OWNERS` 配置沿用已有代码，本次没有重新设计配额；豁免账号与日常问答共用队列，批量评测可能挤占处理能力，也可能影响普通账号的全局配额。建议低峰手动运行，本页面不自动触发模型。

## 统一模型选择

在平台「模型配置」选择引擎、模型及是否允许 Codex→Devin 接管。问答评测无需单独填写模型或 API Key，继续使用真实队列；本地 Provider 仅在内存读取配置版本并随每题提交，服务端校验后冻结任务快照。同一批次中配置变更会导致后续提交明确失败，不自动换引擎继续。原始报告记录实际模型、引擎、所选配置版本；新版归档展示这些信息，旧记录显示未记录，不用当前配置补填历史。

检索/冒烟评测只调用 MCP，只读工具不因模型配置而增加推理消耗。生成候选题与 Promptfoo 自定义扩展不属于平台问答引擎路由，须按各自脚本说明执行。

问答 Provider 使用 `/client/eval/settings`、`jobs`、`result`，Key 不会兑换为后台 Cookie，也不能管理账号、模型或凭据；任务仍标记为 eval，不进入日常会话列表。
