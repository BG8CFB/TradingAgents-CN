# 数据域规划（A 股为主，预留港股/美股）

> 版本：v0.2（2026-12-17）。依据：`docs/任务目标.md` 方向一 §1.4、`docs/design/01-data-layer-update.md`、`docs/research/2026-12-17-research-data-update-timing.md`。
> 事实源：schema `app/data/schema/domains/*.py`、索引与唯一键 `app/data/storage/mongo/index_definitions.py`、新鲜度 `app/data/config/freshness_rules.yaml`、调度 `app/data/scheduler/jobs/<market>/schedule.yaml`。

## 1. 约定

- **命名**：集合名 = `{domain}`（CN）/`{domain}_hk`/`{domain}_us`（`get_collection_name`）；元数据集合三市场共用，用 `market` 字段区分。
- **公共字段**（`CommonFields`，`app/data/schema/base/common_fields.py`）：`symbol`、`market`（CN/HK/US）、`data_source`、`updated_at`（ISO 8601 UTC，写入时自动补齐）。中性命名：`symbol` 非 `code`，`data_source` 非 `source`。
- **唯一键（单版本覆盖语义）**：唯一索引不含 `data_source`；同键新写入覆盖旧值（`upsert_many`），多源差异写 `sync_events` / 质量集合，不并存多版本。旧含 `data_source` 唯一索引由启动期清理（`index_definitions._LEGACY_UNIQUE_WITH_SOURCE`）。
- **市场扩展**：`MarketType`（CN/HK/US）+ `DataDomain` + Provider 注册；港股/美股接口骨架已存在于同 schema 与 `sources/{hk,us}/`，暂不采集具体数据。
- **as_of**：按域业务日期（`trade_date`/`cal_date`/`datetime`）、`announce_date`（财务）、`publish_time`（新闻）过滤，见 `01-data-layer-update.md` §5。

## 2. 已落地数据域（CN 完整，HK/US 按骨架）

| 域 | 集合(CN) | 唯一键 | 核心字段（中性名） | 来源 | 更新频率/策略 | 质量校验 |
|---|---|---|---|---|---|---|
| 基础信息 | `basic_info` | `symbol` | name/full_symbol/exchange/industry/list_status/list_date/delist_date/currency | Tushare `stock_basic`、AKShare | 每日 09:00 全量（`basic_info`） | symbol 非空、list_status ∈ L/D/P/S |
| 交易日历 | `trade_calendar` | `exchange+cal_date` | exchange/cal_date/is_open/pretrade_date | Tushare `trade_cal`、AKShare | 每日 00:00 全量 | is_open 布尔、cal_date 升序 |
| 日线行情 | `daily_quotes` | `symbol+trade_date+period` | open/high/low/close/pre_close/change/pct_chg/volume/amount/turnover_rate | Tushare/AKShare/BaoStock | 交易日 16:15 增量 | OHLC 非负、high≥low、volume≥0 |
| 指数日线 | `index_quotes` | `symbol+trade_date` | 同行情 OHLCV | Tushare/AKShare | 交易日 16:25 增量 | 固定基准指数宇宙 |
| 每日指标 | `daily_indicators` | `symbol+trade_date` | pe_ttm/pb/ps_ttm/turnover_rate/total_mv/circ_mv/volume_ratio/dividend_yield/shares_outstanding | Tushare `daily_basic` | 交易日 16:45 增量 | 市值/估值非负、换手率 0–100 |
| 复权因子 | `adj_factors` | `symbol+trade_date` | adj_factor/fore_adj_factor/back_adj_factor | Tushare/AKShare/BaoStock | 交易日 17:00 增量 | 因子为正；不混存多源口径（按来源+口径判定） |
| 公司行动 | `corporate_actions` | `symbol+ex_date+action_type` | record_date/pay_date/amount/currency/ratio_from/ratio_to/rights_price/announce_date | Tushare/AKShare | 每日 20:00 增量 | action_type 枚举、日期先后 |
| 财务数据 | `financial_data` | `symbol+report_period+statement_type` | report_period/statement_type/fiscal_year/announce_date/filing_url/revenue/net_profit/total_assets/total_equity/roe/roa/eps… | Tushare/AKShare | 每日 20:00 最近 5 期全市场 | announce_date 用于 as_of；缺失不进 as_of 结果 |
| 实时行情 | `market_quotes` | `symbol` | last_price/open/high/low/close/pre_close/pct_chg/volume/amount/bid/ask/pre_market/post_market | Tushare/AKShare | 交易日 15:35 全量 + 分析前刷新 | 延迟/实时标记 `quote_source_type` |
| 新闻/公告语料 | `news` | `content_hash` | title/content/source/publish_time/url/category/type/summary/keywords | AKShare/东财等 | 每 2 小时增量 | content_hash 去重、publish_time 必填 |
| 资金流向 | `money_flow` | `symbol+trade_date` | main_net_inflow/huge/large/medium/small_net_inflow | Tushare/AKShare 东财 | 交易日 16:30 增量 | 单位元；缺键丢行 |
| 融资融券 | `margin_trading` | `symbol+trade_date` | margin_balance/short_balance/margin_buy_amount/total_balance… | Tushare 明细 | 交易日 09:10 同步上一交易日 | 单位元/股 |
| 龙虎榜 | `dragon_tiger` | `symbol+trade_date+reason` | close/pct_chg/reason/buy_amount/sell_amount/net_amount | Tushare/AKShare | 交易日 20:50 增量 | reason 参与唯一键 |
| 大宗交易 | `block_trade` | `symbol+trade_date+buyer+seller` | price/volume/amount/buyer/seller | Tushare/AKShare | 交易日 21:10 增量 | 不用浮点 price 作唯一键 |
| 计算因子快照 | `factor_scores` | `symbol+trade_date` | 技术/估值/基本面因子 + score_short_term/score_balanced/score_value | 本任务读库计算 | 交易日 20:15 全市场 | 只读库计算，不访问上游 |
| 互联互通（HK） | `connect_status` | `symbol+trade_date` | 互联互通持股 | HK 源 | 骨架 | — |
| 南向持股（HK） | `southbound_holding` | `symbol+trade_date` | 南向持股量与占比 | HK 源 | 骨架 | — |
| 盘前盘后（US） | `pre_post_market` | `symbol+trade_date+session_type` | 盘前/盘后价量 | 无同步来源 | 仅历史读取 | 截止日与交易时段隔离 |
| 分钟线 | `intraday_quotes` | `symbol+datetime+freq` | OHLCV/pct_chg | AKShare 等 | 按需 | freq ∈ 1/5/15/30/60 |
| 指数成分 | `tushare_universe` | `symbol+trade_date` | 指数成分快照 | Tushare | 按需 | — |

## 3. 元数据与治理集合

| 集合 | 唯一键/索引 | 用途 |
|---|---|---|
| `sync_checkpoints` | `market+domain+source` | 各域同步检查点（增量水位、状态、条数、耗时） |
| `sync_events` | `market+created_at`、`event_type`、`domain+timestamp` | 同步事件流（START/SUCCESS/FAILED/SKIPPED/PARTIAL/RETRY/回退/熔断/完成通知） |
| `source_health` | `market+source+domain` | 源健康度（熔断态、成功率、延迟） |
| `system_configs` / `system_secrets` | `version` / `name` | 系统配置与密钥引用 |
| `agent_specs` / `workflow_specs` / `workflow_revisions` | slug + revision | 智能体/工作流注册表（方向六） |
| `knowledge_entries` / `knowledge_entry_revisions` / `knowledge_injection_logs` | entry_id / revision | 经验知识条目与注入日志（方向五） |
| `verification_tasks` / `review_records` / `improvement_actions` | task_id / record_id / action_id | 预测验证与复盘（方向四/五） |
| `screening_runs` / `screening_strategy_templates` | run_id / id,slug | 筛选运行记录与策略（方向七） |
| `analysis_tasks` / `analysis_events` | task_id | 分析任务与事件 |

## 4. 缺失数据域（gap 台账，按方向一 §1.4 调研结论）

以下专业投研数据域尚未建标准集合与 Adapter，按优先级滚动补齐（每条落地时新增集合索引、schema、Adapter、调度与测试，并回填本表）：

| 域（建议名） | 主键/唯一键 | 关键字段 | 主源（免费优先） | 更新频率 | 优先级 | 状态 |
|---|---|---|---|---|---|---|
| 公告全文元数据 `announcements` | `symbol+announcement_id` | title/announce_date/url/announce_type/summary | AKShare 东财公告 `stock_notice_report` / 共享 `fetch_em_notices` | 按需刷新（analyst 前置/手动；as_of 按 `announce_date`） | 高 | 已落地（schema `app/data/schema/domains/announcements.py`、仓储 `app/data/storage/mongo/repositories/announcements_repo.py`、源适配 `app/data/sources/cn/akshare/api/announcements.py`、adapter `adapt_announcements`；测试 `tests/data/test_new_domains_adapters.py`；未建定时 Job） |
| 股东股本 `shareholder` | `symbol+report_period+holder_type+holder_name` | 前十大股东/流通股东、持股数、占比、变动、股东户数（holder_name=`__count__`） | AKShare `stock_gdfx_top_10_em` / `stock_gdfx_free_top_10_em` / `stock_zh_a_gdhs_detail_em` | 按需刷新（季报披露后周级新鲜度） | 中 | 已落地（schema `app/data/schema/domains/shareholder.py`、仓储 `app/data/storage/mongo/repositories/shareholder_repo.py`、源适配 `app/data/sources/cn/akshare/api/shareholder.py`、adapter `adapt_shareholder`；测试 `tests/data/test_new_domains_adapters.py`；未建定时 Job） |
| 分红送配 `dividend` | `symbol+report_period+plan_id` | plan_text/cash_dividend/bonus_ratio/transfer_ratio/record_date/ex_date/pay_date/announce_date/progress | AKShare `stock_fhps_em`（Tushare `dividend` 留待后续 adapter） | 按需刷新（周级新鲜度；as_of 按 `announce_date`） | 中 | 已落地（schema `app/data/schema/domains/dividend.py`、仓储 `app/data/storage/mongo/repositories/dividend_repo.py`、源适配 `app/data/sources/cn/akshare/api/dividend.py`、adapter `adapt_dividend`；测试 `tests/data/test_new_domains_adapters.py`；未建定时 Job） |
| 研报评级 `research_reports` | `symbol+report_id` | title/institution/rating/target_price/publish_date/author/url/summary | AKShare `stock_research_report_em` | 按需刷新（日级新鲜度；as_of 按 `publish_date`） | 中 | 已落地（schema `app/data/schema/domains/research_reports.py`、仓储 `app/data/storage/mongo/repositories/research_reports_repo.py`、源适配 `app/data/sources/cn/akshare/api/research_reports.py`、adapter `adapt_research_reports`；测试 `tests/data/test_new_domains_adapters.py`；未建定时 Job） |
| 宏观指标 `macro` | `indicator_code+period` | GDP/CPI/PPI/PMI/M2 等（indicator_code/indicator_name/period/value/unit/publish_date，symbol 占位 indicator_code） | AKShare `macro_china_gdp` / `macro_china_cpi` / `macro_china_ppi` / `macro_china_pmi` / `macro_china_money_supply_em` | 按发布日历（周级新鲜度） | 中 | 已落地（schema `app/data/schema/domains/macro.py`、仓储 `app/data/storage/mongo/repositories/macro_repo.py`、源适配 `app/data/sources/cn/akshare/api/macro.py`、adapter `adapt_macro`；as_of 按 publish_date、缺省按 period 期末日；测试 `tests/data/test_new_domains2_adapters.py`；未建定时 Job） |
| 概念题材 `concepts` | `concept_code+symbol` | concept_code/concept_name/symbol/trade_date（概念成分映射，最新快照覆盖；概念行情由 `sector_quotes` 承接） | AKShare `stock_board_concept_name_em` + `stock_board_concept_cons_em` | 每日（交易日盘后） | 中 | 已落地（schema `app/data/schema/domains/concepts.py`、仓储 `app/data/storage/mongo/repositories/concepts_repo.py`、源适配 `app/data/sources/cn/akshare/api/concepts.py`、adapter `adapt_concepts`；as_of 按 trade_date；测试 `tests/data/test_new_domains2_adapters.py`；未建定时 Job） |
| 板块行情 `sector_quotes` | `sector_code+trade_date` | 行业/概念板块涨跌、成交额、领涨股 | AKShare 东财板块（源内东财直连兜底） | 交易日盘后（16:35，`schedule.yaml`） | 高 | 已落地（schema `app/data/schema/domains/sector_quotes.py`、仓储 `app/data/storage/mongo/repositories/sector_quotes_repo.py`、源适配 `app/data/sources/cn/akshare/api/sector_quotes.py`、工具 `app/engine/tools/datasources/china_market.py` 经 DataInterface；测试 `tests/data/test_sector_quotes_adapter.py`、`tests/engine/test_tool_asof_isolation.py`） |
| 停复牌 `trading_suspensions` | `symbol+suspend_date+suspend_type` | suspend_date/resume_date/suspend_type（停牌/复牌/其他）/reason | AKShare `stock_tfp_em`（东财停复牌信息表；1.20.78 的 `stock_zh_a_stop_em` 实为两网及退市列表） | 每日 | 中 | 已落地（schema `app/data/schema/domains/trading_suspensions.py`、仓储 `app/data/storage/mongo/repositories/trading_suspensions_repo.py`、源适配 `app/data/sources/cn/akshare/api/trading_suspensions.py`、adapter `adapt_trading_suspensions`；as_of 按 suspend_date；测试 `tests/data/test_new_domains2_adapters.py`；未建定时 Job） |
| 业绩预告/快报 `earnings_forecast` | `symbol+report_period+forecast_type` | report_period/forecast_type/net_profit_min/net_profit_max/change_pct_min/change_pct_max/announce_date/summary（净利润元） | AKShare `stock_yjyg_em`（暂仅业绩预告，快报留后续） | 披露季每日 | 中 | 已落地（schema `app/data/schema/domains/earnings_forecast.py`、仓储 `app/data/storage/mongo/repositories/earnings_forecast_repo.py`、源适配 `app/data/sources/cn/akshare/api/earnings_forecast.py`、adapter `adapt_earnings_forecast`；as_of 按 announce_date、缺公告日不返回；测试 `tests/data/test_new_domains2_adapters.py`；未建定时 Job） |

## 5. 保留与质量策略

- 保留：行情/指标/因子等日频域默认永久保留；`sync_events`/注入日志按 TTL 或定期归档（当前 MongoDB 未建 TTL 索引，由运维脚本滚动清理；裁定：日志类集合保留策略不阻塞主链路，后续如数据量增长再在集合定义加 TTL 索引）。
- 质量：写入前 Adapter 层做单位换算/0 值保真/缺键丢行（`tests/data/test_akshare_adapter_units.py`、`tests/data/test_new_domains*_adapters.py`）；层内质量校验由 `app/data/core/health.py` 与 `app/data/monitoring/` 聚合；更正留痕由 `data_revisions` 承接（`app/data/storage/mongo/revisions.py`、`repositories/base.py:_audit_revisions`、`tests/data/test_data_revisions.py`，`01-data-layer-update.md` §5.2）。
- 更新策略：调度时间见各市场 `schedule.yaml`；新鲜度预算见 `freshness_rules.yaml`；更新策略矩阵（模式/时间窗/优先级/重试/补采）配置化见 `01-data-layer-update.md` §4。

## 6. 文档—代码对应表

| 文档条目 | 代码位置 | 状态 |
|---|---|---|
| 公共字段与中立命名 | `app/data/schema/base/common_fields.py:34` `CommonFields` | 已落地 |
| 已落地 25 个数据域 schema | `app/data/schema/domains/*.py`（25 文件，含 sector_quotes 与 2026-12-17 新增 8 域；另有 4 个骨架域 `connect_status`/`southbound_holding`/`pre_post_market`/`tushare_universe` 保留集合与读取接口，盘前盘后无手动或定时任务） | 已落地 |
| 唯一键与索引 | `app/data/storage/mongo/index_definitions.py::INDEX_DEFINITIONS`、`::get_unique_key` | 已落地 |
| 新鲜度规则 | `app/data/config/freshness_rules.yaml`、`app/data/core/reader.py:_load_freshness_rules` | 已落地 |
| 调度时间表 | `app/data/scheduler/jobs/{cn,hk,us}/schedule.yaml`、`app/data/scheduler/engine.py` | 已落地 |
| 市场扩展枚举/注册 | `app/data/core/domain.py`、`app/data/sources/{cn,hk,us}/`、`app/data/schema/domains/` | 已落地（HK/US 骨架） |
| 新增投研四域（`dividend`/`shareholder`/`research_reports`/`announcements`） | schema `app/data/schema/domains/{dividend,shareholder,research_reports,announcements}.py`、仓储 `app/data/storage/mongo/repositories/*_repo.py`、源适配 `app/data/sources/cn/akshare/api/{dividend,shareholder,research_reports,announcements}.py`、测试 `tests/data/test_new_domains_adapters.py` | 已落地（按需刷新接通；未建定时 Job） |
| 新增四域（`macro`/`concepts`/`trading_suspensions`/`earnings_forecast`） | schema `app/data/schema/domains/{macro,concepts,trading_suspensions,earnings_forecast}.py`、仓储 `app/data/storage/mongo/repositories/*_repo.py`、源适配 `app/data/sources/cn/akshare/api/{macro,concepts,trading_suspensions,earnings_forecast}.py`、测试 `tests/data/test_new_domains2_adapters.py` | 已落地（按需刷新接通；macro 缺 publish_date 时 as_of 按 period 期末日；未建定时 Job） |
| 缺失数据域（§4） | 见上表「状态」 | 部分已落地（逐项补齐并回填） |
