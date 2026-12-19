# 筛选市值、最新市净率与量比 v1.0

## 调研

[每日指标 32](https://tushare.pro/document/2?doc_id=32)（2026-12-19 查阅）列出 total_mv、circ_mv 的源单位万元，量比为倍数，pb 是普通市净率，公开列清单未列独立 pb_mrq。项目的日指标适配器将市值标准化成元，`app/models/screening.py` 对外的两个市值单位均为亿元，普通和最新季度市净率独立。历史验收库 120 条估值都有 pb，没有独立 pb_mrq、circ_mv 或 volume_ratio。不能拿普通市净率冒充季度值。

代码审查定位了三种可复现偏差。最新期按股分组遗漏 pb_mrq，筛选条件推到 MongoDB 时只给 total_mv 换算单位，量比既可由指标也可由因子提供却被限制为指标列下推。返回值也忽略了因子回退。均可从筛选字段清单进入。

## 冻结规则

1. 保持对外字段和单位，total_mv、circ_mv 均按亿元输入/展示，数据库标准单位元。标量、闭区间、集合条件换算一致，字段对字段比较仅可在同量纲下推，不能重复转换。最终匹配、排序、解释、输出与未下推求值一致。
2. 日指标标准 schema 和适配器允许来源明确给出的最新季度市净率 pb_mrq。缺失保留 None，0 保留。A 股两类适配器不得把 pb、市净率、历史截止日以后的数据当作该字段，Tushare daily_basic 只请求文档中存在的字段。最新指标分组、历史筛选和结果投影需保留有值的 pb_mrq。
3. 量比以每日指标为准，包括 0，仅缺值时回退现有因子值。不做会提前剔除混合来源的单集合强制过滤。筛选、排序和返回均使用同一个合并值。历史筛选继续遵守各域截止日。普通市净率、历史财报可见性、缺失值默认语义和来源选择规则不变。
4. 真实 MongoDB 独立库验证显式季度市净率与仅普通市净率、流通市值 50 至 100 亿元的内外及端点、量比回退/优先/缺失，覆盖正常和历史日期两个入口，补充实际适配器转换断言。网页验证数据不全时的解释及可操作性。无需迁移，回退对应提交即可。

### v1.1 零命中状态

网页实测条件“最新市净率 > 0”、截止 2026-11-09，服务端返回 0 命中、缺失字段 5583，页面只提示“未找到符合条件的股票”。用户无法区分有完整信息但不符合条件和无法判断。对自定义筛选页，若服务返回 total=0 且 exclusions.missing>0，显示“没有可确认的匹配结果”和缺失股票数，解释这些股票未能判定，提供“调整条件”回到表单并保留当前输入和截止日。其余零命中明确可修改条件，无结果翻页或请求失败不再伪装为条件未命中。保留已有重置条件入口和查询历史。加载、异常、无记录三个状态互斥；历史结果文案随已完成查询保持稳定。双端确认。

## 代码与复验记录（2026-12-19）

| 契约 | 实现 | 复验 |
|---|---|---|
| v1.0 源值、单位 | `app/data/schema/domains/daily_indicators.py`、`app/data/sources/cn/{akshare,tushare}/adapter.py`、`tushare/api/daily_indicators.py` | 仅保留源端明确提供的季度值。官方字段清单不据本地测试数据扩充。 |
| v1.0 字段筛选与返回 | `app/data/query/screening_query.py` | `tests/data/test_screening_field_parity.py` 在独立 MongoDB 验证历史和最新查询、金额边界、排序、条件比较。两条服务路径量比升序为 0、1.2、2.5、缺失，0 不回退。 |
| v1.1 页面状态 | `frontend/src/views/Screening/index.vue`、`frontend/src/api/screening.ts` | 仅已完成查询显示命中计数和导出按钮。375 和 1440 像素视口验证缺失、保留条件、离线与复网。 |

- 在 Miniconda tradingagents 和开发容器独立测试库执行 `python -m pytest tests/models/test_models_screening.py tests/services/test_screening_status.py tests/services/test_screening_dsl.py tests/routers/test_screening_strategies_api.py tests/routers/test_screening_knowledge_api.py tests/routers/test_screening_api.py tests/data/test_screening_repos.py tests/data/test_screening_query.py tests/data/test_screening_field_parity.py tests/data/test_screening_as_of.py tests/data/test_adapters_cn.py tests/data/test_financial_history.py tests/data/test_indicator_calendar_consumers.py -q`，初版字段测试有 10 项未过，修正并扩展服务测试后合计 `150 passed in 96.51s`。前端目录运行 `node --test tests/*.test.ts` 74 项通过，`npm run type-check`、ESLint 和 `npm run build` 成功，构建 18.86 秒。
- 浏览器高级构造器选择历史截止日 2026-11-09、总市值大于 0，关闭 ST、停牌和新股排除。隔离库 5583 只基础股票中，[补采前](../research/screenshots/screen-fields-desktop-total-mv.png)有 2 只有日指标。用 `DataInterface.refresh` 限定 CN、600519、daily_indicators、30 日及同一截止日，AKShare 实际入库 21 行，截止日后行数仍为 0。[补采后](../research/screenshots/screen-fields-plus-ready-final-desktop-total-mv.png)两端均命中 600519、300750、000001，分别为 18063.55、11505.19、2307.36 亿元，其余 5580 只缺数据。这反映验收库的覆盖范围。
- 改为流通市值、最新市净率或量比大于 0，三个条件分别返回 0 命中、缺 5583 只。[缺失解释](../research/screenshots/screen-fields-plus-ready-final-mobile-pb-mrq.png)、[调整条件](../research/screenshots/screen-fields-plus-ready-final-mobile-adjusted.png)保留日期、字段和阈值 0。回到表单顶部的纵坐标桌面 75.5、手机 76，标题未被顶栏遮住。[浏览器断网](../research/screenshots/screen-fields-plus-offline-fixed-mobile-error.png)产生预期的网络错误，不显示零命中。[联网重试](../research/screenshots/screen-fields-plus-offline-fixed-mobile-recovery.png)按原参数返回 3 只。常规流程浏览器错误为 0。
- 没有据此推断其他日期的行情覆盖或源端长期可用性。回滚仅撤回该次字段与页面提交，不删除已采集的行情。

## 因子截面与范围筛选

发现两个错误。策略接口接受 universe.market 但执行层只检查证券和行业，导致板块选错。因子重算只读取最新基础资料，后来的名称和行业会改变历史 ST 排除、行业排名乃至交易候选。依据 [历史筛选契约](07-screening.md)、`app/data/core/as_of.py::project_basic_info_for_as_of`、`app/data/schema/base/common_fields.py` 及实库，CN 表示市场，不能直接和创业板比较。

先验证历史截面重算，再验证条件和策略两条入口。按实际因子交易日使用统一基础资料投影。列表日在该日之后的标的不能参加计算，易变字段不可证时不拿以后的名称、行业或 ST 状态替代。保留代码、可用行情和原始因子，缺少可证明的行业时沿用行业分位缺值规则，不虚构综合分。重新计算时缺失字段显式清空对应旧值，避免同主键更新后保留原行业或分数。证券、行业和板块约束求交集，空条件与 CN、A股、ALL 仍保留原义。跨日标的以实际截面为准，已有旧分数不能声明为严格无偏，未授权批量覆盖历史数据。

| 规则 | 文件与入口 | 验收 |
|---|---|---|
| 过滤不可见的基础资料、未上市及晚更新行业，保持同日覆盖幂等 | `app/data/factors/engine.py::FactorScoreEngine.compute_factors`、`_to_records` 与 `app/data/schema/domains/factor_scores.py` | `python -m pytest tests/data/factors tests/data/test_factor_score_job.py` |
| 资产池交集、板块与市场 | `app/models/screening_dsl.py::matches_universe_metadata`、`app/services/screening/strategy_service.py::_apply_universe`、`app/data/query/screening_query.py` 和 `app/services/screening_service.py` | `python -m pytest tests/services/test_strategy_service.py tests/data/test_screening_as_of.py tests/data/test_screening_query.py` |

回退时撤回对应提交，存量数据无迁移。历史回算在本次专属测试库进行；无法从当前快照完整重建历史退市样本和行业沿革。

五日资金流按最近五个市场日的有效主力净流入求和，各日只算一笔。任一天缺失就不显示五日总和，金额缺日或五日成交额分母非正时不算占比。估值分位、量比和股息率须有该股截面当日指标，不借用前日值。由 `FactorScoreEngine._compute_flow`、`_compute_valuation` 实施，以 `tests/data/factors/test_factor_engine.py` 缺日和缺值样本对照。

验收采用独立 MongoDB 和代码可核算的日线、未标周期、周线、错位资料及缺失字段。显式日线与旧记录同日重复时，修正前五日动量 340%，实算约 2.2321%；修正后只取显式日线整行，资金占比从 10% 回到 20%。再去掉一日资金字段，旧结果 4000 万、16%，修正后两项均为空。另一只仅缺一日成交额，仍保留五日净额。主控运行 `python -m pytest tests/data/factors tests/data/test_factor_score_job.py tests/services/test_strategy_service.py tests/services/test_insight_service.py tests/data/test_screening_as_of.py tests/data/test_screening_query.py tests/data/test_indicator_calendar_consumers.py -m "not ai"`，75 项通过，Ruff 与四条导入契约通过。此批仅验证因子生成，板块范围另列。

### 板块、行业和日线的交集

同一项多选取并集，代码、板块、行业之间须同时满足。历史日期先遮蔽晚更新的可变资料。没有可用板块时，按当日有效的普通股号段识别，不能据此推定上市或退市日期。旧北交所代码与其他市场存在重叠，缺乏当时可见的板块证据时留空。2021 年 4 月 6 日前的原中小板按当时分类。新生成的因子记录携带板块，同日重算覆盖过期值，旧记录读取时仍能按代码分类。

- [上交所证券交易业务指南第 4 号，2026 年第 4 次修订，附件代码表第 6 类](https://www.sse.com.cn/lawandrules/guide2025/stock/jyglywznylc/zn/c/c_20261217_10841120.shtml)将主板 600、601、603、605 和科创板 688 与 689 存托凭证区分。
- [深交所证券代码区间表，2024 年 12 月修订，第 1 页及创业板代码段](https://www.szse.cn/marketServices/technicalservice/doc/P020241212550140892927.pdf#page=1)区分 001200 起的主板股票和 300000–309799 创业板股票。[深证会〔2019〕21 号](https://www.szse.cn/disclosure/notice/general/t20190111_564048.html)、[深证上〔2021〕339 号第二条](https://www.szse.cn/disclosure/notice/general/t20210331_585343.html)以及 [003816 上市公告第 1 页](https://disc.static.szse.cn/disc/disk02/finalpage/2019-08-26/d0cf1692-ab6b-427b-a695-63b8c4b766e6.PDF#page=1)为合板前的区间提供依据。
- [北交所 920 号段启用公告](https://www.bse.cn/important_news/200021629.html)和[新旧代码表](https://www.bse.cn/service/code_mapping.html)用于区分 2024 年 4 月 22 日以后的新代码与旧代码。

| 验证范围 | 代码与实测 |
|---|---|
| 三种入口 | `resolve_screening_board`、`ScreeningQueryService.fetch_universe`、`StrategyService._apply_universe`、`ScreeningService.run`。去除旧条件分支。技术路径沿用同一投影，回传板块、交易所。新增输出断言先复现 `KeyError: 'board'`，两条路径均已通过。 |
| 取价和成交量 | `_daily_quote_lookup` 和 `_fetch_quotes` 在截止日内选同一整行，日线优先于无周期，不用周线替代。隔离库按现有索引构造 5,600 只、163,520 条记录，4,480 只应命中，1,120 只不得返回。实际逐股核对一致，执行计划使用 `symbol_1_trade_date_-1_period_1`，读取 8,960 条文档，集合扫描 0 次。 |
| 用户路径 | [手机真实筛选](../research/screenshots/board-screen-mobile.png)。1440 和 375 两种视口按 20 日均线大于零查询，返回 600519、300750、000001，桌面展开解释，CSV 和 JSON 各三行，跳转验证页后股票和市场一致，未触发额外模型任务。 |

主控执行 `python -m pytest tests/data/factors tests/data/test_factor_score_job.py tests/services/test_strategy_service.py tests/services/test_insight_service.py tests/data/test_screening_as_of.py tests/data/test_screening_query.py tests/data/test_indicator_calendar_consumers.py tests/services/test_screening_dsl.py tests/routers/test_screening_api.py tests/routers/test_screening_strategies_api.py tests/models/test_models_screening.py tests/data/test_adjusted_quotes.py -m "not ai"`，191 项通过。Ruff 与四条导入契约通过。该次现场基于 5,583 条资料、三只有足够行情的隔离库，首轮界面耗时 8.3–8.9 秒，须继续消除逐股往返。撤回本提交即可恢复旧查询，历史样本和用户配置均无需改写。

### 技术筛选的批量窗口

| 边界 | 运行代码与观察 |
| --- | --- |
| 请求与求值 | `app/services/enhanced_screening_service.py` 根据条件、交叉和排序字段选路。`app/models/screening_dsl.py` 的 `evaluate_detail` 和 `sort_records` 供两条路径共用，移除中间树转换、旧求值器和未注册的辅助目录。缺数据不冒充零值，按缺字段统计。 |
| 读库 | `app/data/query/screening_query.py` 的 `fetch_technical_windows` 按批查截至当日、起点前推 220 个自然日的日线和复权因子，`app/data/core/adjusted.py` 复用复权算法。日历与行情回退均按交易日去重，字符串及 BSON 日期混存不再把上市两天的股票误计为一天。 |
| 运算 | `app/services/screening_service.py` 每批至多 200 只。按条件和排序字段计算技术序列，分页后补展示列。交叉使用相邻两根可见 K 线，MA60 与其他均线沿用 `app/utils/indicators.py` 的 `min_periods=1`，短历史的均线取已有样本。成交量按股。 |
| 稀疏实测 | 5,583 条资料和 467 根日线，20 日均线大于零。MongoDB 命令监听记录日线 find 从 5,583 次降至 28 次，总命令 5,594 → 39，分组计时 8.398–9.086 秒 → 0.284–0.369 秒。3 只结果和顺序不变，缺失数从 0 纠正到 5,580。 |
| 密集实测 | 600 只，窗口内每股 155 根，另有 60 根更早记录及对应因子。日线和因子各 3 次查询，按索引每批各读 31,000 行，600 只命中，总耗时 2.866–3.050 秒。未以稀疏样本估算完整市场耗时。 |
| 交互复验 | 桌面 1440 和手机 375 显示 191、187 毫秒，见[手机改前](../research/screenshots/board-screen-mobile.png)与[改后](../research/screenshots/speed-screen-mobile.png)。CSV、JSON 各三条，验证跳转预填正确。工作流 `8ac9081e-1c18-424d-a02f-25a08879811e` 重跑 2026-11-09，000001、300750、600519 分别 11.89、248.64、1444.99，来源均为当日 akshare 记录。 |

主控在独立库运行 `python -m pytest tests/data/factors tests/data/test_factor_score_job.py tests/services/test_strategy_service.py tests/services/test_insight_service.py tests/data/test_screening_as_of.py tests/data/test_screening_query.py tests/data/test_indicator_calendar_consumers.py tests/services/test_screening_dsl.py tests/routers/test_screening_api.py tests/routers/test_screening_strategies_api.py tests/models/test_models_screening.py tests/data/test_adjusted_quotes.py tests/data/test_screening_field_parity.py -m "not ai"`，229 项通过，Ruff 与四条导入契约通过。撤回本批代码即可恢复旧路径，历史快照与用户数据不变。
