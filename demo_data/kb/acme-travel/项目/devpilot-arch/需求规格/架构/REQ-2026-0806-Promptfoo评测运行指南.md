---
type: requirement
project: devpilot-arch
title: Promptfoo 检索与端到端评测运行指南
created: 2026-08-06
updated: 2026-08-06
---

# REQ-2026-0806 Promptfoo 检索与端到端评测运行指南

## 背景与目标

检索调参不能凭感觉。`rrf_k`、coverage、identifier bonus、rerank 或模型配置的变化，必须用固定基准集和真实接口验证。`eval/` 是独立 Promptfoo 子模块：本地 Windows 运行评测，对 Ubuntu 服务器上的 MCP 检索和 Agent 问答接口做真实调用，再把脱敏结构化结果归档到 `/var/lib/kb-eval`。

目标：

1. 区分检索评测、端到端问答评测和连通性冒烟。
2. 使用真实接口，不用 mock 替代服务行为。
3. 凭据不落盘，归档默认脱敏。
4. 通过率、Hit@1/Hit@3 和耗时口径一致，可横向比较。

## 设计决策与约束

### 三类配置

真实配置文件：

- `eval/promptfooconfig.yaml`：A 类 MCP 检索评测，provider `脚本/providers/mcp_tool.js`，并发 4。
- `eval/promptfooconfig.agent.yaml`：B 类 Agent 端到端问答，provider `agent_ask.js`，并发 6、delay 200。
- `eval/promptfooconfig.smoke.yaml`：3 题连通性冒烟，不计入正式基准统计。

A 类使用 `测试集/基准集.yaml`；B 类使用 `测试集/基准集-问答.yaml`；冒烟使用 `测试集/冒烟.yaml`。测试题必须人工审核入基准集，模型失败不得自动修改标准答案。

### 只读 MCP provider

`mcp_tool.js` 硬编码白名单：

```text
kb_list, kb_search, kb_read, kb_sync_status
```

写工具一律拒绝。检索评测只评估只读工具，不因为评测产生知识写入。

### agent_ask provider 走真实队列

当前仓库的 `agent_ask.js` 真实链路是：

```text
GET  /client/eval/settings
POST /client/eval/jobs
GET  /client/eval/result?id=<job_id>
```

请求使用账号绑定的 Bearer Key 和 `X-Knowledge-Path`，不兑换后台 Cookie；服务端要求公司负责人（owner）身份且具备 write role。任务体携带 `kind: "ask"`、`source: "eval"` 与 `expected_config_revision`。注意当前仓库并没有在这个 provider 中提交 `ask_agent`；“Agent 端到端”是评测套件名称，任务类型以文件内容为准。评测任务走同一真实 worker 与模型配置，不进入日常会话列表或普通追问上下文。

`eval/README.md` 中仍可见早期 `/api/admin/login` + `/api/admin/ai/jobs` 的描述；编写运维文档时以当前 provider 文件为准，并把 README 视作有版本演进的历史说明。

服务端代码读取 `KB_AI_UNLIMITED_OWNERS`（systemd 示例用 `DEVPILOT_AI_UNLIMITED_OWNERS` alias）对评测账号豁免配额，但这只豁免提交配额，不改变队列执行顺序。评测账号与日常问答共用 worker，批量评测可能挤占处理能力。

### 凭据约束

`eval/脚本/测评.ps1` 从 Windows 用户级环境变量读取：

- `knowledgePath`
- `DEVPILOT_MCP_AUTH` 或按公司 hash 派生的变量名
- 兼容旧名 `WEN_KB_MCP_AUTH`

Bearer Key 必须匹配 `^Bearer kbm_[A-Za-z0-9_-]{43}$`。脚本把值注入进程环境，不落盘、不写仓库。SSH 私钥由 `~/.ssh/config` 的 `aliyun` 别名管理，仓库不保存。

## 关键机制

### 一键入口

依赖为 Node.js（实测 v24）、`npm ci` 锁定的 promptfoo 0.124.1、OpenSSH 客户端和 Python 3 stdlib。

典型命令：

```powershell
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Smoke
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -Agent
powershell -ExecutionPolicy Bypass -File 脚本\测评.ps1 -AutoSync
powershell -ExecutionPolicy Bypass -File 脚本\同步.ps1 -All
```

默认添加 `--no-cache`，保证真实调用；只有显式 `-UseCache` 才允许 Promptfoo cache。

退出码：

- `0`：全部通过。
- `100`：存在断言失败，但报告正常生成。
- `1/2`：环境或引擎错误。

### runId 与本地产物

每次运行生成 `eval/报告/runs/<runId>/`，包含：

- `result.json`
- `report.html`
- `清单.json`
- `摘要.md`
- `cases.json`
- `同步状态.json`

`result.json` 与 `report.html` 可能含原文摘录。默认同步只上传 manifest、summary、cases 和 sha256 校验文件；只有显式 `-IncludeFull` 才上传完整文件。

### 服务器归档

服务器端 `eval_archive.py` 校验：

- runId 格式
- 文件清单
- sha256
- manifest 字段
- 单文件和整包大小限制

归档到 `/var/lib/kb-eval/runs/<runId>` 时采用原子语义。同一 runId 已存在会返回 duplicate，不覆盖旧记录。归档目录与知识库 `/var/lib/devpilot/library` 完全隔离。

### 调参快照

`eval/配置/` 中已有真实实验快照：

```json
hybrid-rrf-k10.json  {"mode":"hybrid","rrf_k":10,"embedding_timeout_s":10}
hybrid-rrf-k60.json  {"mode":"hybrid","rrf_k":60,"embedding_timeout_s":10}
hybrid-rrf-k200.json {"mode":"hybrid","rrf_k":200,"embedding_timeout_s":10}
```

这些文件只是实验配置快照，不是生产默认值。生产默认 `rrf_k=60` 仍由 `src/devpilot/knowledge/retrieval.py` 的 `RETRIEVAL_DEFAULTS` 决定。

## 指标口径

### 通过率

通过率是通过全部所需断言的题目占比。它不等于人工确认的事实正确率，也不代表模型答案可直接入库。

### Hit@1 / Hit@3

Hit@1 与 Hit@3 只按包含对应断言的题目计算。题目没有该断言时显示“未记录”，不能填 0 或按失败处理。

### 耗时

Provider 记录的是调用耗时。问答评测包含排队与轮询，因此不能等同于模型纯生成时间。检索评测则主要反映 MCP/检索路径延迟。

### 断言通过与扣分分开

例如 `missing_steps` 可以 `pass=true` 但 `score=0`。页面显示“通过 / 0”，不能把扣分抹掉。

### 对比条件

只有同类型、相同测试集与规则 SHA256 的运行才展示整体变化量。知识库版本、模型版本或配置版本不同，只能辅助比较共同题目。

## 边界与退化行为

1. Promptfoo 引擎失败与断言失败不同；前者不能当成质量回归。
2. 网络错误、超时、断言未通过要分别统计。
3. 评测账号豁免配额但仍共享单 worker，批量运行可能让普通用户排队。
4. `source=eval` 的旧数据重分类只能按任务编号、会话编号、公司与问题哈希核对，不按标题猜测。
5. 补充详情包绑定原 manifest SHA256，不重新执行模型。

## 运维注意事项

- 调参实验建议低峰运行，尤其是 `-Agent`。
- 不要用 `-UseCache` 验证线上真实变化；cache 只适合调试 harness。
- 同步失败先重试 `同步.ps1 -Retry`，不要重新调用模型。
- `cases.json` 虽经白名单导出，仍需人工确认题目和答案不含敏感生产明细。
- 评测结果页面只读，不在网页触发评测。

## 验收标准

1. 冒烟 3 题能证明 provider、断言和 MCP 真实调用链路可用。
2. 检索调参至少有同一测试集、同一规则 SHA 的前后对照。
3. 端到端报告记录实际 provider、model、配置版本和 source=eval。
4. 默认归档不包含 Bearer Key、授权头或完整 `result.json`。
5. duplicate runId 不覆盖服务器已有归档。

## 非目标

Promptfoo 评测不是完整事实核验系统，也不替代人工验收。它提供可重复、可比对的工程信号；最终检索配置仍要结合真实用户问题和线上失败样本评审。
