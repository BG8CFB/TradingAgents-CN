# 提交后的会话结束时机 v1.0

## 原因

历史任务 `ff40652f-ecd6-4204-9691-9e59781c85a8` 的市场分析师在序号 26 已成功发布报告。随后模型又请求两次，序号 31 重复调用 submit_report，被正确拒绝。其余节点也会在提交后请求一次收尾回复。报告在第一次成功提交时已定稿，额外请求可能带来等待和重试。核对 `app/llm/runner.py`，同轮工具执行完成后一律返回循环，超过轮数时还可能请求一次无工具回答。

## 边界与功能

- `ToolDef` 增加最后一个可选布尔字段 `stop_on_success=False`，仅供本地调度判断，不加入外部模型参数或工具 JSON Schema。只有分析节点提交工具设置为真。普通工具、聊天、收件箱、子代理保持既有行为。
- 同轮工具仍按现有分区执行，按调用 ID 配对落完整结果块和事件。若有明确标记的工具成功，记录本轮消息和工具计数后结束循环，`stop_reason="terminal_tool"`。无须再向模型发送消息、排空消息队列或触发 max_turns 抢救。提交内容及字段仍从 SubmissionBox 取得，不能以确认文案代替正文。失败、非法参数或金额不一致不能结束循环，应允许修正。正常提交文案不再要求模型继续回复。不要按工具名称硬编码。
- Runner 内复用一个可真测的内部函数 `_terminal_tool_succeeded(tool_defs, tool_uses, result_blocks) -> bool`，工具定义序列及两列有序调用和实际 ToolResultBlock。若结果不对应调用 ID，不能将其他工具的结果计为成功。工具定义序列以本轮实际调度的定义为准。测试必须执行真实 `make_submit_report_tool` 和 Runner `_execute_partitioned`，不虚构模型客户端。网页另以真实 deepseek-flash 实跑，逐节点核查提交后没有后续 LLM 请求，失败仍有修正机会。
- 不改变模型提供方协议、报告事件结构、工具循环失败补救、未提交的普通文本回复或历史报告。回退代码即可，不迁移存储。

### 固定样本允许的唯一变化

在 `tests/engine/workflow/golden/baseline.json` 原五个场景中，只有 g5_submit_protocol 触发提交。只允许删除成功工具返回与该节点 agent_end 之间的 llm_request、llm_response，保留四组未提交路径的全部基线、所有阶段开始、报告事件、输出、决策和时序检查。按旧文件精确转换后用原测试比较，不从当前执行结果整体重建。

## 代码与验收

| 契约 | 落点 | 核对方式 |
|---|---|---|
| 默认继续、显式终止 | `app/llm/core/types.py::ToolDef`、`app/engine/orchestrator/workflow/submission.py::make_submit_report_tool` | 普通工具、失败可纠正、成功即定稿 |
| 先收齐同轮工具，再按实际分派的定义、位置和调用 ID 判断 | `app/llm/runner.py::_terminal_tool_succeeded` 和 `run_conversation` | `tests/llm/test_runner_terminal_tool.py` 执行真实提交与分区调度，包含失败提交与成功普通工具 ID 重号。仅按 ID 关联时实测 1 失败、7 通过，修正后全部通过 |
| 其余编排保持兼容 | `tests/engine/workflow/test_golden_equivalence.py` 与 `golden/baseline.json` | 旧基线独立转换后逐项相等。仅 g5 移除 16 对请求与应答。既有回放用于契约比较，另以网页获取真实事件 |

复跑 `python -m pytest tests/services/test_verification_workflow_selection.py tests/services/test_verification_isolation.py tests/services/test_verification_service.py tests/routers/test_verification_api.py tests/routers/test_workflows_api.py tests/engine/workflow/test_stage_selection.py tests/engine/workflow/test_quick_workflow_seed.py tests/engine/workflow/test_new_workflow_by_spec_only.py tests/engine/workflow/test_loader_validator.py tests/engine/workflow/test_golden_equivalence.py tests/engine/workflow/test_compiler_plan.py tests/engine/workflow/test_service_workflow_nodes.py tests/llm/test_runner_terminal_tool.py tests/engine/workflow/test_submission_e2e.py tests/engine/workflow/test_submission.py tests/llm/test_runner_max_turns.py tests/llm/test_tool_markup.py tests/engine/test_report_event_integrity.py tests/engine/test_block_trade_submission.py tests/llm/test_usage_recording_hooks.py -q -rs`，294 passed, 5 warnings in 140.48s。测试在 Miniconda 的 tradingagents 环境和独立开发库内执行。

两次均通过网页提交 300750、截至 2026-11-09、同一短线规格，使用隔离开发网关上的 Claude Code deepseek-flash。按任务与 agent_key 从 analysis_events 取成功提交后的 llm_request 序号。

| 报告 | 市场、短线资金、交易员、总结依次提交 | 各节点成功后又发出的请求 | 全任务请求 |
|---|---|---|---|
| 300750_20261219_100304 | 27、46、56、66 | 29 和 33、47、57、67 | 15 |
| 300750_20261219_104955 | 23、34、41、48 | 各为 0，紧接 24、35、42、49 结束 | 9 |

后次仍有两次 report_ready、两篇分析正文、交易员方案与结构化总结。两次也有分析师输入差异，仅比较提交后是否继续，不能外推总请求或费用降幅。回滚时将工具标志、调用循环、文案与对应固定样本一起还原，历史报告和事件不用迁移。

并发交互另验。提交后不应为收尾消费迟到消息。排队回执不能代表消息已注入，需把排队、实际送入模型和未送达分别呈现。上述四个节点的事件样本不含用户插话。

## 观望决策的提交约定 v1.2

切换推理模型后，300750 截至 2026-11-09 的报告 `300750_20261219_150521` 在交易员正文末尾写明 action 枚举中找不到“观望”，只以普通文本收尾。市场、短线和总结提交成功，交易员没有调用 submit_report。现有入口已经能把“观望”规范成“持有”，但给模型的工具描述只列“买入、持有、卖出”，与期限规则要求条件不满足时“观望”的表述没有对应起来。

修复范围限定在交易员与最终决策节点的提交契约、期限提示和回归。保留 action 三个规范值，明确正文“观望、等待、暂不交易”统一以 action="持有" 提交，最终信号为 Hold。无持仓观望不意味着拥有头寸，不虚填入场价、目标或止损。允许正文明确条件和重新评估触发点。已有真实持仓的继续持有沿用原语义。保留旧输入别名与现有结构化验证，不增加额外轮次或伪造工具成功事件。缺少提交仍按已有降级机制记录。验收检查工作流、直传和工具描述三条路径，网页同一标的和基准日重新提交四个节点。

| 约定 | 代码 | 验收 |
|---|---|---|
| 观望映射持有，区分空仓和已有持仓 | `app/engine/prompts/horizon.py` 与 `app/engine/orchestrator/workflow/submission.py` | `tests/engine/workflow/test_submission.py` 校验注册表、工具描述和真实提交 |
| 终态节点与普通裁决提示互不污染 | `app/engine/agents/generic_node.py`、`agents/debaters/generic.py` | `tests/engine/workflow/test_horizon_prompt.py` 检查终态与各角色 |
| 同标的同基准日再次提交 | [第十三份报告](../research/2026-12-19-analysis-quality.md#第十三份复核) | 4/4 回执成功，观察结论无虚构价位 |

主控执行 `python -m pytest tests/engine -m "not ai" -q`，1,279 通过、5 未选。全仓 Ruff 与四项导入约束通过。回退只需还原提示与提交描述，历史三值枚举不变。
