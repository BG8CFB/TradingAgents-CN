# 历史财报查询统一规则 v1.0

## 调研与边界

[因子与财报合并](01-financial-factor-cutoff.md) 处理了新采集和质量计算。2026-12-19 复核三个额外入口。Reader 的历史财报读取以公告日原始字符串比较，先 limit 再校验区间，read_latest 只判断报告期，筛选在选出最新行以后才校验是否合法。早已公告但使用紧凑日期的行会被误删，虚构的未来报告期和 02-30 等无效日期可能遮住合格旧记录。旧测试及部分存量财报使用季度编码 2025Q3，需要兼容，不能直接按文本与 2025-09-30 比较。

## 冻结规则

1. 只对指定历史日期的财报查询启用。公告日与报告期必须存在且是有效日期，两者均不晚于北京时间截止日。纯日期含当日，兼容 YYYYMMDD、YYYY-MM-DD、YYYY/MM/DD、合法 ISO 时间与 BSON 日期。报告期额外允许 YYYYQ1 到 YYYYQ4，按季度最后一日。保留返回记录原始日期表示，data_cutoff 为标准化公告日。无 as_of 的常规读取不变。
2. DataInterface.read 先按股票、可选 statement_type、报告期起止日（含两端）及上面两个日期校验，再排序和限量。DataInterface.read_latest 的 as_of_date 路径遵守同一规则，投影仅影响输出。筛选按域内股票及数据源筛选，可见性过滤在每股最新记录分组之前。按报告期新到旧，同期优先 indicator 合并行，再按公告日、更新时间和 _id 倒序，禁止把不明来源的跨期记录拼接在一起。质量因子兼容季度编码并显式选择 indicator。
3. 共享历史查询在 MongoDB 端处理，支持已验证的日期格式，错误值排除，无需落库，不把全市场历史拉回进程。聚合里日期表达式只作筛选与排序，不对外返回辅助字段。单独公告日可见性工具仍接受调用方只投影 announce_date 的旧契约，但显式给出的报告期不能无效或在未来。公告日缺失不得使用报告期代替。
4. 验收使用独立 MongoDB，构造同一股票正式披露、未披露、未来报告期、无效和缺日期行，检查 limit=1、区间、只返回部分字段、季度、同一期不同类型、多股票和数据源。全部既有断言保留，依赖完整 MongoDB 管道的用例迁到真库。性能检查分开记录扫描范围和耗时。无需迁移，回退对应提交即可。

### v1.1 因子复用

质量因子和筛选共用 MongoDB 的可见性过滤与同股同期排序。先投影必需字段，保留排序所需的 _id 和 updated_at，按股票和报告期顺序流式消费。每股仅取第一条合格记录作为本期，上一年相同期间也仅用第一条合格记录。若该行缺净利润，不允许用另一套报表回补。两期净利润均为正才沿用原有同比公式。用同组季度编码、晚更正、同一时间多版本及缺利润记录对照三个入口。

## 实现与验收（2026-12-19）

| 规则 | 实现 | 证据 |
|---|---|---|
| 双日期与排序 | `app/data/core/financial_history.py::financial_history_stages` 在匹配市场、来源与股票之后用 MongoDB 日期解析、日历日回转校验及排序，移除辅助字段。`app/data/core/as_of.py` 对齐季度、公告时点和不明日期规则。 | `tests/data/test_financial_history.py` 的原始 4 组业务断言均曾失败。筛选 ROE 从未来报告的 97 回到 20，最新读取从 4 回到 2，季度编码和投影通过。 |
| 区间、投影、每股第一条 | `app/data/core/reader.py` 的 read 和 read_latest，`app/data/query/screening_query.py::_fetch_latest_financial` | 原 `tests/data/test_as_of_read.py` 的历史财报组迁到真实独立 MongoDB。投影仅在限量后执行，原始表示如 2025Q3 不变。 |
| 质量与同比 | `app/data/factors/engine.py::_compute_quality` | `tests/data/factors/test_financial_visibility.py` 同股同一期 ROE 错取 44，复用排序后为 17，季度基数同比 20%，另一股首选基数缺失时同比也缺失。 |

`python -m pytest tests/data/test_financial_history.py tests/data/test_as_of_read.py tests/data/test_screening_as_of.py tests/data/test_reader_extensions.py tests/data/test_data_interface.py tests/data/factors tests/data/test_financial_moneyflow_batch.py tests/data/test_screening_query.py tests/data/test_indicator_calendar_consumers.py tests/data/test_adapters_cn.py -q` 139 passed（81.63 秒）。Ruff 通过，4 条导入契约通过。真实 MongoDB 最初拒绝 $dateToString 的 onError 参数。现只在 $dateFromString 上设置 onError，并以 statement_type 明确识别 indicator。

**规模探针。** 独立开发库构造 1,000 个测试代码、2023 至 2026 年各 4 个季度，16,000 行；索引 (symbol, report_period)，截至 2026-10-01，第三季于 10-15 公告。读全量历史筛选、算质量、再读单股，三次均为 1,000 股、最新 2026-06-30、首股 ROE 26。原 pandas 按股分组路径为 1.527 秒，共享查询的两轮为 0.171 / 0.187 秒。对应筛选为 0.096 / 0.088 / 0.092 秒，单股 0.016 / 0.013 / 0.013 秒。仅为本机固定样本墙钟耗时。空库初始化时遇到未建视图的 NamespaceNotFound 警告，三次均读取目标集合并在验证后清理样本。全市场仍需扫描命中记录，未承诺线上时延或不存在的历史更正版本。
