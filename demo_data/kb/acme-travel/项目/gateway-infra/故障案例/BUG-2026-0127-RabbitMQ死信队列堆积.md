---
type: bug
project: gateway-infra
title: order-notify 死信队列堆积导致通知延迟
status: resolved
created: 2026-01-27
updated: 2026-01-31
---

# BUG-2026-0127 order-notify 死信队列堆积导致通知延迟

## 现象

2026-01-26 08:52，消息中间件告警 `ERR_RABBIT_DLX_BACKLOG`：`DLX.order-notify` 深度达到 18,430，最老消息年龄 6 小时 12 分。主队列 `order-notify` 深度不高，但企业客户订单状态通知延迟从 10 秒上升到 7–15 分钟。

```bash
rabbitmqctl list_queues name messages messages_ready messages_unacknowledged consumers | grep -E 'order-notify|DLX'
```

输出节选：

```text
order-notify               312   288    24    6
order-notify.retry.30s     4201  4190   11    0
DLX.order-notify           18430 18430  0     0
```

消费者实例没有全部宕机，说明不是单纯容量不足。部分订单状态变化最终能通过轮询补偿，但实时推送不可用。

## 根因

直接根因是 01-25 夜间 `order-core` 为订单取消通知新增 `rollbackStep` 字段，`notify-push-consumer` 的旧版反序列化器把该字段视为必填枚举之外的扩展对象，遇到特定 `rollbackStep=null` JSON 表示时抛出 `IllegalArgumentException`。消费失败后进入 30 秒重试队列，连续 5 次仍失败，最终转入 `DLX.order-notify`。

基础设施侧的问题是：

1. `rabbitmq_queue_topology` 已登记 schema owner，但消费端未启用兼容模式检查。
2. `DeadLetterReplayer` 只支持人工全量重放，没有按错误指纹限流重放。
3. DLX 深度阈值虽然存在，但缺少按最老消息年龄触发的升级，导致堆积超过 1 万后才电话通知值班。

## 排查步骤

### 1. 确认消息没有丢失

先在 `rabbit-prod-02` 只取一条消息且 requeue：

```bash
rabbitmqadmin get queue=DLX.order-notify count=1 ackmode=ack_requeue_true
```

返回消息头包含 `x-death`、`traceId` 和 `messageHash`，payload 中的客户信息已由采样工具脱敏。消息仍在 DLX，说明不是 broker 丢信，而是消费链路失败。

### 2. 统计 x-death 原因

抽样 100 条消息的 header，不保存完整 payload：

```text
reason=expired      0
reason=rejected     97
reason=maxlen       3
```

`rejected` 占绝大多数，指向消费者显式拒绝，而非 TTL 或队列长度。

### 3. 查看消费者异常

`notify-push-consumer` 日志：

```text
2026-01-26 02:12:17.318 ERROR [notify-push-consumer-3] [traceId=mq-7110ab42]
c.a.mq.notify.NotifyMessageDecoder       : decode failed queue=order-notify messageHash=9f0c...
java.lang.IllegalArgumentException: rollbackStep must be object
```

异常从 01-26 02:04 开始，和 `order-core` 发布窗口 01:55–02:10 完全重合。

### 4. 核对拓扑与版本登记

```sql
SELECT queue_name, exchange_name, routing_key, dlx_name, dlx_routing_key, consumer_group, version
FROM rabbitmq_queue_topology
WHERE queue_name = 'order-notify';
```

拓扑为 `order.events`/`order.notify`/`DLX.order-notify`/`order-notify.dead`，与项目说明一致，排除错误绑定。消费者镜像版本 `notify-push-consumer:1.18.2` 仍是旧 schema。

### 5. 判断是否能直接重放

从 `rabbitmq_dlx_replay_task` 查询，过去 24 小时没有重放任务。由于消费者尚未修复，直接重放只会让消息再次进入 DLX。值班组决定先修复 decoder，再小批量重放。

## 解决方案

### 1. 止血与兼容修复

10:08 将 `notify-push-consumer` 滚动升级到 1.18.3-hotfix：`rollbackStep` 允许 null、object 或缺省，未知字段按 JSON 原样保留但不参与业务判断。升级后新消息 5 分钟内恢复正常消费。

### 2. 受控死信重放

通过 `DeadLetterReplayer` 创建任务：

```text
queue_name=DLX.order-notify
from_time=2026-01-26 02:00:00
to_time=2026-01-26 10:30:00
batch_size=200
rate_limit=100 msg/s
operator=sre-oncall
approved_by=msg-lead
```

先按错误指纹抽样重放 200 条，确认无重复异常后分 6 批执行。`rabbitmq_dlx_replay_task` 记录 `message_hash` 与结果，不复制完整 payload。

### 3. 拓扑与 schema 防护

- `RabbitTopologyManager` 增加 `schema_contract_version` 字段，部署消费者时检查是否支持当前生产 schema。
- `order-core` 发布新增字段时必须遵循“生产者先兼容、消费者后升级”顺序；破坏性变更走接口变更流程。
- `DeadLetterReplayer` 增加按 `x-death.reason`、错误指纹和时间窗过滤，默认限速 100 msg/s。
- DLX 告警增加最老消息年龄：深度超过 1000 或年龄超过 30 分钟即 P2，超过 5000 或 2 小时即 P1。

### 4. 通知补偿

业务团队确认延迟通知不需要重发短信/邮件，只需恢复实时推送顺序。少量客户由客服主动告知状态刷新延迟。

## 验证结果

- 01-26 13:40 DLX 深度降为 0，主队列 P95 投递延迟恢复到 8 秒。
- 使用包含 `rollbackStep=null`、缺失字段、未知扩展字段的三类消息做消费者回归，全部正常 ack。
- 重放后抽样 50 个 `message_hash`，没有发现重复推送同一最终状态；消费端幂等键按订单号+事件时间生效。
- 01-31 复查一周，DLX 日均深度小于 20，均为人工测试消息。

## 适用范围

适用于 `order.events`/`order-notify`/`DLX.order-notify` 拓扑和使用 `DeadLetterReplayer` 的消息。其他队列不能照搬 100 msg/s 重放阈值，必须根据消费者容量评估。本文不说明消息 payload 的业务合法性判断。

## 来源

消息中间件组 2026-01-26 告警记录、`rabbitmq_dlx_replay_task` 任务 `DLR-20260126-03`、`notify-push-consumer` hotfix 发布单、2026-01-31 复盘纪要。
