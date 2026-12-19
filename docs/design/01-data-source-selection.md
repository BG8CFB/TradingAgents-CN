# 数据源对比与选型报告（A 股，方向一 §5）

> 版本：v1.0，2026-12-17。依据：`docs/任务目标.md` 方向一 §5；本地实测（容器内 akshare 1.20.78）；公开来源见 §3。
> 结论先行：**付费主源保留 Tushare；免费主打源选 AKShare（覆盖最广、社区维护活跃），BaoStock 作为免费稳定备源负责历史行情/复权/财务的交叉校验与回退；EFinance 不单独接入；东财/新浪/腾讯直连只作为 adapter 内部回退通道，不得以独立口径入库。**

## 1. 对比矩阵

| 维度 | Tushare Pro | AKShare | BaoStock | EFinance | 东财/新浪/腾讯直连 |
|---|---|---|---|---|---|
| 定位 | 付费数据平台（积分制） | 免费聚合库（爬虫封装，覆盖最广） | 免费证券数据平台（免注册/登录接口） | 免费轻量库（主封装东财） | 原始网页/HTTP 接口 |
| 数据覆盖（A 股） | 最全（行情/财务/资金/股东/龙虎榜/两融/公告/新闻） | 广（行情/指标/资金/龙虎榜/两融/大宗/新闻/板块/宏观） | 中（日线/复权/财务/基础信息，无资金/龙虎榜/新闻） | 中（行情/资金流/基础） | 实时性强，需自行拼装 |
| 稳定性 | 高（商业接口，限频明示） | 中低：依赖上游页面，接口常改名/移除（本地实测 1.20.78 下多处旧函数已改名/移除，见 §2） | 中（历史数据稳定，但节奏/限流较严，曾有更新滞后反馈） | 中低（依赖东财匿名接口，2025 起东财限流明显） | 低（反爬、限流、字段易变） |
| 历史深度 | 完整（按积分权限） | 完整（东财/新浪历史日线可回溯多年，具体按接口） | 2000 年代起（日线/复权/财务） | 完整（东财口径） | 视接口 |
| 字段完整性 | 最完整 | 中上（字段多但各接口列名不统一） | 基础字段齐全 | 基础 | 需映射 |
| 限频/成本 | 积分分级限频（2000 分 200 次/分；5000+ 常规无上限），token | 无官方限频；上游限流/封 IP（东财实测会触发 5~40 分钟限流） | 免费，有调用限制与登录态（session_limit 配置 50） | 无官方限频；东财限流 | 受限流 |
| 维护状态 | 持续商业维护 | 持续活跃，发布频繁（changelog 1.20.x），版本间接口变更频繁 | 仍在更新（v0.9.x，2026 年有发布）但有滞后反馈 | 个人维护，规模较小 | 上游自行变更 |
| 口径统一难度 | 低（文档清晰，adapter 已统一手→股/千元→元） | 中（需逐接口单位/列名确认；本次已实测东财手/元、新浪股/元、腾讯手/万元） | 低（接口规范统一） | 中 | 高 |
| 适用定位 | 付费主源 | 免费主打源（覆盖全数据域的第一回退） | 免费稳定备源/交叉校验 | 不接入 | adapter 内部回退仅限同口径 |

## 2. 本地实测记录（2026-12-17，容器内 akshare 1.20.78）

- 单位实测：`ak.interface_info("stock_zh_a_hist_em")` 成交量=手、成交额=元；`stock_zh_a_spot_em` 同；新浪 `stock_zh_a_daily` 返回值 `volume=114326261（股） amount=1359371444（元）`；腾讯快照 `volume=1143263（手） amount=135937（万元）`（换算后与新浪一致）；东财大宗 `成交量=208100（股）、成交额=2518000（元）`、`成交价×成交量≈成交额` 验证无误。
- 接口变更实测：`ak.stock_zh_a_hist` 已不存在（现名 `stock_zh_a_hist_em`）；`stock_zh_a_daily`→`stock_zh_a_hist_sina`；`stock_zh_a_spot`→`stock_zh_a_spot_sina`；`stock_zh_a_minute`→`stock_zh_a_hist_min_sina`；`stock_individual_fund_flow`→`stock_fund_flow_individual_hist_em`；`stock_financial_abstract_ths` 在 1.20.41 移除。
  - 缓解措施：`app/data/sources/cn/akshare/api/compat.py` 统一候选名解析（见本次修复合集），并把「akshare 接口存在性」纳入启动/健康检查与回归测试。
- 东财匿名接口限流实测：短时多次请求后返回 `Push2RateLimitError`（5 分钟，反复可能 40 分钟）→ 限流参数与退避必须保留，且不能把东财作为唯一通道。

## 3. 来源

- AKShare 文档与更新日志：https://akshare.akfamily.xyz/introduction.html 、https://akshare.akfamily.xyz/changelog.html
- AKShare GitHub：https://github.com/akfamily/akshare
- Tushare 积分与频次：https://tushare.pro/document/1?doc_id=290 、https://tushare.pro/document/1?doc_id=108
- BaoStock 官网：https://www.baostock.com ；PyPI 0.9.1（2026-04-14）
- EFinance 讨论「破限流困境，efinance 服务端计划启动」：https://github.com/Micro-sheep/efinance/discussions/216
- 第三方评测：知乎《A股数据获取方案对比：Baostock / AKShare / 腾讯/ 东财》https://zhuanlan.zhihu.com/p/2067944129309446823 ；火山引擎《2026 年 Python 股票数据接口选型指南》https://developer.volcengine.com/articles/7687534967982653449 ；财联社《TusharePro 突发停运引量化圈震荡》https://www.cls.cn/detail/2125736

## 4. 选型结论与落地

1. `app/data/config/default_priorities.yaml`（CN）：保持 `tushare → akshare → baostock`（Tushare 有 token 时优先）；无 token/超额时自动回退 AKShare → BaoStock。
2. 免费主打源职责边界：AKShare 负责全数据域主通道（行情/指标/资金/龙虎榜/两融/大宗/新闻/板块），必须经 adapter 统一口径 + 接口兼容层；BaoStock 负责历史日线/复权/财务备源与交叉校验（质量对拍测试：同标的同日 OHLCV 在容差内一致）。
3. EFinance 不接入（与 AKShare 东财通道同质、维护体量小、东财限流同样受限）。
4. 东财/新浪/腾讯直连：仅允许出现在 `app/data/sources/cn/akshare/` 内部作为同口径回退，不得被消费层引用（lint 契约）。
5. 接口健康检查：新增启动/巡检任务验证已安装 akshare 所需接口名存在（存在性检查脚本/测试 `tests/data/test_akshare_compat.py`），失败时记 `source_health` 告警。

## 5. 文档—代码对应表

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| 优先级配置 | `app/data/config/default_priorities.yaml` | 已有（沿用） |
| AKShare 口径统一 | `app/data/sources/cn/akshare/adapter.py` | 已落地（ab2c2984） |
| AKShare 接口兼容层 | `app/data/sources/cn/akshare/api/compat.py` | 已落地（bc6a7f52，`tests/data/test_akshare_compat.py`） |
| 接口健康检查 | `app/data/monitoring/source_health.py` + `tests/data/test_akshare_compat.py` | 已落地（运行期健康统计 + 接口名存在性契约测试） |
| 交叉一致性测试（东财/新浪/腾讯/baostock 同行对拍） | `tests/data/test_akshare_adapter_units.py`（东财/新浪单位换算、新浪回退补昨收/换手率÷100） + `scripts/compare_cross_source_quotes.py` | 已落地：2026-12-17 实盘对拍 000001（2026-12-10~16）AKShare（东财限流回退新浪）vs BaoStock 5/5 日一致（close/pre_close/volume/amount/turnover_rate/pct_chg）；同源国内东财/新浪/腾讯快照单位由单测覆盖 |

### AKShare 兼容与财务报告期间（2026-12-18）

本机 Miniconda 中 AKShare 1.18.60 的 `stock_financial_abstract_ths` 实测 600519 返回 28 条年度摘要，首行为 1998，末行为 2025。旧合并逻辑取各表首行，可能把不同期间的数值写在一起。修复后实测首两期为 2025-12-31、2024-12-31。旧版本货币供应量字段依据已安装包 `economic/macro_china.py::macro_china_money_supply` 核对，M2 金额及同比列与 adapter 匹配。

| 设计 | 代码位置 | 验收 |
|---|---|---|
| 同花顺概念名登记、旧版东财日线和货币量候选 | `app/data/sources/cn/akshare/api/compat.py::INTERFACE_CANDIDATES` | 解析器、调用点、实网日线 |
| 年度转年末、营业总收入对齐摘要列、最新同一期合并、已知公告日期取最晚 | 同目录 `financial.py::_fetch_financial_abstract/_build_financial_row` | 不用陈旧值补齐最新记录，无有效报告期时报错 |
| 统一报告期闭区间，公告日不能充当报告期 | 同文件 `_filter_df_by_report_period/_report_periods` | 含时分秒的截止日纳入，非法日期排除 |
| 东财历史行情默认网络超时 | `app/data/sources/cn/akshare/api/compat.py::_request_kwargs`、`call_akshare`，覆盖 `daily_quotes.py` 与 `daily_indicators.py` 两处调用 | `tests/data/test_akshare_compat.py` 校验安装版本形参、位置参数与新浪接口隔离 |

复验命令为 `python -m pytest tests/data/test_akshare_compat.py tests/data/test_akshare_adapter_units.py tests/data/test_financial_moneyflow_batch.py -q -rs`。网络用例在独立子进程限时 20 秒，兼容 Windows。只改变后续采集，历史库不自动回写。上游缺公告日期时无法据此证明公开时点。

本机 AKShare 1.18.60 的 `stock_feature/stock_hist_em.py::stock_zh_a_hist` 默认 timeout 为 None，直接传给 requests.get。实测编排超时后工作线程仍阻塞在该调用上。仅当解析出的 stock_zh_a_hist 或 stock_zh_a_hist_em 显式支持 timeout 且调用者未传入时，采用 8 秒网络超时，给工具层的 30 秒预算留出回退时间。这个值约束单次网络操作，不保证整条链路在 8 秒内结束。对 000001 的 2024-12-02 至 12-31 区间实测，东财单独请求 1.69 秒后出现 ConnectionError，随后调用 `fetch_daily_quotes` 4.36 秒取得 22 条英文列日线。该次实测覆盖连接失败的回退路径，没有人为制造超时。

### A 股交易日历与指数日线的公开备选源

验证日期为本机 2026-12-19，安装版本为 AKShare 1.18.60。参考[新浪交易日历接口说明](https://github.com/akfamily/akshare/blob/main/docs/data/tool/tool.md)和[指数接口实现](https://github.com/akfamily/akshare/blob/main/akshare/index/index_stock_zh.py)，覆盖范围以运行时返回为准。日历接口返回 8,797 个开市日，首尾为 1990-12-19 和 2026-12-31。沪深 300 接口返回 6,055 行，首尾为 2002-01-04 和 2026-12-18。这些观测不保证未来覆盖。

使用顺序仍为用户配置优先。默认先尝试 Tushare，再尝试 AKShare。未实现日历读取的 BaoStock 不参与该域默认路由。两类返回都通过标准化、校验、写库、统一读取，业务侧无需识别新浪代码格式。

| 目标 | 对应实现 | 可核验边界 |
|---|---|---|
| 只声明真实能力 | `app/data/config/capability_matrix.yaml`、`default_priorities.yaml` | AKShare 两域均为部分支持，日历只接受 SSE |
| 补齐日历与前一开市日 | `app/data/sources/cn/akshare/api/market_reference.py::fetch_trade_calendar`、`_build_calendar` | 只在上游覆盖的首尾交易日之间推导休市日，无交集明确报空 |
| 指数代码、前收和单位 | 同模块 `fetch_index_quotes`、`_prepare_index_frame`，`adapter.py::adapt_index_quotes` | 只接收六位数字加 .SH 或 .SZ，排序去重和计算前收后再裁剪。量额单位未确认时留空 |
| 路由到标准库 | 同目录 `provider.py`、`api/compat.py`、`app/data/processor/normalizer.py::DOMAIN_METHOD_MAP` | 日历与指数均经过 Normalizer，重复写入不产生重复主键 |

本机隔离库从路由拉取 2026-05-01 至 2026-12-17 数据，SSE 日历写入和读回均为 231 行，000300.SH 指数日线均为 155 行。首次实测暴露了标准化映射缺项，已修复并将两组真实读写回归改为经过 Normalizer。复验命令为 `python -m pytest tests/data/test_akshare_market_reference.py tests/data/test_akshare_compat.py tests/data/test_akshare_adapter_units.py tests/data/test_capability_registry.py tests/data/test_daily_gaps.py tests/routers/test_cn_daily_gaps.py -q`，87 项通过。

### 无成功记录时的来源分类 v1.1

真实全仓回归发现，原本将跳过和业务空一起拼到“所有源失败”，与回退链、熔断和事件检查点对跳过的约定冲突。调整 `app/data/processor/fallback_router.py` 的 FallbackRouter.fetch 与 FetchResult 汇总，不改选择顺序、公开参数、单源判定和成功时的 fallback_from。没有注册源和全部跳过均不可伪造已查询，全部跳过只给汇总原因，不记录跳过者为故障。全部可执行源为空才有 no_data，其中 CN 公司行为保留最后一次完整核查的来源。真实故障与空并存时仍失败，错误描述分别列出失败源和正常空源。无需迁移，回退只需恢复汇总方法和调用点。用真实 FetchResult 的状态组合测试与原有不支持、熔断、检查点回归核对。

| 分支 | 实现 | 主控验证 |
|---|---|---|
| 未执行、仅业务空、失败与空混合、事件来源 | `FetchResult.finish_without_records` 与 `FallbackRouter.fetch` | `tests/data/test_fallback_router.py`、`tests/data/test_cn_actions_sync.py`、`tests/data/test_review_fixes_v2.py` |

全仓运行的两项不支持能力错误在独立运行中复现。收窄普通调用参数后，一项旧空结果测试恢复，另外两项仍失败，故直接修复汇总语义。重新执行 `python -m pytest tests/data/test_fallback_router.py tests/data/test_fallback_router_empty_results.py tests/data/test_review_fixes_v2.py tests/data/test_fallback_router_trade_dates.py tests/data/test_processor_fallback.py tests/data/test_scheduler_failure_semantics.py tests/data/test_sync_checkpoint_fix.py tests/data/test_cn_actions_sync.py tests/data/test_baostock_isolation.py tests/data/test_pr4_data_platform.py tests/data/sources/test_s_group_fixes.py tests/data/test_review_fixes.py -q --disable-warnings --tb=short --durations=6`，424 passed、1 warning、116.21 秒。包含真实来源的测试在 BaoStock 阻塞修复后完成。Ruff 及 lint-imports 的四条约束通过。
