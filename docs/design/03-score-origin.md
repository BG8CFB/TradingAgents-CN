# 决策分数来源与单位 v1.0

## 证据与冻结规则

宁德时代第十三份报告的交易员只提交持有。运行时将两个可选字段补成 0.7 和 0.5；摘要显式自评 30 分、风险 8/10。两条来源的含义各自独立。原有文本提取提示也要求缺值填常数；这会给缺乏证据的判断赋予数值。结算与验证对摘要 1 分的自动量纲推断有放大至 100 的风险。

1. 交易员 `decision.confidence`、`risk_score` 为 0–1 比例，可缺省。无输入、空值、非有限数、布尔、未提供数字或完全降级时存空值；方向、价位、原文、降级标记独立保留。显式零是真实值。保留现有对有限数的上下限处理。文本提取只提取明确分数，不能凭形容词估算。结构化入口原有非法值拒绝契约保持。
2. 总结 `structured_summary.model_confidence` 是百分制，1 表示 1 分。交易员 1 才表示百分制 100 分。最终决策以有效的实际信号来源为准，不从另一阶段借分。历史百分制字段不能再次乘 100。维持原有信号优先级、无有效方向时降级语义、Hold 不进方向命中与校准。已落库记录不重写，也不按 0.7 或 0.5 猜测历史来源。
3. 报告、任务和导出缺失项保留空值，展示“暂无”或等价说明，不能因少一项而丢失其他内容。摘要与交易员保持各自单位，风险 0–1 与摘要 0–10 分开。验收包括直传、文本、异常、零、1、跨阶段冲突、降级与校准分母，数据库回归和双端复查。

## 数据边界补充

摘要的工具提交仍要求明确的数字。旧文本解析、输入失败与完全降级保留字段及失败原因，但数值和风险等级缺失时为空。旧报告不改写。历史记录若含明确降级标志，不显示原来的占位零分或最高风险。旧无标识的档案不按数字推断是否降级。

| 来源 | 约定 |
|---|---|
| 交易员与终端 | 0–1，历史决策中大于 1 的百分制值按旧单位兼容；原始输出不变 |
| 摘要与任务 | 0–100，真实摘要方向和分数同源；无摘要时读取明确的旧任务字段或独立决策，摘要存在但缺分不借其他分数 |
| 报告 API | 有摘要时将其百分制分数除以 100 返回，原始 structured_summary 保持百分制。旧无摘要顶层字段沿用原形式 |
| 页面与导出 | 有摘要时直接按分制显示，缺分不绘制空环或风险星级。任务在无有效摘要时可以单独展示真实交易员决策。决策 Markdown 按比例输出，缺失标为暂无 |

## 文档与代码对应表

| 规则 | 实现 | 验收 |
|---|---|---|
| 结构化及文本评分取值 | `app/engine/runtime.py`、`agents/{postprocess/signal_processor,stage_4/summary_agent}.py`、`app/utils/report_scores.py` | `test_engine_signal_processing.py`、`test_engine_summary_agent.py`、`test_p4b_terminal_contract.py` |
| 任务、报告和导出 | `app/services/analysis/{executor,tasks,reports}.py`、`app/services/reports_service.py`、`app/routers/analysis.py` | `tests/services/test_analysis_result_fields.py` 通过真实数据库和 Markdown 读回，含零分、旧占位、仅证据和观望反例 |
| 信号与校准 | `app/services/{settlement_service,verification_service}.py`，`select_signal_confidence` 按来源读取 | `tests/services/test_settlement_rules.py`、`test_settlement_service.py`、`test_verification_{service,auto_score}.py` |
| 入口一致性 | `frontend/src/utils/analysisScores.ts`、`TaskReportPanel.vue`、`ReportDetail.vue`、`Stocks/Detail.vue` | `frontend/tests/analysisScores.test.ts`，1440 与 375 像素真实报告、任务、个股页 |

验收时个股页发现兼容占位被补成操作建议，Markdown 也会列出同一动作。两个新增反例修前失败，显式观望的对照已通过。现只把明确动作当作操作建议，保留原始字段和模块正文，去掉个股页不可能触发的运行态、重复结果包解析与原始报告日志。本人历史接口按用户过滤，后端重启后用当次隔离账号在浏览器重新提交 000001、2026-11-09 单分析师任务 `e3575083-5f58-4a35-89e0-ad2c049014e5`。同一档案 11 条事件、16 项计算、1 份正式报告，计划一致，无交易决策、无分数、0 条结算。主控重跑引擎、报告、结算、预测及路由 31 个文件 `python -m pytest … -m "not ai"`，531 通过、3 项 AI 排除。前端 143 项通过，类型、ESLint、构建及两个宽度无溢出。

- 55 分、风险 7/10 的 [桌面报告](../research/screenshots/report-score-000001-20261219-160013-desktop.png)、[移动报告](../research/screenshots/report-score-000001-20261219-160013-mobile.png)和[任务](../research/screenshots/process-score-mobile-a85c0.png)。
- 无决策的 [桌面报告](../research/screenshots/report-score-000001-20261219-163231-desktop.png)、[移动报告](../research/screenshots/report-score-000001-20261219-163231-mobile.png)、[任务](../research/screenshots/process-score-mobile-f522b.png)和[新账号个股历史](../research/screenshots/process-score-mobile-stock.png)。

只影响新写入的缺省值和读取解释，不回填旧档。应用回退时保留可空分值，避免把旧版本的默认数字用于历史重算。
