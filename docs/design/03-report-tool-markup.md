# 未执行工具请求与报告完整性 v1.1

## 依据

真实任务 `02640018-4306-42c7-b6ed-77627aea3683` 原始市场正文开头为 `<｜｜DSML｜｜ calls>`，带 calc_batch 的 invoke 与 parameter。市场节点没有正式提交，事件与前置条件见[质量复评](../research/2026-12-19-analysis-quality.md)。NFKC 规范化将两根全角竖线变成两根 ASCII 竖线，旧正则前缀只允许零或一根。工具标记未被识别，文本降级、旧报告页面和下载均需统一。

## 冻结契约

1. Python 沿用 `app.llm.runner.has_tool_markup(text) -> bool`，前端沿用 `analysisIntegrity.ts` 内部 hasToolMarkup。NFKC 后允许尖括号与可选的闭合斜杠、连续一个或多个竖线或无竖线、DSML 与控制词之间的原分隔，识别 calls、function_calls、invoke、parameter 等既有控制词以及截断前缀。包含完整标签的混合正文同样无效。完整普通标签、表格、比较式、单独 DSML 文字、其他前缀不报。只识别，不执行或解析参数。
2. 现有 Runner 有界纠正机制、submit_report 拒绝、报告事件分类和总结降级共同使用该判定。已落库的旧报告保留原始值。桌面和移动报告详情及任务报告面板显示包含失败模块的提示，原始工具文本不得作为分析正文或判断依据。历史 report_ready 回放按失败处理，新的正常正文可覆盖该状态。
3. Markdown、Word、PDF 共用导出路径，含标记的模块或摘要替成明确中文失败提示，保留其他有效正文与附录。标明整份报告存在不完整输入，不能把请求参数、内容片段或提取出的数字当作结果。原始事件接口保留诊断用途。
4. 验收覆盖原始错误样本、截断与全角、正常报告不变、后端真实提交与前端回放、三格式实测、网页重跑。

## 代码与实测

| 约束 | 代码路径 | 验收 |
|---|---|---|
| 解码与识别 | `app/utils/tool_markup.py`，`app/llm/runner.py` 继续提供旧导入和有界重试，`app/engine/report_integrity.py` 直接复用纯函数 | `tests/llm/test_tool_markup.py` 覆盖多分隔、全角英文、截断与合法近似文本 |
| 提交与降级 | `app/engine/orchestrator/workflow/submission.py::_submission_conflict`、`app/engine/agents/stage_4/summary_agent.py` | 直接正文、嵌套列表和 JSON 解码后的文本统一判定。固定失败说明与金额、均线核验共享降级路径 |
| 页面与旧回放 | `frontend/src/utils/analysisIntegrity.ts`、`views/Reports/ReportDetail.vue`、`components/Analysis/TaskReportPanel.vue` | `frontend/tests/analysisIntegrity.test.ts`、[桌面提示](../research/screenshots/report-markup-300750-20261219-111452-desktop.png)、[桌面模块](../research/screenshots/report-markup-300750-20261219-111452-desktop-notice.png)、[手机提示](../research/screenshots/report-markup-300750-20261219-111452-mobile.png)、[手机模块](../research/screenshots/report-markup-300750-20261219-111452-mobile-notice.png) |
| 下载和附录 | `app/utils/report_exporter.py`、`app/utils/report_evidence.py` | `tests/services/test_report_exporter.py` 发现标题恢复请求原文，旧版 1 失败、27 通过，改用模块名后通过 |

2026-12-19 对同一份 1,108 字符的市场原文和真实 submit_report 复核。修前识别 False，分类 valid，正式提交被接受，Markdown 保留 calc_batch。修后识别 True，分类 failed，提交拒绝，降级只报未执行，重新读取的原文不变。手机浏览器实际下载 Markdown 35,073 字节、Word 29,014 字节、PDF 221,542 字节。逐字比对 Markdown，解析文档 XML 和 PDF 全部 11 页，三者均保留 5 个编号、5 条完整指纹与 20 期窗口，均提示市场报告未完成，均无 DSML、calc_batch、calc_expression 或原请求的带宽参数。旧报告原值和旧事件仅供追溯，不能以旧 degraded=false 代替检查。

执行 `python -m pytest tests/engine/test_ma_review.py tests/engine/test_index_tool_routing.py tests/engine/test_preload_inject_and_payload.py tests/engine/test_comparable_evidence_windows.py tests/engine/test_tool_asof_isolation.py tests/engine/test_engine_builtin_loader.py tests/engine/workflow/test_quick_workflow_seed.py tests/engine/workflow/test_golden_equivalence.py tests/services/test_verification_workflow_selection.py tests/services/test_verification_isolation.py tests/services/test_verification_service.py tests/routers/test_verification_api.py tests/routers/test_workflows_api.py tests/engine/workflow/test_stage_selection.py tests/engine/workflow/test_new_workflow_by_spec_only.py tests/engine/workflow/test_loader_validator.py tests/engine/workflow/test_compiler_plan.py tests/engine/workflow/test_service_workflow_nodes.py tests/llm/test_runner_terminal_tool.py tests/engine/workflow/test_submission_e2e.py tests/engine/workflow/test_submission.py tests/llm/test_runner_max_turns.py tests/llm/test_tool_markup.py tests/engine/test_report_event_integrity.py tests/engine/test_block_trade_submission.py tests/llm/test_usage_recording_hooks.py tests/engine/test_daily_evidence_stats.py tests/services/test_report_exporter.py tests/services/test_report_evidence_export.py tests/services/test_report_rendering.py tests/test_events_enhanced.py -q -rs`，489 passed, 1 skipped, 30 warnings in 223.45s，跳过项为未配置 ARK_API_KEY 的模型测试。整理用例后复跑报告导出、工具标记、报告事件 36 passed in 13.64s。前端 `node --test tests/*.test.ts` 75 通过，type-check、ESLint、build 通过。ruff 通过，lint-imports 四条契约均满足。回滚时成组还原识别、提交、导出、展示及测试，无数据库改写。

复测使用同一证券、截止日和持有期，[第九份真实报告](../research/2026-12-19-analysis-quality.md#工具标记修正后的第九份报告)四次提交均成功，三份正文均可用，完整 38 条事件未见伪请求。复评仍发现两处日期错误，由时点校验单独处理。
