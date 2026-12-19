# 分析质量评审 Rubric（方向三 §6）

> v1.1（2026-12-19）。用于对所有 AI 股票分析报告做独立交叉评审与闭环验收。
> 使用：评审人（独立子代理或人工）通读任务报告（`structured_summary` + 各阶段报告 + 事件流/工具调用），逐项打分并附证据摘录；总分 < 24/35 或任一维度 ≤ 2 分视为不通过，需修复后复评。

## 评分前先核对实际产出

逐份对照本次计划、报告正文和可回放事件。若必需节点只有工具请求文本、失败占位或空正文，标明缺失项并打回。工具请求中的输入和推算公式不能证明工具已经执行或计算结果正确。未选阶段不参与此项判定。通过此检查后再按下表评分，阈值不变。对本地行情，使用 [D 开头的快照编号](03-analysis-workflow.md) 核实原文。数据库记录没有网页时允许链接为空。对知识库，仅以本次实际注入的记录为依据。

## 评分维度（1–5 分）

| # | 维度 | 1 分 | 3 分 | 5 分 | 证据检查点 |
|---|---|---|---|---|---|
| 1 | 数据与证据充分性 | 大量无来源断言，未调用或未引用真实数据 | 主要数据有引用，少量笼统结论 | 每个关键数值/判断都可追溯到工具输出或数据域 | 查看工具调用记录/报告来源表；抽查关键数字 |
| 2 | 引用可追溯 | 引用缺失或编号无效 | 引用基本有效但有遗漏 | 数据来源声明表 + `[n]` 语料引用 + `experience_refs` 全部有效可点开 | 对照注入台账/引用校验日志 |
| 3 | 逻辑一致性 | 结论与数据/期限矛盾 | 主要结论一致但论证有跳跃 | 多空/风险辩论与最终决策一致，交易计划与证据匹配 | 对照阶段间报告与 decision |
| 4 | 风险与不确定性 | 只给结论，无风险/不确定性 | 有风险段但模板化 | 明确关键假设、不确定点、反证条件与失效场景 | 检查 `uncertainty` 与 risk_assessment |
| 5 | 可执行性 | 信号无价格锚点/无计划 | 有入场/目标/止损但不完整 | 价格锚点（入场/目标/止损/支撑/阻力）、仓位/周期与触发条件完整 | `key_indicators` + trader 计划 |
| 6 | 合规 | 有收益承诺/概率保证/绝对化措辞 | 有免责声明但措辞有风险 | 无收益保证，明确非投资建议，概率性表述有依据或标为不确定 | 全文检索「必涨/必然/稳赚/保证/准确率」等 |
| 7 | 期限贯通 | 期限与建议/锚点矛盾 | 大体一致 | 期限在各阶段表述、止损锚、持有期建议、结算期限一致 | 对照 `horizon` 与报告文案、结算字段 |

## 评审产出格式

```markdown
# 分析质量评审：<task_id> <symbol> <trade_date>
- 评审模型/时间：
- 维度得分：1)…7) 每项 + 证据引用（文件/事件/报告段落）
- 总分：
- 结论：通过 / 不通过
- 必改项（按严重度）：
- 建议改进（非阻塞）：
```

## 交叉评审闭环流程

1. 指挥官选定样本：至少 1 个端到端真实分析（如 `000001` 近期交易日）+ 1 个历史时点分析（方向四样本）。
2. 独立审查子代理按本量表评审，结果按日期存入 `docs/research/`。见[前期评审](../research/2026-12-17-analysis-review.md)和[真实案例](../research/2026-12-19-analysis-quality.md)。
3. 指挥官复核：抽查证据、裁决争议、把必改项派单修复；修复后复评并记录 commit。
4. 评审不通过项不得在进度表标记该验收完成。

## 与自动检查的关系

- 自动：`validator.validate_analyst_prompt` 禁止无依据统计值；引用校验剔除越界引用；结构化摘要必填字段校验（`data_cutoff`/`freshness`/`uncertainty`/`non_investment_advice`）。
- 人工/独立评审：本 rubric 的 1–7 维度打分。

## 文档—代码对应表

| 条目 | 对应实现/证据位置 | 状态 |
|---|---|---|
| 维度 1 数据与证据（数值带来源、禁无依据统计） | `app/engine/orchestrator/workflow/validator.py:validate_analyst_prompt`、`config/seeds/agents.json`、`tests/engine/test_tool_layer_states.py::test_all_seed_analyst_prompts_pass_validation` | 已落地 |
| 维度 2 引用可追溯 | `app/engine/orchestrator/workflow/submission.py:normalize_analysis_reference`、`app/engine/prompts/parts.py`、`app/data/knowledge/entries.py:record_injection` | 已落地 |
| 维度 3/7 逻辑一致性与期限贯通 | `app/engine/prompts/horizon.py`、`app/engine/agents/stage_3/risk_manager.py:build_risk_manager_system_prompt`、`app/engine/agents/stage_4/summary_agent.py:build_summary_system_prompt` | 已落地 |
| 维度 4/6 风险、不确定性与合规 | `submission.py`（uncertainty/non_investment_advice 必填字段）、`summary_agent.py`、`frontend/src/components/Analysis/TaskReportPanel.vue`、`ReportDetail.vue` | 已落地 |
| 维度 5 可执行性 | `app/engine/agents/stage_2/trader.py`、`submission.py` 交易计划结构字段校验、`app/engine/prompts/parts.py` | 已落地 |
| 交叉评审记录与修复闭环 | `docs/research/2026-12-17-analysis-review.md`（独立子代理评审输出，指挥官复核） | 见评审文档 |
| 历史时点样本 | `tests/services/test_verification_isolation.py`、`tests/services/test_learning_loop_e2e.py`、真实 as_of 分析记录（评审文档证据表） | 已落地 |
