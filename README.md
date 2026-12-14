# POS 单卡消费 Form

**当前版本：`2.9.0`**（见 `VERSION`；更新概览见 `RELEASE_SUMMARY`）

> **Form 系统规格中枢：** [pos-form-system](https://github.com/ignativs1/pos-form-system)  
> 本仓库是现场桌面 Form（F-DS-01）。API 来自 [pos-swipe-helper-three](https://github.com/ignativs1/pos-swipe-helper-three)；主数据来自 [AccountManager.Dock](https://github.com/ignativs1/AccountManager.Dock)。

现场落地桌面程序：**一台 POS + 一张卡**，用卡号/卡名简易检索后，一笔确认记消费。

| 项 | 内容 |
|----|------|
| 仓库 | https://github.com/ignativs1/pos-single-swipe-form |
| 形态 | Python + tkinter 桌面 Form（可打包 exe） |
| 依赖 API | 刷卡助手（默认 `http://127.0.0.1:8767`；现场实际常为 `http://192.168.1.111:8768`） |
| 写接口 | **`POST /api/swipes`**（单笔，**不调用** `/api/swipes/batch`） |
| 幂等契约 | [`docs/idempotency-contract.md`](docs/idempotency-contract.md) |
| 统一规格 | [pos-form-system · 04 单卡 Form](https://github.com/ignativs1/pos-form-system/blob/main/docs/04-pos-swipe-form.md) |
| 需求 | [`docs/requirements.md`](docs/requirements.md) |
| 设计 | [`docs/single-swipe-design.md`](docs/single-swipe-design.md) |

> **2.0 起不再做批量多选。** 目标是现场「拿机 → 搜卡 → 记一笔 → 下一张」。  
> **2.9 起流水线工具默认只做规划**，现场批量登记必须显式开启，且只处理可刷状态的卡片。

## 主流程

```text
选择 POS（单机）
  → 输入卡号 / 卡名片段（也支持银行、持卡人、BillID）
  → 列表点选（唯一命中时 Enter 直接提交）
  → 确认记消费
  → POST /api/swipes { bill_id, pos_id, request_id }
  → 成功后清空检索，保留 POS，继续下一张
```

## 启动

```bash
# 1) 安装依赖
pip install -r requirements.txt

# 2) 先启动刷卡助手 API（如 pos-swipe-helper-three，端口 8767/8768）
# 3) 启动本 Form
python main.py
```

或双击 `启动单卡消费.bat`。

### 已打包 exe

```text
dist\PosSingleSwipeForm.exe
```

与同目录 `config.json`、`VERSION`、`RELEASE_SUMMARY` 一起分发。

## 界面与排版

1. **顶部小行**：`v版本`、连接状态、当天刷卡统计、刷新 / 当天刷卡 / 日志。
2. **API 行**：地址与保存；自动刷新默认关闭。
3. **① 选机器**：正常窗口显示品牌筛选 + 单行横向滚动磁贴；**窗口高度 < 700 时自动切换为 POS 下拉框**，把高度让给结果列表。
4. **② 找卡**：大输入框，输入即搜；无关键词不展示全表（防误点）；高级筛选默认折叠。
5. **③ 列表 + 确认**：表格按窗口宽度自动隐藏低优先级列；右侧为当前卡片与「确认记消费」。
6. **小窗口（820×560）**：自动隐藏预览、详情、危险操作与快捷键提示；右侧保留 4 行关键摘要，删除账单与快捷键说明收进「更多操作」。
7. **详情区自适应**：卡片详情按可用高度裁行，超出以「…」收尾；窗口加高后自动补全，不会出现被截断的半行。

### 快捷键

| 键 | 作用 |
|----|------|
| `F5` | 刷新 |
| `F6` / `Ctrl+T` | 当天刷卡流水 |
| `F2` | 修改卡名 |
| `Enter` | 检索框内：唯一命中则直接记消费；已选中则提交 |
| `Esc` | 清空检索 / 取消选中 |
| `↑↓` | 在结果列表中切换（焦点在列表时） |
| 双击结果行 | 直接确认提交 |

## 检索规则

数据源：`GET /api/dashboard?pos_id=`。  
库表无独立卡号字段时，以 **`CardName`（卡名）** 与 **BillID** 为主，并支持银行、持卡人。

| 输入 | 匹配 |
|------|------|
| 卡名全称 / 前缀 / 包含 | `card_name` |
| 数字片段 | `card_name` 中的数字、卡号后四位、BillID |
| 银行名 / 持卡人 | 模糊包含 |

## 配置

从 `config.example.json` 复制为 `config.json`：

| 字段 | 说明 |
|------|------|
| `api_base_url` | API 地址，默认 `http://127.0.0.1:8767` |
| `api_token` | 可选 Bearer Token；留空则不带鉴权头 |
| `db_host` / `db_port` / `db_name` / `db_user` | 只读查询与账单维护使用的数据库连接 |
| `db_password` | 建议留空，通过 `POS_DB_PASSWORD` 注入 |
| `last_pos_id` | 上次 POS |
| `auto_refresh_sec` | 自动刷新秒数，0=关 |
| `window_geometry` | 窗口几何，默认 `1180x760` |
| `log_keep_sessions` | 保留的会话日志数量，默认 60 |
| `pipeline_execute_enabled` | 流水线现场登记开关，默认 `false` |

### 环境变量（优先于 config.json）

| 变量 | 对应字段 |
|------|----------|
| `POS_API_BASE_URL` | `api_base_url` |
| `POS_API_TOKEN` | `api_token` |
| `POS_DB_HOST` / `POS_DB_PORT` / `POS_DB_NAME` / `POS_DB_USER` | 数据库连接 |
| `POS_DB_PASSWORD` | `db_password`（**不要把密码写进仓库或文档**） |
| `POS_REQUEST_TIMEOUT` | `request_timeout_sec` |
| `POS_LOG_KEEP` | `log_keep_sessions` |
| `POS_ENABLE_PIPELINE` | 流水线现场登记：`1/true/yes/on` 开启 |

## 打包

```bat
build.bat
```

产物：`dist\PosSingleSwipeForm.exe` + 配置与版本文件。

注意 `dist\config.json` 由 `config.example.json` 复制而来，**不含数据库密码**；`db_host`/`db_user`/`db_name` 有默认值（见 `config.py`），只需补 `db_password`（或设环境变量 `POS_DB_PASSWORD`）。不配也能用，只是资金状态显示「离线」。

## 业务要点

- **单机单卡**：一次只记 1 笔，不提供批量多选。
- **防误刷**：同一卡 + 同一 POS 4 秒内重复提交直接拦截；超时后不自动重试，先刷新对账；核对后重试同一卡 + 同一 POS 会复用同一 `request_id`，避免服务端重复记账。
- 金额固定 `0`（与看板一致）。
- **已还 / 已刷**允许再记，但确认窗强制提示。
- **持卡人资金标记**：按「持卡人 + 发卡银行」记录资金状态（🟢有钱 / 🟡低于2K / 🔴没钱）。列表用状态列展示，右键菜单或右侧操作面板可切换；账单还款或还款日过后自动重置为【🟢有钱】；记消费时对【🔴没钱】或【🟡低于2K】给出防误刷警告。
- **账单维护**：账单还款（单卡）、软删除账单（单卡，解绑关联卡片）。批量入口已从现场 UI 移除。
- **流水查询与对账（F6 / Ctrl+T）**：独立流水页面，支持任意日期查询、关键字过滤、到账银行汇总、多维树形分组与导出对账文本。
- 切换 POS 清空当前选中卡。

## 流水线工具（独立入口）

`pipeline_planner.py` 用于离线规划“最少主力 POS 覆盖”，默认**只规划不写库**：

```bash
python pipeline_planner.py
```

- 保存 / 载入 / 复制方案不受限制。
- 现场登记需 `POS_ENABLE_PIPELINE=1` 或 `pipeline_execute_enabled=true`。
- 批量执行只处理 `status == "ready"` 的卡片，逐笔调用 `POST /api/swipes`，不调用 batch 接口。

## 测试

```bash
python tests/test_search.py
python tests/test_pipeline_planner.py
python tests/test_api.py
python tests/test_rebind.py
```

- `test_api.py` 用本地假服务器验证 Bearer 头、`X-Request-ID` 和超时文案，不访问现场 API。
- `test_rebind.py` 会写数据库，默认整类跳过；必须同时满足：
  - `POS_TEST_DB=1`
  - 数据库名包含 `test`
- 其他测试不写生产库。

### UI 验收（连真实 API）

```bash
python tools/acceptance_ui.py
```

读请求走真实服务器，写请求在 `ApiClient.request` 类级拦截并记录，不会落库；覆盖空检索不出全库、尾号命中、Enter 单笔提交、4 秒判重、取消零写入、820×560 紧凑排版等 21 项断言。退出码非 0 表示有断言失败。

## 与刷卡助手关系

| 项目 | 职责 |
|------|------|
| `pos-swipe-helper-three` 等 | Web + API + DB |
| **本仓库** | 现场单卡检索记消费客户端 |
