---
type: bug
project: gateway-infra
title: Redis 热点 pattern 穿透导致订单摘要读取降级
status: resolved
created: 2025-12-19
updated: 2025-12-23
---

# BUG-2025-1219 Redis 热点 pattern 穿透导致订单摘要读取降级

## 现象

2025-12-18 22:16，缓存平台告警 `ERR_CACHE_PENETRATION`：`cache:order:brief:*` pattern 5 分钟 miss 率从 8% 升至 91%，Redis Cluster 总 QPS 反而下降，但上游订单摘要接口 QPS 从 700 增至 5300。网关访问日志出现大量不同 `orderNo` 的 404 请求：

```text
2025-12-18 22:17:42.551 INFO  [traceId=cp-721be120] route=order-query-v1 client=partner-northstar
 upstream=order-core status=404 latencyMs=23 errorCode=NONE cache=MISS
2025-12-18 22:17:42.612 INFO  [traceId=cp-9a18cc77] route=order-query-v1 client=partner-northstar
 upstream=order-core status=404 latencyMs=21 errorCode=NONE cache=MISS
```

22:21 起，`hotkey_detector` 又输出 `ERR_CACHE_HOTKEY_DEGRADED`，因为 miss 请求集中在少量非法 pattern 上，Redis 代理 CPU 升高，正常订单摘要缓存读取 P95 从 4ms 升至 37ms。

## 根因

根因是合作方 `partner-northstar` 的新批量同步任务把内部流水号误当作 acme-travel 订单号，按 `cache:order:brief:{orderNo}` 对应接口批量轮询不存在订单。`CachePenetrationGuard` 本应缓存短 TTL 空值，但 2025-12-15 网关升级时，`cache.nullValue.enabled` 被配置中心灰度模板覆盖为 false。

因此每个不存在订单都直接穿透到 `order-core`。同时非法订单号前缀高度相似，Redis 代理将它们识别为热点 pattern，触发额外的热点统计与复制判断，放大代理 CPU。问题不是单个真实热点订单，而是“热点化非法 key pattern + 空值缓存失效”的组合。

## 排查步骤

### 1. 先确认缓存层是否真的异常

在 `redis-prod-03` 只读副本执行：

```bash
redis-cli -h redis-prod-03 -p 6380 INFO stats | grep -E 'keyspace_hits|keyspace_misses|instantaneous_ops_per_sec'
redis-cli -h redis-prod-03 -p 6380 SLOWLOG GET 5
```

结果显示 misses 增长 11 倍，但慢日志没有明显大 key 或阻塞命令。这说明瓶颈不是 Redis 数据结构本身，而是访问 pattern 改变。

### 2. 查看热点检测快照

```sql
SELECT key_pattern, node, qps, hit_ratio, avg_value_bytes, decision
FROM cache_hotkey_snapshot
WHERE window_start BETWEEN '2025-12-18 22:15:00' AND '2025-12-18 22:35:00'
ORDER BY qps DESC
LIMIT 10;
```

最高 pattern 是 `cache:order:brief:*`，`hit_ratio=0.02`，`avg_value_bytes=0`，决策为 `NULL_CACHE_RECOMMENDED`。这与正常热点 key 高命中率完全不同。

### 3. 还原 key 生成来源

网关日志不记录完整原始 key，只记录规范化 pattern、hash 和 trace。抽 20 个 trace 后发现请求路径中的订单号均为 `FR2025...` 形式，而 acme-travel 订单号应为 `OC` 前缀。联系合作方后确认其任务把自家流水号传入接口。

### 4. 检查防护开关

```bash
curl -s "https://config-center.internal/actuator/config/gateway-cache?instance=gateway-prod-02" \
  -H 'Authorization: Bearer <redacted>' | jq '.nullValue.enabled,.nullValue.ttlSeconds'
```

返回：

```json
{"nullValue":{"enabled":false,"ttlSeconds":30}}
```

配置版本 `CFG-20251215-GWCACHE` 的灰度模板确实把 enabled 覆盖为 false。模板原本只想调整 TTL，却包含了旧版默认完整对象。

### 5. 评估影响边界

`cache:inventory:hotel:*` hit ratio 正常，`cache:order:brief:*` 是唯一异常 pattern。`order-core` 查询本身返回 404 正常，没有错误码增长；风险主要是读流量放大和 Redis 代理降级。

## 解决方案

### 1. 止血

22:41 在配置中心单独修复 `gateway-cache.nullValue.enabled=true`，只推送该字段而不是完整对象。22:45 `CachePenetrationGuard` 开始对不存在订单写 30 秒空值标记。

同时对 `partner-northstar` 的 `order-query-v1` 启用临时 `PASS_WITH_HEADER` 限流策略，阈值 300 QPS，响应头添加 `X-Acme-Cache-Degraded: penetration-guard`。没有直接封禁合作方，因为仍有少量合法流量。

### 2. 合作方修复

合作方在 12 月 19 日 01:20 停用错误同步任务，改为先调用订单映射接口，再按有效 `OC` 订单号查询。网关组保留 7 天临时限流观察。

### 3. 防护长期修复

- `CachePenetrationGuard` 增加格式白名单：`cache:order:brief:*` 只允许 `OC` + 13–16 位数字，格式不符直接返回 404，不访问上游。
- 空值缓存配置拆分为独立 key，禁止被完整对象模板隐式覆盖。
- `hotkey_detector` 区分 `VALUE_HOTKEY` 与 `MISS_PATTERN_HOTKEY`；miss 型热点不触发热点复制，只触发穿透防护。
- 合作方批量任务接入评审要求提供 QPS、参数来源和错误订单号处理策略。

## 验证结果

- 12 月 19 日 10:30 使用 10 万个不存在的 `FR` 前缀订单号压测灰度节点，上游 QPS 稳定在 180 以下，Redis miss 型 pattern 被空值缓存吸收。
- 正常 `OC` 订单命中率为 92%，P95 缓存读取恢复到 5ms。
- 配置覆盖回归测试验证：修改 `ttlSeconds` 不会改变 `enabled`。
- 12 月 23 日复查 72 小时无重复投诉，`ERR_CACHE_PENETRATION` 未再触发。

## 适用范围

适用于 `cache:order:brief:*` 与 `CachePenetrationGuard` 保护的只读边缘缓存。其他缓存 pattern 不能直接复用订单号格式白名单；必须先定义自己的合法参数格式。本文不覆盖缓存雪崩场景，也不授权在 Redis 中使用 `KEYS` 排查。

## 来源

缓存平台组 2025-12-18 值班日志、`hotkey_detector` 快照、合作方 northstar 事故邮件、配置中心变更 `CFG-20251215-GWCACHE`、2025-12-23 复盘记录。
