# POS 单卡消费 Form

## 命令
- 安装依赖: pip install -r requirements.txt
- 运行: python main.py
- 测试: python tests/test_search.py && python tests/test_pipeline_planner.py && python tests/test_api.py
- 写库测试: 仅当 POS_TEST_DB=1 且库名含 test，见 tests/test_rebind.py
- 打包: build.bat

## 产品
单机单卡 + 卡号/卡名检索 + POST /api/swipes
不要批量；不调用 /api/swipes/batch。
同一卡 + 同一 POS 4 秒内重复提交拦截；超时不自动重试；重试复用同一 request_id。
窗口高度 < 700 进入紧凑模式：POS 磁贴换下拉框，隐藏预览/详情，右侧保留关键摘要。

## API 依赖
默认 http://127.0.0.1:8767 （pos-swipe-helper-three 等）
现场常为 http://192.168.1.111:8768。
鉴权：config.api_token 或 POS_API_TOKEN（Bearer）。
每次单笔提交带 request_id + X-Request-ID；幂等契约见 docs/idempotency-contract.md。

## 数据库
db_password 不得写进仓库；用 POS_DB_PASSWORD 或本机 config.json。
测试写库必须显式 POS_TEST_DB=1，且库名包含 test。

## 流水线
pipeline_planner.py 默认只规划。现场登记需 POS_ENABLE_PIPELINE=1
或 pipeline_execute_enabled=true；批量只处理 status=ready 的卡片。
