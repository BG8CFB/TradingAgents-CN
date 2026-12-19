# 可复算的历史窗口 v1.0

## 证据与边界

平安银行 2026-11-10 验证报告 000001_20261219_064611 给出 20 期相对沪深 300 的比较。股票 D86bbe507 已保存 10-13 基期与 11-10 末价，指数 D24ae42c1 的千字摘录从 11-02 开始，读者无法独立还原指数基期。本次补充已记录的证据元信息，不增调行情，不事后向旧报告拼入数据。不同交易日、停牌、短窗口、复权口径需要单独解释。

## 冻结契约

1. `market_quotes` 只有 _index_series 完整通过校验，且日期严格升序或严格降序的单一指数序列，才能生成可选 `index_stats`。每窗只包含 `days, start_date, end_date, price_change`。沿用 daily_stats 的 3、5、10、20、60 期。price_change 结构与个股一致，含 base_date、base_close、end_close、pct。基期为末尾窗口前一条，必须有 N+1 条；pct 等于 (末值/基值 − 1) × 100，保留 4 位小数。有限正收盘点位，不依赖 volume；不足的窗口不生成。序列乱序不补排拼窗，三指数单日概览不生成统计。原指纹与编号只绑定实际行，不因新增统计而改变。
2. 个股原有 daily_stats 不变。分析师预加载使用同一张复核表，在各自编号处列明标的、基期与末日、基价和末价、N 期涨跌。指数不制造均量、均价或成交量。个股与指数仅在基期和末日一致时允许按百分点比较，样本不足或错位不得减算。标出当日涨跌使用前收，窗口均价首日不一定是涨跌基日，日 K 线不能用来断定尾盘、盘中路径和交易动机。
3. 网页与导出附录在已有编号下展示实际存在的复算窗口。信任边界为受支持的工具、日期、正有限数值和数值关系。严格检查基期 < 窗口首日 ≤ 末日 ≤ 截止、持久化百分数与基末值一致（容差 0.000051 个百分点）。畸形或重复窗口忽略，绝不展示外部对象、调用参数或错误字符串。旧记录不反推，不补造。原有摘录不替换。
4. 由不同执行者分别负责引擎和边界测试、网页展示与测试、离线附录及真实数据复核。回退新增可选字段的生产与展示无需迁移，原始持久快照留存。

### v1.1 合并约束

同一编号与完整指纹仅合并兼容的描述。后续记录中非空的工具、标的、截止日与首个非空值冲突时整条忽略，避免把另一标的的统计、摘录及引用状态嫁接到原快照。缺省描述仅允许兼容补全。窗口依赖匹配的来源工具、该条记录的截止日和匹配的标的，不借用其他条目的截止日校验。前后端百分数统一使用上述容差。

## 文档与实现对照

| 契约 | 实现 | 验收 |
| --- | --- | --- |
| 单指数标准序列及任意顺序拒算 | app/engine/orchestrator/data_evidence.py 的 _index_series、_index_stats 和 build_data_evidence | tests/engine/test_comparable_evidence_windows.py、test_daily_evidence_stats.py |
| 同起止口径和汇总行 | app/engine/orchestrator/agents.py 的 _format_daily_review_table 与 build_tool_data | tests/engine/test_tool_asof_isolation.py、test_index_tool_routing.py |
| 统计独立核验与冲突忽略 | frontend/src/utils/reportDataEvidence.ts、frontend/src/components/Analysis/ReportDataEvidence.vue、app/utils/report_exporter.py | frontend/tests/reportDataEvidence.test.ts、tests/services/test_report_evidence_export.py |
| 可执行数据入口 | AGENTS.md 数据层示例，app/data/core/interface.py 的 read(market, domain, symbol=...) | 旧例将股票传给 domain，实跑报未注册数据域。改为域在前，代码使用关键字，实库查询成功 |

日线的均量、均价与基末涨跌独立校验。无效涨跌幅只移除涨跌项，仍可用的均值正常展示。历史数据不回写。未变更任何指数行情或既有指纹。

### 真实验收

- 两份股票与指数，读取 2026-10-01 至 11-10 各 24 根日线。20 期从 10-13 收盘到 11-10。000001 的 11.57 → 11.86 与 000300.SH 的 4275.68 → 4059.111 分别为 +2.5065% 和 −5.0651%。300750 与 399006.SZ 分别为 −13.5420% 和 −15.6827%。改动前后对应指数编号 D06c0ea96、D90c4625b，指纹前缀 81878053ea0502、11d639d0d122c6 未变。直接用 DataInterface.read 取同一窗口的收盘价复核。
- 网页任务 5c028e43-8109-497d-ba24-aba35bd7b398，300750_20261219_072614，截止 11-09，个股 D62390bf9 和创业板指 Dd6e8cac6。分别读库 80 行，3、5、10、20 期基末日和涨幅逐项通过，差值 +1.7094、+3.5235、+11.2808、+0.3776 个百分点。正文实际引用 3、5、20 期。不同截止窗口的编号分开核验。
- [桌面](../research/screenshots/report-window-300750-20261219-072614-desk.png) 和 [手机](../research/screenshots/report-window-300750-20261219-072614-mobile.png) 点开真实折叠，1440 和 375 均无窗口溢出。手机下载同一报告的 Markdown、Word、PDF，依次 46972、37440、275031 字节。[PDF 第 13 页](../research/screenshots/j4pdf-13.png) 为指数窗口。逐份解析 5 个不同编号、完整指纹、基末点位与两项 20 期涨跌，均通过。PDF 共 15 页，检查了长表、折行和最后一页。Markdown 与原记录重新生成逐字一致。
- 先失败后修复。指数窗口新测初跑 5 项失败。元数据合并红测后端 2 项、前端 3 项失败。复测后端 169 项通过，命令为 `python -m pytest tests/engine/test_index_tool_routing.py tests/data/test_index_quotes_repo.py tests/engine/test_tool_asof_isolation.py tests/engine/test_engine_builtin_loader.py tests/engine/test_preload_inject_and_payload.py tests/services/test_settlement_benchmark.py tests/services/test_favorites_service.py tests/engine/test_data_evidence.py tests/engine/test_daily_evidence_stats.py tests/services/test_report_exporter.py tests/services/test_report_evidence_export.py tests/routers/test_reports_access_control.py tests/services/test_report_rendering.py tests/services/test_report_prefetch_visibility.py tests/services/test_reports_service.py tests/engine/test_comparable_evidence_windows.py -q`。前端目录执行 `node --test tests/*.test.ts` 共 74 项通过，类型、ESLint、构建通过。Ruff 通过，lint-imports 4 条契约均通过。
- 范围限制。评审时确认短线报告正文一次错抄另一数据域的大宗交易明细，股价和基准窗口计算无误。保留原件，单独登记金额核对工作。龙虎榜补数超时和资金流源失败也仍需处理。
