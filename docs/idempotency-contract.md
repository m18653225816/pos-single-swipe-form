# 消费登记幂等契约（客户端 ↔ 刷卡助手）

**版本：** 2.9.0  
**适用范围：** `POST /api/swipes` 单笔登记；流水线逐笔登记复用同一契约  
**状态：** 客户端已按本契约发送；helper 侧唯一约束/去重仍需实现（当前 helper 3.1.1 会接受 `request_id`，但不据此去重）

## 1. 为什么需要

现场网络抖动或 API 超时时，客户端无法判断“服务端是否已经写入”。如果直接重试，可能同一张卡、同一台 POS 在同一周期被记两笔，造成对账差异。因此每次提交都要带一个客户端生成的幂等标识，由服务端保证同一标识最多写入一次。

## 2. 客户端行为（已实现）

每次点击「确认记消费」或流水线单笔登记时：

1. 生成 `request_id = uuid4().hex`（32 位十六进制，无连字符）。
2. 请求体：

```json
{
  "bill_id": 4,
  "pos_id": 5,
  "request_id": "9f1c2b7e4a6d4f0e8b3c5a7d9e1f2a3b"
}
```

3. 同时发送请求头：

```text
X-Request-ID: 9f1c2b7e4a6d4f0e8b3c5a7d9e1f2a3b
Content-Type: application/json
Authorization: Bearer <api_token>   # 配置了 token 时
```

4. **超时/连接中断不自动重试**。界面提示“结果未知，请刷新对账”，由操作员先核对当天流水，再决定是否重新提交。
5. 同一张卡 + 同一台 POS 在 4 秒内重复触发时，客户端直接拦截，不产生第二次请求。
6. 每次请求的 `request_id` 写入本地日志，便于与服务端记录对照。
7. 结果未知（超时 / 连接中断）时，客户端保留该卡 + POS 的 `request_id`；操作员核对后再次提交同一卡 + 同一 POS 时**复用同一个 id**，由服务端去重。成功写入后清除。若服务端返回 `idempotent_replay: true`，界面提示“已存在（未重复记账）”。
8. 待定 `request_id` 仅保存在本次运行内存中；程序重启后请按日志中的 `request_id` 对账，确认未记账再提交。

## 3. 服务端要求（helper 待实现）

### 3.1 唯一约束

`swipe_records`（或 helper 实际写库表）增加可空唯一列：

```sql
ALTER TABLE swipe_records
  ADD COLUMN request_id VARCHAR(64) NULL,
  ADD UNIQUE KEY uk_swipe_request_id (request_id);
```

- `request_id` 允许为空，兼容旧客户端与手工补录；空值不参与唯一冲突（MySQL 唯一索引对多个 NULL 不冲突）。
- 长度限制 64，服务端应拒绝超长值（HTTP 422/400），不要截断后写入。

### 3.2 写入语义

对 `POST /api/swipes`：

1. 若请求带 `request_id`，先按该值查询。
2. 已存在：**不新增记录**，返回既有记录，HTTP 200（或 201），响应中带 `"idempotent_replay": true`。
3. 不存在：正常写入；若并发插入触发唯一键冲突，捕获后按“已存在”返回既有记录，而不是 500。
4. 请求未带 `request_id`：保持现有行为，仅做业务校验后写入。
5. 业务校验（卡不存在、POS 不存在、卡状态不允许等）仍应返回 4xx，不得用幂等逻辑掩盖。

建议响应：

```json
{
  "id": 12345,
  "bill_id": 4,
  "pos_id": 5,
  "request_id": "9f1c2b7e4a6d4f0e8b3c5a7d9e1f2a3b",
  "idempotent_replay": false
}
```

### 3.3 作用域与有效期

- `request_id` 全局唯一，不按日期或 POS 重置。
- 至少保留一个完整账单周期（建议永久保留，随流水归档）。
- 不得把 `request_id` 用作业务主键或对外展示编号。

## 4. 流水线工具

- 流水线默认只规划，现场登记需显式开启：`POS_ENABLE_PIPELINE=1` 或配置 `pipeline_execute_enabled=true`。
- 批量执行只处理 `status == "ready"` 的卡片；`repaid` / `swiped` 自动跳过并在确认框提示数量。
- 每一笔都单独生成 `request_id`，逐笔调用 `POST /api/swipes`，不调用 `/api/swipes/batch`。
- 某笔超时后该笔标记失败，继续后续卡片；操作员需按日志中的 `request_id` 对账。

## 5. 验收用例

| 场景 | 预期 |
|------|------|
| 同一 `request_id` 连续提交两次 | 只产生 1 条流水，第二次标记为重放 |
| 两个不同 `request_id` 提交同一卡同一 POS | 按现有业务规则处理（可能 2 条，由状态/周期校验决定） |
| 请求超时后客户端不自动重试 | 无重复写入；日志保留 `request_id` |
| 超时后操作员重新提交同一卡 + 同一 POS | 复用同一 `request_id`，服务端只保留 1 条流水 |
| 旧客户端不带 `request_id` | 行为不变 |
| `request_id` 超过 64 字符 | 4xx，且不写库 |
| 并发同 `request_id` | 1 条成功写入，其余返回同一记录 |

## 6. 兼容与回滚

- 客户端新增字段为向后兼容字段；helper 未实现去重时，功能不劣化，只是仍存在超时重试风险。
- helper 增加唯一索引前需检查历史数据是否已有重复非空 `request_id`；历史行应为 NULL。
- 若需回滚，删除唯一索引即可，客户端无需发版。
