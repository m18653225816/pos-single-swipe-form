# POS 单卡消费 Form

**当前版本：`2.4.0`**（见 `VERSION`；更新概览见 `RELEASE_SUMMARY`）

> **Form 系统规格中枢：** [pos-form-system](https://github.com/ignativs1/pos-form-system)  
> 本仓库是现场桌面 Form（F-DS-01）。API 来自 [pos-swipe-helper-three](https://github.com/ignativs1/pos-swipe-helper-three)；主数据来自 [AccountManager.Dock](https://github.com/ignativs1/AccountManager.Dock)。

现场落地桌面程序：**一台 POS + 一张卡**，用卡号/卡名简易检索后，一笔确认记消费。

| 项 | 内容 |
|----|------|
| 仓库 | https://github.com/ignativs1/pos-single-swipe-form |
| 形态 | Python + tkinter 桌面 Form（可打包 exe） |
| 依赖 API | 刷卡助手（默认 `http://127.0.0.1:8767`） |
| 写接口 | **`POST /api/swipes`**（单笔，**不是** batch） |
| 统一规格 | [pos-form-system · 04 单卡 Form](https://github.com/ignativs1/pos-form-system/blob/main/docs/04-pos-swipe-form.md) |
| 需求 | [`docs/requirements.md`](docs/requirements.md) |
| 设计 | [`docs/single-swipe-design.md`](docs/single-swipe-design.md) |

> **2.0 起不再做批量多选。** 目标是现场「拿机 → 搜卡 → 记一笔 → 下一张」。

## 主流程

```text
选择 POS（单机）
  → 输入卡号 / 卡名片段（也支持银行、持卡人、BillID）
  → 列表点选（唯一命中时 Enter 直接提交）
  → 确认记消费
  → POST /api/swipes { bill_id, pos_id }
  → 成功后清空检索，保留 POS，继续下一张
```

## 启动

```bash
# 1) 先启动刷卡助手 API（如 pos-swipe-helper-three，端口 8767）
# 2) 启动本 Form
python main.py
```

或双击 `启动单卡消费.bat`。

### 已打包 exe

```text
dist\PosSingleSwipeForm.exe
```

与同目录 `config.json`、`VERSION`、`RELEASE_SUMMARY` 一起分发。

## 界面

1. **顶部小行**：`v版本 · 更新概览`
2. **API 栏**：地址 / 刷新 / 保存配置 / 自动刷新 / 连接状态
3. **① POS**：只选一台
4. **② 检索**：大输入框；输入即搜；无关键词不展示全表（防误点）
5. **③ 当前卡片**：详情 +「确认记消费」
6. 双击结果行 = 提交；已还 / 已刷会二次确认

### 快捷键

| 键 | 作用 |
|----|------|
| `F5` | 刷新 |
| `Enter` | 检索框内：唯一命中则直接记消费；已选中则提交 |
| `Esc` | 清空检索 / 取消选中 |
| `↑↓` | 在结果列表中切换（焦点在列表时） |

## 检索规则

数据源：`GET /api/dashboard?pos_id=`。  
库表无独立卡号字段时，以 **`CardName`（卡名）** 与 **BillID** 为主，并支持银行、持卡人。

| 输入 | 匹配 |
|------|------|
| 卡名全称 / 前缀 / 包含 | `card_name` |
| 数字片段 | `card_name` 中的数字、BillID |
| 银行名 / 持卡人 | 模糊包含 |

## 配置

从 `config.example.json` 复制为 `config.json`：

| 字段 | 说明 |
|------|------|
| `api_base_url` | API 地址，默认 `http://127.0.0.1:8767` |
| `last_pos_id` | 上次 POS |
| `auto_refresh_sec` | 自动刷新秒数，0=关 |
| `window_geometry` | 窗口几何 |

## 打包

```bat
build.bat
```

产物：`dist\PosSingleSwipeForm.exe` + 配置与版本文件。

## 业务要点

- **单机单卡**：一次只记 1 笔。
- 金额固定 `0`（与看板一致）。
- **已还 / 已刷**允许再记，但确认窗强制提示。
- 切换 POS 清空当前选中卡。
- Form **不直连数据库**。

## 与刷卡助手关系

| 项目 | 职责 |
|------|------|
| `pos-swipe-helper-three` 等 | Web + API + DB |
| **本仓库** | 现场单卡检索记消费客户端 |
