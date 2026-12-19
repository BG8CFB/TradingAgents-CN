# 报告事件与失败状态 v1.0

## 触发样本和范围

300750 的 2026-11-09 快速分析 `300750_20261219_040516` 出现短线资金报告失败。模型两次返回伪工具标记，分析师按既有约束保留失败说明，摘要也登记输入降级。原流程仍给失败说明发出 `report_ready`，过程页会误列成一份已完成的研报。实际有 44 个持久化事件，序号从 1 到 52，缺号为实时事件。旧记录保持不动。

## 契约

- `agent_end` 只表示智能体停止运行。报告可用性由报告事件独立表达。原提交、回放、摘要降级和结果接口兼容，原始失败说明留存用于追溯。
- 变更候选经现有摘要输入判别逻辑筛查。有效稿沿用 `report_ready` 字段和顺序。新增或变化的明确失败、工具控制标签和空白内容仅发 `report_failed`，携带原 `agent_key`、`phase`、`report_key`、`title` 和固定 `reason`（`invalid_report` 或 `empty_report`），不含原文。未选的节点和未变化的稿件不产生新事件。保持原来的持久化策略，不补号、不改写历史。两处发射点共用一套规则，禁止用占位充当成功提交。
- 过程页对同一报告键按序号接受最新事件。新失败和旧 `report_ready` 的明确整篇失败标记、伪工具调用和空白内容在实时报告区提示标题与“未形成有效报告”，不展示正文，不算有效报告。新成功覆盖同键失败，失败也覆盖同键旧成功。保留多轮正常辩论的最新视图和旧版提交标记。实时、断线回放与完整回放采用相同处理。只重置本任务状态。
- 不改工作流重试与评分规则，不给正常长篇中的风险提示误判失败，不在失败事件中传递异常堆栈。回滚前端和发射逻辑即可恢复旧行为，数据库无需迁移。

## 验收

用真实事件接收器检查存档与回放，覆盖正常、空、失败、伪调用、发生变更、无变化。用前端原生测试检查跨版本回放和时序，桌面与手机打开实际历史失败样本核实。

## 实现与验收对照

| 目标 | 代码 | 结果 |
| --- | --- | --- |
| 共用输入判定与事件发射 | `app/engine/report_integrity.py`、`agents/stage_4/summary_agent.py` | 保留旧摘要判别函数入口，风险提示开头的正常长报告通过。明确占位、空白和伪调用不能发报告成功事件 |
| 直接提交与差量发射 | `app/engine/orchestrator/workflow/submission.py`、`orchestrator/pipeline.py` | `tests/engine/test_report_event_integrity.py` 真实 EventSink 写入、批量持久化和查询，按键与内容去重，同一失败不重复返回正文 |
| 新旧回放 | `frontend/src/utils/analysisIntegrity.ts`、`stores/analysisProcess.ts`、`components/Analysis/LiveReportPanel.vue` | `frontend/tests/analysisIntegrity.test.ts` 检查乱序覆盖、失败恢复、更新与原有降级标记 |
| 原任务浏览器复核 | [桌面](../research/screenshots/process-failed.png)、[375 像素手机](../research/screenshots/process-failed-mobile.png) | 旧短线报告显示“未形成有效报告”和查看过程的路径。600519 的正常任务回放显示九个报告标签，未误报失败。两端页面宽度与视口一致 |

运行 `python -m pytest tests/engine/test_report_event_integrity.py tests/engine/test_engine_summary_agent.py tests/llm/test_tool_markup.py tests/test_events_enhanced.py tests/engine/workflow tests/engine/test_registry.py tests/engine/test_data_evidence.py tests/engine/test_tool_asof_isolation.py tests/engine/test_daily_evidence_stats.py tests/engine/test_tool_layer_states.py tests/engine/test_engine_stage_agents.py -m "not ai" -q` 后得到 521 passed、3 deselected。运行 `node --test tests/*.test.ts` 后 69 项通过，类型、ESLint、构建、Ruff 和四条导入约束通过。初次连续登录时触发 HTTP 429，保留原有限流并错开各次登录后，两端复核均返回 200，未见控制台错误。
