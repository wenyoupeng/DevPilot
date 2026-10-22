# eval/ —— LLM Wiki 本地评测

独立的评测子模块：**本地 Windows 运行 Promptfoo**，对 Ubuntu 服务器上的现有 MCP 检索服务与 Agent 问答接口做真实调用评测，并把**脱敏摘要**经 SFTP 同步回服务器归档（`/var/lib/kb-eval`，与知识库 `/var/lib/kb-mcp-library` 完全隔离）。

## 目录

```
eval/
├── promptfooconfig.yaml        # A类：MCP 检索评测（并发4，只读工具白名单）
├── promptfooconfig.agent.yaml  # B类：Agent 端到端问答（SSH直跑管线，不占 ai/jobs 账号配额）
├── promptfooconfig.smoke.yaml  # 3 题连通性冒烟
├── 测试集/
│   ├── 基准集.yaml             # 31 题检索基准（人工审核，含稳定 id）
│   ├── 基准集-问答.yaml        # 6 题问答基准（≤8，checkpoints/expected_sources 在 metadata）
│   ├── 候选集.jsonl            # 生成测试题产出的待审核候选
│   └── 冒烟.yaml
├── 脚本/
│   ├── 测评.ps1                # 一键评测：-Smoke / -Agent / -AutoSync / -UseCache / -NoRemote
│   ├── 生成测试题.ps1          # 从本地 Markdown 增量生成候选题（去重、待审核）
│   ├── 同步.ps1                # SFTP 同步脱敏摘要：-RunId / -All / -Retry / -InitServer / -IncludeFull
│   ├── 打开界面.ps1            # Promptfoo Web UI（默认 http://localhost:15500）
│   ├── providers/mcp_tool.js   # MCP 只读 provider（白名单+瞬时 busy 重试+延迟记录）
│   ├── providers/agent_ask.js  # Agent provider（ssh→eval_agent.py→process_job 直跑，不占配额）
│   └── lib/                    # 生成候选题.py / 运行清单.py / eval_archive.py + eval_agent.py（部署到服务器）
├── 同步配置.json               # SSH 目标与远端目录（无密钥，密钥走 ~/.ssh/config）
├── 报告/runs/<runId>/          # 每次运行：result.json + report.html + 清单.json + 摘要.md + 同步状态.json
└── .promptfoo/                 # Promptfoo 独立数据目录（PROMPTFOO_CONFIG_DIR，历史评测库）
```

## 快速开始

```powershell
# 前置：本机已配置用户环境变量 WEN_KB_MCP_AUTH（Basic 凭据）与 knowledgePath（公司命名空间）
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1            # A类检索，31题
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Smoke     # 3题冒烟
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Agent     # B类问答，6题（SSH直跑process_job，不占配额）
powershell -ExecutionPolicy Bypass -File 脚本\打开界面.ps1        # 打开可视化界面
powershell -ExecutionPolicy Bypass -File 脚本\同步.ps1 -All       # 同步全部待同步运行
```

## 关键约束

- **凭据**：`WEN_KB_MCP_AUTH` / `knowledgePath` 只从 Windows 用户级环境变量注入进程环境，不落盘、不入库。SSH 密钥由 `~/.ssh/config` 的 `aliyun` 别名管理，仓库内不保存。
- **只读**：`mcp_tool.js` 硬编码白名单 `{kb_list, kb_search, kb_read, kb_sync_status}`，写工具一律拒绝。
- **Agent 不占配额**：`agent_ask.js` 经 SSH 调用 `/var/lib/kb-eval/bin/eval_agent.py`，在服务器上以 agentops 身份直接执行 `process_job` 管线（编目→模型选源→带引用回答→服务端引用校验），与线上 worker 同一代码路径；不进 `ai/jobs` 队列、不写任务库，因此不受 3/min、50/day、pending≤2 的账号配额约束。运行产物隔离在 `/var/lib/kb-eval/agent-run`。
- **脱敏**：默认只上传 `清单.json`（manifest.json）+ `摘要.md`（summary.md）+ 校验文件；`result.json`/`report.html` 含原文摘录，仅 `-IncludeFull` 显式上传。
- **幂等**：服务器端 `eval_archive.py` 校验 runId/文件清单/sha256/manifest 字段后原子归档 `runs/<runId>`；已存在则拒绝覆盖并返回重复状态。
- **退出码**：`测评.ps1` 返回 0=全过、100=有断言失败（报告正常）、1/2=环境或引擎错误。
- **基准集纪律**：测试题人工审核入基准集；模型失败不得自动修改标准答案。

## 依赖

Node.js（实测 v24）+ `npm ci`（锁定 promptfoo 0.124.1）+ OpenSSH 客户端（ssh/sftp/scp）+ Python 3（stdlib only）。
