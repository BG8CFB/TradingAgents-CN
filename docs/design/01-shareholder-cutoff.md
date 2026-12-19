# 股东数据历史可见性与查询去重

## 目标与依据

用户指定历史分析在当日结束前只看当时已知资料。旧实现以报告期补未知公告日，纯函数可复现 2025-09-30 期、未填公告、10 月 1 日可读。季度结束时点与披露时点不同。[上交所《股票上市规则》2026 年 4 月修订第 5.2.2 条](https://www.sse.com.cn/lawandrules/sselawsrules2025/bond/convertible/listing/c/c_20260424_10817746.shtml)规定季度报告披露期限，[Tushare top10_holders 字段表](https://tushare.pro/document/2?doc_id=61)区分 ann_date 与 end_date。上述来源支持区分两者。未知即隐藏是本系统的历史回放决策，不能按披露期限猜发布日期。

## 读契约与实施顺序

先在时点纯函数、真实 MongoDB 单股及全市场查询复现，再修正统一时点规则。shareholder 有 as_of 时，标准 announce_date 必须有效且不晚于截止日，当日可见，缺失、空、非法、未来不能借 report_period 通过。日期范围只限制报告期。不带 as_of 时保留原始查询能力，不回写旧记录。排除不可见记录后才截取 limit，保持已有排序、字段投影及各域自己的时点策略。八个完全相同的仓储查询合并至基类，避免同一修复在各域漂移。

## 文档—代码对应表

| 规则 | 文件与位置 | 验收 |
|---|---|---|
| 公告日期与区间分离 | `app/data/core/as_of.py` 的 `is_record_visible` 与 `mongo_as_of_filter`，`app/data/core/reader.py` 读取股东分支 | 公告缺失、非法、未来、当日，核对时点与无限制读 |
| 先过滤再截断 | `app/data/storage/mongo/repositories/base.py` 的 `MongoBaseRepo._find_visible`，同目录 shareholder、announcements、concepts、dividend、earnings_forecast、macro、research_reports、trading_suspensions 仓储 | 单股及全量排序，其他域回归 |

主控执行 `python -m pytest tests/data/test_new_domains_adapters.py tests/data/test_new_domains2_adapters.py tests/data/test_as_of_read.py tests/data/test_screening_as_of.py tests/data/test_schema_domains.py tests/data/test_manual_sync_domains.py tests/data/sources/test_tushare_financial_cutoff.py tests/data/factors/test_financial_visibility.py tests/data/test_screening_query.py tests/llm/test_usage_parsing.py -m "not ai" -q`，153 项通过，含 13 个流式协议回归。Ruff、4 条导入契约及空白检查通过。无数据库迁移。按提交回退代码和测试可恢复旧读法，回退后未知披露日再次存在提前读取风险。

## 实测

新增反例在旧实现 8 失败、30 通过。除范围读取外，`Reader.read_latest` 对 2025-10-01 的查询会选到 10 月 25 日才公告的记录。修正后排序与投影前校验公告日，严格校验日历，拒绝无效尾缀。仓储使用同一查询，在达到实际可见数量后按 [Motor 3.7.1 游标接口](https://motor.readthedocs.io/en/stable/api-asyncio/cursors.html) 关闭游标，不为获取第一条加载全库。删除八套相同方法及不可能命中的时间判断，含测试净减 86 行。

本机 AKShare 1.18.60 的 `stock_feature/stock_gdfx_em.py` 两类前十股东返回列没有公告日，`stock_gdhs.py` 股东户数另有公告日。缺披露证据的记录仅在无历史截止的场景使用；当前修正未向原始上游补造时间，也没有改写旧库。
