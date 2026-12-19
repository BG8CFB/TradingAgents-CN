# 价格与均线比较核验 v1.0

## 依据与范围

对照真实报告 300750_20261219_104955 两个段落和截至 2026-11-09 的数据库原始日线。60 个收盘价均数 313.2810，末收 248.64。以均线为分母时，收盘低于均线 20.6336%。以收盘为分母时，均线高于收盘 25.9978%。交易员写对了，市场报告两处把前一数值用于后一说法。独立评审发现分母问题，复算用未舍入的行情。摘要与报告必须支持返回修改，旧任务原样保留。

## 冻结契约

- `app/engine/orchestrator/ma_review.py::ma_comparison_issue(content, evidence=()) -> str` 只读纯函数。只核对同一标的同一截止日唯一有效日线证据。要求 tool_id=daily_quotes、ref 为 D 加八位十六进制、symbol、as_of，daily_stats 中 days 匹配、mean_close 与 price_change.end_close 有限且正、end_date 不晚于 as_of。重复相同证据允许，样本冲突、缺值、损坏不判断。只读取结构化字段，不解析摘录猜数。
- 识别明确的 MA5/10/20/60 与收盘或收盘价的“高于、低于、较…高/低、在…上方/下方”关系，可带原值、括号、空白、加粗与约数。仅当同句没有异源引用、其他标的、指数、非日线、预测、条件、历史日期干扰，且百分比至少两位小数、数值匹配相反分母并与正确口径有显著差异时，返回非空纠错提示，指明编号、分母以及两种正确表述。明确比较中方向颠倒且数值精确命中任一比例也要拒绝。其余返回空字符串。区间、阈值、仅写“距MA”、未知百分比、未支持的自然语言均放行，不做全文自动改写，不因两数四舍五入后不可区分而打回。
- 复用 `workflow/submission.py` 的逐文本叶子扫描，正式提交冲突时抛 SubmissionError 允许模型更正。最终降级文本仍冲突时返回固定的 MA_COMPARISON_FAILURE 占位，报告与总结发 report_failed，禁止写错文到黑板。保留大宗核验原文和路径。交易员与总结从分组 state 一次性收集有 daily_stats 的日线和既有大宗证据。提示词列出方向与分母的计算方法。
- 以真实报告原话正反例、混合来源、结构损坏、摘要 JSON 与降级、回放既有报告、重跑网页分析验收。不能将规则覆盖范围解释为报告其余数字全部正确。

## 代码与验收

| 职责 | 落点 | 实际检查 |
|---|---|---|
| 明确比较的上下文和分母 | `app/engine/orchestrator/ma_review.py` | `tests/engine/test_ma_review.py` 覆盖两处原句、正确反向句、结构损坏、重复、歧义、阈值、日期和条件等 |
| 预加载说明、提交、降级 | `agents.py::_format_daily_review_table`、`workflow/submission.py::_evidence_conflict`、`app/engine/agents/stage_4/summary_agent.py::_process_summary_result` | `tests/engine/test_report_event_integrity.py` 覆盖错误后更正只发一次就绪、嵌套 JSON 降级只发一次失败、错误内容不入库 |

首轮 50 项纯函数通过。主控追加负例后观察到 6 处误拦，包括“昨日”“未高于”、含其他主语和“以上”阈值。将主语和关系词之间限制为原值与排版标记，排除历史语义与阈值。2 项事件测试早期写成单个对象，按真实 daily_stats 列表结构更正。执行 `python -m pytest tests/engine/test_ma_review.py tests/engine/test_index_tool_routing.py tests/engine/test_preload_inject_and_payload.py tests/engine/test_comparable_evidence_windows.py tests/engine/test_tool_asof_isolation.py tests/engine/test_engine_builtin_loader.py tests/engine/workflow/test_quick_workflow_seed.py tests/engine/workflow/test_golden_equivalence.py tests/services/test_verification_workflow_selection.py tests/services/test_verification_isolation.py tests/services/test_verification_service.py tests/routers/test_verification_api.py tests/routers/test_workflows_api.py tests/engine/workflow/test_stage_selection.py tests/engine/workflow/test_new_workflow_by_spec_only.py tests/engine/workflow/test_loader_validator.py tests/engine/workflow/test_compiler_plan.py tests/engine/workflow/test_service_workflow_nodes.py tests/llm/test_runner_terminal_tool.py tests/engine/workflow/test_submission_e2e.py tests/engine/workflow/test_submission.py tests/llm/test_runner_max_turns.py tests/llm/test_tool_markup.py tests/engine/test_report_event_integrity.py tests/engine/test_block_trade_submission.py tests/llm/test_usage_recording_hooks.py tests/engine/test_daily_evidence_stats.py -q -rs`，436 passed, 30 warnings in 235.98s。改动文件 ruff 通过。

对验收库 2026-12-19 三只股票有日线统计的 17 份报告逐个检查分报告和总结 JSON，共 104 段。仅 `300750_20261219_104955` 市场正文中两句触发均线校验，原有大宗校验仍命中 `300750_20261219_072614` 短线正文。将前者两处数字在内存中改为 25.9978% 后通过。没有写回历史记录。

网页复跑 `300750_20261219_111452`，短线正文与交易员均明确以均线为分母。**整份报告不通过**，市场报告却只有双竖线工具标记与免责声明，旧识别规则漏报。单独处理报告完整性，不能用其他节点的正确比较替代该节点。回退本步时同步还原提示、核验、提交和总结降级逻辑，无数据迁移。
