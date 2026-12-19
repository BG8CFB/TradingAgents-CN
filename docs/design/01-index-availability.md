# CN 指数来源与公开边界 v1.0

## 取证

2026-12-19 的两次真实手动指数作业均只成功三只，`SYNC_PARTIAL.failed_symbols` 只含 `899050.BJ`。AKShare 的请求校验与入库规范化都只识别沪深市场。依照[北交所公布的指数代码](https://www.bse.cn/bse_indices_news/200013968.html)和[中证指数 2026-02-27 资料页](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/899050factsheet.pdf)，北证 50 的指数代码为 899050，发布日期为 2022-11-21。按 [AKShare 指数日线文档](https://github.com/akfamily/akshare/blob/main/docs/data/index/index.md)核对本机 1.18.60，调用 `stock_zh_index_daily(symbol="bj899050")` 返回 1125 行，始于 2022-05-05，止于 2026-12-18，2026-02-27 收盘为 1537.132。起点早于发布日，说明不能直接按上游首日推断可用时间。

## 冻结契约

1. 只给在 `app/data/core/index_universe.py` 已登记的北交所指数放开 BJ 标识。请求接收规范 `899050.BJ`（不区分大小写），向新浪传 `bj899050`。适配器接受已注册的明确 BJ 前缀或后缀并统一成 `899050.BJ`。不推断裸数字代码，拒绝未知 BJ、前后缀冲突和把已知北交所代码标为沪深的输入。保持现有沪深、SS 别名及上游优先级。不能用其他指数填补。
2. 将首个公开日期与基准池同处维护，来源无关。发布日期前的回填行不能用于当时的分析、筛选或基准收益。历史读取和验证结算都走数据层统一边界。保留源记录，不能直接删库。未经确认的市场不推断发布日期。相关日期以交易所和指数发布方资料为准。没有可用的基准时说明原因，不填零。

### 逐只补采 v1.1

初轮实库留下三只有 12 月 18 日收盘、北证 50 为空的集合。域进度为 12 月 18 日；新适配器只按该日追赶会漏掉此前历史。配置了交易日检查点的 CN 指数任务按每只指数核对实库。已有记录时按该只实库日期与域检查点较早者重放，无记录时按原首次同步起点。保持 `full` 模式，避免一只为空迫使另外三只重拉整段。巡检时域检查点和域最大日期都达标仍须比较固定基准池每只的日期，缺失或过旧时明确返回代码和原因，不改变并发、互斥、重试及其他域的单次查询行为。无历史的指数不能用其他代码代替。

### 可用日期 v1.2

- [沪深 300 资料页](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000300factsheet.pdf)给出的首发日为 2005-04-08，[深交所创业板指数公告](https://www.szse.cn/disclosure/notice/general/t20100531_500454.html)为 2010-06-01。[上交所发布会](https://www.sse.com.cn/aboutus/mediacenter/conference/c/c_20200619_5130972.shtml)说明 2020-07-22 收盘后发布科创 50 历史行情，次日才有实时行情。按日任务以收盘后为口径，日内截止时间保守从次日开放首个收盘记录。北证 50 采用前述 2022-11-21。
- 按 `as_of` 的分析、最新行回放和结算仅采纳正式公开起点及以后交易日，早于发布日且空结果的请求不触发按需补数。未指定时间的资料管理读取保留上游全部历史，保证可以审计回填范围。基准结算带入区间末日作为截止日，不能用更晚的收盘替代较早的入场价。非注册指数、港美股沿用原契约。

### 市场概览与结算 v1.3

市场工具的 `MARKET_INDICES` 包含上证指数和深证成指，原计划只采集四只基准，三只概览指数中只有创业板指具备日常补数。将概览两只缺口纳入同一登记表和定时同步，标记用途，保持原有四个板块的基准选择。按[中证上证指数资料页](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/000001factsheet.pdf)与[深交所公告](https://www.szse.cn/disclosure/notice/general/t20150320_501397.html)，上证指数与深证成指公开日分别为 1991-07-15、1995-01-23。科创 50 在首发日收盘后公布历史数据，该日早盘不可作为可实时交易的入场基准，从 2020-07-23 起才允许计算入场收益。

报告证据白名单按概览用途取三只，与基准清单一致管理。概览按具体代码展示有数据、库内未查到或读取失败，部分缺失时保留已取得指数的快照，禁止向报告输出原始异常。市场工具查当日板块原本在库空时直接调用手动刷新方法，可能绕过关闭预取的约定，改走 `DataInterface.read` 的按需补采开关并保留当日无记录时回退至最近交易日的说明。自动补数的开启与关闭分别测试。

### 实施与验收记录

| 规则 | 落点 | 直接验证 |
|---|---|---|
| 只接受已登记的北交所指数及明确交易所 | `core/index_universe.py`、`sources/cn/akshare/{adapter,api/market_reference}.py` | `test_akshare_market_reference.py` |
| 单只缺口独立确定补数起点，六只交易日均覆盖才完成 | `scheduler/checkpoint.py`、`jobs/base/sync_job.py`、`freshness_patrol.py` | `test_index_sync_coverage.py` |
| 公开日、首个可入场日和结算截点 | `index_quote_window`、`resolve_benchmark`、`core/reader.py`、`core/interface.py`、`services/settlement_service.py` | `test_index_publication.py`、`test_settlement_benchmark.py` |
| 只读、部分覆盖、锁竞争时的说明 | `engine/tools/common/index_snapshot.py`、`datasources/china_market.py` | `test_market_overview_readonly.py`，真实 MongoDB、Redis 和线程桥 |

2026-12-19 在独立开发库调用 `CNIndexQuotesJob.execute()`，指定 AKShare 并启用强制同步，保留已有三只 11,763 行。北证 50 独立回补 1,125 行，最早一行 2022-05-05。增补上证和深成后一次写 17,485 条（含 4 条重算），库内共 30,369 行。连续重跑每次只更新 6 条，总量不变，`SYNC_SUCCESS`、最新实存日及 scheduled 检查点均与 2026-12-18 对应。

在同一数据库把每只截止日设为公开前一天。沪深 300、上证、深成、创业板、科创 50、北证 50 分别有 782、144、958、0、132、135 条原始行。带 `as_of` 的读取均返回 0 条，未启动自动补数，公开日均可读。用 `database_reads_only()` 调取 2026-11-09 市场工具，三只指数收盘依次为 3660.792、11145.49、2458.562，均携带来源和对应交易日。该探针只证明这次真实数据及截止口径，不能证明供应商所有历史修订均有当时版本。

主控在 Miniconda 环境运行 `python -m pytest tests/data/test_market_overview_readonly.py tests/data/test_akshare_market_reference.py tests/data/test_index_publication.py tests/data/test_index_sync_coverage.py tests/data/test_as_of_read.py tests/data/test_core_utils.py tests/services/test_settlement_benchmark.py tests/data/test_scheduler_failure_semantics.py tests/data/test_update_strategy_retry.py tests/data/test_scheduler_distributed_lock.py tests/data/test_scheduler_engine_failure.py tests/data/test_scheduler_compute_job.py tests/data/test_scheduler_engine.py tests/data/test_update_strategy_revision_audit.py tests/data/test_scheduler_checkpoint.py tests/data/test_freshness_patrol.py tests/data/test_patrol_coverage.py tests/data/test_sync_job_integrity.py tests/data/test_scheduler_schedule_phases.py tests/data/test_index_definitions.py tests/engine/test_tool_asof_isolation.py tests/engine/test_data_evidence.py tests/engine/test_daily_evidence_stats.py -q` 对应联合范围，321 passed，22 warnings。Ruff 通过，四项导入契约通过。回退时可单独还原该提交，保留已采原始数据。
