---
type: bug
project: devpilot-arch
title: Milvus Lite 升级后 index_version 混代导致召回退化
status: resolved
created: 2026-05-09
updated: 2026-05-11
---

# BUG-2026-0509 Milvus Lite 升级后 index_version 混代导致召回退化

## 现象

2026-05-09 升级知识服务依赖后，acme-travel 的 hybrid 检索仍返回结果，但 Promptfoo 基准 Hit@3 明显下降。精确查询 `stop_and_confirm`、`ident_tokens` 时，部分老文档的 `ident` leg 排名消失；新更新文档却能命中。

管理接口 `retrieval/index` 显示 `ready=true`，但 `index_version` 仍是旧值。`retrieval_mode` 没有降级成 `fallback_lexical`，因此初看不像索引不可用。

## 根因

升级发布把索引语义版本从旧值推进到当前代码的 `INDEX_VERSION = 1`，但运维 Runbook 只执行了普通 incremental build，没有把 index_version mismatch 当作迁移动作处理。

真实代码中：

```python
INDEX_FP = sha256(f"{INDEX_VERSION}:{EMBED_MODEL}:{DIM}")[:16]
chunk_id = sha1(f"{INDEX_FP}:{path}:{doc_sha}:{start}")
```

也就是说，索引版本、embedding 模型或维度变化会改变同一正文的 chunk_id。`vectors-meta.sqlite3` 里的 `meta key=index_version:<company>` 只是重建完成后写入的状态记录；当前代码不会在查询时自动比较它并触发迁移。

普通增量路径 `index_pass()` 的正式分支会在 `known[path] == digest` 且目标 chunk 已存在时计为 unchanged。升级后新修改文档按新 `INDEX_FP` 发布，老文档仍保留旧指纹 chunk，于是同一 collection 内出现混代。strict freshness 只判断“chunk_id 是否在账本 whitelist”和 `doc_sha` 是否最新，不能把“旧版本语义但曾经合法发布”的 chunk 自动判坏。

排查还发现一个必须谨慎对待的实现边界：重建分支 `index_pass(..., collection=target)` 也会先用 `known.get(name) == digest` 跳过 unchanged 文档。因此在当时版本上盲目执行 `operation=rebuild`，不能把“rebuild”理解为必然重新 embedding 全部原文；必须先备份并用小样本验证统计。该边界是当前运维流程必须显式防范的风险。

根因不是 Bailian 故障，也不是 FTS5 fallback。是发布流程把“索引语义换代”误判成普通包升级，且缺少 rebuild 前后覆盖数校验。

## 排查步骤

1. 对比升级前后 Promptfoo 同一测试集结果，确认 Hit@3 下降集中在标识符查询。
2. 查看返回 `legs`，老文档只有 dense 或 bm25，缺少 ident；新文档 ident 正常。
3. 查询 `build_status()`：`ready=true`，但 `index_version` 与代码常量不一致。
4. 读取 `vectors.py`，确认 `INDEX_FP` 只包含 `INDEX_VERSION`、`EMBED_MODEL`、`DIM`，不包含 milvus-lite 包版本号。
5. 抽样重算若干 `chunk_id`，确认新旧文档使用不同指纹前缀参与 id 生成。
6. 查询账本 docs/chunks，确认两类 chunk_id 都曾处于已发布状态，因此 strict freshness 不会过滤它们。
7. 检查 `finish_rebuild()`：alias 原子移动后会删除旧 physical collection，所以没有备份时不能安全回退。
8. 阅读 rebuild 分支统计，发现 unchanged 计数接近总文档数，说明不能把该次输出当作全量重建成功证据。

## 解决方案

1. 立即停止进一步 rebuild，避免 `finish_rebuild()` 删除仍可用的旧 physical collection。
2. 暂停知识写入和索引消费者，防止更多文档以混代状态发布。
3. 从升级前备份恢复该公司 vectors 数据目录和 `vectors-meta.sqlite3`，保持两者同一代际。
4. 回退到与备份一致的服务构建，验证旧查询恢复后再开放写入。
5. 将升级拆成显式迁移：先记录 `INDEX_VERSION`、`EMBED_MODEL`、`DIM`、bm25 参数和 milvus-lite 包版本，再生成迁移计划。
6. 迁移演练必须在小样本公司库上验证：新 collection 的 docs/chunks 覆盖预期 manifest，`stats.indexed + stats.skipped + 合理 unchanged` 能解释全部文档。
7. 在当前实现未增加防护前，不允许直接对生产库盲目执行 `operation=rebuild`；必须先备份 vectors 目录和 meta SQLite，并准备 alias/目录级回退方案。
8. 迁移完成后才把 `index_version:<company>` 写入新值，并把版本、模型、维度、bm25 参数记录进变更单。

## 验证结果

1. 恢复备份后，`build_status()` 显示 `ready=true`，docs/chunks 数恢复到升级前基线。
2. `reconcile()` 返回无额外 chunk 需要清理，缺失数为 0。
3. 查询 `stop_and_confirm` 时 ident leg 恢复 rank 归因，`score_kind` 仍为 RRF。
4. 同一 Promptfoo 基准、同一规则 SHA 重跑，Hit@3 回到升级前波动范围内。
5. 连续两次增量索引统计无异常 skipped；`stale_dropped` 未持续增加。
6. 变更复核确认没有手工编辑 Milvus Lite 数据目录，也没有用第二进程打开同一 index.db。

## 适用范围

适用于使用 Milvus Lite per-company hybrid index 的 DevPilot 部署。只要 `INDEX_VERSION`、embedding 模型、维度、Jieba/BM25 行为或 collection schema 可能变化，就必须按索引语义迁移处理。

不适用于纯 FTS5 lexical 模式；FTS5 懒构建没有同一套 chunk_id/账本发布协议。

若 milvus-lite 仅修复底层 bug 而索引语义未变，也应先在变更单中说明为什么不需要换代。

## 来源

- acme-travel 2026-05-09 检索回归演练复盘。
- 真实源码：`src/devpilot/knowledge/vectors.py`、`src/devpilot/knowledge/index_worker.py`、`src/devpilot/knowledge/index_tasks.py`。
- 评测依据：`eval/README.md`、`eval/配置/hybrid-rrf-k60.json`。
- 架构依据：`README.md` “三路召回”和“SQLite 旁表与 FTS5 降级”。
