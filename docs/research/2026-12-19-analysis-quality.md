# 历史分析真实样本与独立交叉评审

## 检查方法

按[七维评审量表](../design/03-analysis-quality-rubric.md)，总分至少 24/35 且每项至少 3 分。模型执行与独立评审使用不同的 Claude Code 会话，均指定 `deepseek-flash`。独立会话读取脱敏的实际摘要、阶段报告和持久化事件索引，主控核对数据库、任务输出和计算口径。这是同一个模型的独立上下文评审，不代表独立专家意见。

模型请求经本次隔离验收客户端发出。客户端向模型转交引擎消息与工具契约，由项目执行工具调用，模型输出格式损坏时可请求它重新生成。该方式验证编排、工具、报告与落库，无法证明已有供应商 SDK 的认证有效。输入为本地历史数据，并非所有域都有覆盖。行情缺失、缺少知识注入、引用来源和错误响应按实际情况保留。只评估软件输出，样本中的价位均为核对一致性所用。

## 变更前样本

| 股票及历史截止日 | 持久化报告与事件 | 数据、引用、逻辑、风险、执行、合规、期限 | 裁定 |
|---|---|---|---|
| 600519，2026-11-09 | `600519_20261219_011805`，58 条事件，提交序号 21、39、50、60 | 4、2、3、4、4、5、3，共 25 分 | 引用低于 3 分，未通过 |
| 000001，2026-11-09 | `000001_20261219_013645`，62 条事件，提交序号 21、43、54、64 | 3、2、2、4、3、5、3，共 23 分 | 引用与逻辑均未达标 |

- 600519 的市场、短线资金和交易员报告分别有 7013、3830、4853 字符。计划中的部分进场区下限为 1364.21 或 1386.52，低于同时给出的 1392.05 风险线。收益风险比存在两种口径。均线偏离采用不同分母，影响可复核性。
- 000001 对应三份报告分别有 8265、3914、7614 字符。理想买价 11.07 和第三档买区下限 11.17 均低于风险线 11.20。交易员和汇总中对于一次跌破或连续两个收盘跌破的说明不一致。工作流虽为 `default-4stage`，本次两个辩论阶段沿用了关闭值，不能计为全阶段实测。
- 两份报告都选择了七个交易日，却同时出现了“2-6 周”的预测口径。引用数组仅列阶段报告名，未把关键数值定位到本地行情。独立评审指出链接和语料编号为空。主控复核后将实际缺项界定为本地数值缺少可复核来源。没有外部链接、没有注入知识时，不要求模型伪造网址、语料编号或经验记录。
- `app/services/analysis_events.py::load_events` 读回的序号与库中已保存事件按顺序一一对应，未见重复。实时事件不全量入库，持久化序号允许间隔。重放的是原有证据，重新生成的模型文本不保证逐字相同。

## 文档—代码对应表

| 观察 | 代码路径 | 检查 |
|---|---|---|
| 期限和风险条件冲突 | `app/engine/prompts/horizon.py`、`app/engine/agents/stage_3/debator_factory.py`、`app/engine/orchestrator/workflow/node_types.py` | [期限协议与测试](../投资期限贯通.md) |
| 名单和实际阶段不同 | `app/engine/orchestrator/pipeline.py::run_pipeline`、`app/services/reports_service.py::resolve_report_analysts` | [名单和报告的归属](../design/03-analysis-workflow.md) |
| 早期一次输入失败的 600519 | `app/engine/agents/stage_4/summary_agent.py`、`app/services/verification_service.py::extract_decision` | 该次另有报告编号，专门用于[审核与复盘演示](2026-12-19-verification-learning.md)，没有混入第二次的评分 |

## 600519 的一次不合格复测

报告 `600519_20261219_020139` 为 2026-11-09 截止、7 交易日的真实双分析师快速流程。数据库回读 38 个持久事件，序号与回放 API 服务一致，间隔对应不持久化的实时事件。独立评审依次给出 4、3、4、4、4、5、5，总分 29/35。**主控否决**。两份分析师正文是未执行的 DSML 计算请求，评审把请求中的数值当成了有依据的结论。只有交易员和汇总节点实际调用了提交工具。没有证据支撑两名分析师已得出观点，不能据此认可分析质量。保留该报告以复现问题，后续另取样验证。

| 核对点 | 实测与结论 |
| --- | --- |
| 来源和日期 | 真实预载行情截至 11 月 9 日，末行收盘 1444.99，编号 `[D2786453d]`。两份正文都没有引用。两个提供记录对应一个相同的原文快照，界面合并后显示「仅提供未引用」，不生成外链。[桌面截图](screenshots/report-600519-20261219-020139-proof.png) |
| 手机可读性 | 375 像素视口下页面本身无溢出，原来的指纹占 422 像素，超出 299 像素的资料区。改为可收缩网格和指纹换行后内层宽度为 299/299，只有行情表保留横向滚动。[改前](screenshots/proof-digest-before.png) / [改后](screenshots/report-600519-20261219-020139-proof-mobile.png) |
| 复核标准 | 应先排除伪调用、错误占位、没有实际结论的正文，再做七维评分。引用状态由真实输入和正文决定，不允许为通过评审而补填。 |

### 对上述失败的处理及复查

| 边界 | 代码 | 验证 |
| --- | --- | --- |
| 模型返回了未执行的调用文本 | `app/llm/runner.py::has_tool_markup`、`app/engine/orchestrator/invoker.py` | 不解释或运行标记，与空回复共用一次纠正机会，耗尽、截断及收敛返回无效正文时给出停止原因 `invalid_tool_markup` |
| 提交与消费 | `app/engine/orchestrator/workflow/submission.py`、`app/engine/agents/stage_4/summary_agent.py` | 含此类正文的提交被拒绝，历史无效输入归入失败项。[评审量表](../design/03-analysis-quality-rubric.md)把正文有效性列为评分前置检查 |
| 旧报告可读性 | `frontend/src/utils/analysisIntegrity.ts`、`ReportDetail.vue` 和 `TaskReportPanel.vue` | 同一旧记录的两个无效节点展示为未形成有效报告，原始数据保留。[桌面](screenshots/report-600519-20261219-020139-invalid.png)和[手机](screenshots/report-600519-20261219-020139-invalid-mobile.png)提示均列明市场和短线资金两项缺失，正文不再暴露伪调用 |

复查运行 `python -m pytest tests/llm/test_tool_markup.py tests/llm/test_runner_max_turns.py tests/engine/workflow tests/engine/test_engine_summary_agent.py tests/services/test_verification_service.py tests/engine/test_engine_signal_processing.py -m "not ai" -q`，374 项通过，2 项未选中。前端 `node --test tests/*.test.ts` 29 项通过，类型检查、ESLint 和生产构建通过。该结果仅说明代码路径及旧报告展示已修复，模型是否能交出可用的新报告需要独立复测。
