> **归档说明（2026-07）**：本文档为早期「批量多选」设计，**不是**当前落地范围。
> 现行产品见 [requirements.md](./requirements.md) 与 [single-swipe-design.md](./single-swipe-design.md)（单机单卡 + 检索 + POST /api/swipes）。

# 选中 POS · 批量选卡消费 — 设计文档

## 1. 文档信息

| 项 | 内容 |
|----|------|
| 项目 | POS 批量消费 Form（独立仓库 `pos-batch-consume-form`） |
| 版本基线 | Form `1.0.0`（对接刷卡助手 3 API） |
| 端口 | `8767` |
| 文档状态 | 设计定稿（实现前） |
| 实现形态 | **独立本地 Form 桌面程序**（本仓库）；Web 看板见 `pos-swipe-helper-three` |
| 相关仓库 | `ignativs1/pos-batch-consume-form`（本项目）；API 源 `ignativs1/pos-swipe-helper-three` |
| 数据源 | 外部 MySQL `AccountManager`（与现网一致） |

### 1.1 目标一句话

**先选中一台 POS，再勾选多张银行卡，一次确认后批量写入消费（刷卡）记录；操作路径短、界面直观，适合现场连点。**

### 1.2 非目标（本期不做）

- 不改还款业务规则与 `POST /api/repayments` 语义。
- 不强制改造主看板拖拽单笔流程（Form 程序独立窗口，互不干扰）。
- 不引入真实交易金额采集（与现网单笔一致：`Amount = 0`，仅记「该 POS 对本卡消费过」）。
- 不做跨 POS 混合批量（一批只绑定一台 POS）。
- 不做批量撤销 UI（若误记，沿用现有数据侧处理方式）。

---

## 2. 业务背景

### 2.1 现状

| 能力 | 现状 |
|------|------|
| 选 POS | 看板 `selectedPosId` / `GET /api/dashboard?pos_id=` |
| 记消费 | 单笔 `POST /api/swipes`：`{ bill_id, pos_id }` |
| 交互 | 点卡、拖卡到消费区、拖 POS 到卡 |
| 「已刷」 | **本卡当前账单周期内，该 POS 已有 `SwipeRecord`** |
| 「已还」 | 本还款周期已有还款记录；状态 `repaid` |
| 单笔再刷 | 前端 `confirm` 后允许；后端不硬拦 |

现场一台 POS 连续刷多张卡时，单笔确认重复、路径长，需要 **批量选卡 + 一次总确认**。

### 2.2 本期场景（主路径）

```text
操作员拿到某一台 POS
  → 打开本地 Form「批量消费」
  → 点选 / 下拉锁定该 POS
  → 列表只展示（或默认聚焦）该 POS 可处理的卡
  → 勾选多张卡（含「已还」卡，若需要）
  → 点「批量记消费」
  → 系统弹出确认清单（含需特别确认的卡）
  → 确认后逐条写入 SwipeRecord
  → 展示成功/失败摘要，列表刷新
```

---

## 3. 业务规则（定稿）

### 3.1 选中 POS

- 一批消费 **有且仅有一台** 目标 POS。
- POS 必须存在且 `Status = 1`（启用）；否则整批拒绝提交。
- 切换 POS 时：清空已勾选卡（避免跨机误记）。

### 3.2 卡状态与是否允许记消费

| 卡状态（相对当前选中 POS） | 是否允许进入批量 | 提交前是否需确认 |
|----------------------------|------------------|------------------|
| `ready`（可刷）且本周期该 POS 未用过 | ✅ 默认可勾选 | **整批一次确认即可**（清单确认） |
| `swiped`（本周期本 POS 已刷） | ✅ 可勾选 | **必须确认**（清单中标红/警告） |
| `repaid`（本期已还） | ✅ **允许刷卡** | **必须确认**（清单中标红/警告） |
| 账单/卡停用 `BillStatus ≠ 1` | ❌ 不可勾选 | — |
| POS 停用 | 整批不可提交 | — |

**关键定稿（按产品要求）：**

1. **已还（`repaid`）允许刷卡。**
2. **已还卡刷卡前必须确认**（不可静默写入）。
3. 本周期同 POS 再刷（`swiped`）同样允许，但 **必须确认**（与现网单笔精神一致，批量不可绕过）。
4. 若勾选列表中 **存在任意一张需特别确认的卡**（已还 / 已刷 / 本周期同 POS 再记），则提交前 **必须弹出确认对话框**；用户取消则 **整批不写库**。
5. 若全部为「干净可刷」的 `ready` 卡：仍建议 **一次清单确认**（防误触全选），文案可较弱（「确认用 XX 记 N 笔？」），不拆成 N 次弹窗。

### 3.3 确认交互原则（操作方便、直观）

- **禁止**对每张卡弹一次 `MessageBox`（N 次确认会毁体验）。
- **只弹一次**总确认窗：列出全部将写入的卡；需特别注意的卡置顶并用醒目标记。
- 确认窗提供：
  - 目标 POS 名称
  - 合计笔数
  - 清单（银行 · 持卡人 · 卡名 · 状态标签）
  - 需确认条数摘要，例如：`其中已还 2 张、本周期已刷 1 张`
  - 按钮：**取消** / **确认记 N 笔**
- 确认窗打开时，主窗体可选卡列表只读，防止改勾选导致确认内容与提交不一致（或提交前以确认窗快照为准）。

### 3.4 写入规则

- 表：`SwipeRecord`（与现网一致）。
- 字段：`BillId`、`PosId`、`SwipeDate=now`、`Amount=0`。
- 同一请求内 `bill_ids` **去重**；同一 `bill_id` 只写一笔。
- 单批上限建议：**50** 张（防误操作；可配置）。
- 事务策略：**逐条提交**（部分成功优于全失败）。
  - 成功写入的保留；
  - 失败的在结果区逐条展示原因；
  - 不因第 k 张失败回滚前 k−1 张。

### 3.5 「已刷」定义（不变）

与看板一致：对某卡取 **当前账单周期** `[cycle_start, cycle_end)`，若存在  
`SwipeRecord.BillId = 该卡 AND PosId = 选中 POS AND SwipeDate ∈ 周期`  
则该卡在「当前 POS 视角」为 **本期已刷**。

已还定义沿用现有 `create_repayment` / dashboard 还款周期逻辑，Form 侧以接口返回的 `status` 为准，不在客户端自造规则。

---

## 4. 实现形态：本地 Form 程序（推荐首发）

### 4.1 为什么用本地 Form

| 诉求 | Form 方案 |
|------|-----------|
| 操作方便直观 | 固定布局、大按钮、勾选列表、键盘友好 |
| 现场少分心 | 独立小窗，不依赖浏览器标签/看板拖拽 |
| 与 3 号实例解耦 | 调本机 `http://127.0.0.1:8767` API，或直连只读+写刷卡接口 |
| 快速落地 | WinForms / WPF / Python `tkinter`·`PySide` 均可 |

### 4.2 推荐技术选型（择一即可）

| 方案 | 说明 | 建议 |
|------|------|------|
| **A. Python + PySide6 / tkinter** | 与现后端同语言；打包 `pyinstaller` 成 exe | **首选**（维护成本低） |
| B. C# WinForms / WPF | Windows 原生体验好 | 团队熟悉 .NET 时选用 |
| C. 仅 Web 页内批量模式 | 复用 `app/static` | 作为二期对齐，不阻塞 Form |

**首发交付：方案 A 或 B 的本地 Form + 服务端批量 API。**  
Form **不直连写库**（推荐）：统一走 HTTP API，权限、校验、版本集中在服务端。

### 4.3 部署关系

```text
┌─────────────────────┐     HTTP      ┌──────────────────────────┐
│  本地 Form 程序      │ ───────────► │  pos-swipe-helper-three  │
│  (本机桌面)          │  8767        │  FastAPI + 现有 DB 访问   │
└─────────────────────┘               └────────────┬─────────────┘
                                                   │
                                                   ▼
                                          MySQL AccountManager
```

- 默认 API Base：`http://127.0.0.1:8767`（可配置，写入 Form 旁 `.env` 或 `config.json`）。
- 服务未启动时：Form 启动自检，提示「请先启动刷卡助手 3」，并给出 `scripts/start-local.sh` / Docker 提示。

### 4.4 程序目录（本独立仓库）

```text
pos-batch-consume-form/
  README.md
  VERSION / RELEASE_SUMMARY           ← 顶部版本行
  docs/
    requirements.md                   ← 项目需求
    batch-pos-consume-design.md       ← 本文档
  main.py                             ← Form 主程序
  config.example.json
  build.bat / 启动批量消费.bat
```

API / Web 看板仍在 `pos-swipe-helper-three`，本仓库不包含后端。

---

## 5. 界面设计（Form · 操作直观）

### 5.1 主窗体布局（一屏完成）

```text
┌─ 批量消费 Form · POS ────────────────────────────── v1.x ─┐
│  v1.0.0 · 更新概览（RELEASE_SUMMARY）                       │
│  API: http://127.0.0.1:8767          [刷新]  状态: 已连接   │
├────────────────────────────────────────────────────────────┤
│  ① 选择 POS                                                │
│  [ 下拉: 民生-白机 ▼ ]   品牌:xx  持有人:xx  可刷约: 12    │
│  或: 左侧 POS 列表（大行高，单击即选中，选中行高亮）        │
├────────────────────────────────────────────────────────────┤
│  ② 筛选     ( )全部  (•)可刷  ( )推荐  ( )已还  ( )已刷    │
│     搜索: [____________]   [全选当前列表] [清空勾选]        │
├────────────────────────────────────────────────────────────┤
│  ③ 银行卡列表（多选）                                       │
│  ┌──┬────────┬──────┬──────┬────┬──────┬────────┐         │
│  │☑│ 银行   │ 卡名 │ 持卡人│分组│ 状态 │ 还款提示 │         │
│  ├──┼────────┼──────┼──────┼────┼──────┼────────┤         │
│  │☑│ 民生   │ 普卡 │ 张三 │ G1 │ 可刷 │ 剩 3 天 │         │
│  │☑│ 招行   │ 商务 │ 李四 │ G2 │ 已还 │ 今日还款│ ← 可勾  │
│  │☐│ 工行   │ ...  │ ...  │ G1 │ 已刷 │ ...    │         │
│  └──┴────────┴──────┴──────┴────┴──────┴────────┘         │
├────────────────────────────────────────────────────────────┤
│  已选 5 张 · 目标 POS：民生-白机                            │
│  其中需确认：已还 1 · 已刷 0                                │
│           [取消勾选]              [ 确认批量记消费 ]        │
└────────────────────────────────────────────────────────────┘
```

### 5.2 控件与交互细则

| 区域 | 要求 |
|------|------|
| POS 选择 | **最上方/最显眼**；下拉 + 可选列表双形态；切换清空勾选并提示 |
| 列表 | 行高 ≥ 36px；状态用色点或徽章：绿可刷 / 橙已还 / 灰已刷 |
| 勾选 | 整行单击切换勾选（不只点小框）；`Space` 切换焦点行 |
| 全选 | 只全选 **当前筛选结果中允许勾选** 的行 |
| 主按钮 | 「确认批量记消费」大按钮、主色；未选 POS 或未勾选时禁用 |
| 键盘 | `F5` 刷新；`Ctrl+A` 全选当前列表；`Enter` 在已启用主按钮时触发提交（仍走确认窗） |
| 结果 | 提交后底部或独立「结果」页：成功 N、失败 M、失败原因列表 |

### 5.3 确认对话框（唯一强制确认）

标题：`确认批量记消费`

正文结构：

```text
将使用 POS「{pos_name}」写入 {n} 笔消费记录。

【需特别确认】
· [已还] 招行 · 李四 · 商务卡
· [已刷] 工行 · 王五 · 金卡   （本周期该 POS 已记过）

【普通可刷】
· 民生 · 张三 · 普卡
· …

以上记录金额均为 0（与看板一致，仅记消费关系）。
确认后将立即写入，本程序不提供一键撤销。
```

按钮：`取消`（默认焦点） / `确认记 {n} 笔`

**规则：**

- 列表中 **只要有已还或已刷**，确认窗必须出现，且「需特别确认」分组置顶。
- 用户点取消 → 不调用 API。
- 用户点确认 → 调用批量 API（可带 `allow_repaid: true`、`allow_repeat: true` 显式声明，见 §6）。

### 5.4 空态与错误态

| 情况 | 展示 |
|------|------|
| 未选 POS | 列表空，提示「请先选择 POS」 |
| 已选 POS 无卡 | 「当前筛选下无卡片」 |
| API 断开 | 顶栏红色「未连接」，主按钮禁用 |
| 批量部分失败 | 对话框或结果区列出失败行，成功行已刷新为新状态 |

---

## 6. API 设计（服务端，Form 与 Web 共用）

### 6.1 已有可复用接口

| 方法 | 路径 | Form 用途 |
|------|------|-----------|
| `GET` | `/api/version` | 连通性与版本展示 |
| `GET` | `/api/pos-machines` | POS 下拉数据 |
| `GET` | `/api/dashboard?pos_id=` | 卡列表、状态、统计（主数据源） |
| `POST` | `/api/swipes` | 兼容单笔；批量不直接循环调它也行，但推荐新接口 |

### 6.2 新增：批量消费

```http
POST /api/swipes/batch
Content-Type: application/json
```

**请求体：**

```json
{
  "pos_id": 12,
  "bill_ids": [101, 102, 103],
  "allow_repaid": true,
  "allow_repeat": true
}
```

| 字段 | 类型 | 说明 |
|------|------|------|
| `pos_id` | int | 目标 POS，必填 |
| `bill_ids` | int[] | 账单卡 ID 列表，1～50，服务端去重 |
| `allow_repaid` | bool | 是否允许对 **已还** 卡记账；Form 确认后传 `true` |
| `allow_repeat` | bool | 是否允许 **本周期同 POS 再刷**；Form 确认后传 `true` |

**服务端校验顺序（单卡）：**

1. POS 启用、Bill 启用。  
2. 若卡在「当前 POS 视角」为已还：  
   - `allow_repaid != true` → 该条失败 `REPAID_NOT_ALLOWED`  
   - `allow_repaid == true` → 允许写入（**视为调用方已完成确认**）。  
3. 若本周期该 POS 已对该卡刷过：  
   - `allow_repeat != true` → 该条失败 `REPEAT_NOT_ALLOWED`  
   - `allow_repeat == true` → 允许再记一笔。  
4. 插入 `SwipeRecord`。

> 说明：HTTP API **不替代** UI 确认；`allow_*` 只表示「客户端声明用户已确认」。  
> 禁止未确认的静默批量：Form **必须**在弹出确认并得到用户肯定后再把 `allow_repaid` / `allow_repeat` 设为 `true`。  
> 若勾选中无已还、无再刷，可传 `false/false`，仅写 ready 卡。

**响应体（部分成功）：**

```json
{
  "pos_id": 12,
  "total": 3,
  "summary": { "ok": 2, "fail": 1 },
  "succeeded": [
    {
      "bill_id": 101,
      "swipe_id": 9001,
      "swipe_date": "2026-07-17 15:01:02",
      "amount": 0
    }
  ],
  "failed": [
    {
      "bill_id": 103,
      "code": "BILL_INACTIVE",
      "message": "账单卡不存在或已停用"
    }
  ]
}
```

**HTTP 状态：**

| 情况 | 状态码 |
|------|--------|
| 全部成功 / 部分成功 | `200` |
| 参数非法、超过上限、POS 无效、空列表 | `400` |
| 服务器错误 | `500` |

### 6.3 错误码（建议）

| code | 含义 |
|------|------|
| `POS_INACTIVE` | POS 不存在或停用（可作整批 400） |
| `BILL_INACTIVE` | 卡/账单不存在或停用 |
| `REPAID_NOT_ALLOWED` | 已还且未允许 |
| `REPEAT_NOT_ALLOWED` | 本周期同 POS 已刷且未允许 |
| `LIMIT_EXCEEDED` | 超过单批上限 |

### 6.4 与单笔 API 的关系

- `POST /api/swipes` **保持现状**：不强制 `allow_*`，行为与现网看板一致（允许再刷/已还再刷，由前端 confirm）。
- 批量接口更显式，便于 Form 与审计。
- 实现上抽取公共 `insert_swipe(bill_id, pos_id)`，单笔与批量共用。

### 6.5 可选增强（非 MVP）

- `POST /api/swipes/batch/preview`：只校验不写库，给确认窗用。  
  MVP 可用 dashboard 状态在客户端组装确认清单，足够直观。

---

## 7. 客户端逻辑（Form）

### 7.1 状态

```text
apiBaseUrl
connected: bool
posList: []
selectedPosId: int | null
cards: []                 // 来自 dashboard.cards 或 groups 扁平化
filter: all|ready|recommended|repaid|swiped
searchText: string
checkedBillIds: Set[int]
busy: bool
```

### 7.2 加载

1. `GET /api/version` → 连通。  
2. `GET /api/pos-machines` → POS 列表。  
3. 用户选 POS → `GET /api/dashboard?pos_id=` → 填充卡表、可刷数量。  
4. 定时刷新可选（如 60s）或仅手动「刷新」。

### 7.3 勾选规则

- 停用卡：不出现或禁用勾选。  
- `ready` / `repaid` / `swiped`：均可勾选（已还、已刷允许）。  
- 筛选「可刷」时仍应能通过筛「已还」勾到已还卡（避免用户找不到入口）。

### 7.4 提交伪代码

```text
function onSubmitClick():
  if not selectedPosId or checkedBillIds empty: return
  cards_sel = cards.filter(c => c.bill_id in checkedBillIds)
  need_confirm_repaid = any(c.status == "repaid" for c in cards_sel)
  need_confirm_repeat = any(c.status == "swiped" or not pos_available(c) for c in cards_sel)

  // 始终展示一次清单确认（直观、防误触）
  if not ShowConfirmDialog(pos, cards_sel): return

  allow_repaid = need_confirm_repaid   // 用户已确认后为 true；若无已还可为 false
  allow_repeat = need_confirm_repeat
  // 更简单实现：确认后两者均 true（用户已看过清单）
  allow_repaid = true
  allow_repeat = true

  result = POST /api/swipes/batch { pos_id, bill_ids, allow_repaid, allow_repeat }
  ShowResult(result)
  Reload dashboard
  Clear checks for succeeded ids（或全部清空）
```

**推荐简化：** 用户点「确认记 N 笔」后，请求固定带 `allow_repaid: true, allow_repeat: true`，因为确认窗已展示全部风险卡；未点确认则根本不发请求。  
这样服务端标志语义清晰：**有确认才允许风险写入**。

### 7.5 操作体验清单（验收用）

- [ ] 选 POS → 勾 5 张可刷 → 一次确认 → 5 笔成功，列表状态更新  
- [ ] 勾选含 1 张已还 → 确认窗置顶展示「已还」→ 确认后写入成功  
- [ ] 勾选含已还 → 确认窗点取消 → **零写入**  
- [ ] 本周期已刷卡再勾选 → 确认后可再记一笔  
- [ ] 切换 POS → 勾选被清空  
- [ ] 未选 POS / 未勾选 → 主按钮灰  
- [ ] 服务挂了 → 明确提示，不静默失败  
- [ ] 全选仅作用于当前筛选结果  

---

## 8. 服务端实现要点（实现阶段）

| 文件 | 改动 |
|------|------|
| `app/main.py` | `BatchSwipeCreate` 模型；`POST /api/swipes/batch` |
| `app/queries.py` | `create_swipes_batch`；复用/抽取 `create_swipe` 校验与插入；判断周期内是否已刷、是否已还 |
| `docs/` | 本文档 |
| `tools/batch-consume-form/` | Form 工程（实现阶段） |

**判断「已还」：** 与 `fetch_dashboard` 同源逻辑，避免 Form 与看板状态不一致。  
批量接口内部可对每张卡计算 status，或接收客户端状态仅作参考、**以服务端再算为准**。

---

## 9. 分期计划

| 阶段 | 交付物 | 说明 |
|------|--------|------|
| **D0 文档** | 本文档 | 规则、UI、API、Form 形态定稿 |
| **M1 API** | `POST /api/swipes/batch` + 手工用 curl/httpie 验收 | 不依赖 Form |
| **M2 Form MVP** | 选 POS、列表勾选、确认窗、批量提交、结果、刷新 | 本地可运行 |
| **M3 体验** | 筛选计数/全选可刷/记忆 POS 与窗口/自动刷新/快捷键/打包 exe | 已实现（`tools/batch-consume-form`） |
| **M4 Web** | Web 看板「批量消费」模式对齐 `POST /api/swipes/batch` | 已实现（主看板按钮 + 底栏） |

---

## 10. 配置示例

`tools/batch-consume-form/config.example.json`：

```json
{
  "api_base_url": "http://127.0.0.1:8767",
  "batch_limit": 50,
  "window_title": "批量消费 · POS 刷卡助手 3",
  "request_timeout_sec": 30
}
```

---

## 11. 风险与注意

| 风险 | 处理 |
|------|------|
| 误把已还卡批量刷掉 | 确认窗置顶「需特别确认」；取消默认焦点在「取消」 |
| 连续点提交 | `busy` 锁按钮；请求进行中禁用主按钮 |
| dashboard 缓存过期 | 打开确认前可强制刷新一次 dashboard |
| 与看板同时操作同一卡 | 可接受；以服务端最终写入为准；刷新后一致 |
| 直连 DB 的 Form | **不推荐**；校验分叉易与 Web 不一致 |

---

## 12. 决议摘要（给实现同学）

1. **形态**：本地 Form 程序 + 现有服务 API；首发不依赖改 Web 主界面。  
2. **路径**：先选 POS → 多选卡 → **一次**确认 → 批量记消费。  
3. **已还**：**允许刷卡**；刷前 **必须确认**（总清单，不逐卡弹窗）。  
4. **已刷/再刷**：允许；须在同一确认清单中体现并经用户确认。  
5. **干净可刷卡**：一并纳入同一次清单确认（防误触），无额外 N 次弹窗。  
6. **API**：`POST /api/swipes/batch`，逐条写入、部分成功；确认后 `allow_repaid/allow_repeat=true`。  
7. **金额**：保持 `0`。  
8. **体验**：大列表勾选、整行点选、全选当前筛选、主按钮明确、结果可读。

---

## 13. 附录：curl 验收草稿（M1）

```bash
# 连通
curl -s http://127.0.0.1:8767/api/version

# 看板（取 bill_id）
curl -s "http://127.0.0.1:8767/api/dashboard?pos_id=1"

# 批量（示例）
curl -s -X POST http://127.0.0.1:8767/api/swipes/batch \
  -H "Content-Type: application/json" \
  -d "{\"pos_id\":1,\"bill_ids\":[101,102],\"allow_repaid\":true,\"allow_repeat\":true}"
```

---

## 14. 修订记录

| 日期 | 说明 |
|------|------|
| 2026-07-17 | 初稿：选中 POS 批量选卡；已还可刷需确认；本地 Form 首发；API 与交互定稿 |
| 2026-07-17 | M1 API + M2 Form MVP + M3 体验（记忆配置、自动刷新、PyInstaller 打包）落地 |
| 2026-07-17 | M4 Web 看板批量模式：勾选卡片、底栏提交、已还/已刷统一确认 |
