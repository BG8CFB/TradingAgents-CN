# 工作流未指定分析师时的默认选择 v1.0

## 复现与范围

在开发容器独立库调用 `VerificationService.create_task`，输入股票 300750、截止 2026-11-09、short、`workflow_slug=quick-2stage`，不传 selected_nodes。验证任务与关联分析任务均为 pending，参数写入短线期限池的五名分析师。对同一规格和参数编译时仅执行市场技术、短线资金两人。另一个只声明期限池外分析师的批阶段，会在交集为空时报错。管理页试运行也会因缺省值改用 phase1 默认集合而意外裁剪固定成员。页面 `VerificationWorkflow.vue::buildSelectedNodes` 已区分池和固定批阶段。

## 裁定

1. `app/engine/orchestrator/workflow/compiler.py` 新增纯函数 `default_batch_selection(spec: WorkflowSpec, pool: Sequence[str]) -> tuple[str, ...]`。仅有 pool 的并行批采用调用方的池，有显式批阶段则依规格顺序收集未 disabled 的 ref。混合规格池在前，显式在后，跳过空项并保序去重。无批阶段返回空元组。沿用现有单一列表和编译器对用户所选子集取交集的语义，不改拓扑与运行参数模型。
2. 验证创建先加载一次已启用的分析工作流，复用同一份 spec 计算快照。用户主动提交的非空 selected_nodes 优先，未指定才按上述规则生成。pool 使用期限默认集合。验证任务、关联任务参数和随后发起的分析一致。旧任务继续尊重已保存的名单，历史文档缺少名单时沿用原兜底。不改写已完成任务或模型选择，不向后推移数据截止日。
3. 工作流管理的 dry-run 未指定分析师时调用同一个函数，pool 仍为 phase1 默认集合。保留显式 selected_nodes 以及旧版 params.selected_analysts / params.selected_nodes；validate-run 的显式空选择与业务服务工作流不受影响。两类入口均不新增外部请求。
4. 真库创建短中长、固定、池内、显式子集和自定义固定批的工作流验证，核对关联任务和编译结果。覆盖管理页试运行及停用、业务工作流拒绝。由主控复验，原始历史记录免迁移。

### v1.1 无批次工作流兼容

只含单个交易员的自定义工作流没有并行分析阶段。纯函数对它返回空元组，但原分析执行器仍要求非空 selected_nodes，关联请求自动回到期限池。实库观察到快照空、关联请求为期限池，两份参数不一致。创建此类验证任务时，明确保存执行器所需的兼容名单，编译计划不得凭空增加批阶段。缺失或被禁用的固定成员不应被池中的同名成员重新开启。

## 实现与证据

| 约束 | 实现 | 真实检查 |
|---|---|---|
| 固定、池、混合 | `app/engine/orchestrator/workflow/compiler.py::default_batch_selection` | 固定短线两人、仅基本面、混合批、三种期限池、停用成员和显式子集，见 `tests/services/test_verification_workflow_selection.py` |
| 创建时解析 | `app/services/verification_service.py::create_task`、`_build_parameters_snapshot` | 同上，读取 verification_tasks 和 analysis_tasks 后对照规格编译。无批次时检查计划里没有并行阶段 |
| 管理页试运行 | `app/routers/workflows.py::_dry_run_params` | `tests/routers/test_workflows_api.py::test_dry_run_fixed_analysts_outside_default_pool` 通过 API 新建含三位分析师的自定义工作流，未指定名单时不再丢失基本面分析师。显式选两名仍为两名，单选基本面保留必需输入缺失提示 |

2026-12-19 使用 MongoDB 隔离库调用创建服务，未启动分析。快速规格的验证快照和关联任务从 5 人变为 market-analyst 与 short-term-capital-analyst，和编译计划一致。两轮均按返回的唯一 ID 清理当次创建的两条测试记录。新库初始化提示缺少旧视图（NamespaceNotFound），未影响两个集合的读写。未改用户现存的历史记录。

原实现下 6 个定向用例 4 个失败。修复后扩展至 205 项通过，另增单阶段案例。与[提交结束协议](03-submit-stop.md)联跑 `python -m pytest tests/services/test_verification_workflow_selection.py tests/services/test_verification_isolation.py tests/services/test_verification_service.py tests/routers/test_verification_api.py tests/routers/test_workflows_api.py tests/engine/workflow/test_stage_selection.py tests/engine/workflow/test_quick_workflow_seed.py tests/engine/workflow/test_new_workflow_by_spec_only.py tests/engine/workflow/test_loader_validator.py tests/engine/workflow/test_golden_equivalence.py tests/engine/workflow/test_compiler_plan.py tests/engine/workflow/test_service_workflow_nodes.py tests/llm/test_runner_terminal_tool.py tests/engine/workflow/test_submission_e2e.py tests/engine/workflow/test_submission.py tests/llm/test_runner_max_turns.py tests/llm/test_tool_markup.py tests/engine/test_report_event_integrity.py tests/engine/test_block_trade_submission.py tests/llm/test_usage_recording_hooks.py -q -rs`，结果 `294 passed, 5 warnings in 140.48s`。涉及的规范、路由、验证服务及回归在同一提交中，可整体撤回。保留全局单一列表的现有约定，混合配置中同一分析师可能在不同阶段各执行一次。
