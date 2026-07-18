# Form 系统对齐分支说明

**分支：** `align/form-system-c`  
**主线（日常用、保持稳定）：** `main`

## 人话

- 打包、现场用的稳定版在 **`main`**，默认不往 main 塞试验改动。  
- 本分支做两件事：  
  1. macOS 风格三步界面等体验改进  
  2. 按 [pos-form-system](https://github.com/ignativs1/pos-form-system) 契约对齐（只调 API，不直连库）  
- **你点头前不合并回 main。**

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
