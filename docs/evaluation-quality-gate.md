# 评测质量门禁：CI 确定性 smoke

本文记录 P1-2 第一层质量门禁：把核心 Agent 质量链路的确定性 smoke 接入 CI。它不是完整模型评测，也不是生产探活；它回答的问题是：**当前 commit 是否破坏了系统最关键的质量链路。**

## 1. 为什么不直接把现有 Promptfoo smoke 放进 CI

`eval/promptfooconfig.smoke.yaml` 面向真实 MCP / 真实服务，适合人工或发布后的 live verification。直接放进 PR CI 会有三个问题：

1. 测到的是已部署旧版本，不是当前 commit；
2. 依赖生产服务、密钥、网络和模型额度，CI 会慢且不稳定；
3. 真实模型输出有波动，容易把模型波动误报成代码回归。

因此质量保障拆成两层：

| 层 | 环境 | 目的 | 是否阻塞 CI |
| --- | --- | --- | --- |
| deterministic smoke | CI 内临时目录、合成知识库、固定脚本化模型 | 验证代码级核心链路回归 | 是 |
| live evaluation / Promptfoo | 真实服务、真实模型、真实密钥 | 验证线上连通性和模型质量趋势 | 当前不作为每次提交门禁 |

## 2. 当前实现

代码位置：`scripts/eval_smoke.py`；CI 位置：`.github/workflows/ci.yml` 的 `Deterministic agent quality smoke` 步骤。

runner 在临时目录构建一篇合成中文知识文档，不访问网络、不读取密钥、不调用真实模型，然后执行五类关键检查：

| 用例 | 验证点 |
| --- | --- |
| `SMOKE-RETRIEVAL-HIT` | 合成知识库能命中目标故障文档，证明索引/检索主链路未断 |
| `SMOKE-RETRIEVAL-EMPTY` | 无意义查询返回空结果而不是异常，证明空结果语义稳定 |
| `SMOKE-TOOL-INPUT-BOUNDARY` | 非法 `limit` 被结构化拒绝，证明工具输入边界仍生效 |
| `SMOKE-TOOL-WHITELIST` | 非白名单工具不会执行，证明工具白名单仍是硬边界 |
| `SMOKE-AGENT-GROUNDED` | 固定脚本化模型经过 `kb_search` / `kb_read` / citation verification / bounded loop，最终产出有效引用回答 |

任一用例失败，脚本退出码为 1，CI 失败；全通过时输出 JSON 报告，包含每个用例的结构化 details。报告不写秘密、不访问用户知识库、不依赖生产状态。

## 3. 验证命令

```bash
.venv/bin/python scripts/eval_smoke.py --output /tmp/eval-smoke-report.json
.venv/bin/python -m pytest -q tests/test_eval_smoke.py
```

`tests/test_eval_smoke.py` 用真实子进程执行同一个 CLI，确保本地开发、pytest 和 CI 使用的是同一条门禁路径，而不是另一套测试替身。

## 4. 架构意义与面试表达

这层设计体现 **shift-left testing（测试左移）**、**deterministic smoke gate（确定性冒烟门禁）** 和 **hermetic test fixture（密闭测试夹具）**。

面试可以这样说：

> 我没有把真实模型评测直接塞进 CI，因为它慢、贵、依赖外部服务且有模型波动。CI 门禁使用 deterministic smoke：合成知识库和 scripted model 只验证系统链路，包括 retrieval、tool whitelist、input boundary、bounded tool loop 和 citation verification。真实 Promptfoo 评测保留为 live evaluation，用来观察模型质量和线上配置。这样把代码回归和模型质量波动分层，门禁既快又可信。

## 5. 当前边界

- 它验证系统链路，不评价真实模型聪明程度；
- 它使用小型合成夹具，不覆盖完整基准集；
- 它目前只覆盖知识检索与知识问答 Agent 的核心质量链路，研发 Agent 端到端 smoke 可作为后续增量；
- 阻止发布依赖团队遵守“CI 绿才发布”的纪律；后续可以把 release workflow 与该检查显式绑定。
