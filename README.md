# POS 批量消费 Form

**当前版本：`1.0.0`**（见 `VERSION`；更新概览见 `RELEASE_SUMMARY`）

独立桌面 Form 项目：先选中一台 POS，再勾选多张银行卡，**一次确认**后调用刷卡助手 API  
`POST /api/swipes/batch` 批量记消费。

| 项 | 内容 |
|----|------|
| 仓库 | https://github.com/ignativs1/pos-batch-consume-form |
| 形态 | 本地 Python + tkinter 桌面程序（可打包 exe） |
| 依赖 API | 刷卡助手 3 等实例（默认 `http://127.0.0.1:8767`） |
| 需求 / 设计 | [`docs/requirements.md`](docs/requirements.md)、[`docs/batch-pos-consume-design.md`](docs/batch-pos-consume-design.md) |
| 版本展示 | 窗口顶部小行：`v版本号 · 更新概览`（对齐刷卡助手 3 主面板） |

> 本仓库**仅含 Form 客户端**，不含 Web 看板与后端服务。后端批量接口由 `pos-swipe-helper-three`（或兼容实现）提供。

## 依赖

- Python 3.10+
- 标准库 `tkinter`（Windows 官方安装包通常自带）
- 本机已启动刷卡助手 API（默认端口 **8767**）

运行本身 **无需** pip 安装。打包 exe 时需要 `pyinstaller`（见下文）。

## 启动

```bash
# 1) 先启动刷卡助手 API（示例：pos-swipe-helper-three）
# docker compose up -d --build

# 2) 启动本 Form
cd pos-batch-consume-form
python main.py
```

Windows 也可双击 `启动批量消费.bat`。

## 操作

1. 顶部确认 **Form 版本 + 更新概览**；检查 API 已连接，必要时点「刷新 F5」。
2. 在 POS 下拉中选中目标机器（会记住上次选择）。
3. 用筛选（带数量）/ 搜索缩小列表；可用「全选当前」「全选可刷」。
4. 点「确认批量记消费」或按 **Enter** → 核对清单（**已还 / 已刷置顶**）→ 确认。
5. 查看成功 / 失败摘要，列表自动刷新。

### 快捷键

| 键 | 作用 |
|----|------|
| `F5` | 刷新连接与列表 |
| `Ctrl+A` | 全选当前筛选列表 |
| `Space` | 切换焦点行勾选 |
| `Enter` | 提交批量（有勾选时） |
| `Esc` | 清空搜索框 |

### 自动刷新

顶部可设 30 / 60 / 120 秒自动刷新当前看板（提交中不会打断）。

### 配置

`config.json`（与程序同目录；exe 同目录；可从 `config.example.json` 复制）：

| 字段 | 说明 |
|------|------|
| `api_base_url` | API 地址 |
| `batch_limit` | 单批上限，默认 50 |
| `auto_refresh_sec` | 自动刷新秒数，0=关 |
| `last_pos_id` | 上次 POS（自动写回） |
| `last_filter` | 上次筛选（自动写回） |
| `window_geometry` | 窗口大小位置（关闭时保存） |

## 版本与更新概览

| 文件 | 用途 |
|------|------|
| `VERSION` | 本 Form 版本号（如 `1.0.0`） |
| `RELEASE_SUMMARY` | 一行更新概览，窗口顶部展示 |

改版本：编辑上述两文件后重新启动（打包 exe 时会复制到 `dist/`）。

## 打包 exe（可选）

```bat
build.bat
```

产物：

- `dist\PosBatchConsumeForm.exe`
- `dist\config.json`（首次从模板复制）
- `dist\VERSION` / `dist\RELEASE_SUMMARY`

## 业务要点

- **已还允许刷卡**，但必须在确认窗确认后才写入。
- 本周期同 POS 已刷的卡也可再记，同样需确认。
- 金额固定 `0`（与看板单笔一致）。
- 切换 POS 会清空勾选。
- Form **不直连数据库**，统一走 HTTP API。

## 与刷卡助手 3 的关系

| 项目 | 职责 |
|------|------|
| `pos-swipe-helper-three` | Web 看板 + FastAPI + MySQL；提供 `/api/swipes/batch` 等 |
| **本仓库** | 现场用桌面 Form 客户端，独立迭代与分发 |

需求文档自刷卡助手 3 的批量消费设计迁移并适配为本独立项目。
