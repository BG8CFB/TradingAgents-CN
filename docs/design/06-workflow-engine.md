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

### 管理页业务执行和记录 v1.2（2026-12-19）

筛选、验证复核、复盘业务流由已登录用户通过 `POST /api/workflows/{slug}/run` 触发。分析流程引导到对应单股应用。保留旧请求的 `service_params`，操作身份由服务端登录上下文给出。业务运行自创建起记录在独立集合 `workflow_service_runs`，不写入分析任务队列。返回值在原有 `reports/service_results/workflow_slug/spec_hash` 上增加 `run_id`，与运行记录的 `task_id` 对应。成功、失败及取消均可追踪，不持久化原始参数、正文或异常详情。业务运行记录沿用 `GET /api/workflows/{slug}/runs` 的分页、过滤和统计，普通用户只看本人，管理员可检查全部。列表项增加 `kind`（service 或 analysis）和 `spec_hash`。版本类型变化时保留同一 slug 的历史。

#### 运行一致性补充 v1.3

服务节点可能创建筛选记录、送审复盘或保存人工判定，执行异常时不能沿用模型节点的自动重试。注册项增加 `retry_on_failure`，保留原有默认值，服务节点显式关闭。执行中失败就结束该次运行，不保证回滚已经完成的上游写入，结果页和运行记录须能识别失败。为按工作流和用户查询历史建立非唯一索引。预览不写业务数据，页面在实际提交时携带详情返回的 `expected_spec_hash`，已变更时返回 409，要求重新打开流程。旧客户端未传版本号时仍按当前可用版本执行。

复核对照必须对应审核人在表单看到的证据。管理页先读取已评分任务，再以 `expected_task_updated_at` 绑定其版本。组合流程复用已显示的评分，过期或已有确认的记录不能由这次提交覆盖。只保存待复核判定，已有最终结论可在验证页显式编辑。管理员可操作可见范围内的验证任务，运行记录归属仍取当前登录人。复盘创建与晋升分别用 `payload`、`promotion` 传参，组合流程优先采用上游新生成的记录号。晋升只生成待审核知识，发布另行审核。

#### 编辑契约 v1.4

快速分析和三种业务种子均省略终端契约，页面从画布切换到表单时实际抛出空值读取异常。前端允许 `terminal` 缺省或为空，只为确有终端声明的规格显示终端编辑和缺失写入者提示。有效标记仍只属于裁决或终端类型。业务节点保持已注册的类型和执行方式。校验、保存与重开均以服务端规格为依据，不为旧工作流自动添加终端。

小屏画布沿用只读预览，编辑可在表单完成。375 像素实测浮动工具条遮住约一半工作区，缩略图与提示叠加，视图按钮被裁。窄屏将操作条放在画布外，隐藏只限桌面的编辑和小地图，保证缩放、平移和适应视图可用。桌面保留完整编辑，工作流的只读属性始终优先。验收时以真实浏览器复测 375 / 1440 宽及切换尺寸。

#### 执行异常和终态 v1.5

业务参数校验失败返回 422，已删除的引用返回 404，状态或版本冲突返回 409，执行异常返回 500。响应与记录不回显内部请求及详细异常。运行只允许从 running 转入一次终态，迟到的取消消息不得抹去先前的完成或失败时间。普通调用必须有用户归属才能列出个人记录和汇总。

工作流同步存储客户端按 UTC 写入，返回值可能没有时区。浏览器实测修订时间与同期运行的本地时间相差八小时。列表、详情、历史与运行记录输出有时区的 ISO 时间，无时区的工作流存储时间补 UTC，已有时区的时间保持原有偏移。前端同一函数转本地时区。无需改写数据库。

在 375 像素上，快速流程的 7 个画布元素和完整流程的 20 个元素都可缩放至无裁切，但全景图缩小后难以阅读。窄屏画布同时提供按实际规格生成的可展开阶段清单，默认展示每组成员。成员取自画布既有成员解析逻辑，保留自动池、辩论裁决和单节点的含义。清单只读，无额外请求和写入。

### v1.6 分析表单与异步校验的一致性

批量预览与请求正文必须读取同一份规范代码列表。旧表单删除标签时只更新预览，提交路径仍引用第二份数组。改为共用 `stockCodes`，请求中的 `symbols` 和兼容字段 `stock_codes` 来自同一个提交快照。异步预览在参数变化后立即失效，旧错误、旧计划和旧警告不能决定新参数的提交。接口短时不可用仍交由服务端提交校验。单股与批量页的用户偏好仅作为初始化默认值，优先于默认全选，不能覆盖本人在等待期间的手工选择，且须与当前工作流允许的节点取交集。保留手工清空、自动池、旧分析师标识兼容性与阶段记忆。无接口变更。

#### v1.6.1 标的规范与向导预填

实测静态路径中，`600519` 和 `600519.SH` 在去重后才做规范化，导致同股出现两次。旧验证器剔除任意非数字字符后把错误输入也变成标的。现在要求代码与市场标识整体匹配，接受原有六位代码、sh/sz/bj 前缀和交易所后缀，允许现有港美股格式校验但不新增其数据采集；有明确市场提示或交易所标识时不混用。批量输入单独保留原始文本，按首次出现的规范代码去重，校验和请求都从当前文本推导。保留无效行供改正，存在无效输入时不提交。新路由到达时预填一次，异步初始化结束不重复覆盖。确认时展示实际股票数量，确认期间若列表变化要求重新核对。

#### v1.6.2 分析记录的真实存储位置

真实界面提交的单股快照位于 `analysis_tasks.result.workflow_snapshot`。直接查 `workflow_snapshot.workflow_slug` 时漏掉了已完成任务。处理中、早期失败或取消的任务可能只存 `parameters.workflow_slug`。在隔离环境以 `check-rapid-1219` 查询，一条已完成、两条执行中的任务都未计入。

按顶层快照、结果中的快照、任务参数的顺序取第一个非空的流程标识。参数只能证明提交时选择的流程，不能当作实际编译版本。只有快照携带的规格指纹可以展示。缺失三者的存量任务不猜测归属。查询沿用原用户范围和分页，兼容旧状态 `processing/running` 和 `queued/pending`。在实际存储位置分别增加按流程和用户检索的非唯一索引，沿用已有顶层索引，无数据迁移。

#### v1.2 至 v1.6.2 文档—代码对应表

| 契约 | 实现 | 复验入口 |
|---|---|---|
| 预览、规格版本、身份 | `app/routers/workflows.py::_viewer_identity`、`run_service_workflow_endpoint`、`app/services/workflow_runner_service.py::run_service_workflow` | `tests/routers/test_workflows_api.py` 测旧版本、停用、异常和归属 |
| 服务节点不重试、复盘输入独立 | `app/engine/orchestrator/workflow/{node_types,service_nodes,executor}.py` 的 `retry_on_failure` 与 `_allows_retry`，`app/services/workflow_service_nodes.py` | `tests/engine/workflow/test_service_workflow_nodes.py` |
| 已显示评分与待复核状态 | `app/services/verification_service.py::_check_review_version`、`score_task`、`review_task` | `tests/services/test_verification_service.py` |
| 历史、终态、时间与索引 | `app/services/workflow_run_service.py::workflow_timestamp`、`mark_service_run_finished`、`list_workflow_runs`，`app/core/database.py` | `test_analysis_runs_include_persisted_result_and_precompile_requests`，`test_service_run_state_is_final_and_personal_history_is_scoped` |
| 新增、编辑与业务执行 | `frontend/src/views/Settings/{WorkflowManagement,WorkflowEditor}.vue`，`frontend/src/components/Workflow/` 下 `Canvas/CanvasStage.vue`、`ServiceRunDialog.vue`、`ServiceRunResults.vue`、`serviceRunParams.ts` 和 `RunsDrawer.vue` | `frontend/tests/serviceRunParams.test.ts` 和[操作记录](../research/2026-12-19-workflow-run.md) |
| 单股与批量的分析师、阶段和表单一致性 | `frontend/src/composables/useAnalysisWorkflow.ts`、`components/Workflow/WorkflowSelector.vue`、`views/Analysis/{SingleAnalysis,BatchAnalysis}.vue`、`utils/stockValidator.ts` | `frontend/tests/stockValidator.test.ts`，浏览器核对确认页和实际请求 |

验证命令与截图见[联合回归](../research/2026-12-19-workflow-run.md)。撤回时还原相应代码即可。已有 `workflow_service_runs` 和新增只读查询索引可以保留，旧程序不会使用它们。

### 运行表单只识别实际执行的阶段

复盘流克隆后删除创建阶段时，画布会保留可供重新编排的节点定义。运行表单若扫描全部定义，仍会隐藏已有记录编号，导致 `app/services/workflow_service_nodes.py` 的晋升节点收不到 record_id。保留节点库，按实际 stages 引用顺序和编译规则确定可执行的服务节点。未引用节点不触发多余输入或模式，缺有效服务阶段提示不可运行。纯晋升必须提交已有记录编号，先创建再晋升仍由上一步传递。兼顾纯评分、纯复核及普通筛选。已保存规格不改写。分析和业务使用不同的运行上下文，允许保留闲置定义，禁止同时启用两类阶段。业务节点需要单节点阶段。未通过验证的旧规格可以查看，须修改后再运行。

| 规则 | 文件与位置 | 验收 |
|---|---|---|
| 阶段顺序、重复及未使用定义 | `frontend/src/components/Workflow/serviceRunParams.ts` 的服务节点提取逻辑，`ServiceRunDialog.vue` 的 init | `cd frontend` 后 `node --test tests/serviceRunParams.test.ts`、类型与构建 |
| 删除创建后仅执行晋升 | 同表单 record_id 与参数组装，`app/services/workflow_service_nodes.py` 接收 | 桌面和手机核对改变阶段后的输入及真实执行记录 |

回退本次提交不需要迁移，回退后需手工去除规格中的闲置节点才能避免旧表单判错。

### 执行和预览共同约束

| 约束 | 实现 | 验收 |
|---|---|---|
| 入口仅取启用阶段，禁用项保留引用检查 | `app/engine/orchestrator/workflow/spec.py` 的 `service_only` 和 `validator.py` | `tests/engine/workflow/test_service_workflow_nodes.py` 涵盖混合、禁用、未使用的分析定义及仅有空批次等边界 |
| 复核修改任务版本，复核后不能再次评分或复核 | `app/services/workflow_runner_service.py::planned_service_slugs` 同时接入 `app/routers/workflows.py` 的试运行和正式入口 | `tests/routers/test_workflows_api.py` 先复现预览有效但无法执行，现已拒绝且不写半次操作。已删除返回 404，旧规格无效返回 422 |
| 评分只接受可判定方向 | `app/services/workflow_service_nodes.py` 与前端参数校验 | 已分析但缺方向的任务，网页不生成可执行预览。直接请求返回明确 422，保留失败审计，原验证记录不变。其他入参错误不回显请求 |
| 旧标识含空白时绑定本次创建的复盘 | `review_promote_handler`、`ServiceRunResults.vue` 和表单按处理器注册名识别，接口返回键仍按旧规格 | 原用例把外部编号当作来源，先复现找不到记录，修正后正确关联新草稿 |

仅在隔离开发库克隆 `flow-review-learning`，去掉创建阶段，保留两个节点定义。按[桌面](../research/screenshots/workflow-standalone-desktop-result.png)和[手机](../research/screenshots/workflow-standalone-mobile-result.png)各运行一次，业务入参均只有 `record_id`。两条运行记录只关联同一知识条目，状态为 `pending_review`，草稿未自动审核。仅评分副本以真实无信号分析试验，两端[阻止执行](../research/screenshots/workflow-standalone-score-mobile-signal.png)，后台计数为零。

主控复跑 `python -m pytest tests/engine/workflow tests/routers/test_workflows_api.py tests/services/test_verification_workflow_selection.py tests/lint/test_router_conventions.py -m "not ai"` 共 413 项通过。前端 `node --test tests/*.test.ts` 共 160 项通过，类型、ESLint、构建与后端 Ruff、导入契约通过。本次不改变知识审核或自动发布策略。回退时一起还原前端表单和后端规则。
