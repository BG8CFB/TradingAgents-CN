# 批量计算的逐项状态 v1.0

## 现场

[真实 MACD 案例](03-macd-evidence.md)的第 30 个事件有成功项，也有 `[DEA_1027] 错误：样本不足（8 个 < window=9）`。旧批算按行加编号后，runner 只在字符串开头检查错误，整批会得到与全部成功相同的标记。模型和回放都可能错过样本不足。该问题仍适用于均线等其他批量任务。

## 冻结契约

- 保持 `calc_batch(tasks)` 的字符串返回和每行原有内容、编号、顺序。计算层在添加编号前确定错误。任务校验失败、单项抛错和单函数的明确错误均计失败；不得按任意工具输出中的中文关键词猜测。非法整批沿用失败行为。
- 内部在工具输出附带失败数量和总数；保留原字符串兼容，可采用轻量带元数据的字符串类型。注册表、直接调用、预算截断、同轮并发、模型消息和实时/持久事件只认同一判定。供模型的混合结果以简短说明标注只修正失败项，不自动重跑整批。保留各项成功结果和明确错误。OpenAI 兼容消息只传正文，Anthropic 仅全败置错误位，均不扩充供应商协议字段。
- `tool_result` 的 `is_error` 维持兼容。仅混合批添加 `partial: true`，`is_error: false`；全败为 `is_error: true`。批量结果可以附 `failed_count`、`total_count`，均为非负整数。部分失败不等同于终态工具成功。历史事件不反推，旧数据照原状态展示。
- UI 同步处理实时、回放、结果先于调用到达的场景。混合状态显示“部分失败”，可用时显示失败数和总数，能展开原文。其他工具不改状态。测试含同轮多个工具、成功/混合/全败三态、直传与注册表、预算、两个协议及桌面/手机浏览器。

## 文档与代码对应

| 行为 | 位置 | 核验 |
|---|---|---|
| 单项判定、保留编号和逐项原文 | `app/engine/tools/builtin/calc.py` 的 `_calc_batch_item`、`calc_batch`，`app/llm/core/types.py` 的 `BatchToolResult` | `tests/engine/test_engine_builtin_calc.py`，非法批次、单项参数、数学定义、错误文字出现在编号 |
| 直接执行、注册表与双协议消息一致 | `app/llm/tools/registry.py` 的 `execute_tool_handler`、`app/llm/runner.py` 的 `_tool_result_status`、`_tool_result_block` | `tests/llm/test_calc_batch_status.py`、`test_runner_terminal_tool.py`，事件预览 8,000 字符，模型保留完整结果，不强制重试 |
| 实时与回放按工具调用编号配对，冲突以全败优先 | `frontend/src/components/Analysis/ChatTimeline/buildChatMessages.ts`、`frontend/src/stores/chatProcess.ts` | `frontend/tests/agentMessages.test.ts` 的 14 个用例，覆盖结果先到、旧数据、同名并发 |
| 组和单项均可键盘展开，显示失败项数 | 同目录 `ChatTimeline.vue`、`ToolMessage.vue` | [实时收到第 10 个事件](../research/screenshots/process-partial-live-desktop.png)、[桌面回放](../research/screenshots/process-partial-replay-desktop.png)、[手机回放](../research/screenshots/process-partial-replay-mobile.png) |

主控在隔离库运行 `python -m pytest tests/engine/test_engine_builtin_calc.py tests/llm/test_calc_batch_status.py tests/llm/test_runner_terminal_tool.py tests/llm/test_result_budget.py tests/llm/test_tool_message_ordering.py tests/llm/test_concurrency.py tests/llm/test_pairing.py tests/engine/test_macd_evidence.py -m "not ai" -q`，107 通过、1 未选。前端 137 通过，类型检查、ESLint、构建通过。浏览器先收到 WebSocket 混合状态，再在任务完成后从持久事件重读，分别在 1440、375 像素核对 1/2、SMA(5) 11.8400、EMA 窗口不足 9 项、展开和收起，检查页面及按钮宽度，无控制台错误。最初选择器假定工具把均值写成中文，现场依据为 `SMA(5)`，复验按实际数值、任务编号和错误原文。参见[单分析师复核与独立核算](../research/2026-12-19-analysis-quality.md#两次单节点失败与实际短样本复核)。回滚兼容旧事件，独立问答历史仍按原契约保存正文。
