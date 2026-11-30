---
type: requirement
project: devpilot-arch
title: Milvus 三路召回、严格新鲜度与 RRF/score_kind 设计
created: 2026-08-04
updated: 2026-08-04
---

# REQ-2026-0804 Milvus 三路召回、严格新鲜度与 RRF/score_kind 设计

## 背景与目标

中文运维知识同时包含自然语言描述、错误片段和精确标识符。单一 dense embedding 擅长改写后的语义查询，却容易稀释 `stop_and_confirm`、`ident_tokens` 这类精确字符串；单一 BM25 又难以处理同义改写。

DevPilot 在 `src/devpilot/knowledge/vectors.py` 使用每公司独立 Milvus Lite 数据目录，在 `src/devpilot/knowledge/retrieval.py` 做 Python 侧融合。目标：

1. 每公司物理隔离，查询不跨公司。
2. dense、正文 BM25、标识符 BM25 三路召回互补。
3. RRF 融合保留每路 rank 归因。
4. rerank 与 RRF 分数量纲不能混排。
5. 只返回账本已发布且仍是当前文档的 chunk。

## 设计决策与约束

### Milvus Lite 单进程约束

`vectors.py` 文件头明确说明：后端是唯一打开 vectors 目录的进程，因为 milvus-lite 一个数据目录只允许一个进程。索引写来自进程内 resident worker 或管理员动作，查询路径不触发索引。

每公司 store 名称来自公司标识，访问名是 alias。`ensure_collection()` 初次创建 `<name>_v1` 并建 alias；全量重建时 `begin_rebuild()` 创建 `<name>_v<timestamp>`，`finish_rebuild()` 先移动 alias，再删除旧 physical collection。

### schema 与索引

真实 schema 字段：

- `chunk_id` VARCHAR primary key
- `text` VARCHAR(8192)，Jieba analyzer
- `ident` VARCHAR(4096)，standard analyzer
- `sparse_text`、`sparse_ident` SPARSE_FLOAT_VECTOR
- `dense` FLOAT_VECTOR，`dim = DIM = 1024`
- `path`、`project`、`doc_type`、`status`、`heading`、`doc_sha`
- `start_line`、`end_line`

dense 索引是 `FLAT` + `COSINE`。两个 sparse 字段使用 `SPARSE_INVERTED_INDEX` + `BM25`，参数来自检索配置中的 `bm25_k1`、`bm25_b`，默认 1.2/0.75。

### `ident_tokens` 的精确语义

`ident_tokens(text)` 只处理匹配 `IDENT = [A-Za-z_][A-Za-z0-9_]{2,}` 的 ASCII 标识符。对每个 token：

1. 加入完整小写形式。
2. 用正则 `([a-z0-9])([A-Z])` 拆 camelCase。
3. 把 `_` 替换为空格再拆 snake_case。
4. 各部分小写。
5. `dict.fromkeys` 去重并保序拼接。

因此 `stop_and_confirm` 会同时保留 `stop_and_confirm`、`stop`、`and`、`confirm`；camelCase 输入也同样保留完整小写及拆分片段。中文正文不由这个函数分词，仍走 `text` 的 Jieba analyzer。

### 文档类型不是 frontmatter 直抄

`doc_scalars(path)` 按路径映射：

- 含 `故障案例` → `bug`
- 含 `需求规格` → `req`
- 文件名为 `项目说明.md` → `spec`
- 位于 `共享知识` → `shared`
- 其他 → `doc`

项目名取 `项目/<project>/...` 的第二段。检索 filter 再按 `kb.allowed_projects`、`kb.shared_read` 和请求 project/doc_type 生成 scalar expression。

## 关键机制

### 三路召回

`_hybrid()` 真实构造：

```python
legs = {
    "dense": store.search_leg("dense", [qv], expr, cfg["dense_candidates"]),
    "bm25": store.search_leg("sparse_text", [query], expr, cfg["bm25_candidates"]),
    "ident": store.search_leg("sparse_ident", [query], expr, cfg["bm25_candidates"]),
}
```

默认配置中 `dense_candidates=50`、`bm25_candidates=50`、`rrf_k=60`、`top_k=10`。配置经 `retrieval_settings()` 白名单和范围校验，未知 key 会被拒绝。

### 严格新鲜度

融合前先读取：

- `fresh_doc_shas(company)`：path → 最新 indexed doc_sha
- `published_chunks(company, paths)`：path → 已发布 chunk_id 集合

只有同时满足以下条件才保留命中：

```python
fresh.get(h["path"]) == h["doc_sha"]
and h["chunk_id"] in published[h["path"]]
```

这是必要的，因为 `INDEX_FP` 进入 `chunk_id`。指纹换代后，同一 `doc_sha` 的旧 chunk 可能尚未从 Milvus 删除；仅比较 doc_sha 会错误放行旧语义块。

### 发布协议

`publish_document()` 的顺序固定：

1. 补齐目标 chunk。
2. 复核目标集合完整。
3. SQLite 账本 `BEGIN IMMEDIATE` 提交 docs/chunks。
4. 清理陈旧 chunk。

代码注释明确：账本事务提交是发布点。提交前崩溃，旧版本在账本和 Milvus 中完好；提交后崩溃，新旧并存但读侧只放行账本清单。

### Python 侧 RRF

`_rrf_merge(leg_hits, k)` 的公式：

```python
score[cid] += 1.0 / (k + rank)
```

rank 从 1 开始。函数保留 `legs[cid][leg] = rank`，供 debug panel 和后续过滤使用。注释说明数学与引擎 RRFRanker 相同，但 Python 侧保留归因。

### bonus 与 dense-only 下限

RRF 后加入以 rank unit 归一的加成：

```python
rank_unit = 1.0 / (cfg["rrf_k"] + 1)
```

加成项包括 coverage、identifier、title/heading、resolved。除数 3.0/2.0/5.0/0.2 是有意的默认权重归一，不是随意常数。

如果命中只来自 dense，且 `distance < dense_min_similarity`（默认 0.4），直接过滤。这个下限只用于 dense-only，避免低质量语义结果挤掉精确标识符命中；多路命中的结果不按该规则删除。

### coverage_floor 不硬过滤

`_hybrid()` 注释明确：`coverage_floor is deliberately NOT applied here`。改写查询字面覆盖率低，却正是 dense leg 的价值；硬过滤会删除 hybrid 新增的赢点。coverage 只作为加分信号。

### rerank 与 `score_kind`

启用 `hybrid_rerank` 或 `rerank_enabled` 时，前 `rerank_candidates` 个候选调用 Bailian `gte-rerank-v2`。输出结果的：

```python
"score_kind": "rerank" if c.get("rerank") is not None else "rrf"
```

旁边注释直接说明量纲：精排分（0~1 相关性）和 RRF 融合分（约 0.03）不能互相比较。rerank 异常时状态为 `skipped`，按 RRF 顺序返回。

## 边界与退化行为

1. `store.available()` 为假时 hybrid 抛错，外层 `retrieve()` 降级到 SQLite FTS5 lexical。
2. `embedding` 数量不符抛 `RetryableIndexError`；维度不是 1024 或含非有限数抛 `ValueError`。
3. `scan_blocks()` 会跳过含疑似凭据的 chunk；全文都敏感时记 `sensitive_only`。
4. 单文档超过 `MAX_DOC_CHUNKS = 512` 抛 `too_many_chunks`，不会半发布。
5. 读取原文时 doc_sha 已变化属于并发更新正常事件，命中丢弃并计入 `stale_dropped`。
6. `rerank` 分数只表示检索相关性，不是答案置信度。

## 运维注意事项

- 排查召回先看返回的 `legs`：dense-only、bm25-only、ident-only 或多路命中含义不同。
- 不要跨 `score_kind` 比较分数；只在同一量纲内看分布。
- 调整 `rrf_k` 会改变所有 rank unit 加成，不应只观察单次查询。
- `KB_EVAL_BAILIAN_KEY` 只用于离线评测；线上通过 Jobs secret channel 读取模型密钥。
- Milvus Lite 数据目录不能由第二个后端或临时脚本同时打开；离线分析必须用复制目录或只读账本。

## 验收标准

1. 查询精确标识符时 ident leg 有 rank 归因。
2. 指纹换代期间旧 chunk 不会因 doc_sha 相同而越过 published whitelist。
3. rerank 失败后结果仍可返回，但 `score_kind` 保持 `rrf`。
4. dense-only 低相似命中被 `dense_min_similarity` 过滤。
5. 检索配置出现未知 key 时保存失败，不静默接受。

## 非目标

本设计不保证 embedding/rerank 的外部服务可用，也不把检索分数当作最终答案可信度。答案生成仍必须在 `ai/worker.py` 中校验引用与原文行号。
