# 选股预设策略说明（方向七）

> 版本：v1（2026-12-17）。事实源：`config/screening/strategies.yaml`（L0 唯一事实源）与 `app/services/screening/strategy_service.py`。
> 前端 `GET /api/screening/strategies` 返回本文档对应的 `description / risks / applicable_scene / data_domains / style / top_n / filters` 字段；修改策略须同步更新本文件与测试。

## 1. 通用规则（对所有策略生效）

- **数据快照**：策略基于 `stock_factor_scores` 最新交易日快照打分排序（`source: factor_scores`），依赖的原始域最新日期通过响应 `data_status` 展示（`period/freshness/latest_date`）。
- **排除规则**（默认全部开启，可在运行请求中调整）：`exclude_st=true` 排除 ST/*ST 名称；`exclude_suspended=true` 排除停牌（行情缺当日或状态停牌）；`exclude_new_days=60` 排除上市不足 60 个交易日的新股；缺失因子字段不参与评分并在 `missing_fields` 标注。响应 `exclusions` 返回各规则排除计数。
- **评分**：每个策略按 `style` 选取评分权重（见 §3），在满足硬条件的股票中按综合分从高到低取 `top_n`；响应 item 带 `score`、`score_*`、`factors`、`signals`、`signal_items` 与逐条件 `hits`（解释为何命中）。
- **缺失/陈旧数据**：依赖 `financial_data` 的策略在财务数据未同步时会返回 0 条并在 `data_status` 标示财务域未就绪；不会把缺失值当作 0 参与比较（`missing_fields` 明确列出）。
- **风险提示**：所有策略输出仅为量化筛选结果，不构成投资建议；每个策略的 `risks` 随结果一并返回并在前端展示。

## 2. 六个内置策略

### 2.1 放量突破主升初期（`volume_breakout`，short_term）
- **含义**：站上 MA20（`bias_ma20 > 0`）、放量（`turnover_amp > 1.5`，当日换手/20 日均换手）、MACD 金叉初期（`macd_golden_days` 在 1–5 天），捕捉主升浪起点。资金流确认见「资金持续流入」策略。
- **适用场景**：市场情绪回暖、量能配合的震荡或上行阶段，寻找刚启动的趋势股短线波段机会。
- **风险提示**：放量突破存在假突破与冲高回落风险；高位放量需结合大盘环境与止损纪律，短线波动较大。
- **数据依赖**：`factor_scores`（交易日收盘后批算，日频）、`daily_quotes`（日频，MA/MACD 计算）、`daily_indicators`（日频，量比）。

### 2.2 强趋势回调买点（`trend_pullback`，short_term）
- **含义**：中期趋势向上（`ma20_slope > 0`、`bias_ma20 > 0`），短期回调 `ret_5d` 在 -8%～0% 之间且未破 MA20，顺势低吸。
- **适用场景**：已确认中期上升趋势的市场环境，在强势板块回调缩量时寻找低吸位置。
- **风险提示**：趋势拐头或跌破 MA20 时可能由回调转为下跌；强势股补跌风险需结合行业与大盘判断。
- **数据依赖**：`factor_scores`（日频）、`daily_quotes`（日频，均线趋势）。

### 2.3 超跌反弹（`oversold_rebound`，short_term）
- **含义**：20 日跌幅超过 15%（`ret_20d < -15`）的深度超跌股，博弈修复反弹（反转确认可叠加 AI 研判）。
- **适用场景**：市场恐慌下跌后的情绪修复阶段，短线博弈技术性反弹。
- **风险提示**：超跌不等于见底，基本面恶化或流动性风险下可能继续下跌；反弹高度有限，需快进快出。
- **数据依赖**：`factor_scores`（日频）、`daily_quotes`（日频）、`market_quotes`（盘中准实时，分钟级）。

### 2.4 高ROE低估值（`high_roe_low_val`，value）
- **含义**：`roe > 15%`、`pe_ttm_percentile < 30`（PE 处历史低分位）且 `dividend_yield > 2%`，经典价值组合（需已同步财务数据）。
- **适用场景**：中长期价值配置与市场风险偏好较低、偏好确定性的阶段。
- **风险提示**：低估值可能是价值陷阱（行业周期下行、盈利可持续性存疑）；价值风格可能存在较长时间跑输。
- **数据依赖**：`factor_scores`（日频）、`financial_data`（财报披露后更新，季频）、`daily_indicators`（日频）。

### 2.5 质量成长（`quality_growth`，value）
- **含义**：`gross_margin > 30%`、`net_profit_yoy > 20%`、`debt_ratio < 60%` 的成长质量股（需已同步财务数据）。
- **适用场景**：盈利周期上行、市场关注基本面成长的中长期配置场景。
- **风险提示**：成长预期兑现不及预期时估值回撤明显；财务数据披露滞后，单季表现波动可能造成误判。
- **数据依赖**：`factor_scores`（日频）、`financial_data`（季频）。

### 2.6 资金持续流入（`steady_inflow`，short_term）
- **含义**：5 日主力净流入为正（`main_inflow_5d > 0`）、换手温和放大（`turnover_amp` 1～2）、站稳 MA20（`bias_ma20 > 0`）的蓄势形态（需已同步资金流数据）。
- **适用场景**：资金面活跃、板块轮动中的蓄势突破前布局。
- **风险提示**：资金流向数据口径与滞后性可能失真；主力资金可能反向出货，需结合盘面与量价确认。
- **数据依赖**：`factor_scores`（日频）、`money_flow`（日频，收盘后）、`daily_quotes`（日频）。

## 3. 评分权重（`score_weights`）

单因子权重（组权重/组内因子数）均 ≤ 40%，组权重和 = 1。

| 风格 | momentum | trend | volume | flow | valuation | quality |
|---|---|---|---|---|---|---|
| `short_term` | 0.35 | 0.25 | 0.20 | 0.20 | — | — |
| `balanced` | 0.20 | 0.20 | 0.15 | 0.15 | 0.15 | 0.15 |
| `value` | 0.10 | — | 0.15 | — | 0.35 | 0.40 |

因子组：`momentum: ret_5d, ret_20d, ret_60d, dist_to_60d_high`；`trend: bias_ma20, ma20_slope, macd_golden_days`；`volume: turnover_amp, consecutive_vol_up_days, volume_ratio`；`flow: main_inflow_5d, main_inflow_5d_pct`；`valuation: pe_ttm_percentile, pb_percentile, dividend_yield`；`quality: roe, gross_margin, net_profit_yoy, debt_ratio`。

## 4. 自定义策略

- **接口**：`GET/POST /api/screening/strategies/custom`、`PUT/DELETE /api/screening/strategies/custom/{id|slug}`；创建体 `{slug, name, description?, style, risks?, applicable_scene?, data_domains?, conditions?, filters?: [{field, op, value}], score_style?, top_n?}`；`slug` 唯一冲突返回 409；条件字段白名单为因子字段 + `industry`，非法条件 422。
- **运行**：`POST /api/screening/run {strategy_id: slug}`；叠加条件（嵌套 DSL）在白名单裁剪后与模板 filters 合并，兼容旧行为。
- **同类校验**：修改后需通过 `tests/routers/test_screening_api.py`、`tests/services/test_screening_dsl.py` 与 `tests/services/test_strategy_service.py`。

## 5. 文档—代码对应表

| 文档条目 | 代码位置 | 状态 |
|---|---|---|
| 策略定义/权重/风险/适用场景/数据依赖 | `config/screening/strategies.yaml`（6 策略 + score_weights + factor_groups） | 已落地（c5c1ab75） |
| 策略服务读取与自定义 CRUD/运行叠加 | `app/services/screening/strategy_service.py` | 已落地（c5c1ab75） |
| 策略 API 返回字段 | `app/routers/screening.py`（`/strategies`、`/strategies/custom`、`/run`） | 已落地（c5c1ab75） |
| 条件 DSL 解释与排除规则 | `app/models/screening_dsl.py` 的 `evaluate_detail`、`app/services/screening_service.py` | 已落地，两条路径共用条件树和缺失语义 |
