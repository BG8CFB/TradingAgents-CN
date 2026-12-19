# 设计：工作流模块化与可扩展性（方向六）

> 版本：v0.1（2026-12-17，设计先行，回填对应表）。
> 依据：`docs/任务目标.md` 方向六；`docs/research/2026-12-17-audit-engine-ui.md` §1、§3；`docs/research/2026-12-17-research-methodology.md` §4；既有设计 `docs/superpowers/specs/2026-09-14-workflow-generalization-design.md`、`2026-09-15-agent-free-orchestration-design.md`。

## 1. 目标

工作流由声明式规格（MongoDB `workflow_specs` 为运行时权威，`config/seeds/workflows.json` 仅初始注入）定义；核心编排器只做通用执行。新增一个完整工作流**只改规格/注册/配置**，不改 `spec.py/compiler.py/executor.py/validator.py`。现有 `default-4stage` 迁移后行为等价（golden 等价测试保持通过）。

## 2. 现状与缺口（来自审计）

已落地：spec 模型、store（缓存/降级/builtin/tombstone）、seeder、loader、validator、纯函数 compiler → `CompiledPlan`、executor 按计划遍历、registry 身份表、workflows API（CRUD/validate/validate-run/set-default）、前端管理页/编辑器/画布、N 方辩论端到端测试。
缺口：
1. 执行器物化硬编码：`_materialize_node` 仅 `trader`/`summary`；辩手/judge 仅内置 slug（`executor.py:42-87,101-175`）。
2. `ParallelBatchStage` 丢弃成员 `NodeRef.inputs`（`compiler.py:213-225`），不能表达 batch 内依赖。
3. 校验器禁止 phase1 分析师进入辩论组（`validator.py:230-240`）。
4. 摘要节点固定读取 4 个报告槽（`summary_agent.py:120-150`）。
5. 新工作流强制 `terminal` 写入者与 `summary_node`（`validator.py:253-277`）。
6. 无版本历史/回滚/克隆/启停独立 API、无试运行、无按工作流运行记录、无新增工作流开发者文档与扩展性测试。
7. `template_inputs` 丢失导致 required fail-fast 静默失效（已修复，e5fc5ac6）。
8. 筛选/预测验证/复盘学习未迁入工作流体系（已由 service 节点类型 + 三个种子工作流 `flow-screening` / `flow-verification` / `flow-review-learning` 及 `POST /api/workflows/{slug}/run` 补齐，见 §4）。

## 3. 规格契约 v2（冻结）

### 3.1 `NodeSpec` / `NodeRef`

- `NodeSpec` 保持 `slug/type/execution/memory/node_name/event_key/report_keys/terminal/tools_enabled`。
- `NodeRef` 新增 `disabled: bool = False`；`inputs` 对 `parallel_batch` 成员**生效**。
- `NodeType` 扩展点：保留 6 日内置类型（analyst/debater/judge/trader/summarizer/terminal）；新增类型通过 `app/engine/orchestrator/workflow/node_types.py` 注册表登记（`NodeTypeSpec(type, execution, materializer, schema_builder)`），`spec.py` 的枚举校验改为「内置 ∪ 注册表」，`submission.SUPPORTED_NODE_TYPES` 由注册表派生。
- `Execution`: `tool_loop` / `single_turn`，校验改为与节点类型默认执行一致但不强制互斥（由节点类型注册项声明）。

### 3.2 节点物化（agent-free）

- `executor` 不再按 slug if/else：按 `node.type` 查注册表 → `materializer(node, spec, deps, context)`；内置 9 节点由注册表条目实现，行为与现状字节等价。
- 通用智能体工厂（`generic_agent.py`）：任意 `agent_specs` 条目可被物化为单节点（`single`）或辩论成员（`debate`），按 `type` 选择提交 schema 与报告键；工具能力由 `tools_enabled` 控制。
- `parallel_batch` 支持成员 `inputs`：编译器按依赖拓扑排序（Kahn），无依赖成员并行，有依赖的在依赖完成后执行，输入取自阶段内已完成成员的报告快照。

### 3.3 阶段与终端

- 运行期可由用户在任意阶段设置 `enabled=false` 跳过（含原先 non-optional 的 trader/summary/analysts）；至少保留一个阶段；跳过阶段不产出报告，下游 `required_sources` 缺失由 `missing_policy` 占位降级（`validate-run` 只返回 warnings，不再阻断提交，2026-12-17）。

- `terminal` 对非分析类工作流可缺省：`TerminalSpec` 变为可选；无终端时结果 `decision` 为空并标记 `terminal=none`。
- `summary_node` 可缺省；摘要节点输入槽由 spec 声明（支持任意 `report_keys`），不再固定 4 键。
- 辩论 sides 允许任何节点（含 phase1 分析师），校验只要求 sides≥2、judge 必填且类型合法。

### 3.4 版本、克隆、启停、试运行、运行记录

- `WorkflowSpec` 增加 `revision: int = 1`；`workflow_revisions` 集合保存每次保存/新建的 spec 快照（`{slug, revision, spec, actor, created_at, note}`）；PUT 保存生成新 revision；支持 `GET /api/workflows/{slug}/revisions`、`POST /api/workflows/{slug}/rollback/{revision}`。
- `POST /api/workflows/{slug}/clone`（新版 slug），`POST /api/workflows/{slug}/enable`、`/disable`。
- `POST /api/workflows/{slug}/dry-run`：用编译校验 + 轻量执行（不建 analysis_task，不写正式结果/不产生结算；可使用 stub LLM 客户端与空 toolkit 或「仅编译」模式参数）返回事件序列/错误，不持久化正式运行记录。
- 运行记录：`GET /api/workflows/{slug}/runs` 聚合 `analysis_tasks`（`workflow_snapshot.workflow_slug`）的状态/起止时间/耗时/失败原因；扩展新流程执行表同理。

### 3.5 管理 API 与前端

| API | 状态 |
|---|---|
| `GET/POST /api/workflows`、`GET/PUT/DELETE /{slug}`、`POST /{slug}/default`、`POST /validate`、`POST /validate-run` | 已有 |
| `GET /{slug}/revisions`、`POST /{slug}/rollback/{revision}` | 新增 |
| `POST /{slug}/clone`、`POST /{slug}/enable`、`POST /{slug}/disable` | 新增 |
| `POST /{slug}/dry-run`、`GET /{slug}/runs` | 新增 |

前端 `/settings/workflows`：列表加启停/克隆/版本历史/回滚/干跑/运行记录入口；编辑器加试运行面板。

## 4. 新增工作流接入方式与示例

- 开发者文档：`docs/how-to-add-workflow.md`（规格字段说明、节点类型注册、示例一：两节点自定义分析流；示例二：非分析流程如「复盘生成」），并配可运行测试。
- 现有流程迁移：预测验证任务（方向四）、筛选（方向七）、复盘（方向五）以工作流定义/服务节点方式注册，不新增核心硬编码。
  - 通用 `service` 节点类型：`app/engine/orchestrator/workflow/service_nodes.py`（`register_service_handler` 注册确定性处理函数，不依赖 LLM）；内置处理函数在 `app/services/workflow_service_nodes.py`，只调用既有服务层公开方法。
  - 种子工作流：`flow-screening`（相关规格：`screening-run`；服务节点执行策略模板/条件 DSL 筛选）、`flow-verification`（`verification-score` → `verification-review`；分析阶段本身已由任务 `workflow_slug` + as_of 走 `default-4stage`）、`flow-review-learning`（`review-create` → `review-promote`）。规格位于 `config/seeds/workflows.json`（`spec.builtin=false`，DB 中作为预置只读种子管理）。
  - 执行入口：`POST /api/workflows/{slug}/run`（`app/routers/workflows.py::run_service_workflow_endpoint` → `app/services/workflow_runner_service.py::run_service_workflow`），只允许纯 service 流程；分析类工作流仍走分析任务入口。既有筛选/验证/复盘业务 API 保留表单化 UX，底层共用同一服务层方法。
- 扩展性验收测试：`tests/engine/workflow/test_new_workflow_by_spec_only.py` —— 仅以 JSON 规格 + 已注册节点类型（不改核心代码）创建一个新工作流并完整执行，断言事件/输出；`tests/engine/workflow/test_service_workflow_nodes.py` —— service 节点注册表、三个种子流程校验/编译、筛选流程实跑、复盘双节点串联实跑、runner 从 DB 加载执行。
- 内置不同深度分析流：种子 `quick-2stage`（市场技术 + 短线资金双分析师 → trader → summary，无辩论；`tests/engine/workflow/test_quick_workflow_seed.py` 校验/锚点/编译/dry-run）。内置种子 `builtin=true`；锚点校验 `validate_registry_anchor(require_complete=...)` 对 `default-4stage` 严格要求 9 节点全集、其他内置分析流只校验自身声明节点子集、纯 service 内置流跳过锚点（`validator.py::validate_or_raise`）。

## 5. 兼容与红线

- golden 等价：`tests/engine/workflow/test_golden_equivalence.py` 必须继续通过（事件序列/state 形状/reports 键集不漂移）。
- `horizon` 不进 spec/state（见 `docs/投资期限贯通.md` §8）。
- 内置工作流只读（PUT/DELETE 403）；内置由种子 hash 升级，用户版本不被覆盖；tombstone 不复活（现有 seeder 语义保持）。
- `template_inputs` 契约必须持久存在（e5fc5ac6）。

## 6. 验收与验证命令

```bash
# 容器内（宿主机无 conda）
docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 -e AGENT_CONFIG_DIR=/app/config_clean/_ \
  tradingagents-dev-backend sh -c 'cd /app && python -m pytest tests/engine/workflow tests/routers/test_workflows_api.py tests/routers/test_agents_api.py -q --timeout=120'
~/.local/bin/ruff check app/engine/orchestrator tests/engine/workflow
docker exec tradingagents-dev-backend sh -c 'cd /app && lint-imports'
```

## 7. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| template_inputs 契约保留 | `store._preserve_template_inputs`、`seeder._first_time_migrate_agents`、`loader.check_required_inputs` | 已落地（e5fc5ac6） |
| NodeType 注册表 / 节点物化去硬编码 | `workflow/node_types.py`（NodeTypeSpec L44、register_node_type L106）、`spec.py:27,42`、`submission.py:90`、`executor.py:75,121`、`app/engine/agents/generic_node.py` | 已落地（cae2f8d5） |
| batch 成员 inputs / DAG 拓扑 | `plan.py:49,58,71`、`compiler.py:129,296,310`、`executor.py:335`、`validator.py:127`、`inputs.py:152` | 已落地（cae2f8d5） |
| 分析师进辩论组 / 摘要槽位泛化 / 终端可选 | `validator.py:301,323`、`compiler.py:168`、`executor.py:461,584`、`debaters/generic.py`、`summary_agent.py:113,164,173`、`spec.py:244,274`、`plan.py:154` | 已落地（cae2f8d5） |
| 版本历史 / 回滚 / 克隆 / 启停 | `workflow/spec.py:275`（revision 字段）、`store.py::create_revision/list_revisions/rollback_revision/clone_workflow/set_enabled`、`routers/workflows.py` 对应路由处理函数、`frontend/src/api/workflows.ts:215-236`、测试 `tests/routers/test_workflows_api.py`、`tests/engine/workflow/test_store.py` | 已落地（70e4847c + 前端界面提交） |
| 试运行 / 运行记录 | `routers/workflows.py::dry_run_endpoint/list_runs_endpoint`、`app/services/workflow_run_service.py:102`、`frontend/src/api/workflows.ts` | 已落地（70e4847c + 前端界面提交） |
| 新增工作流文档与示例测试 | `docs/how-to-add-workflow.md`、`tests/engine/workflow/test_new_workflow_by_spec_only.py`（16 用例） | 已落地（cae2f8d5） |
| 内置快速分析流与 builtin 锚点一致性 | `config/seeds/workflows.json::quick-2stage`、`app/engine/orchestrator/workflow/validator.py::{validate_registry_anchor,validate_or_raise}`、`tests/engine/workflow/test_quick_workflow_seed.py`、`docs/how-to-add-workflow.md` 示例四 | 已落地 |
| 服务节点类型与流程迁移 | `workflow/service_nodes.py`（`register_node_type("service")`、`_materialize_service`）、`services/workflow_service_nodes.py`（5 个内置 handler）、`services/workflow_runner_service.py::run_service_workflow`、`routers/workflows.py::run_service_workflow_endpoint`、`config/seeds/workflows.json`（`flow-screening`/`flow-verification`/`flow-review-learning`）、`tests/engine/workflow/test_service_workflow_nodes.py`（6 用例） | 已落地 |
| 历史任务概览快照 | `app/services/analysis/tasks.py::_get_status_with_record/get_task_overview` 与 `reports.py::_save_analysis_result_web_style` | 优先任务顶层，其次 result 内快照。仅存报告时从已校验归属的报告恢复。 |

### 历史计划恢复（2026-12-18）

保存逻辑将冻结计划放入任务的 `result.workflow_snapshot`。此前概览只查顶层，前端会错误回退到编辑后的工作流。沿用既有响应字段 `task.workflow_snapshot`（对象或 null），读取时兼容两种位置，不重复写入大对象，无需迁移。按保存、读概览、仅留报告、再读概览的顺序核验，两个响应都须等于原始快照。运行 `python -m pytest tests/services/test_analysis_snapshot.py tests/integration/test_task_overview_api.py -q`。

### 执行计划展示（2026-12-18）

| 设计 | 代码位置 | 验收 |
|---|---|---|
| 冻结参数优先、旧节点短 ID 兼容 | `frontend/src/utils/taskPlan.ts` 的 resolveSelectedNodes、resolveStageOverrides、buildPlanRows，依据 `compiler.py::compile_workflow` | `node --test frontend/tests/taskPlan.test.ts` |
| 归档计划、过期请求隔离 | `frontend/src/components/Analysis/TaskDetailSidebar.vue` 的 workflowSlugParam、planRequestSeq 与 planRows | [375 像素归档快照](../research/screenshots/44-plan-375.png) |

优先读取快照的 spec 与 params，旧任务依次读取 selected_nodes、selected_analysts。冻结的是选择列表，动态池总数来自当前配置。历史已选成员退出池或无法加载池时仅显示去重后的已选人数。显式批排除 disabled，无选择时全选可用成员。兼容既有 API，无迁移。前端目录执行 npm run type-check 与 npm run build。

### 用已入库数据复验编排结构（2026-12-19）

运行栈显示行情预加载进入 `read_with_refresh` 后，在新事件循环中读库并等待外部行情，导致同一编排基线受上游服务影响。结构回归需要可重复的数据库输入。为此引入显式作用域，进入时抑制 `DataInterface.read` 的空读自动补数，退出时复原。仅读取这一项行为受作用域约束。手动同步、外部工具、显式刷新都不受影响。线上分析默认保持自动补数，旧接口与种子无需迁移。

| 设计 | 代码位置 | 验收 |
|---|---|---|
| 限于当前执行上下文，支持嵌套及异常还原 | `app/data/core/interface.py::database_reads_only`、`DataInterface.read` | `tests/data/test_database_reads_only.py` 真实空读、线程桥接、记录命中和异常恢复 |
| 结构用例使用真实 MongoDB 与当前事件循环 | `tests/engine/workflow/conftest.py::workflow_replay_db` | golden、horizon、按规格新增、阶段开关、结构化提交的显式 usefixtures 标记 |

执行 `python -m pytest tests/data/test_database_reads_only.py tests/engine/workflow -m "not ai" -q`，281 项通过。运行完整非 AI 组时，补数功能仍由 `tests/data/contract/test_auto_refresh.py` 独立验证。结构测试沿用既有的确定性模型回复，不作为真实模型运行的证明。

### 股票分析入口与业务流程分流（2026-12-19）

复现时验证页把 3 个业务流程与 2 个股票分析流程并列，批量请求虽携带工作流名称，拆分建单和实际执行都只复制了分析参数。选择快速流程可能执行默认流程。统一用节点类型判定，避免依赖种子名称。无需迁移库存规格，列表新增只读字段 `service_only`。停用、仅含业务节点的流程不能设为分析默认项或进入分析队列，管理页仍可检查和试运行。分析任务在入队前绑定具体 slug，执行时重新检查可用性，版本以实际编译的快照为准。

| 设计 | 代码位置 | 回归证据 |
| --- | --- | --- |
| 从规格派生入口类别 | `app/engine/orchestrator/workflow/{spec,validator,loader}.py` 中的 `WorkflowSpec.service_only` 和 `load_analysis_workflow`、`app/engine/orchestrator/pipeline.py` | `tests/routers/test_workflows_api.py` 三个业务流程均保留管理试运行，禁止设默认和分析预览 |
| 单股、批量、历史验证统一选用已启用的分析流程 | `app/routers/{workflows,analysis}.py` 的列表、预览和 `_bind_workflow`，`app/services/verification_service.py::create_task` | 服务流程在三类任务创建前都被拒绝 |
| 每只股票沿用批次工作流，独立持有参数 | `app/models/analysis.py::BatchAnalysisRequest.single_requests` 和批量创建、执行循环 | `tests/models/test_models_analysis.py` 校验 slug、股票与参数互不干扰 |
| 管理和选择页面分流 | `frontend/src/api/workflows.ts`、`components/Workflow/{WorkflowSelector,NodeSelectGrid}.vue`、`views/Settings/WorkflowManagement.vue`（均相对前端 src） | 预置列表在管理页可区分，历史验证选择器实测从 5 项收敛为 2 项 |

联合验收在 Miniconda 运行 `python -m pytest tests/models/test_models_analysis.py tests/routers/test_workflows_api.py tests/routers/test_verification_api.py tests/services/test_verification_service.py tests/engine/workflow`，418 项通过。前端实测见[预测验证设计](04-prediction-validation.md)的工作流预览一节。
