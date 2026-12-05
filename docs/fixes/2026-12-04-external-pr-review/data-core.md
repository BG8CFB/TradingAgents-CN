# 数据核心层修复（K 组）：熔断豁免 / 因子补算 / 批量窗口 / history_days / 杂项

> 修复人：K 组（fix-core）。读者：仓库维护者。涉及证券行业的术语第一次出现时用一句话解释。
> 验证环境：`MONGODB_DATABASE=tradingagents_test_k` + `REDIS_DB=4`（不碰开发库）。

## 术语速查

- **熔断器（circuit breaker）**：一个数据源连续失败达到阈值后，暂时拒绝再访问它（「熔断打开」），冷却一段时间后放一个试探请求验证它是否恢复——这个试探阶段叫**半开（half-open）**，试探成功则完全恢复（关闭），失败则重新熔断。
- **豁免**：有些结果不是数据源坏了（比如「这只股票今天没有两融数据」），不该计入熔断的失败统计，否则好端端的源被误熔断。
- **稀疏域**：龙虎榜、大宗交易、两融这类数据天然只有部分股票/部分日子有记录，逐只股票遍历时大量「正常为空」。
- **复权因子（adj_factor）**：股票分红送股后价格会跳变，复权因子把历史价格折算回可比口径（本项目用后复权：因子序列首日为 1，只在除权除息日变动）。
- **前视偏差 / 时点正确性**：计算某个历史日期的指标时用到了那个日期之后才知道的数据（比如算 6 月 1 日的估值分位却读了 9 月的行情），回测时相当于「提前知道未来」，结果失真。
- **因子**：批量计算的股票日频指标（5 日收益、市盈率分位等），供选股与回测用。
- **增量同步**：只拉库里最新记录之后的数据，而不是每次全量重拉。

---

## K1 熔断豁免的三个问题（PR #54 的收尾）

### K1-a 豁免过宽：任何 `DataNotFoundError` 都免于熔断

**现象与证据**：`app/data/processor/fallback_router.py`（修复前 386-387 行）对 provider 抛的一切 `DataSourceError` 都调 `record_failure(e.code)`；而 `DataNotFoundError` 的 code 恒为 `EMPTY_RESULT`，正好在熔断器的 `_NON_FAILURE_CODES` 豁免清单里（`circuit_breaker.py:49-53`）。数据源侧大量「兜底分支吞掉真实故障后抛 DataNotFoundError」（例：akshare 批量行情四级策略全失败时抛的就是它，见 `app/data/sources/cn/akshare/api/quotes_batch.py:38`）——源彻底坏了也不熔断、不降级。

**根因**：豁免的判据用「错误码」，而错误码 `EMPTY_RESULT` 同时被「真·空结果」和「吞故障的兜底」两类语义共用。跨组契约 2 引入 `EmptyResultError(DataNotFoundError)` 把两者分开（数据源侧 S 组负责只对真·空结果抛它），路由/熔断侧（本组）负责按类型而不是按码豁免。

**修法**（`fallback_router.py`）：

- `fetch_source` 新增 `symbol` 参数区分请求形态；新增 `_handle_empty_result` 辅助方法统一空结果口径。
- 只豁免四种情况：路由内部拿到空 DataFrame 且是**逐标的**请求（非 `"__all__"`）、`EmptyResultError`（逐标的）、`SYMBOL_NOT_FOUND`（标的不存在）、`NOT_SUPPORTED`（源不支持该域）。
- 全市场批量（`symbol == "__all__"`）拿到空结果照常计失败——整批为空更可能是源故障。
- 裸 `DataNotFoundError`（code 是 EMPTY_RESULT 但不是 EmptyResultError，即数据源侧未迁移完的兜底分支）**防御性按真失败计**：`record_failure(error_code=None)`，绕开豁免清单。
- 否掉的方案：在熔断器里改成「按异常类型豁免」——熔断器只拿得到错误码拿不到异常对象，且豁免与否取决于「逐标的还是批量」这个只有路由知道的上下文，必须放在路由层。

**影响面**：调用方只有 `fetch()` 内部（全仓库 grep 确认无其他调用者；docstring 里提到的 sync 侧调用已不存在）。`FetchResult` 新增 `no_data` 字段（见 K1-c）。逐标的遍历稀疏域连续空结果仍不熔断（#54 主修复保持，有测试守卫）。

**新风险与对策**：

- 数据源侧未迁移完时，原先「被豁免的兜底失败」现在会熔断——这是**预期行为**（源坏了就该熔断降级），S 组完成迁移后真·空结果继续豁免。过渡期如果某源的兜底分支抛空错误码，熔断会提前打开，表现为该源被跳过、次源接管——与正确行为一致。
- 批量分支（如 HK/US 全市场快照经 `fetch_source` 的外部调用方）目前无人调用 `fetch_source`，`fetch()` 对 `"__all__"` 已传 symbol，无遗漏。

**测试**：`tests/data/test_fallback_router_empty_results.py`（新建，13 用例）：逐标的空/EmptyResultError/SYMBOL_NOT_FOUND 豁免且健康计数走 no_data；批量空/EmptyResultError 计失败并熔断；裸 DataNotFoundError 与真错误照常熔断；`fetch()` 聚合全源空 → `no_data=True`、批量空 → 普通失败。

### K1-b 半开失灵：空结果探测后熔断器永久失效

**现象与证据**（一次性探针复现，改前输出；探针脚本未入库，回归用例见本节「测试」）：熔断 → 冷却到期 → `is_open()` 放行探测并设 `_probe_granted` → 探测返回空结果 → `record_failure` 在豁免分支（改前 207-209 行）提前 return **不清标记** → `is_open()` 连续 5 次全 False。最硬的危害：`reset()`（改前 261-271 行）也不清标记，reset 后重新 trip 到 open，`is_open` 仍返回 False——**熔断器被永久禁用**（改前探针末行 `after re-trip: open is_open: False`）。

**根因**：`_probe_granted` 的设计是「同一调用链内后续 `is_open` 也放行，由 record_success/record_failure 清除」，但豁免分支的提前 return 让「探测已结束」这个事实永远没被记录，许可标记残留；`is_open()` 第 160 行的短路判断优先于一切状态检查，残留即恒放行。

**修法**（`circuit_breaker.py`）：

- `record_failure` 的豁免分支：清掉 `_probe_granted` / `_half_open_probing`（探测已结束、无结论），状态保持半开等下一次探测。
- `reset()`：一并清两个标记。
- `_trip()`：跳闸即清标记（OPEN 态永不残留探测许可，堵死「跳闸后恒放行」的组合路径）。
- （2026-12-04 返工）探测许可改为**令牌制**：`acquire_permission()` 授予探测时发放递增令牌，`_probe_granted` 存令牌而非布尔值。同一时刻只有一个调用链持有在途探测令牌——**授予后并非全部放行**，其余调用链在探测在途期间（≤60s）被拒绝；同链多次检查由 `fetch_source` 持本地令牌跳过。豁免分支与 `clear_probe` 按令牌匹配清理，详见「返工补充 R1」。

**影响面**：纯熔断器内部生命周期，不改变对外语义（豁免码仍不计失败）。

**新风险与对策**：半开状态下逐标的空结果循环会让每次请求都成为新探测（每次放行一个）——这正是期望行为（空结果不算失败也没有理由阻止探测）；真错误到来时半开分支立即 trip。`_trip` 清标记不影响 H2 修复（同调用链放行）的语义，因为 trip 本身就意味着该调用链已以失败告终。

**测试**：`tests/data/test_circuit_breaker_non_failure_codes.py` 重写——删掉用 `inspect.getsource` 做源码文本断言的 `test_router_passes_empty_result_code`（无行为价值），新增 `TestHalfOpenProbeLifecycle` 4 个用例：空探测清标记保持半开、空探测循环后真错误仍能恢复熔断、reset 清标记（reset 后 re-trip `is_open` 为 True，改前为 False）、CLOSED 态跳闸不残留标记。

### K1-c 健康监控把空结果记成失败；刷新结果不区分「无数据」与「失败」

**现象与证据**：

- `fallback_router.py`（改前 318-326 行）：空结果 `record_call(success=False, error="empty data")` → 失败计数与连续失败增长 → 域健康（`app/data/core/health.py` 的成功率判定）degraded/unhealthy。
- `app/data/core/refresh_service.py`（改前 252-262 行）：所有源失败统一 `status="failed"`、`error="所有数据源失败"` → 预拉取（`app/services/analysis/prefetch.py:63`）对每只没有该域数据的股票打 WARNING。

**根因**：健康监控和刷新结果都只有「成功/失败」两态，没有表达「源正常但无数据」的通道。

**修法**：

- `app/data/monitoring/source_health.py`：`record_call` 新增 `no_data` 参数——单独计数（`no_data_count` / 窗口内 `no_data_count_1h`），不计成功也不计失败、不进成功率分母、不增长连续失败。事件元组第二位从 bool 改为 outcome 字符串。
- `app/data/core/refresh_service.py`：`fetch_result.no_data`（全部源都空且无真失败）→ `dr.status = "no_data"`，不写 checkpoint、不打失败。
- `app/data/core/result.py`：`compute_status` 里 `no_data` 与 `skipped` 同等对待（不拉低整体判定）；全部域 no_data → 整体 `"no_data"`。没有往 `RefreshStatus` 枚举（`app/data/schema/base/enums.py`，不在本组范围）加值——`DomainRefreshResult.status` 本就是 `str`，字符串比较即可，消费方无需改动就兼容。

**影响面**：

- 域健康：稀疏域的空结果不再拖垮 `success_rate_1h`。`core/health.py` 判定逻辑本身无需改动（它读的就是监控产出的成功率），但初版漏了一处口径：1 小时窗口内**全部**是 no_data 事件时，`_compute_health` 把窗口成功率算成 0.0 而不是 None，`health.py` 在 `total_calls_1h` 为 0 时回落累计 `total_calls` 参与判定，稀疏域被判 unhealthy（文案与真失败完全一样）。2026-12-04 返工已修：窗口内没有成败样本时 `success_rate_1h` / `avg_latency_1h` 返回 None，`health.py` 对 None 跳过（见「返工补充 R2」）。
- 预拉取（`app/services/analysis/prefetch.py`，只读核对）：`dr.status == "failed"` 才 WARNING，`no_data` 自动落到 INFO 分支——无需改动即达成「不再对无数据股票打 WARNING」。
- 前端（K6 一并改）：`no_data` 显示「该标的暂无数据」而非「同步失败」。

**新风险与对策**：

- 真故障被误标 no_data 的可能：`no_data` 的判定要求「尝试过的源**全部**返回空且无任何真失败/混合」，混合场景（一个源空一个源超时）仍报 failed。`fetch()` 的 error 文案也区分「所有源均无数据」与「所有源失败」。
- 下游若有硬编码 `status in (fresh, refreshed, failed, timeout)` 的白名单逻辑，`no_data` 会被当成未知状态——已核对仓库内消费方（prefetch / routers/cn/sync.py 透传 / 前端 stockSync.ts），无白名单式判断；`tests/data/contract/` 的断言不受影响。

**测试**：`test_fallback_router_empty_results.py` 断言 `no_data_count` 增长且 `failure_count` 不变；`test_refresh_service.py` 新增 `test_all_no_data` / `test_no_data_does_not_lower_status` / `test_no_data_does_not_mask_failure`。

### K1-d `fetch_source` docstring 过时

docstring 的 status 说明补上 `"no_data"` 语义（「已记熔断失败，应尝试次源」的说法对 no_data 不成立，已分别写明）。docstring 同时声称「供批量域同步调用方（app/data/sync）复用」——全仓库 grep 确认生产调用方只有 `fetch()` 循环体（2026-12-04 返工时已把该句从代码里删掉，改为「仅由 fetch() 的循环体调用」）。

---

## K2 因子补算（PR #57）

**背景**：因子引擎每天收盘后算「最新一天」的因子分；`backfill_missing` 补算历史上缺的日子。四个问题都在 `app/data/factors/engine.py`。

### K2-a 补算的历史行带未来数据（前视偏差）

**现象与证据**：`_compute_valuation(market, trade_date)`（改前 262-293 行）签名带 `trade_date` 但函数体从不用它——`_recent_trade_dates` 不传 `as_of`（取库里最新 500 个日期）、查询只有 `$gte` 没有上界、`cur = series.iloc[-1]` 与 `g.tail(1)` 都取最新一天。补算 6 月 1 日时，`pe_ttm_percentile / pb_percentile / dividend_yield / volume_ratio` 写进去的是 9 月最新一天的值。既有测试测不出来是因为 `tests/data/conftest.py` 把估值列种成常量（每天相同）。

**根因**：`compute_factors` 对行情窗口做了 `as_of` 截断（动量因子是窗口末值，必须截），估值窗口漏做——两处窗口逻辑不同源，一处在 `compute_factors` 内联、一处藏在 `_compute_valuation`。

**修法**：估值窗口与取值全部以 `trade_date` 为上界：`_recent_trade_dates(..., as_of=trade_date)` + 查询 `$lte: trade_date`。考虑过把两个窗口合成一个函数——否掉：估值窗口基于 `daily_indicators` 的 distinct 日期（估值字段在该集合），行情窗口基于 `daily_quotes`，数据源不同。

**影响面**：每日最新批算（as_of = 当天）行为不变（上界就是最新）；只有补算历史日的值从「错的最新值」变成「该日正确值」。

**新风险**：补算日恰好是该股 indicators 数据末日之后的日期 → 窗口为空 → 估值因子 NaN（写 None）。这是正确语义（该日确实没有估值数据），schema 本来就允许因子为 None。

### K2-b 复权因子缺失日按 1.0 补

**现象与证据**：改前 197 行 `quotes["adj_factor"].fillna(1.0)`。后复权因子序列首日为 1、之后随除权除息累积增大（2.0、3.0…），缺因子的日子补 1.0 会让 `close_adj = close × adj_factor` 在那天突然塌掉一半以上，动量/趋势因子错一个量级。

**根因**：把「缺失」当「没有复权」处理。因子只在除权除息日变动（契约 1），缺失日的正确值就是前一天的值。

**修法**：按标的 `groupby("symbol")["adj_factor"].ffill()`（前值填充）；窗口内一个已知值都没有的标的保持 NaN，`close_adj` 及受影响的动量/趋势因子为 NaN（写 None），不假设 1.0。`adj_factors` 集合整体为空时保持旧降级 `close_adj = close`（该市场没有复权数据时的兜底，文档留痕）。

**期初值带入（追加健壮性）**：前向填充只看窗口内，「窗口内无行、窗口之前有行」的标的（AKShare 累计复权因子走新浪稀疏序列只在除权日有行；同步中断超过 120 个交易日）会整列 NaN——对「库里从来没有这只股票的因子」是对的，对「只是窗口内缺行」是错的。修复：`_prior_adj_factors` 取每个待补标的窗口前最近一行因子（2026-12-04 返工从「一次有界聚合」改为**按标的的 (symbol, trade_date) 索引点查**：聚合的 `$match` 没有时间下界，need 覆盖全市场时每次批算都扫全部历史因子行，且 `backfill_missing` 每天最多重算 5 次；点查对任意长缺口都正确——十年没分红的标的（窗口前最近一行在多年前）不会因下界丢期初值，见「返工补充 R6」）；`_apply_prior_adj_factors`（纯 pandas，可单测）把期初值写入该标的**窗口首行**，组内 ffill 自然铺开——as-of 语义：期初因子持有到窗口内第一个真实因子行，之后切换为真实值。两条路径都覆盖：主分支（窗口内有别的标的有行，merge 后该标的 NaN）与 else 分支（全市场窗口内无行，期初值生效、从未有因子行的标的维持「按 1 处理」的既有降级）。检测边界：`groupby("adj_factor").first()` 跳过 NaN，只有**整窗口全缺**的标的进入待补集合；窗口中段才开始有因子行的标的前段保持 NaN（不补期初值），与实现一致。

**影响面**：`adj_factors` 有数据的标的，缺因子日的 `ret_*` / `bias_ma20` / `ma20_slope` / `macd_golden_days` / `dist_to_60d_high` 数值修正；全缺标的这些因子从「错值」变 None（`macd_golden_days` 在配套的 NaN 拦截修入前会写成 -120 这类看似有效的脏值，现在是 None）。依赖 `close × adj_factor` 的消费方（因子分、风格评分）自动受益。评分层（`scoring.py`）对 NaN 因子按覆盖率 <30% 不评分，不会崩。

**新风险与对策**：某标的复权因子在窗口**中段**才开始有值 → 前段 NaN → 该股该日动量因子 None。正确语义（确实不知道前段因子），如果未来 S 组把因子补齐到上市日，行为自动收敛。期初值聚合每次批算多一次索引查询（只对待补标的），开销毫秒级。

### K2-c 「已补」只看日期存在性，半截数据永不重试

**现象与证据**：改前 `backfill_missing`（96-127 行）用 `distinct("trade_date")` 判断缺口——某天写了 30% 的股票也算「已补」，之后每天跑都跳过它。

**根因**：以「日期出现在集合里」代理「该日计算完成」，写库中途失败（进程被杀/异常）会留下「有日期没数据」的半截状态。

**修法**：完整性判定——`factor_scores` 该日行数 < 当日 `daily_quotes` 行数 × 0.8 即视为不完整，重新补算（upsert 主键 symbol+trade_date，幂等覆盖）。0.8 的余量覆盖引擎剔除的 ST 股与上市不足 60 日股票（典型合计 <20%）。比较用浮点不取整（`int(2*0.8)=1` 会让「2 只剩 1 只」漏判，实测踩过）。否掉的方案：落「(market, trade_date) 已完成」标记文档——要新集合或往业务集合塞 meta 文档，所有查询方都得排除它，成本高；行数比例零迁移。

**影响面**：`backfill_missing` 每个 lookback 日多两次 `count_documents`（默认 10 日 → 20 次，有 trade_date 索引，开销毫秒级）。

**新风险与对策**：极端行情（比如某日超过 20% 股票停牌无行情）会把「其实完整」的一天误判为不完整 → 重算一次（幂等，无害，只是多算一遍）。ST 占比在小样本市场（测试库 2 只股 1 只 ST）会持续重算——只影响测试环境耗时，不影响正确性。

### K2-d 质量因子不带日期条件（非时点正确） + 调度吞异常

**现象与证据**：`_compute_quality(market)`（改前 313 行起）无任何日期条件，取库里最新报告期；ST 过滤用 `basic_info` 当前名称 → 补算历史行等于提前知道了「未来的财报」和「现在的 ST 状态」。调度侧（`app/data/scheduler/jobs/cn/__init__.py:156-159`，S 组范围）把补算异常吞成不带堆栈的 WARNING，监控记成功。

**根因**：财务数据的「报告期」与「公告日」是两个时间——报告期 6 月 30 日的财报可能 8 月底才公告。时点正确的取数必须按公告日过滤；引擎当初没区分。

**修法**（引擎侧）：`_compute_quality(market, as_of)` 按「`announce_date` ≤ as_of」过滤后再取最新报告期；**没有 `announce_date` 的行保留**（存量数据多数没有该字段，全滤掉会让质量因子整列为空——这是明确的取舍，见「遗留」）。ST/行业是当前快照的事实写进 `app/data/schema/domains/factor_scores.py` 的模块说明（「时点正确性说明」一节），回测消费方必读。

**返回信息**：`backfill_missing` 返回值新增 `status`（`ok` / `partial` / `failed`），`failed` 列表保持。**需要调度侧（S 组）配合**：`CNFactorScoreJob.compute` 里 `result["backfill"]["status"] != "ok"` 或 `failed` 非空时应记录失败事件/上报监控（当前只 `logger.warning("...%s", e)` 且吞掉异常本身——异常路径请改为 `exc_info=True`）。引擎侧已把补算异常日志改为 `logger.warning(..., exc_info=True)`。

**影响面**：`financial_data` 有 `announce_date` 的行，补算历史日的 roe/毛利率等取「当时已公告的最新期」；无公告日行为与旧版一致。

**新风险**：同一报告期既有带公告日又有不带的行 → 不带的那行永远参与取数（可能取到「未来」行）——受存量数据质量限制，schema 说明已声明，不做静默丢弃。

**测试**（`tests/data/factors/test_factor_backfill.py` 扩充 + `tests/data/conftest.py` 种子增强）：

- `test_valuation_uses_as_of_not_latest`：种一天「未来」的暴跌估值，补算历史日断言分位/量比不受污染（改前失败：cur 取到未来日）。
- `test_adj_factor_ffill_and_missing_stays_nan`：末日元子缺失按前值补（ret_5d 与手算一致，改前差一个因子量级）；全缺标的 ret_5d 为 NaN。
- `tests/data/factors/test_prior_adj_factor.py`（追加，单元 3 + 真库 3）：期初值写入纯逻辑（只写首行 / as-of 语义 / 空 prior 原样返回）；窗口前有行带入后 ret_5d 等于期初因子手算（改前 NaN）；全市场窗口空时 else 分支同样带期初值；窗口中段缺失 ffill。
- `test_incomplete_day_counts_as_missing`：删一半行后 backfill 判缺并补齐（改前 `missing == []`）。
- `test_quality_respects_announce_date`：公告日在 as_of 之后的中报不得被取到。
- conftest：估值字段支持按日序列；`adj_factor` 可选种子（None=该日不写行）；财务种子带 `announce_date`；cleanup 覆盖 `adj_factors`。默认种子保持标量——`test_factor_engine.py` / `test_factor_score_job.py` 数值断言不受影响（12 passed）。

**遗留**：`financial_data` 存量行多数无 `announce_date`，质量因子对它们不是严格时点正确（保留 vs 全滤的取舍已写进 schema 说明）。维护者可选：跑一个回填脚本从数据源补 announce_date，或接受现状。

---

## K3 夜间批量的日期窗口不含当天（存量高危）

**现象与证据**：`app/data/processor/fallback_router.py` 改前 `_recent_sync_trade_dates`（490-513 行）：`dates` 先取库内最近 n 个行情日期，`while len([d for d in dates if d <= latest]) < n:` 才并进日历日——**库内已有 n 个日期时循环不执行，当天永远进不了窗口** → 当天行情要等下一个交易日才入库（`get_latest_trade_day` 在交易日 16:15 后返回的就是当天）。循环体 `cursor - timedelta(days=1)` 按自然日回退不判开市——开发库 `stock_daily_indicators` 里有 2026-10-25（周日）、10-31（周六）、11-01（周日）的行，是旁证。同文件 `_fetch_daily_indicators` 批量分支（改前 526-530 行）只取单日，与 `daily_quotes` 的 6 日窗口不一致（属实，一并修）。

**根因**：窗口语义写反了——把「库内日期」当主、「日历」当补，而夜间批量的目的恰恰是拉「日历知道、库还没有」的新日期。自然日回退则是省事写法，没有查 `is_open`。

**修法**：窗口 = 交易日历（`trade_calendar`）上最近的 n 个开市日（查 `TradeCalendarRepo.get_range`，回看 30 天覆盖节假日连休）；日历不可用（未同步/查询失败/全关）时回退库内 distinct（旧语义）。`_fetch_daily_indicators` 批量分支改为与 `daily_quotes` 相同的 6 日滚动窗口、逐日请求、单日无数据跳过；**调用方显式传单日（`start == end`，如 `multi_source_basics_sync_service.py:266` 的最新交易日附带拉取）时保持单日语义**——那是另一条业务链路，窗口化会改变它「只要最新一天」的语义。

**与「当日行情晚于 16:15 才发布」的关系**（维护者问过）：窗口按日历含当天；调度时刻（16:15 后）当天数据已发布则直接入库，尚未发布则批量请求拿到 `DataNotFoundError` → 单日跳过（DEBUG 日志，不熔断），**次日窗口滚动仍含该日，自动补上**；最迟 6 个交易日内自愈。若某日数据源永远不发布，窗口滚出后靠完整性对账（monitoring/reconciliation）暴露——窗口不是完整性保障，只是常规 catchup。

**影响面**：`_fetch_daily_quotes` / `_fetch_adj_factors_batch` / `_fetch_margin_trading_batch` / `_fetch_daily_indicators`（修复后）四个批量分支。`_fetch_money_flow_batch` 用的是另一个函数 `_recent_quote_trade_dates`（纯库内、按「库内已有行情日」设计），保持不动。

**新风险与对策**：

- `trade_calendar` 未同步的新部署 → 回退库内（等于旧语义，不会更糟）。
- 日历数据错误（把非交易日标成开市）→ 批量请求拿到空跳过，无数据损坏；窗口里混入坏日只浪费一次请求。
- indicators 从单日变 6 日：对 tushare 是 6 次批量请求（限流内），返回体变大——首次部署还能自愈过去 5 日的缺口，是收益。

**测试**：`tests/data/test_fallback_router_trade_dates.py`（新建 3 用例，真实 Mongo 种日历 + 库内旧日期）：库内满 6 个旧日期时窗口仍含今天的开市日（改前失败：当天进不了窗口）；库内混入周末日不得进窗口；日历全关回退库内 distinct。

---

## K4 `history_days` 的语义与校验（PR #56 的收尾）

**现象与证据**：`app/data/core/refresh_service.py` 改前 169-182 行：`if history_days: floor = now - max(1, min(int(history_days), 3650)) 天; if floor < start: start = floor`——只能放大不能缩小窗口：库里已有 10 年数据、用户要 30 天，每次仍按「今天−30 天」拉（覆盖写，返回体大）；0 与负数被 `max(1, ...)` 静默吞成 1 天；>3650 静默截断；一个开关作用于全部增量域（含分钟线、新闻），财务数据（`financial_data` 不在增量域里按 report_period 之外的逻辑走）不受影响。注释里「写入幂等」的说法只在同一条取数路径内成立。

**根因**：PR #56 把「天数」从前端打通到后端时，语义取了最简单的「无条件拉大窗口」，没有与库内已有历史对账。

**修法**（契约 5）：

- 语义改为「库里已有 ≥ N 天历史 → 纯增量（最新记录 −7 天起拉）；不足 N 天才把起点拉到 N 天前」——多查一次该标的最早日期（`find_one sort date_field asc`，走既有索引）。**news 域例外（2026-12-04 返工更正）**：索引定义里 news 的次索引建在 `pub_date` 字段上，而该域实际写的是 `publish_time`（schema 与全部 adapter 的落库口径）——「走既有索引」对 news 不成立，按 symbol 过滤 + 按发布时间排序的增量查询一直在无索引排序。已改索引定义并登记旧索引清理（见「返工补充 R7」）。
- 按域设上限：`intraday_quotes` 30 天（分钟线单股单日数百根，拉 10 年不可行也无意义）、`news` 365 天，其余 `HISTORY_DAYS_MAX_DAYS`（3650）。请求超过所请求域的上限时按上限执行并记一条 INFO（见 R20）。
- 路由层 `app/routers/cn/sync.py`：`history_days: Optional[int] = Field(None, ge=1, le=HISTORY_DAYS_MAX_DAYS)`，常量从 `app.data.core.interface` 导入——0 / 负数 / 超上限直接 422，不再静默纠正。
- docstring 写清语义与单位（自然日）。
- 否掉的方案：按交易日数而不是自然日计算——前端「历史数据天数」的用户心智是自然日，且换算要查日历，成本不对称。

**影响面**：单股刷新（前端弹窗、`di.refresh`）；库内历史充足的标的每次刷新的取数窗口从「N 天」缩回「最新−7 天」，返回体和写入量显著下降（365 天场景下约 50 倍）。

**新风险与对策**：库内最早日期查询失败（异常）→ 保守回退「不足」，把窗口拉大（多拉数据，无损正确性）。`history_days` 与 `force` 组合行为不变。

**测试**：`tests/data/test_refresh_service.py` 新增 `TestHistoryDaysSemantics`（真实 Mongo 种数据）：100 天历史 + history_days=30 → start == 最新−7（纯增量，改前会等于今天−30）；3 天历史 + 365 → start ≤ 今天−365；分钟线域 3650 被夹到 30。

---

## K5 两处小问题

### K5-a（#24）`read_latest_batch` 的投影拼接产生「包含 + 排除」混合

**现象与证据**：`app/data/core/reader.py` 改前 400-407 行：`if proj.get("symbol") != 0: proj = {**proj, "symbol": 1}`——排除式投影（如 `{"close": 0}`）会被拼成 `{"close": 0, "symbol": 1, "_id": 0}`，MongoDB 拒绝包含与排除混投（`$project` 里除 `_id` 外不允许），聚合直接报错。显式 `{"symbol": 0}` 则走「静默返回空」路径：doc 没有 symbol 键 → 组装返回值时全部丢弃。

**根因**：只考虑了包含式投影的调用方（当时确实都是），补 symbol 的逻辑没有区分投影形态。

**修法**：包含式投影补 `symbol: 1`（现状保持）；排除式投影不动（symbol 默认保留），若 symbol 被显式排除则从排除清单移除——返回结构 `{symbol: doc}` 的键依赖该字段，doc 里多带一个 symbol 字段无害，保留排除则整个函数失效。考虑过在显式排除时抛错——否掉：调用方意图大概率是「doc 里别带 symbol」，而不是「让函数返回空」，移除排除是最接近意图的降级。

**影响面**：现有调用方全是包含式，行为不变（有回归用例）。

**测试**：`tests/data/test_reader_extensions.py` 新增 3 用例（真实 Mongo，聚合语义模拟库不支持）：排除式投影返回非空且含 symbol；显式排除 symbol 不再静默返回空；包含式投影回归。

### K5-b（#27）完整率分子分母口径不一；模拟集合缺 `estimated_document_count` 被吞

**现象与证据**：`app/data/core/interface.py` 改前 714-728 行：完整率 = 1 − `count_documents({"symbol": {"$exists": False}})`（精确扫描）/ `estimated_document_count()`（集合元数据近似）——分子分母口径不一；`tests/test_infra.py` 的 `SimulatedMongoCollection` 没有 `estimated_document_count` 方法 → 走 `get_domain_stats` 的宽 `except` → 该域被记成 `records: 0`。同文件 758 行 `check_domain_quality` 的 `count_documents({})` 口径一致没动。

**根因**：性能优化（千万级集合避免 `count_documents({})` 全表扫描）与精确性各取一半，没有统一策略；测试基建没跟上 Motor 接口。

**修法**：

- `interface.py` 新增模块级 `_estimated_count(coll)`：有 `estimated_document_count` 就用（生产 Motor），否则回退 `count_documents({})`（模拟集合）——三处调用点统一换用。
- 完整率分母惰性精确化：`missing_symbol == 0` 时完整率直接 1.0（estimated 分母无关紧要）；`> 0` 说明 schema 已破损，此时才取精确总数做分母——常态零额外扫描、有问题时口径一致。
- `tests/test_infra.py`：`SimulatedMongoCollection` 补 `estimated_document_count()`（内存精确值即近似值），对齐 Motor 接口。

**影响面**：看板统计（`get_domain_stats` / `get_quality_overview` / `get_quotes_stats`）；健康页数字在「有缺失行」的集合上更准。

**新风险与对策**：`missing_symbol > 0` 时多一次全表 count——只在 schema 已破损时发生，可接受（也正是最需要准确数字的时刻）。

**遗留**：`/quality/check` 不带 domain 时逐域全表扫（`check_domain_quality` 的精确计数 + 路由层循环，`app/routers/` 路由文件不在本组范围）——性能遗留，建议维护者决定是否给该端点加 domain 必填或改用 estimated。

**测试**：`tests/test_infra.py` 全量回归（模拟集合新方法不影响既有断言）；`get_domain_stats` 在 sim 库上不再吞异常（既有测试覆盖路径）。

---

## K6 单股同步弹窗的默认选项是空的（存量）

**现象与证据**：`frontend/src/api/stockSync.ts` 改前 78-87 行 `buildRefreshDomains` 不映射 `sync_realtime` 与 `data_source`；`Detail.vue:516` 默认 `syncTypes: ['realtime']` → 请求体 `domains: []` → 后端 `RefreshResult.compute_status` 对空 domains 返回 FAILED（`app/data/core/result.py:41-42`）→ 前端只看外层 `success`（HTTP 200 恒 true）→ 提示「数据同步完成」但什么都没同步。`Favorites/index.vue:616` 同样默认。

**根因**：旧版 stock-sync 后端的选项映射到新版 refresh API 时漏了实时行情域；成败判定只看 HTTP 层不看业务层。

**修法**：

- `buildRefreshDomains`：`sync_realtime → 'market_quotes'`（在后端 `_SUPPORTED_ON_DEMAND_DOMAINS` 里）。
- 成败判定：`syncSingle` 的外层 `success` 改为「HTTP 成功 **且** 后端 `data.status` 不是 `failed`/`timeout`」；域级 `_isSuccess` 把 `no_data` 视为非失败。
- 组装 `market_quotes → realtime_sync`（原来只有 daily_quotes/financial_data/basic_info 三个分支，realtime_sync 恒 null）。
- `data_source`：刷新服务（`DataRefreshService.refresh`）不支持指定源（多源按优先级回退，`router.fetch` 的 `preferred_sources` 未暴露到 refresh 链路）——**界面上删掉这个无效选项**（Detail.vue 与 Favorites 两处弹窗的「数据源」radio），接口字段改可选并注明「传了也忽略」。文档留痕：将来若要支持指定源，需要把 `preferred_sources` 从 `di.refresh` 一路透传到 `router.fetch`。
- `Detail.vue` realtime 分支的 `data_source_used` 死逻辑（后端从不返回该字段）删除，统一为 成功/失败/无数据 三态文案。
- `stockSync.ts` 里描述变更过程的注释（「旧版此处丢弃 days…」）改写为当前语义（「库内不足 N 天才拉到 N 天前」）。

**影响面**：默认选项（只勾实时行情）现在真的会同步实时行情；用户不会再看到「同步完成」的假成功。

**新风险与对策**：`no_data` 文案依赖 K1-c 的后端状态——两者同一批合入，无版本错位问题。批量同步（`syncBatch`）没有 realtime 选项，但其成败判定当时只看 HTTP 层 `res.success`——后端 `status=failed` 也计成功，自选页会弹「批量同步完成 N/N 成功」的假成功；2026-12-04 返工已改为与 `syncSingle` 同口径（见「返工补充 R8」）。

**测试**：`cd frontend && npm run type-check`（通过，无输出）；`npx eslint` 三个文件（无告警）。无前端单测基建，逻辑验证依赖后端契约测试（K1）+ 人工点验建议：打开个股页 → 同步弹窗默认勾「实时行情」→ 开始同步 → 应看到「✅ 实时行情同步成功」且 `market_quotes` 有新数据。

---

## K7 龙虎榜 / 大宗交易批量调用的路由侧传参（存量，#37 因此不生效）

**现象与证据**：`fallback_router.py` 改前 444-445 行：`"dragon_tiger": lambda: provider.get_dragon_tiger(symbol, start, end)`——全市场同步时 `symbol` 是 `"__all__"`（会被源当成一只股票代码查询），且按**位置**把 `start` 绑到了 provider 签名的 `trade_date` 形参上（tushare provider 的签名是 `(symbol=None, trade_date=None, start_date=None, end_date=None)`，见 `app/data/sources/cn/tushare/provider.py:197-200`）——日期全错位。

**根因**：lambda 位置传参依赖「基类与子类签名逐参对齐」这一脆弱前提；具体 provider 在 symbol 之后插入了自己的参数。

**修法**（路由侧，数据源侧归 S 组）：所有带 symbol 的 lambda 一律关键字传参；全市场请求（`symbol == "__all__"`）对 provider 传 `symbol=None`（契约：None 表示「按日期取全市场」，与 news 域既有写法一致）。`market_quotes` 的 `["__all__"]` 同病同修（akshare 会把 `"__all__"` 当股票代码传给行情接口，tushare 忽略该参数——统一传 `None`）。逐一检查过其余 lambda：`index_quotes` / `intraday_quotes` / `corporate_actions` 位置参数与基类签名对齐，但也改为关键字传参防将来错位。

**影响面**：龙虎榜、大宗交易的全市场同步从「静默无数据」变为按日期取全市场；单股路径传参不变（`per_symbol = symbol`）。

**新风险与对策**：数据源侧（S 组）若尚未把 provider 签名统一为 `symbol=None, start_date=None, end_date=None` 兼容 None，全市场分支会拿不到数据（拿到空 → 走 K1-a 的批量失败口径，健康监控可见，不会被静默吞掉）——失败可见就是这条链路修复的意义。

**测试**：传参正确性由关键字参数的函数签名保证（Python 层面不可错位）；全市场链路端到端依赖真实数据源，属于 S 组 `tests/data/sources/**` 的范围。路由侧重跑 `test_fallback_router.py`（回归通过）。

---

## 追加任务（协调者第二轮派单）

### 追加-1 `/quality/check` 不带 domain 时逐域全表扫（原 K5 遗留，已授权修复）

**现象与证据**：`app/routers/{cn,hk,us}/data.py` 的 `/quality/check` 在不带 domain 时循环逐域调 `check_domain_quality`；扫描源头在 `app/data/core/interface.py` 的 `check_domain_quality`——`count_documents({})` 全表计数一次，再对每个必填字段做一次无索引的 `$or [{f: {$exists: False}}, {f: null}, {f: ""}]` 条件计数（否定条件不走索引，必然全表扫）。大集合上一次巡检 = 域数 × (1 + 字段数) 次全表扫描。

**根因**：诊断端点按「单域深查」设计（精确语义合理），被路由层的全量循环放大成巡检负载；计数没有区分「深查」与「巡检」两种口径。

**修法**：

- `interface.check_domain_quality(market, domain, exact=True)`：`total_records` 恒改元数据估算（`_estimated_count`，与 `get_domain_stats` 同口径，返回字段不变）；`exact=False`（巡检口径）时，时序域（daily_quotes / daily_indicators / adj_factors）的缺失检查限定近 30 天窗口（`trade_date` 走索引），占比用窗口分母，返回值多一个 `scope: "recent_30d"` 标记口径；非时序域（basic_info / financial_data）集合规模可接受，保持精确。
- `app/services/data_quality_service.py`（薄转发）加 `exact` 透传；三个市场路由的全量分支传 `exact=not domain`（单域显式检查仍是精确口径）。**接口返回结构不变**（既有字段全部保留，仅窗口口径多一个 scope 键）。
- 否掉的方案：巡检改调 `get_quality_overview`——返回结构不同（缺 issues），破坏兼容；字段缺失计数全量改估算——否定条件没有元数据可估。

**影响面**：`/quality/check` 全量巡检从逐域全表扫降为「估算 + 索引窗口计数」；单域深查数值不变。调用链上 cn/hk/us 三个 `data.py` 各改一行（授权范围：与计数相关的调用）。

**新风险与对策**：窗口口径会漏报 30 天以前的存量缺失——巡检的定位是发现「新写入的数据有问题」，存量治理走单域深查（`?domain=xxx`）或 R 组修复脚本；scope 字段让口径透明。`total_records` 从精确变估算（与看板同口径），文档留痕。

**测试**：`tests/data/test_quality_check.py`（新建 3 用例，真实 Mongo）：exact=True 数窗口内外全部缺失；exact=False 只数近 30 天且带 scope；非时序域两种口径一致（无 scope）。

### 追加-2 龙虎榜 / 大宗交易全市场链路核对（与 S 组对齐）

**核对结论（链路此前是断的）**：调度增量同步 `sync_job._fetch_and_write` 只传 `start_date`（checkpoint），`end_date` 用默认 `2099-12-31`；K7 修复后的 lambda 传 `get_dragon_tiger(symbol=None, start_date=…, end_date=…)`；S 侧 `_fetch_by_date` 在无 `trade_date` 时把区间直传 `top_list`——而 `top_list` 的全市场语义是「按 trade_date 拉当日榜单」，区间参数拿不到数据，且按 K1 批量口径计熔断失败。`block_trade` 官方虽支持区间，但单次上限 1000 行，S 侧 `fetch_block_trade` 对 `trade_date` 形态才走分页（`call_tushare_paged`），区间形态同样受限于单页。

**修法**（路由侧，`fallback_router.py`）：dragon_tiger / block_trade 改走批量包装 `_fetch_dragon_tiger_batch` / `_fetch_block_trade_batch`——provider 的取数方法带 `trade_date` 形参（`inspect.signature` 探测，tushare 形态）时按 6 个交易日窗口（`_recent_sync_trade_dates`，K3 修复后的日历窗口）逐日调用 `symbol=None, trade_date=d` 并合并结果，单日无数据（`DataNotFoundError` 含 `EmptyResultError`）跳过；签名无 `trade_date` 的源（akshare 区间语义）保持 `symbol=None + start/end` 区间透传，不降级既有能力。逐标的路径不变。

**需要 S 组确认的一点**：akshare 侧 `get_dragon_tiger(symbol=None, start_date, end_date)` 的实现需自行处理「None = 全市场」（与契约一致，S 侧已按此改 provider 签名）；tushare 侧无需再改（`trade_date` 形参已就位）。

**影响面**：调度 18:00/18:30 的龙虎榜、大宗任务从「拿不到数据 + 熔断计数」变为按日窗口入库；节假日后首日窗口内全空仍按批量失败计（有日历窗口兜底，实际不易触发）。

**「批量空结果不熔断」的准确口径（2026-12-04 返工更正）**：本节初稿曾表述为「批量分支拿到空结果不熔断」——只对**部分日**无数据成立（单日 `DataNotFoundError` 跳过、不计数）；6 个交易日全空时聚合返回空 DataFrame，按 K1-a 的批量口径整批计失败、正常参与熔断。此外日历停更（最新开市日距今超过约 12 天）时窗口会停在过期开市日，返工已加过期判定（见「返工补充 R5」）。

**测试**：`tests/data/test_fallback_router_trade_dates.py` 扩充 4 用例：按日源逐日调用合并（窗口=日历开市日、symbol=None、结果按日合并）；区间源保持区间透传；逐标的不进批量分支；block_trade 同构覆盖。

### 追加-3 与 S 组契约 2 落地的联合复核

- 抽查 `app/data/sources/tushare_common/caller.py`：空响应经 `is_empty_result` 判定后抛 `EmptyResultError`（124-128 行），异常分类（网络 / tushare 错误码 / 未知）分别映射故障异常——与路由侧「EmptyResultError 逐标的豁免、其余计失败」的口径对得上。
- 抽查 `app/data/sources/base/mappers.py`：`_HTTP_CLIENT_ERROR = {400, 404, 409, 422}` 映射故障异常；tushare 业务码 40001（代码不存在）/ 40002（无数据）映射 `EmptyResultError`——注意 40001/40002 的豁免在路由侧只对**逐标的**请求生效（`SYMBOL_NOT_FOUND` / `EmptyResultError` 分支），批量仍计失败，无缝。
- 全量回归：本组路由 / 熔断 / 刷新 / 因子 / 契约 / lint 测试 125 passed（含 S 侧改动后的联合运行），逐标的空结果不熔断、批量空与故障照常计失败的行为守卫用例全部通过。

### 事务核查（响应协调者事实同步）

grep 确认本组改动的全部模块（`app/data/{processor,core,monitoring,factors}`、`app/routers/cn/sync.py`、质量检查链路）没有任何 `start_session` / `start_transaction` / `with_transaction` 调用——不存在「事务 + 回退」双路径，单机版 MongoDB（无副本集）对本组改动零影响，无需补充回退路径测试。

---

## 给数据修复脚本（R 组）的说明：`stock_factor_scores` 历史行重算判定

开发库 `tradingagents.stock_factor_scores` 里哪些历史行带着本次修复掉的错误：

1. **带未来数据的估值列**（K2-a）：`pe_ttm_percentile` / `pb_percentile` / `dividend_yield` / `volume_ratio` 四列，凡 `trade_date` < 该行写入时库里最新行情日的行，值都是「写入当天的最新值」而非该日值。**判定**：对每个 `trade_date = D` 的行，取 `stock_daily_indicators` 中该股 D 日的值对比 `dividend_yield`/`volume_ratio`（这两列是直取）——不一致即为脏行。简单口径：`updated_at`（引擎写入时间戳）> `trade_date` 的行都可疑。
2. **复权因子错量级的动量/趋势列**（K2-b）：`ret_5d` / `ret_20d` / `ret_60d` / `dist_to_60d_high` / `bias_ma20` / `ma20_slope` / `macd_golden_days` 中出现异常跳变的日期，往往对应 `adj_factors` 缺失日（该股该日无 adj_factor 行）。**判定**：对每行取该股窗口内 `adj_factors` 的缺失日集合，非空且引擎按 1.0 补过的日子即为脏行。
3. **非时点的质量列**（K2-d）：`roe` / `gross_margin` / `net_profit_yoy` / `debt_ratio`，历史行取的是「写入时最新报告期」。**判定**：`financial_data` 有 `announce_date` 且公告日 > 行 `trade_date` 的报告期被取到即为脏行；无 announce_date 的存量数据无法判定（见遗留）。
4. **半截日**（K2-c）：`factor_scores` 某日行数 < `stock_daily_quotes` 同日行数 × 0.8 的日期。

**重算方式**：全部可以直接用修复后的引擎重刷——`FactorScoreEngine().compute_and_store(market, as_of=D)` 对每个可疑日 D 幂等覆盖（主键 symbol+trade_date）。**优先级建议**：估值与复权两类（1、2）影响选股信号，优先；质量列（3）受存量 announce_date 覆盖率限制；半截日（4）让 `backfill_missing` 自己补即可，不必手工。

## 需要其他组配合的事项

- **S 组（调度）**：`CNFactorScoreJob.compute`（`app/data/scheduler/jobs/cn/__init__.py:156-159`）应消费 `backfill_missing` 返回的 `status`/`failed`：非 ok 时上报失败事件；`except` 分支补 `exc_info=True`。
- **S 组（数据源）**：tushare/akshare provider 的 `get_dragon_tiger` / `get_block_trade` / `get_market_quotes` 需接受 `symbol=None` 表示全市场（K7 路由侧已按此传参）；`EmptyResultError` 迁移完成后，路由侧的「防御性计失败」分支自然不再触发。
- **维护者**：`financial_data` 的 `announce_date` 回填（K2 遗留）；前端指定数据源能力是否要做（需透传 `preferred_sources`，K6 遗留）。原 K5 遗留的 `/quality/check` 逐域全表扫已在追加任务中修复（见「追加-1」）。

## 验证命令汇总

```bash
# 本组全部相关测试（107 passed）
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true DEBUG=true MONGODB_DATABASE=tradingagents_test_k REDIS_DB=4 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/test_circuit_breaker_non_failure_codes.py tests/data/test_fallback_router_empty_results.py \
  tests/data/test_fallback_router_trade_dates.py tests/data/test_fallback_router.py \
  tests/data/test_refresh_service.py tests/data/factors/ tests/data/test_factor_score_job.py \
  tests/data/test_reader_extensions.py tests/data/test_data_interface.py tests/data/contract/ \
  tests/test_infra.py -q -p no:cacheprovider --timeout=300

# 静态检查（All checks passed / Contracts: 2 kept, 0 broken）
ruff check <本组改动的文件>
conda run -n tradingagents lint-imports

# 前端（type-check 无输出 = 通过；eslint 无输出 = 无告警）
cd frontend && npm run type-check
npx eslint src/api/stockSync.ts src/views/Stocks/Detail.vue src/views/Favorites/index.vue
```

## 返工补充（2026-12-04 第二轮：独立评审后的返工）

> 编号 R1-R11 对应评审发现 C-F2/F9/F3/F5/F10/F8/F7/F11/F6/F12 与结算基准存量缺陷。
> 术语补充：**指数规范码**——指数的标识代码，A 股带交易所后缀（沪深300 = `000300.SH`，与 6 位股票代码天然区分）；**期初值**——计算窗口起点之前最近一行复权因子，见 K2-b。

### R1（C-F2 / C-F9）半开探测被外层超时取消后熔断器卡死；探测标记可被别人的豁免结果误清

**现象**：半开探测请求被外层 `asyncio.wait_for`（刷新服务 30s / 预拉取 60s）取消时，`CancelledError` 是 `BaseException` 子类、不进 `except Exception`——熔断器收不到任何回调，`_probe_granted` / `_half_open_probing` 残留，此后该 key 的熔断判定永久失效、跨冷却周期不自愈。慢源（重试加退避约 25-37 秒）最容易触发。同区域还有两个标记问题：探测在途时，更早发出的请求返回豁免类（空）结果会清掉别人的探测标记、放出第二个并发探测；`clear_probe` 只清许可标记不清时间戳，「探测在途」判定多挂 60 秒。

**根因**：探测生命周期没有调用链身份——`_probe_granted` 是按 key 的布尔值，谁都能清、谁都算持有；`fetch_source` 也没有「未回报就退出」的兜底。

**修法**（`circuit_breaker.py` + `fallback_router.py`）：

- 熔断器新增 `acquire_permission()`：返回 `None`（拒绝）/ `0`（Closed 常规放行）/ 正整数令牌（本链是当前唯一半开探测）。`is_open()` 委托它（保持布尔语义）。
- `record_failure` 豁免分支与 `clear_probe` 带令牌门槛：令牌 0（非探测链）或与当前授予不一致（已轮换）不清理；`clear_probe` 一并清 `_half_open_probing`。
- `fetch_source` 获得令牌后整体包 `try/finally`：`finally` 里对正令牌调 `clear_probe`——已回报过的清理因令牌不匹配成为空操作，未回报的（取消、`BaseException`）被兜底清理；清理后取消原样向上抛出，不吞。

**影响**：半开探测从「布尔标记」变「令牌持有」，授予后只有持有令牌的调用链放行（此前是全部放行）；路由的两次限流后复查对探测链跳过（探测许可不因别的调用链跳闸失效）。`is_open` 的旧调用方（测试）语义不变。

**回归风险**：依赖「授予后全部放行」的隐藏调用方会改为被拒绝——全仓库 grep 确认 `is_open` 生产调用只在 `fetch_source`（已改为 `acquire_permission` + 本地令牌）。取消路径的清理只动探测标记、不改熔断状态，被取消请求的健康监控计数保持「不记」（无结论）。

**测试**：`tests/data/test_circuit_breaker_probe_lifecycle.py`（新建 6 用例）全绿——`wait_for` 超时取消后新探测可授予且成功后熔断器关闭；`CancelledError` 原样抛出且标记被清；令牌 0 的豁免结果不清在途探测；`clear_probe` 清两个标记；超时轮换后旧令牌空操作。

### R2（C-F3）1 小时窗口内全是业务性空结果时，数据源被判不健康

**现象**：30 次 `no_data` 后 `success_rate_1h` 是 0.0 而不是 None、`total_calls_1h` 为 0；`core/health.py` 的判定在窗口样本为 0 时回落累计 `total_calls` 参与判定，稀疏域（两融/龙虎榜）被判 unhealthy，文案与真失败相同。10 成功 + 20 空的混合场景是正确的（no_data 不进分母）。

**根因**：`_compute_health` 把「窗口内没有成败样本」算成了「窗口成功率 0」。

**修法**（`app/data/monitoring/source_health.py`）：窗口内无成败样本时 `success_rate_1h` / `avg_latency_1h` 返回 None；`core/health.py` 对 None 已有跳过逻辑，前端类型本就是 `number | null` 并显示「无信号」。

**影响 / 回归风险**：消费方（health.py 判定、序列化、前端）全部已兼容 None；累计口径的 `success_rate` 不变。

**测试**：`tests/data/test_monitoring.py` 新增 2 用例（全空窗口 None、混合场景 100%）；`tests/data/test_domain_health.py` 新增「全空窗口不判 unhealthy」用例，全绿。

### R3（C-F5）不分标的的域，空结果被按「逐标的」豁免

**现象**：`basic_info`（全市场股票列表）/ `market_quotes`（全市场行情快照）不区分标的，但单股刷新路径传入的 `symbol` 是个股代码——快照整体为空（源故障 / 上游异常）被当成「该标的暂无数据」豁免熔断，前端显示假「暂无数据」；`market_quotes` 是同步弹窗默认勾选项，影响面直达用户。

**根因**：空结果口径只看 `symbol == "__all__"`，不知道「这个域根本没有逐标的语义」。

**修法**（`fallback_router.py`）：新增 `_SYMBOL_INDEPENDENT_DOMAINS = {basic_info, market_quotes}`；`_handle_empty_result` 对这些域一律按失败计（熔断 + 健康失败计数）。

**影响 / 回归风险**：这两个域的空快照现在会熔断、前端显示同步失败——正确语义（快照空就是源的问题）。逐标的稀疏域（两融/龙虎榜/大宗/资金流）行为不变。

**测试**：`test_fallback_router_empty_results.py` 新增 `TestSymbolIndependentDomains` 3 用例（两域空计失败、连续空照常熔断），全绿。

### R4（C-F10）`symbol=None` 时 market_quotes 收到 `[None]`；区间查全市场的空结果按逐标的豁免

**现象**：`fetch(market, domain, symbol=None)` 时 `market_quotes` 的 lambda 把 `[None]` 传给 provider（`None if symbol == "__all__" else [symbol]`）；龙虎榜 / 大宗按日期区间查全市场（symbol=None 的区间语义）空结果按逐标的豁免。当前调用方都不传 None，属潜伏路径。

**根因**：路由入口没有把 None 归一到批量口径。

**修法**（`fallback_router.py`）：`fetch()` 与 `fetch_source()` 入口把 `symbol=None` 归一为 `"__all__"`——下游按批量口径计空结果，provider 收到 `None`（全市场）而不是 `[None]`。

**测试**：`test_fallback_router_empty_results.py` 新增 `TestNoneSymbolNormalization` 2 用例（None 空结果按批量计失败；`fetch(symbol=None)` 时 provider 收到 None），全绿。

### R5（C-F8）日历停更时夜间批量窗口停在过期的开市日

**现象**：交易日历同步中断但停在 30 天回看窗口内（如 10 天前）时，`open_days` 非空，`_recent_sync_trade_dates` 直接返回过期开市日——既不回退也不并集库内日期，当天数据永远进不了批量窗口。

**根因**：只有「回看窗口内全关 / 查询失败」才走库内回退，「日历非空但过期」没有判定。

**修法**（`fallback_router.py`）：最新开市日距今超过 `_STALE_CALENDAR_MAX_GAP_DAYS = 12` 天（覆盖春节等最长连休加前后周末）视为日历过期，按日历不可用处理、回退库内 distinct。

**影响 / 回归风险**：真实市场连闭 12 天以上不存在（最长春节连休约 10-12 天），误判面小；阈值取小了会把正常长假误判，宁松勿紧。日历停在 12 天内仍按日历走（接受该残余窗口，库内路径与完整性对账兜底）。

**测试**：`test_fallback_router_trade_dates.py` 新增「日历停在 15 天前 → 回退库内日期」用例；原 3 个相对日期用例不受影响（最新开市日都在阈值内），全绿。

### R6（C-F7）期初因子的聚合没有时间下界，长缺口场景全历史扫描

**现象**：`_prior_adj_factors` 的 `$match` 只有 `trade_date < 窗口起点`——`need` 覆盖面大时（新部署、因子长缺口）每次批算扫描全部历史因子行，`backfill_missing` 每天最多重算 5 次。

**根因**：聚合按「窗口前全部历史」取每标的最近一行，没有利用 (symbol, trade_date) 索引做定位。

**修法**（`app/data/factors/engine.py`）：改为按标的点查——`find_one({symbol, trade_date: {$lt: 窗口起点}}).sort("trade_date", -1)`，索引定位取最近一行；并发限 16（`_PRIOR_QUERY_SEM`）避免打满 Motor 连接池。不能用简单的时间下界：十年没分红的标的（窗口前最近一行在多年前）会因此丢期初值——点查对任意长缺口都正确。

**影响 / 回归风险**：扫描量从「每标的全部历史行」降为「每标的一次索引点查」；正确性语义不变（同一最近一行）。

**测试**：`tests/data/factors/test_prior_adj_factor.py` 既有 3 个真库用例全绿；新增「窗口前最近一行在 2015 年（十年缺口）照样带期初值」守卫用例，通过。

### R7（C-F11b）news 索引建在不存在的字段上

**现象**：索引定义里 news 的次索引是 `(symbol, pub_date)`，而该域实际字段是 `publish_time`（schema 与全部 adapter 口径）——`_get_incremental_date_range` 对 news 的「按 symbol 过滤 + 按发布时间排序」查询一直没有索引支持。

**根因**：索引定义与 schema 字段名失同步。

**修法**（`app/data/storage/mongo/index_definitions.py`）：索引改为 `(symbol, publish_time)`；旧名 `symbol_1_pub_date_-1` 登记进 `_LEGACY_NAMED_INDEXES`，启动（`ensure_all_market_indexes`）与 `init_collections` 都会点名清理——键不同 MongoDB 视为不同索引，不登记会一直残留。新索引非唯一，与 `content_hash` 唯一索引无冲突。

**测试**：`tests/data/test_index_definitions.py` 全绿（含三市场实际索引与定义等价断言、无废弃索引残留断言）。

### R8（C-F6）前端批量同步把失败计成功

**现象**：`syncBatch` 只看 HTTP 层 `res.success`，后端 `data.status=failed`（或 timeout）也计成功——自选页弹「批量同步完成 N/N 成功」的假成功。

**根因**：同文件 `syncSingle` 修 K6 时改了口径（整体 status 不是 failed/timeout 才算成功），`syncBatch` 漏改。

**修法**（`frontend/src/api/stockSync.ts`）：与 `syncSingle` 同口径——`res.success` 且后端整体 `status` 不是 `failed` / `timeout` 才计成功。

**测试**：`cd frontend && npm run type-check` 通过；`npx eslint src/api/stockSync.ts` 无告警。

### R9（C-F11a）history_days 的「已有 ≥ N 天」不补中间缺口（登记为已知边界）

**现象**：判定按首尾跨度（最新 − 最早）：两端老数据把跨度撑到 N 天以上时，中间缺口（停牌、稀疏域、历史同步中断）不触发补齐。

**判断**：符合「保证历史深度下限」的本意——按需刷新不是完整性修复器；稀疏域若改按实际行数判定会每次刷新都重拉全区间。补中间缺口走完整性巡检 / 修复脚本。已在 `_get_incremental_date_range` 的 docstring 写明该边界并列为遗留，未改行为。

### R10（C-F12）交易日历查询用 `is_open: 1`，入库是布尔值

**现象**：`interface.py` 查日历开市日用 `{"is_open": 1}`，而 adapter 入库写的是布尔 `True`——BSON 类型不匹配，`count_documents` 恒为 0，`get_domain_stats` 的 `coverage_rate` 恒 None。

**修法**（`app/data/core/interface.py`）：改 `{"is_open": {"$in": [True, 1]}}`，兼容可能残留数字 1 的旧行。

**同类残留（已一并修）**：`app/data/sync/cn_data_integrity_service.py` 的「最近 5 个交易日缺日线」检查用的是同一个 `is_open: 1` 条件，恒为空，检查形同虚设；R16 修掉了它。另一处 `app/data/storage/mongo/repositories/trade_calendar_repo.py:39` 的 `{"is_open": 1}` 是 `find_one` 的**投影**参数（只决定返回哪些字段），没有过滤语义，不需要改。

**测试**：随 R11 一并跑 `tests/data/contract/` 与 interface 相关用例，全绿。

### R11（存量）结算基准永远读不到指数：`normalize_symbol` 无条件剥交易所后缀

**现象**：`DataInterface.read` 读 `index_quotes`（集合 `index_daily_quotes`，存储口径带后缀，如 `000300.SH`）时，`normalize_symbol` 把 `000300.SH` 归一成 `000300`——查询永远落空，模拟交易结算的基准六字段全是 None；`tests/services/test_settlement_benchmark.py` 5 个用例在合并前 CI 里一直红。

**根因**：归一化不知道「这个域的主键口径带后缀」。指数规范码（A 股带交易所后缀，与 6 位股票码天然区分）与股票码共用同一个无条件剥后缀的实现。

**修法**（`app/data/core/symbols.py` + `app/data/core/interface.py`）：`normalize_symbol` 增加可选 `domain` 参数；`SUFFIXED_SYMBOL_DOMAINS = {index_quotes, tushare_universe}`（指数规范码域）保留后缀、只做大小写归一。interface 的 read / read_latest / read_latest_batch / read_batch 透传 domain；refresh 在单域刷新时透传（多域刷新不区分，股票码语义）。

**影响 / 回归风险**：结算基准恢复（5 个存量失败转绿）；股票域行为不变（两参调用兼容）；`tushare_universe`（指数成分）一并修正。香港 / 美股指数码（HSI / SPX）本就无后缀，不受影响。

**测试**：`tests/services/test_settlement_benchmark.py` 6 passed（含此前 5 个存量失败）；`test_core_utils.py` 新增 5 个域感知归一化用例；相邻结算用例（rules / reflection / service）与 `tests/data/contract/` 无回归。

## 返工补充（2026-12-04 第三轮：第二次独立复核之后）

> 第二次复核的对象是上一轮返工本身，以及协调者加的「复权因子同一标的只来自一个来源」防线。编号 R12-R17。

### R12 复权因子单一来源：落地路径改到真正会走的那条上

**现象**：上一轮把「逐股同步复权因子取全历史并整只替换」写在了调度任务基类（`BaseSyncJob._fetch_and_write`）里。复核指出那段分支永远走不到：调度上复权因子是批量域（`_needs_symbol_list` 把它排除，标的列表恒为 `["__all__"]`）。真正逐股的路径是按需刷新 `DataRefreshService._refresh_domain`（分析前预加载、单股同步弹窗都走它），而它按库内最新日期增量拉、按键覆盖写入——也就是说，此前真正在跑的只有「夜间批量跳过」这半边防线，按需刷新这条路径上不同来源的行仍会拼进同一只股票。

**修法**：

- `app/data/core/refresh_service.py`：`adj_factors` 从 `_INCREMENTAL_DOMAINS` 移出，登记到新的 `_WHOLE_REPLACE_DOMAINS`；`_refresh_domain` 对它不带日期区间取全历史，写入走 `_replace_whole_symbol` → `AdjFactorsRepo.replace_symbol`。其它域不变；`history_days` 对它不再有意义。
- `app/data/scheduler/jobs/base/sync_job.py`：删掉走不到的分支（恢复成与 `HEAD` 一致）。
- `app/data/sources/cn/tushare/api/adj_factors.py`：逐股 `fetch_adj_factors` 改用 `call_tushare_paged`（offset / limit 翻页）。Tushare 单次响应有行数上限（约 5000-6000 行），上市超过约 20 年的股票有七八千行，不翻页会被截断在最近的一段。

**影响 / 回归风险**：按需刷新复权因子时，这只股票整段换成当时可用的来源——Tushare 可用就是 Tushare 序列，不可用就是新浪序列。同一只股票的因子数值会随「当时哪个源可用」切换口径，但任何时刻只有一个来源；消费方只用因子的比值，口径切换不影响跨日收益的计算。每次按需刷新多取一次全历史：AKShare 路径本来就是三次请求取全历史，Tushare 路径多一两页。**Tushare 翻页没有对真实接口执行过**（本机令牌不可用），依据是按日全市场的同一接口已在用同一个翻页模板，以及用真实连接对象执行的翻页用例。

### R13 `replace_symbol` 加覆盖校验

**现象 / 根因**：整只替换是「先按键覆盖写入新序列、再删别的来源的旧行」。新序列如果是截断的（数据源单次响应上限）或比库里的旧（源滞后），旧行里新序列没覆盖到的日期会被删掉。

**修法**：`AdjFactorsRepo.replace_symbol` 写入前比较新序列与库内旧序列的首末日，覆盖不了就抛 `ValueError`、一行不写。库里没有这只股票的因子时不校验。

**影响**：`_refresh_domain` 把它记成 `failed` 并带上原因；修复脚本把它当取数失败处理（混存标的保留原来源，纯 AKShare 标的保留就地改正后的行）。

**回归风险**：库内旧序列若有一行日期明显偏早的脏数据（比如早于上市日），这只股票的整只替换会一直被拒——日志里有原因，需要人工清理那一行。

### R14 夜间批量的跳过不再静默；来源不明的行不写

- `upsert_many` 跳过「库里已有别的来源的行」的标的时由 INFO 改为 WARNING，并说明这些标的的因子要等下一次按需刷新整只替换才会更新。
- 缺 `symbol` 或 `data_source` 的行没有来源判定依据，直接不写并记 WARNING（三个适配器的 schema 都强制这两个字段，目前没有生产路径会触发）。
- **已知边界**：被跳过的标的的因子会停在旧日期，而数据层的新鲜度检查是域级的（`app/data/core/health.py`、`freshness_patrol` 只看同步检查点，批量任务即使整批被跳过也会推进检查点），发现不了单只股票停更。能兜底的是按需刷新（分析前预加载会触发）和日志里的 WARNING。

### R15 伪代码请求按批量口径计空结果

**现象**：基础信息同步用伪代码 `"__calendar__"` 取交易日历（`app/data/sync/multi_source_basics_sync_service.py`），它既不是 `"__all__"`，所在域也不在「不区分标的的域」清单里——日历源持续返回空结果时被当成「该标的无数据」豁免熔断。

**修法**：`fallback_router` 入口把「`__` 开头的伪代码」与 `None` 一样归一成批量口径（`_is_batch_symbol`）。

**测试**：`tests/data/test_fallback_router_empty_results.py::test_pseudo_symbol_empty_counts_as_batch_failure`。

### R16 完整性检查「最近 5 个交易日缺日线」形同虚设

**现象**：`app/data/sync/cn_data_integrity_service.py::_check_missing_dates` 查日历用 `is_open: 1`（库里是布尔值，恒为空），每次只写一条「交易日历为空」就返回。修掉类型条件后还会暴露同一段里的另外两个问题：拿 `YYYYMMDD` 格式的今天去和 `YYYY-MM-DD` 格式的日历比较（同一年份内，未来的日期也能通过「不晚于今天」的过滤），以及同一天多个交易所的行会被当成多个交易日。

**修法**：`is_open` 用 `{"$in": [True, 1]}`；日期统一成 `YYYY-MM-DD` 后在 Python 里过滤「不晚于今天」，再按日期去重取最近 5 个。

**影响**：这项检查开始如实报告缺日线的交易日。它看的是「这一天全市场有没有任何日线」；开发库里只有 53 只股票有日线，所以每天同步之后它报的是全市场层面的情况。

**测试**：`tests/data/test_data_integrity_service.py::TestMissingDates`（独占一个临时库）。

### R17 因子测试的种子清理

`tests/data/factors/test_factor_engine.py` 给 ST 测试股的种子改用夹具：用例前后都清，用例中途失败也不留种子（残留的种子会经引擎的全集合日期窗口把别的因子用例带偏）。

### 范围外登记（未改）

- `tushare_universe` / `southbound_holding` / `connect_status` / `pre_post_market` 不在 `fallback_router._fetch_raw` 的方法表里：经路由取数会返回空并按 no_data 处理。这是存量缺口，本轮的空结果口径只是让它从「豁免失败」变成 no_data。
- 日历停在 12 天以内时，批量窗口仍按日历走（R5 的取舍）。

### 第三轮验证

```bash
# 复权因子路径、修复脚本、刷新服务、调度、S 组用例 → 225 passed, exit 0（存量数据修完后的收尾复跑；修复脚本的测试由 16 个增至 29 个）
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_i REDIS_DB=6 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/test_adj_factor_single_source.py tests/scripts/test_repair_data_consistency.py \
  tests/data/test_refresh_service.py tests/data/test_sync_checkpoint_fix.py \
  tests/data/test_scheduler_engine.py tests/data/test_factor_score_job.py \
  tests/data/sources/test_s_group_fixes.py -q -p no:cacheprovider --timeout=180

# 空结果口径、完整性检查、因子 → 57 passed, exit 0
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_i REDIS_DB=6 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/test_fallback_router_empty_results.py tests/data/test_data_integrity_service.py \
  tests/data/factors/ tests/data/test_adj_factor_single_source.py -q -p no:cacheprovider --timeout=180
```

## 复权口径消费方收敛（日线存不复权价的后续）

**背景**：`daily_quotes` 已约定存不复权价（ex-rights price，即交易所实际成交价格，分红送股后在除权除息日真实跳水）。此前库里一部分股票是前复权价（除权缺口被抹平），消费方按不复权直接算收益「碰巧是对的」；统一为不复权价后，这些消费方在除权日附近会算错；对夜间批量同步写入的不复权价股票则一直是错的（存量缺陷）。

**受影响的消费方与改法**：

| 消费方 | 位置 | 改法 |
| --- | --- | --- |
| 模拟交易结算 | `app/services/settlement_service.py` `_settle_record` | `return_pct` 改用 `open_adj`/`close_adj`；落库的 `entry_price`/`exit_price` 仍存不复权原值（展示口径）；一字板判定继续用不复权 `open/high/low/pre_close`（涨跌停价按交易所公布的不复权价算，本就正确）；`pre_close` 为空时按「前一根收盘 × 前日因子 ÷ 当日因子」推算（见下文「结算的昨收推算」） |
| 聊天行情工具 | `app/services/chat/tools.py` `query_stock_quotes` | 区间涨跌幅改用 `close_adj` 比值；括号里展示给用户的价格仍为不复权原值 |
| 传统选股 | `app/services/screening_service.py` `run` | `pct_chg` 缺失时用 `close_adj` 补（库里有值则保留——交易所口径的 `pct_chg` 在除权日按除权参考价计算，本就正确）；技术指标在前复权价序列上计算（各日复权价除以最后一行 `adj_factor`，最后一行价格等于不复权原价），价格区间类条件继续命中不复权原值 |

**新增读取函数** `app/data/core/adjusted.py`（消费方经 `DataInterface` 的推荐入口）：

- `apply_adj_factors(quote_rows, factor_rows)`：纯函数，把 `adj_factors` 域的累计复权因子（后复权基准，只在除权日变动）按阶跃语义对齐到每根日线——每行取 ≤ 该日的最近一行因子，首个因子行之前为 1.0；在原字段之外追加 `adj_factor` 与 `open_adj`/`high_adj`/`low_adj`/`close_adj`/`pre_close_adj`（原字段为空时为 None）。
- `read_factor_rows(di, market, symbol, quote_rows, end_date)`：取对齐这批日线所需的因子行。只读两段：[窗口首日, end_date] 的行，加窗口首日当天及之前最近的一行（`DataInterface.read_latest(as_of_date=…)` 按主键点查）。因子可能是稀疏的除权日行，窗口起点之前最近的一行必须带入；更早的行用不到（见下文 R19）。窗口里没有日线时不读因子。
- `read_daily_quotes_adjusted(market, symbol, start_date=None, end_date=None)`：异步读 daily_quotes，再经 `read_factor_rows` 取因子，返回按 `trade_date` 升序、带上述追加字段的行。两个域的读取失败都沿用 `DataInterface.read` 的抛异常行为。

**降级行为与限制**：库里没有任何因子行的股票按 1.0 处理（复权价 = 不复权价）。因子域读取失败不降级、直接抛出（原因见下文 R18）。**港股 / 美股当前未接入复权因子数据，恒走降级路径**——这两个市场跨除权日的收益在接入因子源之前仍是原始价口径。技术指标的前复权变换在 `last_factor` 为 1.0 时跳过（恒等除法）。

**基准对比（`_compute_benchmark`）未改**：基准读的是 `index_quotes` 域（沪深300、恒生指数、标普500 等指数），指数点位由交易所连续计算，不存在个股的除权除息，用原始 `open`/`close` 即正确。`test_settlement_benchmark.py` 的 5 个存量失败与复权无关，根因是 `normalize_symbol` 曾无条件剥掉交易所后缀（`000300.SH` → `000300`），而 `index_daily_quotes` 的存储口径带后缀，查询永远落空——已由 R11 修复（按域区分归一化）。

### 结算的昨收推算（协调者补充，2026-12-04）

**现象**：AKShare 日线（东财 / 新浪）不返回昨收列，逐股路径写入的行 `pre_close` 为空（开发库实测：AKShare 来源的 222 行日线里 210 行没有昨收）。结算用昨收算涨跌停价、判定「一字涨停买不进 / 一字跌停卖不出」，昨收为空时这项判定直接跳过，按「可以成交」结算——在一个 Tushare 不可用、日线全靠 AKShare 的部署里，这项判定等于不存在。存量修复脚本给重拉的 49 只补了昨收，但日常逐股刷新按主键整行覆盖，会把补好的那一行重新写成空。

**根因**：结算假定日线自带交易所公布的昨收（Tushare 口径），而项目里另一条主力取数路径不提供这一列。

**修法**（`app/services/settlement_service.py`）：新增纯函数 `fill_missing_pre_close`——序列里 `pre_close` 为空的行，取前一根日线的 `close × 前日 adj_factor ÷ 当日 adj_factor`，保留两位小数（价格最小变动单位）。`_quotes` 把读取窗口向前多取 `_PRE_CLOSE_LOOKBACK_DAYS = 15` 个自然日，只用来给窗口首行（入场日）推算昨收，返回值仍只含原窗口的行。15 天的依据与修复脚本的同名常量见下文 R21。

**为什么是这个公式**：后复权价（不复权价 × 累计因子）两日连续，前一日收盘换算到当日价格尺度的比值就是除权参考价系数，所以除权除息日同样成立（探针实测 300750 在 2026-04-22：推算 440.6935，交易所公布 440.69，四舍五入到分后一致）。

**影响 / 回归风险**：已有昨收的行不受影响；入场日之前库里没有任何日线的股票（刚上市且首日一字、或入场前的历史从未同步）推不出来，判定照旧跳过。推算值是没舍入的除权参考价，四舍五入到分后就是交易所公布值（实测 1 例一致）；理论上参考价恰好落在半分边界时，推算的涨停价会与公布价差 0.01 元——偏大时把真的一字板漏判成可成交（与修复前行为相同），偏小时把「全天一个价、停在比涨停价低一分钱」的极端行情判成一字板。测试覆盖的是远离涨停价的反例（全天一个价、涨幅 5%），这个一分钱边界没有用例。

**测试**：`tests/services/test_settlement_rules.py::TestFillMissingPreClose`（4 用例：由前收推算且不改入参、除权日保留缺口、保留两位、推算值接入一字板判定）；`tests/services/test_settlement_service.py::TestSettle`（3 个真库用例：没有昨收的一字涨停判为 unfillable、没有昨收但未到涨停价的一天一个价不误判、入场日前没有任何日线时不判）。

**选股服务豁免清偿**：`screening_service.py` 原以 `# data-access-exempt: 直接实例化 Reader` 豁免数据访问 lint；改走 `read_daily_quotes_adjusted`（经 DataInterface）后已移除该标记，并同步从 `tests/lint/test_data_access_conventions.py` 的豁免快照删除对应条目。

**测试**：`tests/data/test_adjusted_quotes.py`（17 用例，真实 MongoDB；其中 6 个是提交前复审补的，见文末 R18、R19）——编造标的 609201，日线含一个除权日（前收 20.0、除权日收盘 10.5，因子 1.0 → 2.0）：纯函数阶跃语义与纯度、窗口外因子行带入、无因子行降级、港股降级、结算收益复权口径 +5%（不复权为 -47.5%）、聊天区间涨跌幅复权口径、选股 `pct_chg`/MA5/价格区间三条件同时验证。

```bash
# 验证命令（协调者复跑，2026-12-04；测试库与 Redis 库号换成自己专用的）
# ① 复权价读取、选股、聊天工具、数据访问约定 lint → 46 passed, 1 skipped
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_c REDIS_DB=7 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/test_adjusted_quotes.py tests/data/test_screening_query.py \
  tests/data/test_screening_repos.py tests/services/chat/ \
  tests/lint/test_data_access_conventions.py -q -p no:cacheprovider --timeout=180

# ② 结算（规则 / 服务 / 反思）→ 79 passed
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_c REDIS_DB=7 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/services/test_settlement_rules.py tests/services/test_settlement_service.py \
  tests/services/test_settlement_reflection.py -q -p no:cacheprovider --timeout=180

# ③ test_settlement_benchmark.py 随「返工补充」的主套件一并复跑 → 主套件 217 passed, 0 failed
#    （此前该文件 5 个存量失败，R11 之后转绿）
```

## 评审返工记录（提交前复审，2026-12-05）

提交前由一路只读评审看数据层的改动，查出四条（一条中危、三条低危）。我为了核实其中那条性能发现，在开发库上跑了一个探针，带出一条更严重的缺陷（R18）。五条都在这一轮修完。

### R18（高）复权价读取在开发库上对一部分股票静默退回不复权价

**现象与证据**：开发库里有日线的 53 只股票中，17 只调用 `read_daily_quotes_adjusted` 拿到的 `adj_factor` 全是 1.0，「复权价」等于不复权价，跨除权日的收益照样算错，调用方只看得到一条 WARNING。探针对 600519 的输出：

```text
File "app/data/core/reader.py", line 519, in check_freshness
    updated_at = max(candidates)
TypeError: '>' not supported between instances of 'datetime.datetime' and 'str'
…
DataUnavailableError: 数据不可用: CN/adj_factors，原因: '>' not supported …
```

`stock_adj_factors` 的 `updated_at` 两种类型并存：ISO 字符串 373,936 行（`CommonFields.to_db_doc` 写入），datetime 对象 65,248 行（早期写入路径留下）。19 只股票的同一段历史里两种都有，其中 17 只同时有日线。

**根因**：两层叠加。

1. 数据层（存量缺陷，main 上就有）：`Reader.check_freshness` 跨行比较 `updated_at` 取最大值，两种类型不能比较，抛 `TypeError`，被 `DataInterface.read` 包成 `DataUnavailableError`，整个域对该标的读取失败。
2. 消费方（本轮修复引入）：`read_daily_quotes_adjusted` 把因子读取失败 `except` 成「没有因子行」，按 1.0 返回。

结果是一个只影响「新鲜度」这项附带信息的类型问题，让结算、选股、聊天行情工具拿到了错的复权价，而且没有任何报错。

两路评审都没发现。测试库里所有行都是同一条路径刚写入的，`updated_at` 类型一致；评审的抽查测试也都在测试库上跑。

**修法**：

- `reader.py` 新增 `_as_utc_datetime`：每行的 `updated_at` 先归一成带时区的 datetime 再取最大值，解析不了的行忽略。
- `adjusted.py` 删掉降级分支，因子读取失败直接抛出。「没有因子行」仍然按 1.0，港股、美股和没同步因子的股票依赖这条路径。

**影响面**：`check_freshness` 是全部域读取的公共路径。开发库里 `daily_indicators`、`financial_data`、`news`、`basic_info` 等集合的 `updated_at` 同样是字符串或两种类型混合；目前没有哪个标的因它读取失败，是因为这些集合里同一标的的行类型恰好一致（逐个核查：`daily_quotes`、`daily_indicators`、`financial_data`、`basic_info`、`news` 里两种类型并存的单个标的数为 0）。修复后不再依赖这个巧合。

因子读取失败改为抛出之后，三个调用方的表现：选股逐标的包了 `try`，该标的跳过；结算该条保持待结算，下次重试；聊天行情工具返回错误。存储故障时 `daily_quotes` 的读取会先一步失败，所以这条分支只在因子域单独出错时才会走到。

**修复可能引入的新问题**：

- 「读取失败 → 默认值」变成「读取失败 → 抛出」，调用方必须接得住：三个调用方逐一核过，见上。
- 「因子读取失败不降级」没有自动化用例。不打桩没法只让因子域出一次真实的存储故障。

**测试**：`tests/data/test_data_freshness.py` 新增 2 个（混合类型不抛且以最新一行为准；最新一行是 datetime 时同样取到），先在修复前跑过，以同一条 `TypeError` 失败。`tests/data/test_adjusted_quotes.py` 新增 `test_read_daily_quotes_adjusted_with_mixed_updated_at_types`（真库里同一标的的因子行两种 `updated_at` 并存，读出的因子照常对齐）。

**开发库复核**：修复后同一个探针对 600519、000001 分别读出 38、39 行并带上了因子。

### R19 因子全历史读取：逐股调用的消费方每只多读几千行

**现象与证据**（开发库实测）：AKShare 的因子序列现在是逐交易日的，长历史股有数千行（000001 为 8,489 行、600519 为 6,059 行），而一个 220 个自然日的窗口里只有 149 行。第一版的因子读取不带下界，每次调用都把全历史读出来。下表是同一个 220 天窗口下两种读法的单次耗时（各 9 次，取中位数，机器空载时测）：

| 标的 | 窗口内日线行 | 全历史因子行 | 第一版（全历史读因子） | 现在（窗口内因子 + 期初一行） |
| --- | --- | --- | --- | --- |
| 000001 | 125 | 8,489 | 56.2 ms | 21.1 ms |
| 600519 | 124 | 6,059 | 44.1 ms | 19.6 ms |
| 000002 | 20 | 8,482 | 51.3 ms | 19.0 ms |
| 300750 | 19 | 2,060 | 20.0 ms | 13.3 ms |
| 600381（窗口内无日线） | 0 | 9 | 5.2 ms | 1.3 ms |

选股逐只调用这个函数，全市场一次就是几千次。

**根因**：第一版为了保证「窗口起点之前最近的一行」能带入，简单地不带 `start_date`。结果正确，代价是读取量随历史深度增长。

**修法**：新增 `read_factor_rows`，只读两段：[窗口首日, end_date] 的因子行，加窗口首日当天及之前最近的一行。后一段需要「某个日期之前最近一行」的读取能力，`DataInterface.read` 表达不了，给 `read_latest` 加了可选参数 `as_of_date`（`Reader` 里是一条按 `(symbol, trade_date)` 索引的点查）。窗口里没有日线的标的不再读因子。

与全历史读取结果一致的理由：`apply_adj_factors` 对每根日线取「不晚于该日的最近一行有效因子」，早于窗口首日的行里只有最近的一行可能被取到。期初行本身不是有效因子行（缺日期、因子非数值）时退回全历史读取，更早的有效行照样能取到。

**影响面**：`DataInterface.read_latest` 多一个可选参数，现有 4 处调用都不传，行为不变。选股每个标的的查询从 1 次变成 3 次（日线窗口、因子窗口、期初点查），都是小查询。

**修复可能引入的新问题**：窗口首日取的是这批日线里最早的一天，不依赖入参顺序；期初行与窗口内的行同一天时不重复带入。两点都有用例。

**测试**：`tests/data/test_adjusted_quotes.py` 新增 5 个。`read_latest(as_of_date=…)` 的 as-of 语义（真库）；`read_factor_rows` 只读「窗口内加期初一行」且不重复（用一个只实现两个读方法的替身记录调用范围——读多少是 I/O 量，从返回值上看不出来）；没有日线时不读因子；期初行在多年前照样带入；期初行无效时退回全历史读取。

### R20 `history_days` 的上限只定义一次

**现象**：上限 3650 在刷新服务（夹取用）和路由（pydantic 校验用）各写一份，注释说「与路由层校验一致」，没有机制保证。按域的更严上限（分钟线 30 天、新闻 365 天）在路由校验之后静默夹掉，请求 3650 天分钟线实际只拉 30 天，日志里看不出来。前端三个同步表单各自写死了同一个数（见 `web-api.md`）。

**修法**：刷新服务里改为公开常量 `HISTORY_DAYS_MAX_DAYS`，经 `app.data.core.interface` 导出，路由的 `Field(le=…)` 直接引用。被按域上限夹小时记一条 INFO。

**测试**：`tests/routers/test_cn_sync_history_days.py`（2 个）：上限值恰好可用，超出上限与 0、负数被拒；按域上限不超过总上限。

### R21 昨收回看天数：修复脚本与结算服务对齐

**现象**：结算服务推算昨收时向前多读 15 个自然日，修复脚本重拉日线时向前多拉 10 个自然日。用途相同，值不同，互不引用。

**依据**（开发库交易日历，1990-12-19 至 2026-12-31，共 8,797 个开市日）：相邻两个交易日最长相隔 20 天（1999 年春节）、17 天（1996 至 2002 年）、13 天（2004 年春节）、11 天（2024 年、2026 年春节）。10 天够不着春节后的第一根日线；15 天覆盖 2003 年以后的全部休市间隔。

**修法**：脚本改为 15，两处注释互相点名并写明依据。

**测试**：`tests/scripts/test_repair_data_consistency.py` 重跑通过。取数窗口随常量变化，断言不依赖具体天数。

### 提交前复验证

```bash
# ① 复权读取、新鲜度、刷新服务、路由上限、架构约定 lint → 见 README 第 8 节全量结果
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_rc REDIS_DB=10 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/test_adjusted_quotes.py tests/data/test_data_freshness.py tests/data/test_refresh_service.py \
  tests/routers/ tests/lint/ -q -p no:cacheprovider --timeout=300
```
