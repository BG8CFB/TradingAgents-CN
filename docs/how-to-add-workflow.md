# 新增工作流开发指南（规格 / 注册表扩展）

本文说明如何**只通过规格与注册表**新增一个完整工作流，不改核心编排代码（`spec.py` / `compiler.py` / `executor.py` / `validator.py`）。对应设计契约见 `docs/design/06-workflow-engine.md` §3–§5 与 §7 的 v1.2–v1.6.1 条目。

**先区分两类流程**：`WorkflowSpec.service_only` 由节点类型派生，列表接口原样返回；纯 `service` 流程不能设为分析默认项或进入分析任务队列，只能通过业务运行入口执行；含 LLM 节点的分析流程走分析任务入口。两类流程的模型与运行记录见 §5–§7。

## 1. 权威载体

| 数据 | 运行时权威 | 初始注入 | 说明 |
|---|---|---|---|
| 工作流规格 | MongoDB `workflow_specs`（`_id` = slug，`spec` = WorkflowSpec dump） | `config/seeds/workflows.json` | 内置工作流 `builtin=true` 只读；种子 hash 变化升级，用户修改不覆盖 |
| 智能体定义 | MongoDB `agent_specs`（`_id` = slug，`spec` = `{slug, name, roleDefinition, template_inputs, ...}`） | `config/seeds/agents.json` | 任意节点类型（含自定义辩手 / judge / 单节点 / 分析师）都从这里读取 |
| 节点类型 | 进程内注册表 `app/engine/orchestrator/workflow/node_types.py` | 内置 6 类型自动注册；`service` 由 `service_nodes.py` 注册 | 新增类型用 `register_node_type(...)` 登记（进程启动时执行） |

新增工作流的最短路径：写一份 WorkflowSpec JSON →（如需新智能体）在 `agent_specs` 入库 → 调 `POST /api/workflows` 或代码里 `store.save_workflow_spec(...)`；分析流程在任务配置里传 `workflow_slug`，纯 service 流程调 `POST /api/workflows/{slug}/run`（§5）。写接口需管理员并有 `slug` 格式约束：`^[a-z0-9][a-z0-9_-]{0,63}$`。

## 2. WorkflowSpec JSON 字段

```jsonc
{
  "version": 1,
  "slug": "my-flow",              // 全局唯一
  "name": "我的工作流",
  "description": "",
  "enabled": true,
  "builtin": false,               // 自定义工作流恒 false（API 强制）
  "terminal": {                   // 可选：非分析类工作流可省略整个字段
    "decision_field": "my_decision",       // 声明 terminal 时必填
    "signal_fallback": ["my_decision"],    // 可选：出口文本探取链（点路径）
    "summary_node": "summary"              // 可选：可省略
  },
  "nodes": [ /* NodeSpec[]，库层节点定义 */ ],
  "stages": [ /* 有序阶段列表，执行顺序 = 列表顺序 */ ]
}
```

### 2.1 `NodeSpec`

| 字段 | 必填 | 说明 |
|---|---|---|
| `slug` | 是 | 节点唯一标识；引用 `agent_specs` 条目时须与条目 slug 一致 |
| `type` | 是 | 节点类型：内置 `analyst/debater/judge/trader/summarizer/terminal/service` 或注册表自定义类型（`service` 见 §5 示例三） |
| `execution` | 否 | `tool_loop` / `single_turn`；缺省取节点类型注册项默认执行语义 |
| `memory` | 否 | `bull/bear/invest_judge/trader/risk_manager` 之一（记忆槽） |
| `node_name` | 是 | 旧英文执行节点名（进度 / 计时 / 事件显示锚点） |
| `event_key` | 是 | 事件流 `agent_key` |
| `report_keys` | 否 | 本节点报告键全集（首个为主报告键；黑板 `reports` 写入键） |
| `terminal` | 否 | `true` = 终端节点，写 `workflow.terminal.decision_field`；只允许 `judge`/`terminal` 类型 |
| `tools_enabled` | 否 | `null`=按类型默认（analyst 开、其余关）；`false`=仅保留 `submit_report`；`true`=装配该智能体可调用工具 |
| `builtin` | 否 | 内置标记（自定义节点写 `false`） |

`analyst`（内置强制 `tool_loop`）、`debater`（内置强制 `single_turn`）的执行语义由注册项 `enforce_execution` 声明；自定义类型默认不强制互斥。

### 2.2 阶段（`stages[]`）

三类阶段（`mode` 判别）：

**`parallel_batch` — 并行批（分析师段）**

```json
{
  "id": "analysts", "optional": false, "event_phase": "analysts",
  "mode": "parallel_batch",
  "nodes": [
    {"ref": "market-analyst"},
    {"ref": "short-term-capital-analyst", "inputs": {"analyst_reports": ["market_report"]}},
    {"ref": "disabled-node", "disabled": true}
  ],
  "pool": null,
  "concurrency": 5
}
```

- `nodes` 与 `pool` 二选一；`pool: "phase1_analysts"` 为动态池（由任务 `selected_nodes` 选择）。
- 成员 `NodeRef.inputs` 生效：编译器按成员输入依赖（连线键命中其他成员 `report_keys`）做稳定 Kahn 拓扑；无依赖成员保持并行，有依赖成员等待上游波次完成后注入上游报告（`resolve_inputs` 解析后传入分析师首轮会话）。循环依赖（含自引用）在保存校验与编译期均报错。
- `NodeRef.disabled: true`：成员在编译期跳过、不产出报告。

**`debate` — 公平辩论组**

```json
{
  "id": "debate", "optional": true, "event_phase": "debate",
  "mode": "debate",
  "state_key": "my_debate_state",
  "sides": ["debater-a", "debater-b"],
  "rounds": 1,
  "judge": "my-judge",
  "report_view": "generic",
  "inputs": {"analyst_reports": ["my_report"]}
}
```

- `sides` ≥ 2，成员可为 `nodes` 库任意节点，也可直接引用 phase1 分析师池 slug（如 `market-analyst`，此时走通用辩手执行器，报告键取该分析师身份的报告键）。
- `judge` 必填且类型必须为 `judge`/`terminal`（不能同时是辩手）。`rounds` 为附加轮数，总发言轮次 = `rounds + 1`；同轮各方并行 + barrier，上下文只读完整历史轮（公平性）。
- `report_view`：`investment` / `risk`（内置视图）或 `generic`（按 `sides` 的 `node_name` 物化分节标题）。
- `inputs` 为组公共输入（全体辩手与 judge 共用同一份阶段开始快照）。

**`single` — 单节点阶段**

```json
{
  "id": "trader", "optional": false, "event_phase": "trader",
  "mode": "single",
  "node": "trader",
  "inputs": {"analyst_reports": ["my_report"], "judge_decision": "my_debate_state.judge_decision"},
  "disabled": false
}
```

- `disabled: true`：阶段在编译期跳过（下游引用其产出键缺键容忍）。
- 节点可为任意注册类型 / 任意 `agent_specs` 条目：`analyst` 类型复用分析师工具装配与 `run_analyst`；其余类型走通用节点执行器（读取 `roleDefinition`、渲染输入槽、`submit_report` 提交并写回 `report_keys`）。

### 2.3 输入连线（`inputs`）

槽名 → 连线值，支持三种形态：

| 连线值 | 语义 |
|---|---|
| `"report_key"` | 单报告键 → 该报告正文（`reports` 黑板优先、顶层同名键回退） |
| `"state_key.field.leaf"` | 点路径 → 标量/嵌套值 |
| `["report_a", "report_b"]` | 报告键集合 → `{key: content}`（缺键整段省略） |
| `"all_upstream"` | 全部黑板报告（仅自定义工作流；内置工作流禁用） |

校验规则：连线键必须由**拓扑序在前的阶段**（或同批已完成依赖成员）产出；`template_inputs.required_sources` 在编译期 fail-fast（裁掉必需上游即拒绝任务）。

## 3. 节点类型注册表扩展点

模块：`app/engine/orchestrator/workflow/node_types.py`

```python
from app.engine.orchestrator.workflow.node_types import (
    NodeTypeSpec, SubmissionSchema, register_node_type, unregister_node_type,
)
from app.engine.orchestrator.workflow.spec import Execution

register_node_type(
    "risk_reviewer",
    execution=Execution.SINGLE_TURN,
    # 可选：自定义 submit_report 参数 schema + 校验（不传 = 仅 content 参数）
    schema_builder=lambda: SubmissionSchema(
        properties={"verdict": {"type": "string"}, "score": {"type": "number"}},
        required=("verdict",),
        description_extra="，并填写 verdict/score",
        validator=lambda fields: {"verdict": str(fields.get("verdict", "")),
                                  "score": float(fields.get("score", 0))},
    ),
    # 可选：自定义物化器；不传则按 agent_specs 通用执行器物化（agent_free=True）
    materializer=None,
    enforce_execution=False,  # True = NodeSpec.execution 必须等于 execution
    allow_no_terminal=True,   # False = 出现在未声明 terminal 的工作流中即报错
    agent_free=True,          # 无 materializer 时是否允许通用执行器物化
)
```

- `register_node_type` 支持两种调用：`register_node_type(NodeTypeSpec(...))` 或 `register_node_type("name", ...)`；同名覆盖。
- 注册后：`spec.NodeType` 自动接受该类型（未登记类型仍被拒绝）；`submission.SUPPORTED_NODE_TYPES` 同步刷新；`build_params_schema(type)` 返回 `content` + 自定义属性；`validate_submission` 调用自定义 `validator`（抛 `SubmissionError` 会作为工具错误回传模型重试）。
- 自定义 `materializer` 签名：`(node: PlannedNode, deps: PipelineDeps, context: NodeMaterializeContext) -> async node_fn(state) -> dict`。`context.role` 为 `single` / `debate_side` / `debate_judge`，`context.group` 为 `DebateGroup | None`，`context.phase` / `context.terminal_field` 等由 executor 注入。
- 测试中注册的自定义类型请用 `unregister_node_type("name")` 清理，避免污染后续用例。

### 3.1 通用智能体节点（`agent_specs` 直接复用）

`type` 为 `analyst/debater/judge/trader/summarizer/terminal` 或 `agent_free=True` 的自定义类型时，无需写任何 Python 代码：

1. 在 `agent_specs` 写入条目：`{"slug", "name", "roleDefinition", "template_inputs": [{"slot": "...", "required": false, "missing_policy": "..."}], "skills": [...], "mcp_tools": [...]}`。
2. `roleDefinition` 中可写 `{{inputs.槽名}}` 占位符（按 `template_inputs` 契约渲染）；未写占位符时，工作流声明的全部输入槽会作为 `<input name="槽名">` 上游输入消息注入。
3. `submit_report` 参数 schema 由 `node.type` 决定；提交失败走 `final_text` 降级；结果写入节点 `report_keys` 并触发 `report_ready` 事件。
4. `tools_enabled`：`null` 分析师开/其余关；`false` 禁全部工具（仅 `submit_report`）；`true` 按 `skills`/`mcp_tools` 装配可调用工具（外加确定性计算工具）。

## 4. 终端与摘要

- **terminal 可选**：`WorkflowSpec.terminal` 可整体省略。无 terminal 时执行器正常产出，`CompiledPlan.snapshot()` 的 `terminal` 为 `null`、`terminal_mode` 为 `"none"`，导出状态带 `terminal_mode: "none"`。声明 `terminal` 时必须有 `decision_field` 且存在 `terminal: true` 的节点写入它。
- **summary_node 可选**：声明 terminal 时可省略 `summary_node`；写了就必须命中 `nodes` 库。
- **摘要节点泛化**：内置 `summary` 节点从 `state["_stage_inputs"]` 收集全部输入槽：
  - 任意「值全为字符串的 dict」槽并入报告集合（核心四键 `market_report/news_report/fundamentals_report/sentiment_report` 仍映射到原标签位，其余进入 `<other_reports>`）；
  - 字符串标量槽进入 `<extra_inputs>`；
  - 辩论 state 槽（含 `rounds`/`judge_decision`/`history`）派生成历史文本；
  - 既有 `analyst_reports` + `trader_plan` + `final_decision` + `risk_debate_history` 四槽行为逐字兼容。

## 5. 示例

### 示例一：两节点自定义分析流

```json
{
  "version": 1,
  "slug": "quick-analysis",
  "name": "快速双节点分析",
  "builtin": false,
  "terminal": {
    "decision_field": "quick_decision",
    "signal_fallback": ["quick_decision", "quick_debate_state.judge_decision"]
  },
  "nodes": [
    {"slug": "quick-analyst", "type": "analyst", "execution": "tool_loop",
     "node_name": "Quick Analyst", "event_key": "quick_analyst",
     "report_keys": ["quick_analysis_report"], "builtin": false},
    {"slug": "quick-bull", "type": "debater", "execution": "single_turn",
     "node_name": "Quick Bull", "event_key": "quick_bull",
     "report_keys": ["quick_bull_report"], "builtin": false},
    {"slug": "quick-bear", "type": "debater", "execution": "single_turn",
     "node_name": "Quick Bear", "event_key": "quick_bear",
     "report_keys": ["quick_bear_report"], "builtin": false},
    {"slug": "quick-judge", "type": "judge", "execution": "single_turn",
     "node_name": "Quick Judge", "event_key": "quick_judge",
     "report_keys": ["quick_judge_report"], "terminal": true, "builtin": false}
  ],
  "stages": [
    {"id": "analysis", "event_phase": "analysis", "mode": "single",
     "node": "quick-analyst", "inputs": {}},
    {"id": "debate", "event_phase": "debate", "mode": "debate",
     "state_key": "quick_debate_state",
     "sides": ["quick-bull", "quick-bear"], "rounds": 1,
     "judge": "quick-judge", "report_view": "generic",
     "inputs": {"analyst_reports": ["quick_analysis_report"]}}
  ]
}
```

对应 `agent_specs`（写库后生效，`/api/agent-configs/2` 或直接插入）：

```python
entries = [
    {"slug": "quick-analyst", "name": "快速分析师", "roleDefinition": "你是快速分析师……",
     "phase": 1},  # 单节点 analyst 需 phase=1 以复用分析师工具装配
    {"slug": "quick-bull", "name": "快速多头", "roleDefinition": "你是多头辩手……"},
    {"slug": "quick-bear", "name": "快速空头", "roleDefinition": "你是空头辩手……"},
    {"slug": "quick-judge", "name": "快速裁决", "roleDefinition": "你是裁决官……"},
]
```

保存与运行：

```python
from app.engine.orchestrator.workflow import store
store.save_workflow_spec(spec_dict)          # 或 POST /api/workflows
# 任务配置传入 workflow_slug="quick-analysis" 即可用 run_pipeline 执行
```

### 示例二：非分析流程（「复盘生成」，无 terminal）

```json
{
  "version": 1,
  "slug": "postmortem-notes",
  "name": "复盘生成",
  "builtin": false,
  "nodes": [
    {"slug": "flowtest-producer-1", "type": "judge", "execution": "single_turn",
     "node_name": "Producer 1", "event_key": "producer_1", "report_keys": ["prod1_report"]},
    {"slug": "summary", "type": "summarizer", "execution": "single_turn",
     "node_name": "Summary Agent", "event_key": "summary"}
  ],
  "stages": [
    {"id": "producer", "mode": "single", "node": "flowtest-producer-1"},
    {"id": "summary", "mode": "single", "node": "summary",
     "inputs": {"notes": ["prod1_report"], "context": ["prod2_report"]}}
  ]
}
```

- 无 `terminal` 字段：校验通过，执行后状态带 `terminal_mode: "none"`。
- `summary` 输入槽名 `notes`/`context` 非固定 4 键：报告进入 `<other_reports>`，标量进入 `<extra_inputs>`。

### 示例三：确定性服务流程（`service` 节点，不调用 LLM）

`service` 由 `app/engine/orchestrator/workflow/service_nodes.py` 注册，`execution=single_turn`、`allow_no_terminal=True`、`retry_on_failure=False`（业务写入失败即结束本次运行，不自动重试，也不回滚已完成的上游写入）。处理函数按节点 `slug` 注册（`register_service_handler(slug, async_handler)`）；物化时入参为 `{"params", "ticker", "trade_date", "state", "service_results"}`，其中 `params` 来自 `PipelineDeps.config["service_params"]`，`service_results` 是此前节点的结构化结果（下游读取用 `request["service_results"]`）。handler 返回 `{"report": str, "data": Any}`；执行器写 `reports[report_keys]` 与 `service_results[slug]`。未登记 handler 时运行期抛 `RuntimeError`。

内置种子（`config/seeds/workflows.json`，`builtin=true`，DB 由 seeder 作为预置只读管理；校验时纯 service 流程跳过 9 节点锚点，内置分析流仅对自身声明的节点做子集锚点）：

| slug | 节点序列 | 处理函数 | 用途 |
|---|---|---|---|
| `flow-screening` | `screening-run` | `screening_run_handler` | 策略模板 / 条件 DSL 筛选（`service_params` 传 `strategy_id` 或 `conditions`） |
| `flow-verification` | `verification-score` → `verification-review` | `verification_score_handler` / `verification_review_handler` | 验证任务评分与人工复核 |
| `flow-review-learning` | `review-create` → `review-promote` | `review_create_handler` / `review_promote_handler` | 复盘记录生成 → 晋升知识条目（下游自动取上游 `record_id`） |

**运行接口**：`POST /api/workflows/{slug}/run`，需登录，只接受已启用且纯 service 的流程（否则 422，不建运行记录）。请求体：

```jsonc
{
  "expected_spec_hash": "GET /api/workflows/{slug} 返回的 spec_hash", // 可选；管理页必传，不一致 409
  "service_params": { /* 见下表，按流程模式填写 */ },
  "ticker": "000001",     // 可选，写入运行记录
  "trade_date": "2026-12-19" // 可选
}
```

`service_params` 按节点模式区分（管理页按节点集合自动判定，顺序为筛选 → 验证 → 复盘 → 通用）：

| 模式 | 参数结构 |
|---|---|
| 筛选（含 `screening-run`） | `strategy_id`、`conditions`（DSL 对象）、`date`（`YYYY-MM-DD`，≤今天）、`market`（固定 `CN`）、`adj`（指定 `date` 时 `none`，否则 `qfq`）、`limit` 1–500、`offset` ≥0、`exclude_st`、`exclude_suspended`、`exclude_new_days` 0–1000、`score_style`（`short_term`/`balanced`/`value`）、`use_database_optimization`、`universe`、`order_by`（数组）；策略模板与条件 DSL 可同时填 |
| 验证（含 `verification-score` / `verification-review`） | `task_id` 必填；含 `verification-review` 时另传 `verdict`（`accurate`/`partial`/`inaccurate`）、`reason`（≤4000）、`controllable_factors`、`uncontrollable_factors`（≤20 条、每条 ≤100 字符），强制 `review_status="pending"`，并从查询到的任务带 `expected_task_updated_at`。仅评分时 `task_id` 即可 |
| 复盘（含 `review-create` / `review-promote`） | 创建参数在 `service_params.payload`（`verification_id`，或手动模式 `symbol`/`task_id`/`market`/`as_of_date`/`horizon`/`verdict`/`why_right`/`why_wrong`/`summary`/因素）；晋升参数在 `service_params.promotion`（`lesson` ≤20000、`category`、`sub_category`、`detail`、`tags`、`valid_from`/`valid_until`、`confidence` 0–1）。组合流程不传 `record_id`，自动取上游 `review-create` 的 `record_id`；仅晋升时传 `record_id` |
| 通用（其它 service 节点） | 原样作为 `service_params` JSON 对象提交；不得含身份字段 |

**身份与写入边界**：

- 操作身份 `user_id/actor/owner_id/reviewer` 由服务端登录上下文派生（用户名优先，回退用户 id；管理员查询/操作可见范围内记录，归属仍取当前登录人）。请求中的同名键会被覆盖，`is_admin` 被移除；管理页预览阶段直接拒绝身份字段 `user_id/actor/owner_id/reviewer/created_by/reviewed_by`。
- 返回 `{workflow_slug, spec_hash, run_id, reports, service_results}`。`run_id` 即 `workflow_service_runs.task_id`（UUID）；运行记录只存状态、归属、耗时、`spec_hash` 等元数据，**不存原始参数、报告正文或异常详情**。
- 运行创建即写 `running`，终态 `completed/failed/cancelled` 只允许从 `running` 转入一次；失败/取消只落固定文案，迟到取消不覆盖已有终态。
- **禁止重复写**：已有 `record_id` 的复盘按幂等规则返回既有记录（不覆盖他人记录）；创建复盘只生成 `draft`，晋升只生成 `pending_review`，均不自动批准；验证复核只保存待复核判定，状态为 `reviewed` 的任务禁止由业务执行覆盖，需到验证页显式编辑；服务节点失败不做自动重试。

以下 TypeScript 示例供已登录的前端模块使用。沿用项目请求封装处理身份和 CSRF。运行成功会创建一条筛选记录和一条业务运行记录。

```ts
import { workflowApi } from '@/api/workflows'

const slug = 'flow-screening'
const detail = await workflowApi.get(slug)
const version = detail.data?.spec_hash
if (!version) throw new Error('无法取得工作流版本')
const result = await workflowApi.run(slug, {
  expected_spec_hash: version,
  service_params: {
    conditions: { logic: 'AND', children: [{ field: 'pe_ttm', operator: '<=', value: 20 }] },
    market: 'CN',
    limit: 20,
  },
})
```

或代码内调用 `app.services.workflow_runner_service.run_service_workflow(slug, service_params, *, ticker="", trade_date="", user_id=None, actor=None, owner_id=None, reviewer=None, is_admin=False, expected_spec_hash=None)`（显式传身份参数会覆盖 `service_params` 同名键，供服务端调用；HTTP 入口由路由派生）。自定义处理函数只需 `register_service_handler("my-node", handler)` 并在规格中写 `"type": "service", "slug": "my-node"`，无需改核心编排代码。服务节点实现见 `tests/engine/workflow/test_service_workflow_nodes.py`，HTTP 行为见 `tests/routers/test_workflows_api.py`。

### 示例四：内置快速分析流 `quick-2stage`

`config/seeds/workflows.json` 的 `quick-2stage` 声明「市场技术 + 短线资金」双分析师并行 → `trader` → `summary`（无多空/风险辩论），展示同一套节点类型/阶段 DSL 可组合出不同深度的工作流。种子校验、锚点、编译计划与 dry-run 见 `tests/engine/workflow/test_quick_workflow_seed.py`；`default-4stage` 保持完整 9 节点锚点不变。

## 6. 管理台、校验、试运行、克隆与历史查询

### 6.1 页面路径

| 路径 | 组件 | 入口与行为 |
|---|---|---|
| `/settings/workflows` | `WorkflowManagement.vue` | 左侧「设置 → 工作流管理」。卡片展示校验状态、`service_only` 标记；按钮：**业务执行**（仅 `service_only && valid && enabled`）、**去分析**（非 service 流程）、**设为默认**（仅分析流程）、**克隆**、**版本历史**、**试运行**、**运行记录**、**删除/停用/启用**（仅自定义）；新建支持复制现有流或空白画布 |
| `/settings/workflows/:slug/edit` | `WorkflowEditor.vue` | 编辑和查看已保存的流程。保存前调 `POST /api/workflows/validate`（管理员，合法请求体的规格校验返回 200，返回 `{valid, errors}`，按 `valid` 拦截）；画布「试运行」打开 `DryRunDialog` 调 `POST /{slug}/dry-run` |
| 版本历史抽屉 | `RevisionDrawer.vue` | `GET /{slug}/revisions`（revision 倒序）；自定义流可 `POST /{slug}/rollback/{revision}`，生成新修订、历史不可变；内置流只读 |
| 业务执行对话框 | `ServiceRunDialog.vue` | 打开时 `GET /{slug}` 取 `spec_hash` 与节点清单；缺 `spec_hash` 禁用预览与执行。**生成预览**由 `serviceRunParams.ts::buildServiceRunPayload` 在浏览器构造请求体与 warnings，不调用执行接口、不写业务数据；**确认执行**要求预览仍为最新（表单、已查询任务或 `spec_hash` 变化即失效），仅在此时 `POST /{slug}/run` |
| 运行记录抽屉 | `RunsDrawer.vue` | `GET /{slug}/runs?status&page&page_size` 聚合 `analysis_tasks` 与 `workflow_service_runs`；字段含 `kind`（`service`/`analysis`）、`status`、`duration_ms`、`spec_hash`、`error`/`status_message`；`summary` 按可见范围全量统计，`pagination.total` 为 `status` 过滤后结果；默认按 `created_at` 降序、`task_id` 升序 |

### 6.2 试运行（`POST /api/workflows/{slug}/dry-run`）

登录用户可调；不执行 LLM、不建分析任务、不写正式结果。请求体可省略（`selected_nodes` 留空时取 `default_selected=true` 的 phase1 分析师，未声明则取全部 phase1）：

```jsonc
{
  "selected_nodes": ["market-analyst"],
  "stage_overrides": { "analysts": {"concurrency": 2}, "research_debate": {"enabled": false} },
  "params": { "phase2_enabled": false, "analyst_concurrency": 3 } // legacy 配置映射，随后叠加 stage_overrides
}
```

分析页参数和预填规则见 [工作流设计](design/06-workflow-engine.md) v1.6 与 v1.6.1。试运行返回的 `data` 包含以下字段 `{valid, errors, plan}`。`plan` 含 `workflow_slug`、`spec_hash`、`revision`、`total_units` 与 `stages[]`（`stage_id`、`kind`、`nodes`，`batch` 附 `concurrency`，`debate` 附 `rounds`）。工作流不存在 404；规格损坏仍 200 且 `valid=false`。`POST /api/workflows/validate-run` 供分析页裁剪校验，使用 `load_analysis_workflow`，服务流程会被拒绝；`dry-run` 使用 `load_workflow_by_slug`，管理页可对业务流试运行。

### 6.3 克隆与版本

管理员可在已登录的前端模块中执行下例。新 slug 须匹配 `^[a-z0-9][a-z0-9_-]{0,63}$`，同名返回 409。试运行只校验并编译副本。

```ts
import { workflowApi } from '@/api/workflows'

await workflowApi.clone('flow-screening', { slug: 'my-screening', name: '我的筛选流程' })
const trial = await workflowApi.dryRun('my-screening')
if (!trial.data?.valid) throw new Error('请核对试运行结果')
```

克隆复制源 spec，置 `builtin=false`、`revision=1`，重新做 schema 与结构校验；新建、更新、回滚、启停、克隆都会生成修订记录。内置工作流（含三种服务流）对 PUT/DELETE/rollback/enable/disable 返回 403。

### 6.4 权限、版本与冲突

| 场景 | 状态码 | 行为 |
|---|---|---|
| 未登录 | 鉴权拦截 | 所有 `/api/workflows*` 需登录 |
| 写操作非管理员 | 403 | `POST /api/workflows`、PUT/DELETE、default、validate、rollback、clone、enable/disable 走 `require_admin` |
| 修改/删除/启停/回滚内置流 | 403 | 克隆为自定义流程后编辑 |
| 新建/克隆重名 slug | 409 | 先换 slug；已软删除同名记录不阻断 |
| 预览后流定义被修改，仍提交旧 `expected_spec_hash` | 409 | 不创建运行记录；重新打开流程、生成预览后再执行（旧客户端不传该字段时按当前版本执行） |
| 验证任务已变更、非 `scored`（复核）或已有 `reviewed` | 409 / 前端预检阻止 | 重新查询任务再复核；`reviewed` 任务到验证页显式编辑 |
| 业务参数非法、流程停用或含非 service 节点 | 422 | 响应只给固定提示，不回显输入值与异常详情；流程停用/非 service 不建运行记录 |
| 引用的验证任务、复盘记录或策略不存在 | 404 | 重新查询后重试 |
| 无权限访问验证任务 | 403 | 管理员按可见范围操作，运行归属仍取登录人 |
| 执行中异常 | 500 | 返回固定文案；`workflow_service_runs` 记 `failed` 与固定说明 |
| 查看运行记录 | 按身份过滤 | 普通用户仅本人（`user_id` 兼容字符串与 ObjectId）；管理员可见全部 |

## 7. 测试与验证命令

```bash
# 宿主机 Miniconda（先启动 docker compose -f docker-compose.dev.yml up -d mongodb redis；真实 Mongo，无 mock）
conda activate tradingagents
python -m pytest tests/engine/workflow tests/routers/test_workflows_api.py \
  tests/routers/test_agents_api.py -q --timeout=120
python -m pytest tests/engine/workflow/test_service_workflow_nodes.py \
  tests/routers/test_workflows_api.py -q --timeout=120

# 静态检查与架构契约
ruff check app/engine/orchestrator app/services/workflow_runner_service.py \
  app/services/workflow_run_service.py app/services/workflow_service_nodes.py \
  app/routers/workflows.py tests/engine/workflow tests/routers/test_workflows_api.py
lint-imports
python -m pytest tests/lint -q

# 前端参数构造与类型检查
cd frontend && node --test tests/serviceRunParams.test.ts && npm run type-check
```

- 扩展性验收测试：`tests/engine/workflow/test_new_workflow_by_spec_only.py`（仅 JSON 规格 + 注册执行新工作流、注册自定义节点类型、batch 依赖拓扑、分析师进辩论组、无 terminal / 无 summary、自定义摘要槽、禁用节点）。
- 服务节点与业务运行：`tests/engine/workflow/test_service_workflow_nodes.py`、`tests/routers/test_workflows_api.py`（试运行、版本、克隆、启停、运行记录、身份、失败脱敏、过期预览 409、终态唯一）。
- golden 等价基线：`tests/engine/workflow/test_golden_equivalence.py` 必须保持通过，**不要重生成**基线（除非契约变更并评审）。

## 8. 常见错误

| 报错 | 原因与处理 |
|---|---|
| `未知节点类型: 'xxx'`（SubmissionError / pydantic ValidationError） | 节点类型未登记。调用 `register_node_type(...)` 后再构造 spec。 |
| `analyst 节点 execution 必须为 tool_loop` / `debater 强制 single_turn` | 内置类型 `enforce_execution=True`；按注册项修改 `execution`。 |
| `parallel_batch 成员存在循环依赖: a -> b` | 成员 inputs 互相引用（含自引用）；用 `validator.validate` 或 `compile_workflow` 检查连线。 |
| `'xxx' 未由任何上游阶段产出` | 连线键不是此前阶段/同批已完成成员的产出；检查阶段顺序与 `report_keys`。 |
| `未命中 nodes 库或 phase1 分析师池` | `sides` / `single.node` 引用未在 `spec.nodes` 声明，且不是 phase1 分析师 slug。 |
| `judge 'x' type=... 不是 judge/terminal` | 裁决位节点类型必须为 `judge`/`terminal`（或自定义注册类型中 `terminal` 标记仍仅允许这两类）。 |
| `terminal: 工作流内无 terminal: true 节点` | 声明了 `terminal` 却无节点标记 `terminal: true`；或直接省略 `terminal` 字段。 |
| `terminal.summary_node: 'x' 未命中 nodes 库` | `summary_node` 非空时必须指向 `spec.nodes` 中的节点。 |
| `stages: 至少需要一个阶段` | 空 `stages` 列表被拒绝（至少启用一个阶段）。 |
| 节点执行时 `未找到 xxx 智能体配置` | 该 slug 在 `agent_specs` 无条目（或 tombstone）；先入库智能体条目。 |
| `节点 'xxx' 的必需输入 'yyy' 未由计划内上游产出` | `template_inputs.required_sources` 编译期 fail-fast；补上产出该键的上游节点/阶段。 |
| 自定义类型调用 `submit_report` 报字段缺失 | `schema_builder` 的 `required` 与 `validator` 校验规则不一致；保持两者一致。 |
| 无 terminal 工作流 `CompiledPlan.snapshot()["terminal"]` 为 `null` | 预期行为：`terminal_mode == "none"` 且导出状态含 `terminal_mode: "none"`。 |
| 业务运行返回 `422` / `409` | 422 为参数或流程类型/启用状态问题；409 为 `expected_spec_hash` 或验证任务版本冲突（重新预览或重新查询任务）。响应不回显输入原文。 |
| 业务运行 500 或运行记录 `failed` | 节点执行异常已落固定失败文案，详情查服务日志；服务节点不自动重试，已完成的业务写入不自动回滚。 |
| 服务流程设默认或分析预览被拒 | 纯 service 流程不是分析流程；用 `/settings/workflows` 的「业务执行」或 `POST /{slug}/run`。 |
| 前端「确认执行」不可用 | 未生成预览或预览已过期（表单/任务/`spec_hash` 变化）；缺 `spec_hash` 时关闭后重新打开。 |

## 9. 文档—代码对应表

| 文档条目 | 代码位置 | 验证入口 |
|---|---|---|
| 规格 / 注册表 / 种子 | `app/engine/orchestrator/workflow/{spec,node_types,validator,compiler,executor,store,seeder,seeds}.py`、`config/seeds/{workflows,agents}.json` | `tests/engine/workflow/` |
| 节点类型与服务节点 | `node_types.py`、`service_nodes.py`、`app/services/workflow_service_nodes.py` | `tests/engine/workflow/test_service_workflow_nodes.py`、`test_new_workflow_by_spec_only.py` |
| CRUD / 校验 / 版本 / 克隆 / 启停 / 试运行 | `app/routers/workflows.py`（`validate_workflow`、`clone_workflow`、`dry_run_workflow`、`list_workflow_revisions`、`rollback_workflow`、`enable_workflow`、`disable_workflow`） | `tests/routers/test_workflows_api.py` |
| 业务运行入口与执行器 | `routers/workflows.py::run_service_workflow_endpoint`、`services/workflow_runner_service.py::run_service_workflow` | `test_workflows_api.py::test_run_service_workflow_endpoint`、`test_service_run_*` |
| 业务运行记录与聚合查询 | `services/workflow_run_service.py::{create_service_run,mark_service_run_finished,list_workflow_runs}` | `test_service_run_records_identity_and_merges_into_runs`、`test_service_run_state_is_final_and_personal_history_is_scoped` |
| 管理台与业务执行对话框 | `frontend/src/views/Settings/{WorkflowManagement,WorkflowEditor}.vue`、`components/Workflow/{ServiceRunDialog,ServiceRunResults,RunsDrawer,DryRunDialog,RevisionDrawer}.vue`、`frontend/src/api/workflows.ts`、路由 `frontend/src/router/index.ts`（`/settings/workflows`、`/settings/workflows/:slug/edit`） | `frontend/tests/serviceRunParams.test.ts`、`npm run type-check` |
| 参数校验与请求体构造 | `frontend/src/components/Workflow/serviceRunParams.ts::{buildServiceRunPayload,resolveWorkflowMode,extractServiceNodeSlugs,evaluateVerificationTask}` | `node --test frontend/tests/serviceRunParams.test.ts` |
| 筛选参数与服务共用 | `app/services/screening/execution.py::ScreeningRequest`、`app/services/workflow_service_nodes.py::screening_run_handler` | `tests/data/test_screening_as_of.py`、`test_service_workflow_nodes.py` |
| 设计依据 | `docs/design/06-workflow-engine.md` §3.4–§3.5、§7 v1.2–v1.6.1；`docs/design/07-screening.md` | 对应设计文档验收项 |
