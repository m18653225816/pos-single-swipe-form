# Form 系统对齐分支说明

**分支：** `align/form-system-c`  
**主线（日常用、保持稳定）：** `main`

## 人话

- 打包、现场用的稳定版在 **`main`**，默认不往 main 塞试验改动。  
- 本分支做两件事：  
  1. macOS 风格三步界面等体验改进  
  2. 按 [pos-form-system](https://github.com/ignativs1/pos-form-system) 契约对齐（消费写入只调 API；卡名/资金/账单维护直连只读库）  
- **你点头前不合并回 main。**

## 本分支相对 main 的要点

| 项 | 说明 |
|----|------|
| UI | macOS 三步：选机器 → 找卡 → 确认 |
| POS | 若 API 返回 `status`，只展示启用（1）机器 |
| 依赖 | 建议配合 helper 的 `align/form-system-c`（POS 带 status） |

## 切换

```bash
git checkout main
git checkout align/form-system-c
python main.py
```

## 自检

先开 helper API，再：

```bash
python ../pos-form-system/tools/check_helper_contract.py --base http://192.168.1.111:8768
python main.py
```
