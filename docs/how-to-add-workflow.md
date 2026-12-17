# 新增工作流开发指南（规格 / 注册表扩展）

本文说明如何**只通过规格与注册表**新增一个完整工作流，不改核心编排代码（`spec.py` / `compiler.py` / `executor.py` / `validator.py`）。对应设计契约见 `docs/design/06-workflow-engine.md` §3–§4。

## 1. 权威载体

| 数据 | 运行时权威 | 初始注入 | 说明 |
|---|---|---|---|
| 工作流规格 | MongoDB `workflow_specs`（`_id` = slug，`spec` = WorkflowSpec dump） | `config/seeds/workflows.json` | 内置工作流 `builtin=true` 只读；种子 hash 变化升级，用户修改不覆盖 |
| 智能体定义 | MongoDB `agent_specs`（`_id` = slug，`spec` = `{slug, name, roleDefinition, template_inputs, ...}`） | `config/seeds/agents.json` | 任意节点类型（含自定义辩手 / judge / 单节点 / 分析师）都从这里读取 |
| 节点类型 | 进程内注册表 `app/engine/orchestrator/workflow/node_types.py` | 内置 6 类型自动注册 | 新增类型用 `register_node_type(...)` 登记（进程启动时执行） |

新增工作流的最短路径：写一份 WorkflowSpec JSON →（如需新智能体）在 `agent_specs` 入库 → 调 `POST /api/workflows` 或代码里 `store.save_workflow_spec(...)`；运行时在任务配置里传 `workflow_slug`。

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

`service` 是内置注册的节点类型（`app/engine/orchestrator/workflow/service_nodes.py`），
处理函数按节点 `slug` 注册（`register_service_handler(slug, async_handler)`），
handler 接收 `{params, ticker, trade_date, state, service_results}`，返回
`{"report": str, "data": Any}`；执行更新写 `reports[report_keys]` 与
`service_results[slug]`（可供下游节点经 `payload["service_results"]` 读取）。
`service_params` 从执行参数 `PipelineDeps.config["service_params"]` 传入。

内置种子（`config/seeds/workflows.json`，`builtin=true`，DB 由 seeder 作为预置只读管理；校验时纯 service 流程跳过 9 节点锚点，内置分析流仅对自身声明的节点做子集锚点）：

| slug | 节点序列 | 处理函数 | 用途 |
|---|---|---|---|
| `flow-screening` | `screening-run` | `screening_run_handler` | 策略模板 / 条件 DSL 筛选（`service_params` 传 `strategy_id` 或 `conditions`） |
| `flow-verification` | `verification-score` → `verification-review` | `verification_score_handler` / `verification_review_handler` | 验证任务评分与人工审核（`task_id` 等） |
| `flow-review-learning` | `review-create` → `review-promote` | `review_create_handler` / `review_promote_handler` | 复盘记录生成 → 晋升知识条目（下游自动取上游 `record_id`） |

运行方式：

```bash
curl -X POST http://localhost:8000/api/workflows/flow-screening/run \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"service_params": {"conditions": {"logic":"AND","children":[{"field":"pe_ttm","operator":"<=","value":20}]}, "limit": 20}}'
```

或代码内 `app.services.workflow_runner_service.run_service_workflow(slug, service_params)`。
自定义处理函数只需 `register_service_handler("my-node", handler)` 并在规格中写
`"type": "service", "slug": "my-node"`，无需改核心编排代码；无法解析的 handler 名会在
执行时抛 `RuntimeError`。验收见 `tests/engine/workflow/test_service_workflow_nodes.py`。

### 示例四：内置快速分析流 `quick-2stage`

`config/seeds/workflows.json` 的 `quick-2stage` 声明「市场技术 + 短线资金」双分析师并行 → `trader` → `summary`（无多空/风险辩论），展示同一套节点类型/阶段 DSL 可组合出不同深度的工作流。种子校验、锚点、编译计划与 dry-run 见 `tests/engine/workflow/test_quick_workflow_seed.py`；`default-4stage` 保持完整 9 节点锚点不变。

## 6. 测试与验证命令

```bash
# 容器内运行工作流与相关路由测试（真实 Mongo，无 mock）
docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 -e AGENT_CONFIG_DIR=/app/config_clean/_ \
  tradingagents-dev-backend sh -c 'cd /app && python -m pytest tests/engine/workflow \
  tests/routers/test_workflows_api.py tests/routers/test_agents_api.py \
  tests/engine/test_registry.py tests/engine/test_legacy_state_contract.py \
  -q -p no:cacheprovider --timeout=180'

# 静态检查
~/.local/bin/ruff check app/engine/orchestrator app/engine/agents tests/engine/workflow
docker exec tradingagents-dev-backend sh -c 'cd /app && lint-imports'
docker exec tradingagents-dev-backend sh -c 'cd /app && python -m pytest tests/lint -q'
```

- 扩展性验收测试：`tests/engine/workflow/test_new_workflow_by_spec_only.py`（仅 JSON 规格 + 注册执行新工作流、注册自定义节点类型、batch 依赖拓扑、分析师进辩论组、无 terminal / 无 summary、自定义摘要槽、禁用节点）。
- golden 等价基线：`tests/engine/workflow/test_golden_equivalence.py` 必须保持通过，**不要重生成**基线（除非契约变更并评审）。

## 7. 常见错误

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
| `stages: 至少需要一个阶段` | 空 `stages` 列表被拒绝。 |
| 节点执行时 `未找到 xxx 智能体配置` | 该 slug 在 `agent_specs` 无条目（或 tombstone）；先入库智能体条目。 |
| `节点 'xxx' 的必需输入 'yyy' 未由计划内上游产出` | `template_inputs.required_sources` 编译期 fail-fast；补上产出该键的上游节点/阶段。 |
| 自定义类型调用 `submit_report` 报字段缺失 | `schema_builder` 的 `required` 与 `validator` 校验规则不一致；保持两者一致。 |
| 无 terminal 工作流 `CompiledPlan.snapshot()["terminal"]` 为 `null` | 预期行为：`terminal_mode == "none"` 且导出状态含 `terminal_mode: "none"`。 |
