---
type: bug
project: pms-sync
title: PMS XML 命名空间升级后房态解析失败
status: resolved
created: 2026-05-27
updated: 2026-05-30
---

# BUG-2026-0527 PMS XML 命名空间升级后房态解析失败

## 现象

2026-05-27 02:30，澜庭云 PMS 对 `NJGL03` 进行供应商小版本升级。升级后中央房态 28 分钟未更新，`PmsXmlGateway` 连续报：

```text
ERR_PMS_XML_SCHEMA hotel=NJGL03 operation=RoomStateResponse
reason=unexpected namespace expected=urn:lanting-pms:v2 actual=urn:lanting-pms:v2.1
```

供应商报文开头为：

```xml
<lantPms:RoomStateResponse xmlns:lantPms="urn:lanting-pms:v2.1">
  <hotelCode>NJGL03</hotelCode>
  <stayDate>2026-05-27</stayDate>
  <eventSeq>991204</eventSeq>
```

在此期间 `RoomStateSnapshotService` 没有新数据，前台看到的中央房态停留在 02:25。库存推送未立即中断，但 drift 风险升高。

## 根因

供应商将命名空间从 `urn:lanting-pms:v2` 改为 `urn:lanting-pms:v2.1`，但报文字段结构与 v2 完全兼容。中央解析器采用“命名空间字符串精确匹配”且没有版本协商，导致所有响应被当成 schema 错误丢弃。

第二个问题是升级窗口发生在夜审前后。运维只检查 PMS 登录页面可用，没有执行接口探针；中央错误率告警因阈值设置为连续 30 分钟，直到 02:58 才通知前厅技术组。

## 排查步骤

### 1. 查看解析错误分布

```sql
SELECT operation,error_code,COUNT(*) cnt,MAX(created_ts) last_seen
FROM pms_interface_error
WHERE hotel_code='NJGL03'
  AND created_ts >= '2026-05-27 02:20:00'
GROUP BY operation,error_code;
```

`RoomStateResponse/ERR_PMS_XML_SCHEMA` 每分钟出现，其他操作正常，排除了 VPN 或门店网络整体故障。

### 2. 抓取脱敏响应头

网关采样显示 HTTP 200、Content-Type 为 `text/xml; charset=utf-8`，响应体完整。错误不是编码或截断，而是 namespace。

### 3. 对照供应商变更单

澜庭云变更单写着“兼容字段不变，仅命名空间增加 minor 版本”。该说明未同步给前厅技术组，变更审批里也没有接口 conformance 检查项。

### 4. 验证事件序号

最后一次成功 `pms_event_seq=991188`，供应商当前已到 991204。存在 16 个事件空洞，必须全量补偿，不能简单从最新值继续。

## 解决方案

1. 解析器改为支持显式白名单：`urn:lanting-pms:v2` 与 `urn:lanting-pms:v2.1`。
2. minor 版本只在字段兼容时接受；major 版本或未知 minor 仍报 `ERR_PMS_XML_SCHEMA`。
3. 对 `NJGL03` 立即触发全量房态快照，补齐 02:25–02:58 之间漏掉的事件。
4. 将接口探针纳入供应商升级检查，至少验证房态、订单查询和取消三类操作。
5. 告警阈值从连续 30 分钟降为连续 5 分钟，并按门店升级窗口临时提高优先级。
6. 与澜庭云约定 minor namespace 变更提前 7 天通知，并先在 sandbox 跑 conformance。

## 验证结果

1. v2 与 v2.1 样本在测试环境均解析成功。
2. 伪造 `v3` namespace 仍被拒绝，未放宽成任意字符串。
3. 全量补偿后 `pms_event_seq` 追到 991204，维修房与在住房数量一致。
4. `PmsStateReconciler` 连续两轮无新增 drift。
5. 2026-05-30 复盘确认未造成超售或到店无房，但有一次库存推送延迟 31 分钟。

## 适用范围

适用于澜庭云 XML 接口及所有混合 XML/JSON 渠道回执。兼容性判断必须基于 schema 版本策略，不得为恢复服务而关闭全部校验。

## 来源

- 澜庭云 2026-05-27 供应商升级通知。
- 前厅技术组接口错误采样与补偿记录。
- 运维组 2026-05-27 告警时间线。
- pms-sync 2026-05-30 多版本 schema 测试结果。
