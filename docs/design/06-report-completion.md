# 分析可交付内容与完成状态 v1.0

## 真实失败及目标

只选择市场技术分析师，关闭交易员和总结。任务 `e7a69554-929b-4844-978f-f25bac375250`、`5adacf91-7e9f-40c9-a534-1ed826aae114` 的 4 条持久事件分别是开始、模型请求、结束、report_failed。最后仅留“❌ 分析失败：拒绝非模型输出”，但报告与任务均已完成，决策为占位，结算为零条。此前发布成功条件只检查报告写入。第二次定位到验收客户端把通知项目也当作非文本操作。依据 [Codex SDK 项目类型](https://github.com/openai/codex/blob/main/sdk/typescript/src/items.ts) 和 [非交互事件说明](https://developers.openai.com/codex/noninteractive/)，隔离客户端区分日志通知、实际失败和工具操作，仍要求成功终态及真实用量。应用不能依赖某一路模型总能成功。

## 冻结契约

1. 普通分析、批量子任务和预测验证在取得保存权后使用同一判定，写报告前必须至少有一项真实内容。包括有效报告、非占位的有效总结或独立且有效的交易决策。未选的阶段不参与失败统计。单分析师无决策、部分节点失败但保留正文均可完成。历史无信号验证仍沿用 no_signal。不使用空摘要、仅含数据证据的字典、默认 Hold、工具控制标记或失败文本宣告成功。明确失败的终态文本不得再生成新交易方向。
2. 失败不写成功报告、成功引用、结算、评分队列或成功通知。按原执行者 run_id 绑定的同一条件更新，保留非空 workflow_snapshot 以便查看当时计划，保留事件。只公开固定失败原因“未生成有效分析内容”，不返回原始异常。取消或换代后旧执行者不能覆盖。预测验证及关联任务按既有规则收尾。
3. 任务页允许查失败事件和快照，无结果时不加载结果接口。历史成功数据不回写，旧失败占位仍可阅读并识别。优先非空旧顶层快照，空字典不能挡住有效嵌套快照。无快照的老任务只可从同归属、同任务的报告恢复，不能冒充当前流程。
4. 主控集成与双端核验，子任务分开负责判定、持久化条件与 UI。验收覆盖完整缺失、占位、仅证据、混合、真实无决策、文本与结构化决策、同 ID 不同执行者、取消及验证工作流。无生产迁移，回退还原发布条件和失败记录扩展，已保存的快照可供旧读法使用。

## 文档与代码对应表

| 契约 | 位置 | 验证依据 |
|---|---|---|
| 可发布内容 | `app/engine/report_integrity.py::has_analysis_output`、`runtime.py::_extract_final_signal`、`app/utils/tool_markup.py` | `tests/engine/test_analysis_output.py`、`test_report_event_integrity.py` 识别占位、控制标记与正常输出 |
| 失败终态 | `app/services/analysis/{executor,lifecycle,reports}.py`、`app/services/verification_service.py`、`analysis_tasks_repo.py::finish` | `take_workflow_snapshot` 与终态同一执行者条件写入，任务生命周期与验证测试确认不产生成功副作用 |
| 读取及回放 | `app/services/analysis/tasks.py::get_task_overview`、`frontend/src/views/Analysis/TaskDetail.vue`、`frontend/src/utils/{analysisIntegrity,taskResultAccess}.ts` | 快照归属、同一任务终态切换、失败说明及标签测试 |

## 验收

- 主控以独立真实 MongoDB、Redis 运行 `python -m pytest -m "not ai" -q --show-capture=no` 加本次提交的七个 Python 测试文件，104 项通过，2 项警告。报告、工作流、结算、验证相关扩展组 213 项通过，2 项警告，范围有交叠。前端 `node --test tests/*.test.ts` 147 项通过，类型、ESLint、构建、后端 Ruff 和四项依赖检查通过。
- 隔离开发库以真实模型客户端的 1 毫秒超时触发失败。000001，2026-11-09，任务 `9f2f8ed2-722b-4176-8860-51e76f5208e9` 留有启动、模型请求、结束、报告失败四条事件以及计划。无结果、报告、结算。1440 和 375 宽检查 [失败原因与快照](../research/screenshots/process-failure-mobile.png)、[失败节点](../research/screenshots/process-failure-mobile-events.png)，无浏览器错误或横向溢出。对照正常任务 `e3575083-5f58-4a35-89e0-ad2c049014e5`，单分析师、无交易决策，有效报告完成，11 条事件、0 结算。隔离时限不改变应用默认配置。
