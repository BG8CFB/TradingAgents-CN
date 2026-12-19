# 技术分析中的 MACD 证据 v1

## 取证与设计取舍

300750 截至 2026-11-09 的[第十份回放](../research/2026-12-19-analysis-quality.md)使用了截至当日的 60 根收盘价。模型计算了多次 EMA 并在 10 月 16 日才开始保留 DIF。第 30 号工具事件中，10 月 27 日只得到 8 个 DIF，不足以算 9 期 DEA。11 月 9 日的 DIF 为 −14.0755，按截短后的 17 个 DIF 计算，DEA 约 −19.3075，双倍柱约 10.464。相同收盘价、不同初始化区间或中间舍入都会改变数值。报告没有说清截短起点，复核者容易得到不同的结果。

[StockCharts 的 MACD 定义](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-indicators/macd-moving-average)采用快慢 EMA 之差、信号线与差值柱。[山东大学经济学院的计算示例](https://www.econ.sdu.edu.cn/jrtzx/info/1395/25210.htm)与[同花顺指标说明](https://quant.10jqka.com.cn/view/dataplatform/detail/285)可对照国内双倍柱的口径。[TA-Lib 关于 EMA 初值的实现比较](https://github.com/TA-Lib/ta-lib/blob/main/docs/studies/ema-seeding/README.md)说明起始值需要明确。这里选用项目计算器的首段均值初始化，限定同一份载荷的尾部 60 根，便于原始工具结果与报告逐项复算。筛选已有的平滑与预热区间保持原规则，两者不能直接混用。

## 冻结的日线扩展

仅 daily_quotes 合格日线新增可选的 macd。保留既有标的、来源、载荷摘要与指纹，禁止向后补行情或加入盘中数据。末 60 根从旧到新，均为有效收盘，日期不重复且不晚于分析截止日。样本不足、混标的、输入不明或数值异常均省略。不要求自然日连续，不剔除已知的异常行后再取更早记录顶替。取前 N 个收盘的均值为 EMA(N) 首项，递推时当日权重 2/(N+1)。第 26 根起 DIF = EMA12 − EMA26。对连续的 35 个 DIF 取 EMA9，第 34 根出现首项 DEA。柱 = 2 × (DIF − DEA)。计算中不舍入，输出用十进制四舍五入至 4 位，按价格单位展示。取最近两个有效交易日和窗口内最近一次交叉，前柱非正转正为 up，非负转负为 down。无交叉时省略 last_cross，舍入后无法从两端符号核对时也省略，不推测方向。

```json
{
  "method": "ema_sma_seed_12_26_9_double", "samples": 60,
  "start_date": "2026-08-10", "dif_start_date": "2026-09-14", "signal_start_date": "2026-09-24",
  "previous": {"date": "2026-11-06", "dif": -15.1070, "dea": -20.7772, "histogram": 11.3404},
  "latest": {"date": "2026-11-09", "dif": -14.0755, "dea": -19.4369, "histogram": 10.7227},
  "last_cross": {"direction": "up", "previous_date": "2026-10-30", "date": "2026-11-02",
                 "previous_histogram": -0.3762, "histogram": 2.1388}
}
```

网页、离线导出读取既有报告时使用同一组校验。samples 必须是数值 60，method 固定。五个日期须有效且严格升序，末日不晚于 as_of，两个交易日的值均为有限数，柱体与按已展示值复算结果之差不超过 0.00025（浮点误差另留 1e-9）。如有交叉，两个日期在信号起点和末日之间且严格升序，方向、符号、与前一日或末日重合时的柱值必须一致，不得与最近两日已知的反向交叉矛盾。任一不合法时仅隐藏该指标，禁止把原始字段直接拼入展示或导出。缺失不视为零。禁止用统计表现替代风险披露或把交叉解释为收益保证。

## 分工与验收

A 负责 app/utils/report_evidence.py 的 parse_macd(raw, as_of) 清洗和 app/utils/report_exporter.py 的三格式展示，B 负责 Vue 的类型、解析、界面与对应测试。主控负责从已验证的日线计算、预载、提示词及多端真实复核。模型与页面应能看到初始区间、35 个 DIF、最新两行及可核实的交叉。禁止把单个子计算失败伪装为全批成功，保留有效项。旧版摘要保持兼容。验收覆盖原始样本、短序列、混标的、交叉、失配与损坏证据，用真实股票任务在两种屏宽与三格式下载中核对。

## 确认后的边界与代码

不把存储中超出四位的值再舍入为有效证据。显式空交叉对象视为损坏；省略交叉时若末两柱明确非零异号，也视为冲突。已展示为零的前柱可能由舍入产生，仅据此无法认定最近发生交叉。前后两根为相邻交易日，不能在它们之间插入另一个交叉日期。报价键、摘要和来源编号沿用原始载荷，无迁移。

| 设计 | 实际实现 | 验收 |
| --- | --- | --- |
| EMA 与完整信号线 | `app/engine/tools/common/momentum.py` 的 ema_series、daily_macd，`app/engine/tools/builtin/calc.py` 的 ema 共享首段初始化 | `tests/engine/test_macd_evidence.py` 从原始 61 根验证只用末 60 根，EMA12 为 249.5687，EMA26 为 263.6442。首轮 1 失败、7 通过，接入后通过 |
| 同次生成与模型输入 | `app/engine/orchestrator/data_evidence.py` 的 build_data_evidence、`agents.py` 的 _format_daily_review_table | 真实 D62390bf9，两个分析师使用同源快照。市场正文引用双倍柱 10.7227 和 11.3404，交易事件中只另算布林带 |
| 格式校验、界面、下载 | `app/utils/report_evidence.py` 的 parse_macd，`app/utils/report_exporter.py` 及 `frontend/src/utils/reportDataEvidence.ts`、`frontend/src/components/Analysis/ReportDataEvidence.vue` | `tests/services/test_report_evidence_export.py` 与 `frontend/tests/reportDataEvidence.test.ts` 覆盖四位精度、方向、损坏隔离。Word 读 XML、PDF 提取文字核对 RSI 与 MACD，替代按函数源码位置猜测是否走同一报告模板的断言 |

执行 `python -m pytest tests/engine/test_macd_evidence.py tests/engine/test_engine_builtin_calc.py tests/engine/test_preload_inject_and_payload.py tests/engine/test_comparable_evidence_windows.py tests/engine/test_rsi_evidence.py tests/engine/test_daily_evidence_stats.py tests/engine/test_data_evidence.py tests/services/test_report_evidence_export.py tests/engine/test_report_event_integrity.py -q --disable-warnings -rs` 得 `267 passed in 20.82s`。前端执行 `node --test tests/*.test.ts` 得 114 通过，`npm run type-check`、ESLint 和 `npm run build` 通过，Vite 构建 13.99 秒。Ruff 和四条导入契约通过。网页[桌面](../research/screenshots/report-macd-300750-20261219-150521-desktop.png)与[手机](../research/screenshots/report-macd-300750-20261219-150521-mobile.png)证据区宽度分别 1088 与 299，内容未越出；页面宽度 1440 与 375，无控制台错误。实际下载 Markdown 24174 字节、Word 23728 字节与 PDF 201660 字节（9 页），三份回读均含 5 个不同内容指纹，D62390bf9 及 16 个日期、方向与读数全部匹配。回退本次改动时旧版忽略可选 macd 字段。单次批算的部分失败另按工具事件专项处理。
