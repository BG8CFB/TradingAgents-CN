# A 股每日估值可用日期 v1.0

## 问题与证据

2026-12-19 用 AKShare 1.18.60 的 `stock_zh_valuation_baidu` 读取 [300750](https://gushitong.baidu.com/stock/ab-300750) 的总市值、市盈率(TTM)、市净率，近一年结果截取 2026-10-20 至 11-09。21 个自然日都有记录，标准 SSE 日历为 15 开、6 休。10-24、25、31 和 11-01、07、08 休市。11-06 至 08 的三个值连续都是 11763.39、13.41、3.04，11-09 为 11505.19、13.12、2.97。相同数值本身不能作为剔除依据。

开发容器独立验收库原样保留历史记录。修前，按 11-07、11-08 截止分别读到 19、20 行，`read` 与 `read_latest` 的末日都被推到休市日。11-09 则读到 21 行。使用自然日冒充交易日还会改变因子分位数的样本权重。

## 已冻结契约

1. 仅 CN 的 daily_indicators 排除标准 trade_calendar 中 exchange=SSE、is_open 明示为布尔 false 或数值 0 的 cal_date。不按星期、重复值、缺报价推断。没有日历或只覆盖一部分时保留未知日期，日历读取异常降级时记录告警，不能伪造交易日。保留 HK、US 以及非本域行为，不改历史明细、快照、报告或已结算样本。
2. 在 DailyIndicatorsRepo 提供异步静态方法 `known_closed_dates(market, start=None, end=None) -> set[str]` 和 `trading_query(market, query, *, start=None, end=None) -> dict`。闭区间，范围来自 ISO 日期。组合原查询，不就地改写，不覆盖其他逻辑或时间条件。按批查日历，禁止逐股重复查；日期窗口明确时只查所需范围，不使用跨库全局缓存。
3. 新写入和历史回读共用上述判断。过滤应发生于取最新、数量限制、投影、筛选下推、分组、计算因子样本窗口之前。区间、最新单股、最新批量、批量明细、筛选普通与历史、条件下推、字段统计、因子分位、增量首末日都要对齐。仅有休市行不能记为成功补采。保持审计与原有去重语义。
4. 以真实 MongoDB、DataInterface 和真实筛选/因子入口检验。覆盖周末截止、历史遗留、部分和空日历、无报价开市日、非 CN、投影与限量、先筛后取、已知休市日不入库。真实历史库重放 11-07/08 回到 11-06，11-09 保留且区间共 15 行。观测长日历下的查询开销。

### v1.1 检查点与增量上界

对单股刷新与批量作业，仓储像复权因子一样返回写入变化数与可接收的原行列表。变化数为零仍可能是正常幂等重放。只有可接收行参与检查点，全部为已知休市时不产生成功检查点。单股记录使用实际已接收最大业务日。定时作业继续保留已有检查点不回退约定，巡检及补采起点回查标准库时排除旧的休市行。仅 CN 每日指标在历史上界连续休市时，按日历向前寻找首个未明确休市的日期，遇到未知日即停止，不跳过未知日。

## 实现与验收

| 范围 | 实现位置（相对 app/data） | 验证 |
| --- | --- | --- |
| 日历与仓储 | `storage/mongo/repositories/daily_indicators_repo.py` | 缺日历、范围、数值 0 与布尔 false、未知及非 CN 对照，原条件不变，旧行不清理 |
| 明细与批量 | `core/reader.py` | 最新、批量投影、排序与限量先排除休市日；区间走仓储 |
| 筛选与分位 | `query/screening_query.py`、`factors/engine.py` | 普通、历史、下推、统计及因子；字段统计 5 恢复至 20，分位 51.6129% 恢复至 31/61 = 50.8197% |
| 检查点 | `core/refresh_service.py`、`scheduler/checkpoint.py`、`scheduler/jobs/base/sync_job.py` | 幂等重放 0 变化仍认 01-05，已有 01-06/07 行不能冒充新批次，未知 01-08 仍待补 |

先复现仓储与消费 7 项、调度与增量 2 项失败。实现后在 tradingagents 环境和独立开发库运行以下命令，190 项通过，1 条警告。Ruff 和四条导入契约通过。

```powershell
python -m pytest tests/data/test_indicator_trading_dates.py tests/data/test_indicator_calendar_consumers.py tests/data/test_indicator_refresh_calendar.py tests/data/test_sync_job_integrity.py tests/data/test_scheduler_checkpoint.py tests/data/test_freshness_patrol.py tests/data/test_sync_checkpoint_fix.py tests/data/test_as_of_read.py tests/data/test_refresh_service.py tests/data/factors tests/data/test_data_interface.py tests/data/test_screening_repos.py tests/data/test_screening_query.py tests/data/test_screening_as_of.py tests/services/test_screening_dsl.py tests/services/test_screening_status.py tests/routers/test_screening_api.py -q
```

原验收库重放：11-07 和 11-08 均返回 14 行，截止 11-06，PE TTM 为 13.41。11-09 返回 15 行，截止 11-09，PE TTM 为 13.12。两个最新值入口与明细一致。日历含 4,365 个已知休市日，9 次调用中位耗时为区间 6.1 毫秒、最新 19.6 毫秒、三股批量最新 21.2 毫秒。只代表该开发样本，不作全市场吞吐承诺。日历缺失时保留未知日期，补齐日历后无需回填旧行即可按新日历过滤。

### 三源证券后缀和市销率

2026-12-20 核对 Tushare [股票列表 stock_basic](https://tushare.pro/document/2?doc_id=14)、[每日指标 daily_basic](https://tushare.pro/document/2?doc_id=32)、[实时日线](https://tushare.pro/document/1?doc_id=372)。交易所标识与证券代码后缀分开。最新年报营收与滚动营收分母不同。

- `app/data/sources/cn/{akshare,baostock,tushare}/adapter.py` 共用 `get_full_symbol`，保留 SSE/SZSE/BSE 交易所标识，生成 .SH/.SZ/.BJ，含北交所历史号段。未知后缀不推断市场。
- `tushare/api/daily_indicators.py` 两个入口均请求自由流通换手率。仅 `ps_ttm` 进入滚动市销率字段，缺失不以年报 `ps` 代填。移除 `akshare/api/daily_indicators.py` 未触发的市现率到市销率映射。
- 主控运行 `python -m pytest tests/data/test_adapters_cn.py tests/data/test_tushare_adapter.py tests/data/test_review_fixes.py -q` 对应回归，与股票服务测试合跑共 81 项通过。由真实标准化、MongoDB 写入、按完整代码读取验证，含零值与缺值。没有迁移存量记录。旧库若未取得真实滚动口径，同键的缺值更新不保证清除历史错误值。
