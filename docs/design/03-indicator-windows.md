# 日线动量与观察日序号 v1.0

## 依据与裁定

[第九份真实分析复核](../research/2026-12-19-analysis-quality.md#工具标记修正后的第九份报告)核出两处日期错写。原做法要求模型自行计算 RSI 并遵守时点说明，实际给出了正确数字、错误区间，以及在四个自然日内出现五个交易日的观察表。复核同时看数值和日期。判断只依赖截止日前已提供的证据。

[TC2000 的 RSI 与 Wilder RSI 定义](https://help.tc2000.com/a/747071)及[公式说明](https://forums.worden.com/default.aspx?g=posts&t=57207)区分普通平均与 Wilder 平滑。此处采用与该真实计算记录一致的简单平均法，按涨跌额分别求和。筛选继续沿用 `app/services/screening_service.py` 的前复权序列与 `app/utils/indicators.py` 中已有的指数平滑方法。截断序列、价格口径和平滑方式不同可能给出不同读数。分析证据不能声称与筛选指标等价。值只描述原始收盘的变动，不提供买卖阈值。

## 冻结契约

1. 证据组负责 `app/engine/orchestrator/data_evidence.py`。复用完整日线窗口的过滤，未来、乱序、重复、混股、末尾有效行不足则不生成，不能跨过无效行拼接。只在个股 daily_quotes 的证据顶层新增可选 rsi14，不动 daily_stats 的窗口集合、证据指纹和编号。取末尾 15 根有效收盘的 14 次变动，gain_sum 为正变化之和，loss_sum 为负变化绝对值之和。value = 100 × gain_sum ÷ (gain_sum + loss_sum)，单边涨为 100，单边跌为 0，全平、非有限或精度不足时省略。两项总额保留至多 8 位小数，value 按所示合计四舍五入至 4 位。日期均为 YYYY-MM-DD。
2. rsi14 对象字段为 method="sma"、periods=14、base_date（第一根基价日期）、start_date（第一次变动日期）、end_date、gain_sum、loss_sum、value。base_date < start_date < end_date ≤ as_of，基日至末日至少相差 14 个自然日。跨年允许，未获取连续开市日历时仅表述为数据中的 14 次收盘变化。消费侧校验方法、序列、数值范围和合计复算，旧证据缺少字段正常展示。分析师输入、网页详情和三种文件导出均标注原始收盘、简单平均法、基日、变动区间、涨跌额合计与结果。
3. 提交组按现有 `ma_review` 模式逐字段检查。在单一可核对的同股证据下，若正文把截至该期末的 RSI(14) 明确绑定到不可能的短区间，反馈基日和变动起止日期。兼容把基价日期或首变动日期作起点，排除相异算法、其他证券、其他日期、历史回顾、条件句和无明确关联的数值。无可核对证据不猜测。只对明确将基准日以后的日期标注为本次预测第 N 个交易日且经过的自然日数不足 N 的矛盾报错；不从未来实际行情、补录日历反推历史预测。没有可核实的开市日信息时使用相对序号。
4. 主控负责分析师预载说明、时点提示、提交及降级衔接。已有报告不重写。回归覆盖单边、无变化、缺失、乱序、未来、跨年、不同平滑方式，重放原文与改正文本，网页桌面和手机、三种导出及真实模型再跑。

5. 边界补充（主控逐条重现）。同句明示其他港股代码（例如括号内 00700）时不对照 A 股证据。分析日为 12 月且本次预测明确绑定 1 月无年份日期时按下一年校验，历史回顾仍排除。RSI(14) 与区间之间仅插入当前证据引用号 [Dxxxxxxxx] 仍须校验，不去掉其他来源标记或有意义的分隔文字。

6. 数值补充。0.78125 这样的中点按四舍五入记录为 0.7813，读取快照也不允许接受 0.7812 或原始五位值。前后端以已公布的每项八位以内小数扩大到整数后复算，按万分之一四舍五入后严格比较。普通窗口涨跌幅的历史容差保持不变。

## 文档—代码对应表

| 规则 | 代码 |
| --- | --- |
| 同一份载荷解析一次，保留原始收盘与指纹 | `app/engine/orchestrator/data_evidence.py` 的 _valid_daily_tail、_stats_from_tail、_rsi14_from_tail、build_data_evidence |
| 同一口径复算，拒绝损坏快照 | `app/utils/report_evidence.py` 的 rsi14_value、parse_rsi14，`frontend/src/utils/reportDataEvidence.ts` 的 rsiUnits、parseRsi14 |
| 分析师直接收到基日、14 次变动及计量方法，六类角色统一观察日定义 | `app/engine/orchestrator/agents.py` 的 _format_daily_review_table，`app/engine/prompts/horizon.py` 的 _HEADER、build_horizon_anchor |
| 文本核验、提交纠错与失败降级 | `app/engine/orchestrator/window_review.py` 的 window_issue、_rsi_window_issue、_observation_pairs，`app/engine/orchestrator/workflow/submission.py` 的 _submission_conflict、validate_submission |
| 页面与文件 | `frontend/src/components/Analysis/ReportDataEvidence.vue` 的指标复核区，`app/utils/report_exporter.py` 的 _format_evidence_rsi14 与数据证据段落 |

## 复核与回退

1. 从隔离库读取 27 份真实报告共 144 段，在内存为 39 条旧证据按同股同截止日的库内日线补算，另有 2 条已有值与复算一致。首轮误把“首日 2026-11-10，第 7 个交易日按交易日历约为 2026-11-18”的首日与第 7 日相连。补测先见 3 失败，禁止跨逗号、顿号关联后复测该文件 87 通过。再跑原批次只拦下 6 段，对应大宗错额、均线分母、三段工具标记及第九份报告市场段。在市场段内另逐行命中两处时间错误，改正为 10-21 开始及 11-13 第 4 日后通过。未重写原报告。自然日下限检查无法证明某日确实开市，不替代交易日历。
2. 同日 300750 报告 `300750_20261219_122852` 的[手机](../research/screenshots/report-rsi-300750-20261219-122852-mobile.png)及[桌面](../research/screenshots/report-rsi-300750-20261219-122852-desktop.png)实测。下载 Markdown、Word、PDF（13 页）均有 D4743a810、6 个完整不同指纹、11-30 基日与 12-01 至 12-18 变动、涨 11.67、跌 25.17、31.6775。第一次读取了旧构建，区间断言失败，重新构建后逐端复核通过。
3. 历史复测 `300750_20261219_130326`，[手机启动](../research/screenshots/journey-submit-message-readonly-mobile.png)与[桌面晚接入](../research/screenshots/process-message-readonly-advanced-desktop.png)均为只读。[桌面](../research/screenshots/report-rsi-300750-20261219-130326-desktop.png)及[手机](../research/screenshots/report-rsi-300750-20261219-130326-mobile.png)分别 1440 和 375 像素，组件无横向溢出。浏览器下载后逐份解析 Markdown、Word XML、PDF 文本（14 页），均有 5 个不同完整指纹，含 D62390bf9、基日 10-20、变动区间 10-21 至 11-09、上升 52.58、下降 63.02 及结果 45.4844。摘要、正文和局限见[样本复评](../research/2026-12-19-analysis-quality.md)。
4. 合并验证在 Miniconda tradingagents 环境的隔离库运行，后端 313 项通过，前端 98 项通过，类型、ESLint、构建及 4 条导入契约通过。四舍五入的前后端专用回归均曾在给定 0.7812 时失败，修正后通过。无数据迁移，回退该提交时保留已有证据，旧客户端忽略新字段。

```powershell
python -m pytest -q tests/engine/test_window_review.py tests/engine/test_report_event_integrity.py tests/engine/test_rsi_evidence.py tests/engine/test_ma_review.py tests/engine/workflow/test_submission_e2e.py tests/engine/test_daily_evidence_stats.py tests/engine/test_comparable_evidence_windows.py tests/engine/workflow/test_horizon_prompt.py tests/services/test_report_evidence_export.py tests/services/test_report_exporter.py tests/engine/workflow/test_golden_equivalence.py tests/engine/test_tool_asof_isolation.py tests/engine/test_index_tool_routing.py
ruff check app tests scripts
lint-imports
Set-Location frontend
node --test tests/*.test.ts
npm run type-check
npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts
npm run build
```
