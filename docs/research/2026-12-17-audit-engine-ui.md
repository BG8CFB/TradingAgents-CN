# 审计报告：引擎 / 分析工作流深度 / 工作流模块化 / 选股筛选 / Web 界面

- 审计日期：2026-12-17
- 审计对象：`TradingAgents-CN` 当前工作区（基线提交 `4190aeb6`）
- 审计范围：方向二（Web 界面）、方向三（分析工作流深度）、方向六（工作流模块化）、方向七（选股与筛选）现状盘点，对照 `docs/任务目标.md` 第五节逐条核对
- 方法：只读代码/文件检查（`find` / `wc -l` / `grep -n` / `sed` / `python3 -I` 解析 JSON）。**未修改任何已有文件、未改代码、未连接或写入数据库、未启动/停止服务、未执行联网命令、未运行测试/前端构建**。文中「现状」均为静态代码证据；行号是当前工作区文件的物理行号。
- 说明：`config/seeds/agents.json` 中每条 `roleDefinition` 是单行超长 JSON 字符串，行号指该字符串所在行，引用片段从该字段内抽取原文。

---

## 0. 结论摘要

1. **引擎**已从硬编码四阶段重构为「DB spec → compile → execute」三段式（`spec/store/seeder/loader/validator/compiler/executor`），默认 `default-4stage` 可数据驱动、可复制定制；但执行器节点物化仍硬编码在 `trader`/`summary` 与 5 个内置辩手、2 个内置 judge 上，`docs/superpowers/specs/2026-09-15-agent-free-orchestration-design.md` 自述「待实施」，S1–S3 场景（任意智能体单节点、分析师进辩论、batch 成员连线）仍受阻。
2. **方向三**：14 个智能体、`submit_report` 结构化提交契约、horizon 三档贯通已实现；但 `agents.json` 多个角色提示词**正文**仍含无依据概率/伪回测表述（校验器只查 ``` 代码块内文本），输出契约缺数据截止时间/不确定性/非投资建议字段，as-of 防前视只覆盖行情/新闻/知识库/记忆等部分工具，财务、资金流、两融、大宗、情绪、市场概览仍可读到基准日之后的数据。
3. **方向六**：工作流 CRUD、校验、设为默认、智能体库、画布/表单编辑前端齐全，自定义工作流（复制/空白）与 N 方辩论有真实执行测试；但缺版本历史/回滚、试运行（仅编译校验）、按工作流的运行记录、「如何新增工作流」开发文档；新增全新节点类型/阶段语义/新报告视图仍需改核心代码。
4. **方向七**：已有 L0 因子策略选股（6 个模板、19 因子、三风格评分、每日推荐落库、L1 研判配额）+ 自定义条件筛选（DB 四阶段聚合/传统 K 线路径）；缺嵌套条件表达式、条件式排序、结果导出（前端按钮为占位提示）、统一的新股/停牌/ST/缺失规则与缺失说明；筛选尚未迁入工作流体系。
5. **方向二**：页面覆盖较全（分析/任务/报告/筛选/数据/知识库/学习/结算/设置/系统等），任务详情具备实时过程/报告/4 格式下载；单股分析仍是单页长表单而非向导，且存在多处占位按钮与可复现 bug（详见 §5.5）。
6. **方向四/五前端**：无预测验证/回测创建、对照与人工审核页面/接口（仅结算层 `channel=backtest` 口径与记分卡）；`/knowledge` 是新闻语料向量索引管理，`/learning` 是静态教程，均非经验知识库与学习闭环。
7. 前端没有任何组件/单元/E2E 测试文件（`find` 未命中 `*.spec.*` / `*.test.*`）；后端相关测试集中在 workflow/engine/screening 服务层。

---

## 1. 引擎结构（问题 1）

### 1.1 目录树（`find app/engine -maxdepth 4 -type d`）

```
app/engine/
├── __init__.py · default_config.py · runtime.py
├── config/            runtime_settings.py, usage_models.py
├── orchestrator/
│   ├── agents.py · invoker.py · pipeline.py · registry.py · state.py
│   └── workflow/      spec.py · store.py · seeds.py · seeder.py · loader.py
│                      validator.py · compiler.py · executor.py · plan.py
│                      inputs.py · debate.py · submission.py
├── agents/
│   ├── analysts/      dynamic_analyst.py
│   ├── stage_2/       researcher_factory.py, research_manager.py, trader.py,
│   │                  bull_researcher.py, bear_researcher.py
│   ├── stage_3/       debator_factory.py, risk_manager.py,
│   │                  aggressive/conservative/neutral_debator.py
│   ├── stage_4/       summary_agent.py
│   ├── debaters/      generic.py
│   ├── postprocess/   signal_processor.py, reflector.py
│   └── utils/         memory.py, toolkit_*.py, agent_config.py, agent_utils.py 等
├── prompts/           builder.py, horizon.py, parts.py
└── tools/             builtin/ (calc.py, registry.py) · common/ · datasources/ · skill/ · registry.py
```

### 1.2 主要类 / 入口

| 位置 | 符号 | 作用 |
|---|---|---|
| `app/engine/orchestrator/workflow/spec.py:27-41` | `NodeType`（analyst/debater/judge/trader/summarizer/terminal）、`Execution` | 节点类型与执行语义 |
| `app/engine/orchestrator/workflow/spec.py:94-140` | `NodeSpec` / `NodeRef` | 节点定义（slug/type/execution/memory/node_name/event_key/report_keys/terminal）与工作流引用（ref/inputs） |
| `app/engine/orchestrator/workflow/spec.py:143-196` | `Stage`、`ParallelBatchStage`、`DebateStage`、`SingleStage` | 三种阶段模式（并行批/辩论/单节点） |
| `app/engine/orchestrator/workflow/spec.py:199-264` | `TerminalSpec`、`WorkflowSpec`、`CompileParams`、`StageOverride` | 终端契约、工作流拓扑、运行时裁剪参数 |
| `app/engine/orchestrator/workflow/store.py:149-628` | `get_agent_spec` / `list_agent_specs` / `get_workflow_spec` / `save_workflow_spec` / `delete_workflow_spec` / `get_default_workflow_slug` / `upsert_*_from_seed` | Mongo `agent_specs`、`workflow_specs` 唯一运行时权威（30s 缓存 + 写后失效；DB 不可达/空集时降级本地种子） |
| `app/engine/orchestrator/workflow/seeds.py:33-107` | `locate_seeds_dir` / `load_agent_seeds` / `load_workflow_seeds` / `agent_spec_hash` | 定位 `config/seeds/`、读取 JSON 种子、内容 hash |
| `app/engine/orchestrator/workflow/seeder.py:162-280` | `sync_agent_specs` / `sync_workflow_specs` / `sync_all` | 启动幂等注入/升级种子；builtin=false 与 tombstone 不覆盖 |
| `app/engine/orchestrator/workflow/loader.py:26-101` | `load_workflow_by_slug` / `default_workflow_slug` / `check_required_inputs` | 读取+校验 spec、默认工作流解析、required 输入 fail-fast |
| `app/engine/orchestrator/workflow/validator.py:197-366` | `validate` / `validate_inputs` / `validate_analyst_prompt` / `validate_registry_anchor` / `validate_or_raise` | 结构、连线、提示词模板、内置节点↔registry 锚点校验 |
| `app/engine/orchestrator/workflow/compiler.py:51-260` | `params_from_legacy_config` / `compile_workflow` / `REPORT_VIEWS` | 旧 API 参数→`CompileParams`；纯函数编译 `CompiledPlan` |
| `app/engine/orchestrator/workflow/executor.py:42-526` | `_materialize_node` / `_materialize_side` / `_materialize_judge` / `run_compiled` | 按 plan 遍历阶段、物化节点工厂、事件/重试/进度 |
| `app/engine/orchestrator/workflow/inputs.py:65-183` | `resolve_inputs` / `resolve_field` / `render_template` / `check_required_sources` | 槽位连线取值与模板渲染 |
| `app/engine/orchestrator/workflow/submission.py:101-397` | `build_params_schema` / `validate_submission` / `make_submit_report_tool` / `finalize_submission` | `submit_report` 提交协议与结构化 schema |
| `app/engine/orchestrator/registry.py:81-226` | `_STATIC_ROWS`（9 个非分析师节点） / `_build_static_identities` / `_build_dynamic_identities` / `load_identities` | 身份映射单一权威（静态 9 节点 + phase1 分析师动态段） |
| `app/engine/orchestrator/pipeline.py:36-310` | `PipelineDeps` / `run_pipeline` | 流水线入口：加载 spec → 编译 → 冻结快照 → executor |
| `app/engine/runtime.py:64-267` | `AnalysisRuntime` / `propagate` / `propagate_sync` | 分析运行时（客户端解析、memory 装配、执行、后处理） |
| `app/engine/orchestrator/agents.py:216-613` | `run_analyst` / `build_analyst_specs` / `build_tool_data` | 分析师执行、提示词装配、数据预注入 |

### 1.3 分析管线阶段顺序与每阶段读取的 seed/DB 配置

1. **任务提交与执行入口**：`POST /api/analysis/single`（`app/routers/analysis.py:28-86`）→ `create_analysis_task`（`app/services/analysis/tasks.py:60-124`）→ `execute_analysis_background`（`app/services/analysis/executor.py:71-283`）→ `AnalysisRuntime.propagate`（`app/engine/runtime.py:143-265`）→ `run_pipeline`（`app/engine/orchestrator/pipeline.py:190-308`）。
2. **配置组装**：`app/services/analysis/executor.py:497-506` 把 `workflow_slug`、`stage_overrides`、`horizon` 写入 `config`；旧 `phaseN_*` / `selected_analysts` 由 `params_from_legacy_config`（`compiler.py:51-97`）映射，显式 `stage_overrides` 字段级优先。
3. **工作流 spec 加载**：`workflow_slug = config.get("workflow_slug") or default_workflow_slug()`（`pipeline.py:261`）；默认 slug 读 `system_configs.default_workflow_slug`，缺省回落 `DEFAULT_WORKFLOW_SLUG="default-4stage"`（`loader.py:12,65-70`、`store.py:521-560`）；`load_workflow_by_slug` 从 Mongo `workflow_specs` 读取（DB 空/异常时降级 `config/seeds/workflows.json`，`store.py:447-475`），做 pydantic schema 校验、结构校验，内置工作流再做 registry 锚点校验（`loader.py:26-58`、`validator.py:354-366`）。
4. **编译与冻结**：`compile_workflow(spec, params, spec_hash=spec_hash)`（`compiler.py:178-260`）按 `selected_nodes` 裁剪 `parallel_batch` 池、按 `stage_overrides` 开关/轮数/并发；`check_required_inputs`（`loader.py:73-101`）读取 `agent_specs` 的 `template_inputs.required_sources`，裁掉必需分析师即报 `CompileError`（`pipeline.py:264-271`）；`state["_plan_snapshot"] = plan.snapshot()`（`pipeline.py:274`），服务层持久化到任务文档 `workflow_snapshot`（`app/services/analysis/reports.py:330-378`）。
5. **默认阶段顺序**（`config/seeds/workflows.json`）：
   - `analysts`：`parallel_batch`，`pool=phase1_analysts`，`concurrency=5`（`workflows.json:143-150`）
   - `research_debate`：`debate`，sides `bull-researcher` / `bear-researcher`，judge `research-manager`，rounds=1，inputs 槽 `analyst_reports` 枚举 6 个报告键（`workflows.json:152-174`）
   - `trader`：`single`，node `trader`，inputs `analyst_reports` + `judge_decision`（`workflows.json:176-192`）
   - `risk_debate`：`debate`，sides `risky-analyst` / `safe-analyst` / `neutral-analyst`，judge `risk-manager`，inputs `analyst_reports`（含多空报告与裁决）+ `trader_plan`（`workflows.json:194-221`）
   - `summary`：`single`，node `summary`，inputs `analyst_reports` / `trader_plan` / `final_decision` / `risk_debate_history`（`workflows.json:223-244`）
   - 终端契约 `decision_field=final_trade_decision`、`signal_fallback`、`summary_node=summary`（`workflows.json:11-23`）
6. **Stage 1 分析师**：`executor._run_batch_stage`（`executor.py:372-438`）以 `selected_nodes` 调用 `build_analyst_specs`（`agents.py:495-613`）；分析师条目由 `DynamicAnalystFactory.load_config` 从 `store.list_agent_specs(phase=1)` 读取（`app/engine/agents/analysts/dynamic_analyst.py:41-50,121-142`，DB 空时降级 `agents.json` phase1 的 6 条）。提示词来源是 `spec.roleDefinition` + 期限锚点 + 计算硬规则（`agents.py:521,599`）；`data_tools` 走数据源注册表预注入/可调用（`agents.py:554-560`、`build_tool_data` `agents.py:132-215`）；`mcp_tools`/`skills` 来自条目字段与 `config/mcp.json`、Skill 注册表；模板槽 `{{inputs.*}}` 由 `template_inputs` 与工作流 `inputs` 决定。
7. **Stage 2/3 节点**：`research_debate` 与 `risk_debate` 的辩手/judge 物化（`executor.py:101-175`）分别调用 `researcher_factory.create_researcher`、`debator_factory.create_debator`、`research_manager.create_research_manager`、`risk_manager.create_risk_manager`，内置节点提示词与 `template_inputs` 来自 `agent_specs` phase2/phase3（`config/seeds/agents.json:107-257`）；上游输入由 `resolve_inputs` 按 stage `inputs` 连线从 state/reports 快照（`executor.py:515-520`、`inputs.py:65-135`）。
8. **Stage 4 摘要**：`create_summary_agent`（`app/engine/agents/stage_4/summary_agent.py:111-323`），system prompt 在 `app/engine/prompts/parts.py:4-43`，通过 `submit_report` summarizer schema 提交 `structured_summary`。
9. **出口与后处理**：`run_pipeline` 回填顶层 `*_report` 并 `export_legacy_state`（`pipeline.py:281-302`）；`runtime._extract_final_signal` 按 `terminal` 契约取最终信号（`runtime.py:29-49`）；`reflect_and_remember`（`runtime.py:372-438`）、`SignalProcessor`（`postprocess/signal_processor.py`）、结算登记由分析服务层完成。
10. **其他配置读取**：内置 9 个非分析师节点身份硬编码在 `registry.py:81-150`；种子目录可用 `AGENT_CONFIG_DIR` 覆盖（`seeds.py:33-46`）；`workflow_specs` 仅 1 个工作流种子（`config/seeds/workflows.json`）。

### 差距清单（§1 引擎结构）

1. 执行器节点物化表硬编码 `trader`/`summary` 与 5 个内置辩手、2 个内置 judge slug（`executor.py:74-87,101-175`），新增节点类型或任意智能体单节点执行必须改核心代码 → 落地注册式工厂/通用物化，落实 `2026-09-15-agent-free-orchestration-design.md`。
2. `ParallelBatchStage` 成员的 `NodeRef.inputs` 在编译期被忽略（`compiler.py:213-225` 只取 `ref.ref`；`tests/engine/workflow/test_stage_inputs.py:70` 断言 batch stage 无 inputs），无法表达「分析师 A → 分析师 B」串行链 → 编译期保留成员连线并在执行期按 stage 快照注入。
3. 校验器禁止 phase1 池分析师进入辩论 sides（`validator.py:230-240`），角色与 kind 强绑定 → 放开「位置决定角色」，仅保留裁决位类型约束。
4. 摘要节点固定读取 4 个报告槽名（`summary_agent.py:120-150`），自定义分析师报告进不了核心摘要 → 摘要改为从声明输入槽位消费并支持缺失说明。
5. 新工作流必须包含 `terminal` 写入者与 `summary_node`（`validator.py:253-277`），非分析类新流程（筛选/复盘）难以复用同一执行器 → 泛化终端契约或允许终态可选。

---

## 2. 方向三：股票分析工作流深度化（问题 2）

### 2.1 `config/seeds/agents.json` 智能体清单与提示词现状

共 14 条（格式 `{"phase": int, "spec": {...}}`；`format_version: 1`）：

| phase | slug | 名称 | 行号（slug / roleDefinition） | 关键配置 / 提示词现状 |
|---|---|---|---|---|
| 1 | `financial-news-analyst` | 财经新闻分析师 | 7 / 10 | `default_selected`；`data_tools=[news, knowledge_base]`；开头统一「⚠️ 重要指令」：工具三态 status(error/no_data/success) 如实区分、`submit_report` 必交；禁止越界（不做技术/情绪/资金/财务）；含数据来源声明表与三维度新闻评分规则 |
| 1 | `china-market-analyst` | 中国市场分析师 | 21 / 24 | `default_selected`；`data_tools=[daily_quotes, china_market, market_quotes, dragon_tiger, block_trade, money_flow, margin_trade, basic_info]`；涨停/封单/龙虎榜/资金流框架 |
| 1 | `market-analyst` | 市场技术分析师 | 41 / 44 | `default_selected`；`data_tools=[daily_quotes, intraday_quotes, market_quotes, daily_indicators]`；技术面分析 + 输出模板（4 处「输出模板」） |
| 1 | `social-media-analyst` | 新闻舆情与市场情绪分析师 | 57 / 60 | `default_selected`；`data_tools=[sentiment, news, knowledge_base]`；情绪评分、价格预测规则 |
| 1 | `fundamentals-analyst` | 基本面分析师 | 72 / 74 | 无 `default_selected`；`data_tools=[daily_quotes, fundamentals, financial_data, daily_indicators, basic_info]`；财务/估值/质量框架 |
| 1 | `short-term-capital-analyst` | 短线资金分析师 | 88 / 91 | `default_selected`；`data_tools=[daily_quotes, intraday_quotes, money_flow, margin_trade, dragon_tiger, block_trade, china_market]`；大量规则阈值 + 「无回测支撑，不给概率」约束 |
| 2 | `bear-researcher` | 空头研究员 | 107 / 109 | `template_inputs` 行 111：`analyst_reports` required_sources `market_report`+`short_term_capital_report` |
| 2 | `bull-researcher` | 多头研究员 | 125 / 127 | `template_inputs` 行 129：同上 |
| 2 | `research-manager` | 研究部主管 | 143 / 145 | `template_inputs` 行 147：`analyst_reports` |
| 2 | `trader` | 专业交易员 | 157 / 159 | `template_inputs` 行 161：`analyst_reports`(required_sources 同上) + `judge_decision`(missing_policy) |
| 3 | `risky-analyst` | 激进风险分析师 | 179 / 181 | `template_inputs` 行 182：`analyst_reports` + `trader_plan` |
| 3 | `safe-analyst` | 保守风险分析师 | 200 / 203 | `template_inputs` 行 203：同上 |
| 3 | `neutral-analyst` | 中性风险分析师 | 221 / 223 | `template_inputs` 行 223：同上 |
| 3 | `risk-manager` | 首席风控官 | 242 / 244 | `template_inputs` 行 245：`analyst_reports` + `trader_plan`；`terminal=true` 由 `workflows.json` 声明 |

- `summary` 不在 `agents.json`（无 agent_specs 条目），身份是 registry 固定节点（`registry.py:140` 的 `_STATIC_ROWS` 中 `summary` 行），提示词固定在 `app/engine/prompts/parts.py:4-43`。
- phase2/3 提示词模板里的输入占位由 `inputs.py` 渲染；分析师的 `data_tools` 列表以 JSON 行号定位：`agents.json:12-16`（financial-news）、`26-39`（china-market）、`46-49`（market）、`62-68`（social-media）、`76-86`（fundamentals）、`93-105`（short-term-capital）。

### 2.2 无依据统计数字 / 伪回测断言（示例，带行号）

**校验现状**：`validator.validate_analyst_prompt`（`validator.py:291-312`）只扫描 `roleDefinition` 中 ```` ``` ```` 围栏代码块内的文本，正则仅匹配
`\d+\s*次`、`置信度\s*\d{1,3}%\`、`概率\s*[<>=]?\s*\d{1,3}%\`、`样本\s*[<>=]?\s*\d+`（`validator.py:264-273`）；调用点在 `store._validate_analyst_entries`（`store.py:175-191`），只对 phase=1 条目生效。测试 `tests/engine/test_tool_layer_states.py:344-350` 断言当前种子全部通过校验——即**正文不在校验范围内**。

从 `agents.json` 抽取的正文（非代码块，`fence=False`）示例：

| # | 位置 | 原文片段（节选） | 问题 |
|---|---|---|---|
| 1 | `config/seeds/agents.json:24`（`china-market-analyst`） | 「封单量>流通市值5%：强势涨停，次日高开概率高」「封单量>流通市值5%：严重跌停，次日可能继续下跌」；输出模板「次日预期：[高开概率X%，可能继续涨停/可能开板回调]」 | 无回测/样本依据的「概率高/可能」断言与量化百分比占位 |
| 2 | `config/seeds/agents.json:44`（`market-analyst`） | 「历史回测准确率：[如有历史数据，可提供类似信号的历史准确率]」 | 要求模型填补「历史回测准确率」，系统并无该数据/回测工具，易被编造 |
| 3 | `config/seeds/agents.json:60`（`social-media-analyst`） | 「价格预测必须给出历史回测准确率」 | 强制输出无数据支撑的回测准确率 |
| 4 | `config/seeds/agents.json:91`（`short-term-capital-analyst`） | 「尾盘拉升（次日高开概率大）」「大单净流入≥3亿但股价涨幅<3%……确认为真实吸筹」「融资买入额/成交额>12%且个股涨幅>7%，次日高开低走概率显著上升（具体概率须以真实回测数据为准……）」；同字段也有「无回测支撑，不给概率」「本系统未提供回测工具……禁止编造样本数、概率与置信度」 | 正文仍含方向性概率断言；规则阈值与防编造约束并存，易互相冲突；占位符 `[X]次` / `[X]%` 合法 |

- 补充：对 14 个 `roleDefinition` 统计「非投资建议」「数据截止」均为 **0 次**；「不确定性」仅出现在分析师（0/5/10 次）与多空/中性少量出现，phase3 与 risk-manager、trader、research-manager 为 0；交易员/风险组提示词缺不确定性表达要求。
- 种子清洗历史：`docs/AGENTS.md` 项目经验（2026-12-05）记录过提示词清洗只删了点名几处，Git 历史未逐项验证；上述为当前文件实存内容。

### 2.3 输出契约（报告结构）定义位置与现状

- **机器强制契约 = `submit_report` 工具参数 schema**（`app/engine/orchestrator/workflow/submission.py`）：
  - 支持 6 类节点：`SUPPORTED_NODE_TYPES = ("analyst","debater","judge","trader","summarizer","terminal")`（`submission.py:61-63`）
  - analyst / debater / judge：仅 `content`（完整 Markdown 正文）（`submission.py:119-123,193-196`）
  - trader / terminal：`content` + `action`（枚举 买入/持有/卖出，必填）+ 可选 `target_price` / `confidence`(0-1) / `risk_score`(0-1) / `reasoning`（`submission.py:125-148,197-210`）
  - summarizer：`content` + `key_indicators`(entry_price/target_price/stop_loss/support_level/resistance_level) + `model_confidence`(0-100) + `risk_assessment`(level/score/description) + `analysis_summary` + `investment_recommendation` + `analysis_reference` + `final_signal`(Buy/Hold/Sell)（`submission.py:150-190`，必填 `_SUMMARIZER_REQUIRED` `submission.py:203-210`）
  - 提交失败时模型有界重试；模型未调用工具时降级 `final_text` 并标 `fallback_text`（`submission.py:379-397`；`pipeline/agents.py` 使用 `finalize_submission`）
- **摘要提示词与字段**：`app/engine/prompts/parts.py:4-43`（`SUMMARY_SYSTEM_PROMPT` 的 JSON 结构定义）；`summary_agent.py:16-29` 兜底默认值（`_DEFAULT_STRUCTURED_DATA`），失败/降级打 `degraded` 标记（`summary_agent.py:193-216,281-319`）。
- **分析师/辩论节点报告结构**：无统一 schema，仅靠 `roleDefinition` 中的 Markdown 模板（如 `market-analyst` 的「输出模板」、`financial-news-analyst` 的「数据来源声明表」）与 `prompts/builder.py` 的 `<report>` 包裹防注入约定；`registry.py:314-321` 提供报告标题解析。
- **契约不一致（具体）**：
  - `SUMMARY_SYSTEM_PROMPT` 要求 `analysis_reference` 为对象数组 `{"title","url","summary"}`（`app/engine/prompts/parts.py:31-35`），而 `submit_report` schema 定义为**字符串数组**（`submission.py:171-176`），`validate_submission` 直接 `[str(item) for item in reference]`（`submission.py:282-286`）——按提示词传对象会被 schema 拒收或字符串化成 dict 字面量，两者必须收敛为一种契约。
  - 结构化输出缺「数据截止时间」「数据新鲜度」「不确定性说明」「非投资建议提示」字段。前端仅在 `Reports/ReportDetail.vue:77-95` 与 `TaskReportPanel.vue:31` 有静态免责声明文案，报告提示词和 `structured_summary` 均无这些字段（全项目 `agents.json` 中「非投资建议」「数据截止」= 0 次）。

### 2.4 「指定截止时间只读此前公开数据」（as-of / 防前视）现状

**已具备的能力**：

- 参数与入口：`AnalysisParameters.analysis_date: Optional[datetime]`（`app/models/analysis.py:39`）；前端日期选择禁用未来日期（`SingleAnalysis.vue:679-681`）；任务执行格式化为 `YYYY-MM-DD`（`app/services/analysis/executor.py` 后台执行段）。
- 基准日注入工具：`app/engine/tools/datasources/registry.py:88-270` 的 `inject_args` 把 `current_date`→`trade_date` 注入 `daily_quotes`(101)、`intraday_quotes`(132)、`market_quotes`(142)、`fundamentals`(160)、`news`(169)、`sentiment`(178)、`knowledge_base`(190)、`daily_indicators`(250)，`china_market` 注入 `date`(205)、`dragon_tiger` 注入 `trade_date`(214)；预注入执行上下文来自 `agents.py:250-266,415-430`（`trade_date = state["trade_date"]`）。
- 行情窗口裁剪与校验：`market.py` `get_stock_data` 默认窗口锚定 `current_date`，`end_date > current_date` 截断（`market.py:140-156` 附近），`_validate_window` 调 `MCPToolValidators.validate_date_window`（`market.py:35-41`；`common/param_validators.py:160-190` 拒绝 `end_date > as_of`）；分钟线/指数/估值工具同样接收 `current_date` 并截断（`market.py:186-250,290-360`）。
- 新闻：`_filter_news_asof` 剔除 `publish_time > as_of` 的新闻（`news.py:133-158`），`get_stock_news` 个股/市场兜底均过滤（`news.py:176-195`）。
- 知识库：注入工具传 `as_of=current_date`（`datasources/knowledge.py:75-140`），检索层 `app/data/knowledge/retrieval.py:22-44` 用 `publish_ts <= as_of` 过滤。
- 记忆（反思教训）：`_filter_visible_asof` 过滤 `resolution_date > as_of`（`agents/utils/memory.py:13-24`）；`fetch_memory_brief(... as_of=state.get("trade_date"))` 在 trader、researcher、research_manager、risk_manager、generic 辩手处传入（`stage_2/trader.py:51`、`researcher_factory.py:221`、`research_manager.py:80`、`risk_manager.py:76`、`debaters/generic.py:262`）。
- 数据层时点查询能力：`DataInterface.read_latest(..., as_of_date=...)`（`app/data/core/interface.py:225-234`、`app/data/core/reader.py:384-396`）；因子引擎按 `announce_date <= trade_date` 过滤财务且行情窗口上界收到 trade_date（`app/data/factors/engine.py:198-285,433-460`）。

**缺口（历史分析仍可能读到未来信息的具体路径）**：

| # | 位置 | 问题 |
|---|---|---|
| 1 | `registry.py:123-128`（`financial_data` 工具）+ `fundamentals.py:172-240`（`get_company_performance_unified`） | `inject_args` 只有 `symbol`/`data_type`，**不注入 `current_date`**；默认 `end_date = get_current_date_compact()`（`fundamentals.py:222-224`）；读取 `financial_data` 时不按 `announce_date <= as_of` 过滤，历史分析能看到尚未披露的报告 |
| 2 | `fundamentals.py:26-110`（`get_stock_fundamentals`） | 只校验窗口 `validate_date_window`（`fundamentals.py:60`），随后 `read_with_refresh("CN","financial_data",symbol=symbol)` 读整表且输出含 `announce_date`（`fundamentals.py:85-105`），未用 `current_date` 过滤记录；港股/美股路径同样未过滤 |
| 3 | `registry.py:217-244`（`block_trade` / `money_flow` / `margin_trade`）+ `china_market.py:217-240`、`capital_flow.py:23-130` | 这三类工具无 `current_date`/`trade_date` 注入，默认 `end_date = get_current_date_compact()`（今天），历史分析会读到当日及之后数据 |
| 4 | `china_market.py:30-110`（`get_china_market_overview`） | 收到 `date` 参数（`registry.py:205`）但未使用：指数读 `di.read("CN","market_quotes",symbol=...)` 取最新（`china_market.py:63-77`）；板块直接实时调 akshare / eastmoney 直连（`china_market.py:88-110`），历史分析泄漏实时行情 |
| 5 | `sentiment.py:47,120-129` | 情绪统计调用 `_fetch_news_data(symbol, 20)` 未传/未用 `_filter_news_asof`（对比 `news.py:133-158`），且美股分支直接读全量 news（`sentiment.py:139-147`）；`current_date` 只用于打印 |
| 6 | `registry.py:267-270`（`basic_info`） | 无 as-of 注入，读取当前 basic_info（含名称/行业/市值口径等可能随时间变化的字段） |
| 7 | `app/models/analysis.py:39` | 后端 `analysis_date` 无「不得晚于今天」校验，仅前端 `disabledDate` 限制 |
| 8 | `app/services/analysis/executor.py` 预拉取段（`prefetch_data` 默认 True） | 历史分析同样拉取最新数据入标准库；因上述工具不过滤，库里新数据会被直接读到 |

### 2.5 投资期限贯通（对照 `docs/投资期限贯通.md`）

结论：**文档所述方案 A 已落地**，证据：

- 单一事实源 `app/core/horizons.py:17-75`：`AnalysisHorizon`(short/mid/long)、`HORIZON_DAYS`(7/20/60)、`HORIZON_LABELS`、`HORIZON_DEFAULT_POOL`、`horizon_days_of`、`max_wait_days`。
- 参数校验：`app/models/analysis.py:66-80`（非法值 422，None 兼容旧客户端）。
- 任务透传与结果记录：`app/services/analysis/executor.py:505-506`（`config["horizon"]`）、`:669`（result 写 `horizon`）。
- prompt 锚点：`app/engine/prompts/horizon.py:69-86` `build_horizon_anchor`（mid/long 注入、short/None 返回空串）；注入点 `orchestrator/agents.py:514-521,599`（分析师）、`stage_2/trader.py:103-106`、`stage_2/research_manager.py:63-69`、`stage_2/researcher_factory.py:199-205`、`debaters/generic.py:105-111,244-250`。
- 执行器物化传参：`workflow/executor.py` 的 `_materialize_node`（trader 行 52-56）、`_materialize_side`/`_materialize_judge`（101-175）、`_run_batch_stage` 调 `build_analyst_specs(..., horizon=config.get("horizon"))`。
- 结算与记分卡：`app/services/settlement_service.py:237`（登记 `horizon_days`）、`:450-453`（等待上限 `max_wait_days`）、`:503-504`（第 N 交易日出场）、`:729-742`（`by_horizon`）、`:939-958`（`horizon_days` 筛选）；`app/routers/settlement.py:23-60`。
- 前端：`SingleAnalysis.vue:112-126`（三档 radio，默认 `short` 行 483）、提交行 887；切档推荐池联动 `SingleAnalysis.vue:594-620`；详情侧栏展示 `TaskDetailSidebar.vue:49-51,307-310`。
- 与文档一致的边界：风险组辩手/risk-manager/summary 不注入锚点（`horizon.py` 模块说明）；观点级期限（方案 B）未实现（`docs/投资期限贯通.md:83-85`）；golden 红线要求 horizon 不进 spec/state（文档 §8）。

### 差距清单（§2 方向三）

1. 重写/清理 `agents.json` 正文中的无依据概率与伪回测表述（`agents.json:24,44,60,91` 等）；把提示词统计断言校验从「只查 ``` 代码块」扩到正文并重跑测试（改 `validator.py:264-312`）。
2. 固化输出契约：在 `structured_summary`/报告模板中加入 `data_cutoff`、`freshness`、`uncertainty`、`non_investment_advice` 字段；统一 `analysis_reference` 的对象/字符串定义（`parts.py:31-35` vs `submission.py:171-176,282-286`），让提示词由同一 schema 生成。
3. 补全 as-of：给 `financial_data` / `fundamentals` / `money_flow` / `margin_trade` / `block_trade` / `basic_info` 注入分析日期并按 `announce_date`/`trade_date`/`publish_time` 过滤；`sentiment` 改用 `_filter_news_asof`；`china_market` 改用基准日历史数据而非实时 akshare/eastmoney。
4. 后端校验 `analysis_date` 不得晚于当前日，并在执行上下文统一提供 `as_of` 给所有数据工具（当前逐工具手写注入，易漏）。
5. 补齐「指定历史日只读此前公开数据」的自动化泄漏测试（现有测试只覆盖 memory_asof/news/date_window，见 §7）。
6. 扩展投资期限：让风险裁决与最终摘要在提示词中显式感知期限；增加一次端到端分析验证 `horizon` 在 prompt、结果、结算、记分卡全链路的表现。
7. 输出模板逐步从自由文本提示词迁到 `submit_report` 结构化字段或确定性校验；`summary` 摘要节点改从工作流声明的输入槽取值而非固定四键（`summary_agent.py:120-150`）。

---

## 3. 方向六：工作流模块化与可扩展性（问题 3）

### 3.1 声明式规格模块职责与行数

| 文件 | 行数 | 职责 |
|---|---:|---|
| `app/engine/orchestrator/workflow/spec.py` | 264 | Pydantic v2 模型：NodeType/Execution/NodePool/InputSlot/NodeSpec/NodeRef/Stage 三型/TerminalSpec/WorkflowSpec/StageOverride/CompileParams（frozen） |
| `store.py` | 628 | `agent_specs` 与 `workflow_specs` 两集合读写；30s 进程缓存 + 写后失效；DB 不可达降级种子；builtin/seed_hash/tombstone；默认工作流存 `system_configs.default_workflow_slug`；种子 upsert（内置 hash 变化覆盖升级、用户版不动、tombstone 不复活） |
| `seeds.py` | 113 | 定位 `config/seeds/`（`AGENT_CONFIG_DIR` 或向上探测）、读 `agents.json`/`workflows.json`、`agent_spec_hash`（sha256 规范化 JSON）、`find_seed_phase` |
| `seeder.py` | 280 | 启动同步 `sync_agent_specs` / `sync_workflow_specs` / `sync_all`；旧 YAML 首次迁移（phase1-3 yaml、default.yaml）；单条种子校验失败跳过并记 ERROR |
| `loader.py` | 105 | `load_workflow_by_slug`（DB 权威→pydantic→结构+锚点校验，spec_hash 缓存）；`default_workflow_slug`；`check_required_inputs` |
| `validator.py` | 366 | 结构校验（stage id 唯一、节点 ref 解析、辩论≥2 方且有 judge、terminal 写入者、report_key 唯一等）；输入连线可达性 `validate_inputs`/覆盖 `validate_inputs_coverage`；提示词代码块统计校验；内置节点↔registry 锚点 |
| `compiler.py` | 260 | 纯函数 `compile_workflow(spec, params, spec_hash)` 产出 `CompiledPlan`；旧 API 映射 `params_from_legacy_config`；`REPORT_VIEWS`（investment/risk/generic）；`_memory_reflections` |
| `executor.py` | 526 | `run_compiled` 按 plan 遍历 stages；节点物化工厂（`_materialize_node`/`_materialize_side`/`_materialize_judge`）；batch 并发、辩论公平轮次与 barrier、事件、进度、重试、计时；输入槽快照注入 |
| `plan.py` | 159 | `PlannedNode/PlannedBatch/PlannedDebate/PlannedSingle/MemoryReflection/CompiledPlan` 与快照方法 |
| `inputs.py` | 183 | `resolve_reports/resolve_field/resolve_inputs`、`render_template`（`{{inputs.*}}` 占位符）、`format_report_bundle`、`check_required_sources` |
| `debate.py` | 81 | 辩论组拓扑 `DebateGroup`/`DebateNodeBinding`、内置 side key 映射 |
| `submission.py` | 397 | `submit_report` schema、参数校验、提交盒、黑板写入与 `report_ready` 事件 |
| `registry.py` | 363 | 身份注册表：9 个非分析师节点静态段 + phase1 分析师动态段，slug/node_name/event_key/report_keys/kind/progress 文案 |
| `pipeline.py` | 310 | `PipelineDeps`、`run_pipeline`、合并/事件/进度工具函数 |
| `workflow/loader.py` 等合计 | — | 测试 `tests/engine/workflow/test_store.py:21-281` 覆盖种子加载、降级、内置升级、tombstone、提示词校验接入 |

### 3.2 `config/seeds/workflows.json` 内容摘要

- 顶层 `format_version: 1`；`workflows` 数组**只有 1 条**：
  - `slug: default-4stage`，`name: 默认四阶段分析`，`version: 1`，`enabled: true`，`builtin: true`（`workflows.json:4-11`）
  - `terminal`: `decision_field=final_trade_decision`、`signal_fallback=[final_trade_decision, investment_plan, risk_debate_state.judge_decision, trader_investment_plan]`、`summary_node=summary`（`workflows.json:11-23`）
  - `nodes` 9 个（`bull-researcher`/`bear-researcher`/`research-manager`/`trader`/`risky-analyst`/`safe-analyst`/`neutral-analyst`/`risk-manager`/`summary`），每个声明 type/execution/memory/node_name/event_key/report_keys/terminal/builtin（`workflows.json:24-141`）
  - `stages` 5 段：`analysts`(parallel_batch, pool=phase1_analysts, concurrency=5) → `research_debate`(debate, rounds=1, judge=research-manager) → `trader`(single) → `risk_debate`(debate, rounds=1, judge=risk-manager) → `summary`(single)（`workflows.json:142-244`）
- 种子注入与降级：`store._seed_workflow_docs`（`store.py:403-417`），DB 空/异常时只读降级；`seeder.sync_workflow_specs`（`seeder.py:259-269`）。

### 3.3 新增一个工作流是否要改核心代码

**仅通过规格/API/前端即可完成的**（不改核心代码）：

- 新建自定义工作流（复制现有或空白画布）：`POST /api/workflows`（`routers/workflows.py:134-149`），前端 `WorkflowManagement.vue:98-131`（来源 复制/空白）、`WorkflowEditor.vue`（表单 + 画布 `Canvas/` 组件；内置只读、复制/编辑/校验/保存，`:25-37,765-800`）。
- 复用内置 9 节点与 phase1 分析师；用 `/api/agents` 新建或 fork 智能体（`routers/agents.py:150-269`）并让自定义工作流 `nodes` 引用（测试 `tests/routers/test_agents_api.py:225-232` `test_forked_agent_usable_in_workflow`）。
- 自定义 N 方辩论（2 内置研究员 + 自定义辩手 + 自定义 terminal judge，`report_view=generic`）经 validator/compile/run_compiled 真实执行：`tests/engine/workflow/test_nside_debate.py:1-20,227-260,476-570` 已验证（无 mock，真实子类 LLM 客户端）。

**仍必须改核心代码 / 当前不支持的点**：

1. **任意类型智能体单节点执行**：`executor._materialize_node` 的 `factories` 只有 `trader` / `summary`，其他 slug 直接抛 `RuntimeError("节点 ... 无内置工厂绑定（仅支持内置 single 节点）")`（`executor.py:42-87`）。`docs/superpowers/specs/2026-09-15-agent-free-orchestration-design.md:3-4` 自述「状态：已获用户批准的方向性设计，待实施」，S1/S2/S3 场景被它列为现状阻塞点。
2. **batch 成员串行连线**：`compiler.py:213-229` 对 `ParallelBatchStage` 只取 `ref.ref`，`NodeRef.inputs` 丢失；`plan.py:56-80` 只有 `PlannedDebate`/`PlannedSingle` 带 `inputs`；测试 `test_stage_inputs.py:70` 明确断言 `test_batch_stage_has_no_inputs`。
3. **分析师进辩论组**：`validator.py:230-240` 要求 debate sides 必须是 `spec.nodes` 中节点，且 phase1 池分析师不能作为辩手（错误「未命中 nodes 库（辩手不可来自 phase1 池）」）；执行侧 `_materialize_side` 对非内置 slug 走 generic 单轮（无工具能力）。
4. **新执行语义/节点类型**：`NodeType` 固定 6 值（`spec.py:27-41`），`submission.SUPPORTED_NODE_TYPES` 固定 6 值（`submission.py:61-63`），`Execution` 固定 `tool_loop`/`single_turn` 且与类型强绑定（`spec.py:119-130`）。新增类型要改 `spec.py`、`registry.py`、`executor.py`、`submission.py`。
5. **新辩论报告视图**：`REPORT_VIEWS` 只注册 `investment`/`risk`/`generic`（`compiler.py:36-44`），新视图需在代码注册并改 `state.py` 派生函数。
6. **记忆槽位**固定 5 个 `bull/bear/invest_judge/trader/risk_manager`（`spec.py:60`、`plan.py` `MEMORY_SLOT_FIELDS`）；新节点要用记忆需改代码。
7. **摘要节点槽位**硬编码 4 个报告键与字段（`summary_agent.py:120-150`），`terminal.decision_field` 与 `signal_fallback` 的语义仍假设内置报告键命名。
8. **agent-free 设计的附加能力未实现**：DAG 依赖推导/Kahn 拓扑排序、`tools_enabled`、`NodeRef.disabled`/`SingleStage.disabled`、所有智能体默认带工具、节点运行状态徽标（grep `tools_enabled|disabled|Kahn` 在 `spec.py/compiler.py/validator.py` 均无命中；设计文档 §4-5）。
9. **新增工作流文档/端到端验收**：未发现「如何新增一个工作流」开发者文档（`grep` 仅命中 `docs/任务目标.md:185` 与 `docs/research/2026-12-17-research-methodology.md:79` 的要求本身）；没有自动化测试覆盖「仅规格/注册/配置新增一个**完整**新工作流并端到端跑通」（现有 `test_nside_debate.py` 依赖内置 bull/bear + generic 辩手/judge + summary，`test_workflows_api.py` 只测 CRUD/校验，`test_golden_equivalence.py` 锁默认工作流等价）。

### 3.4 版本管理 / 试运行 / 运行记录

- **版本管理**：只有 schema 版本号 `WorkflowSpec.version: int = 1`（`spec.py:219`）和内容 hash `seed_hash`（`seeds.py:103-107`、`store.py:573-611`）。保存工作流是覆盖式 `update_one({"$set": {"spec": spec, "updated_at": now}})`（`store.py:476-499`），没有修订历史、回滚、diff 或审计记录。删除自定义工作流是逻辑删除 `deleted=True`（`store.py:501-505`、`routers/workflows.py:191-205`）；内置只读、PUT/DELETE 403（`routers/workflows.py:58-65`），智能体内置也 403（`routers/agents.py:43-50`）。
- **启停**：`spec.enabled` 字段存在（`spec.py:223`），前端 WorkflowEditor 表单「启用」开关（`WorkflowEditor.vue:111-113`）经全量 PUT 保存；无独立 enable/disable 端点；停用工作流不可设为默认（`routers/workflows.py:214-216`）。
- **试运行**：无真实执行试运行（dry-run）。只有 `POST /api/workflows/validate`（schema/结构校验恒 200）与 `POST /api/workflows/validate-run`（编译 `CompileParams` + `check_required_inputs`，返回 stages 摘要/total_units，恒 200）（`routers/workflows.py:224-260`）；前端编辑器「校验」按钮调 `workflowApi.validate`（`WorkflowEditor.vue:25,765-791`），分析页调 `validate-run`（`SingleAnalysis.vue:571-580`）。无执行事件/报告/样例数据。
- **运行记录**：无独立 `workflow_runs` 集合或按工作流的运行历史 API/页面（grep `workflow_runs|dry_run|试运行` 无实现命中）。执行计划快照随分析任务存入 `analysis_tasks.workflow_snapshot`（`pipeline.py:274`、`app/services/analysis/reports.py:330-378`），任务列表接口特意排除该字段（`app/services/analysis/tasks.py:265-267,382-385`）；可按任务回看（`TaskDetailSidebar`），但不能按工作流统计运行次数/成功率/历史版本。

### 3.5 管理 API 与前端页面

- **API**：
  - `app/routers/workflows.py`（260 行，prefix `/api/workflows`，`tags=["Workflows"]`）：`GET ""` 列表（含校验状态/默认标记）`:95-131`；`POST ""` 新建 `:134-149`；`GET "/{slug}"` `:152-167`；`PUT "/{slug}"` 更新 `:170-188`；`DELETE "/{slug}"` 软删除 `:191-205`；`POST "/{slug}/default"` 设默认 `:208-221`；`POST "/validate"` `:224-234`；`POST "/validate-run"` `:237-260`。没有 clone/版本/试运行/运行记录端点（复制由前端 GET+POST 实现，`WorkflowManagement.vue:287-293`）。
  - `app/routers/agents.py`（269 行，prefix `/api/agents`）：`GET ""` 列表含 builtin/引用计数/身份补充 `:118-147`；`POST ""` 新建 `:150-167`；`GET "/{slug}"` `:170-189`；`PUT "/{slug}"` `:192-213`；`DELETE "/{slug}"`（内置 403、被引用 409）`:216-236`；`POST "/{slug}/fork"` `:239-269`。
  - 前端 API 封装 `frontend/src/api/workflows.ts`（201 行）：`workflowApi`（list/get/create/update/remove/setDefault/validate/validateRun）与 `agentApi`（list/get/create/update/remove/fork）。
- **前端页面/路由**：
  - `/settings/workflows` → `Settings/WorkflowManagement.vue`（503 行，路由 `frontend/src/router/index.ts:423-430`）：列表卡片（内置/默认/校验失败/停用标签）、新建对话框（复制现有/空白画布）、复制、删除、设为默认、进入编辑/查看。
  - `/settings/workflows/:slug/edit` → `Settings/WorkflowEditor.vue`（1060 行，路由 `index.ts:432-439`）：表单/画布双视图、内置只读横幅、校验/保存、复制为自定义副本；画布组件 `frontend/src/components/Workflow/Canvas/`（AgentPalette/CanvasStage/NodeCard/PropertyPanel/StageBand/edgeRules/specMutation/stageAddInteraction 等 7 个文件）+ `WorkflowSelector/NodeSelectGrid/StageSwitches/RunPlanPreview/BindingEditor`。
  - `/settings/agents` → `Settings/AgentManagement.vue`（878 行，路由 `index.ts:414-421`）：智能体库列表/单条 CRUD/fork。
  - 分析页集成：`SingleAnalysis.vue` / `BatchAnalysis.vue` 使用 `WorkflowSelector`（`SingleAnalysis.vue:127-129`、`BatchAnalysis.vue:137`）、`NodeSelectGrid`、`StageSwitches`、`RunPlanPreview`。

### 差距清单（§3 方向六）

1. 落地 agent-free 编排设计：DAG 连线自动拓扑排序、任意类型智能体独立/串行执行、`tools_enabled`/`disabled`、分析师进辩论组、工具能力通用化（改 `spec.py`、`compiler.py`、`validator.py`、`executor.py` 并配测试）。
2. 为工作流增加修订版本（revision）与版本历史/回滚/变更审计，区分 schema `version` 与内容修订号；提供启停独立操作与克隆 API。
3. 实现试运行（编译+可选样例/空跑执行，不产生正式任务或生成隔离运行记录）与按工作流的运行记录查询（聚合 `workflow_snapshot`/任务状态/耗时/失败原因）及前端页面。
4. 编写「如何新增一个工作流」开发者文档与可运行示例（覆盖新节点、新报告视图、新阶段类型的注册扩展点）。
5. 增加「仅规格/注册/配置新增完整工作流并端到端执行」的自动化测试（当前 N 方辩论覆盖不含自定义 single/batch 新节点）。
6. 把筛选、预测验证、复盘学习等新流程迁移为工作流定义（当前仅分析/N 方辩论使用 spec；筛选为专用服务链路，见 §4）。
7. 调整内置节点身份表与种子锚点机制，使新增内置节点只需在一个注册点声明（当前 registry 静态表 + seeds + 锚点测试需同步改，`registry.py:81-150`、`validator.py:315-352`）。

---

## 4. 方向七：选股与筛选体系（问题 4）

### 4.1 现状结构与入口

- 后端路由 `app/routers/screening.py`（298 行，prefix `/api/screening`，`tags=["Screening"]`）：
  - `GET /fields` 字段配置 `:60-84`；`POST /run` 自定义条件或策略 `:170-224`（策略分支 `:173-191`，自定义走增强服务 `:193-220`）；`GET /strategies` `:227-234`；`GET /daily` `:237-247`；`POST /insights` L1 快速研判 `:250-269`；`GET /insights/quota` `:272-280`；`GET /industries` `:283-298`。
- 服务层：
  - `app/services/enhanced_screening_service.py`（330 行）：`screen_stocks` 条件分析→DB/传统路径选择 `:34-162`；异常兜底返回空结果 `:164-175`；`get_industries` 聚合 `:238-318`。
  - `app/services/enhanced_screening/utils.py`（83 行）：`analyze_conditions` 根据字段是否在 `BASIC_FIELDS_INFO` 与技术类型选择路径 `:10-50`；`convert_conditions_to_traditional_format` 扁平均为 AND `:53-83`。
  - `app/services/database_screening_service.py`（61 行，薄壳）→ `app/data/query/screening_query.py`（715 行）四阶段跨集合查询（`daily_indicators`/`basic_info`/`market_quotes`/`financial_data`）：`screen_stocks` `:77-170`，合并 `:487-559`（ma20/rsi/kdj/macd 等固定返回 None `:544-551`），排序 `:561-591`，条件转换 `:667-688`，比较 `:690-714`。
  - `app/services/screening_service.py`（287 行）：传统逐股路径 `run` `:82-225`（复权行情 + 指标计算 pandas），`_get_universe` `:246-287`；DSL 求值在 `app/services/screening/eval_utils.py`（172 行，支持嵌套 AND/OR 与 `cross_up`/`cross_down` `:34-171`）。
  - `app/services/screening/strategy_service.py`（178 行）：L0 策略模板加载、过滤、风格评分排序、每日推荐生成/落库。
  - `app/services/screening/insight_service.py`（255 行）：L1 单次 LLM 研判，按用户日配额，审计落 `screening_insights`。
  - `app/models/screening.py`（347 行）：`OperatorType` 11 种操作符 `:10-23`、`ScreeningCondition` `:33-40`、`BASIC_FIELDS_INFO` 字段定义 `:103-347`。
- 前端：`frontend/src/api/screening.ts`（152 行）接口 `run/getFields/getIndustries/getStrategies/runStrategy/getDaily/postInsights/getInsightQuota`；`frontend/src/views/Screening/index.vue`（929 行）三个 Tab：今日推荐（`DailyTab.vue` 200 行）、策略选股（`StrategyTab.vue` 440 行）、自定义条件（`index.vue` 内）；常量中文标签 `frontend/src/constants/screening.ts`（`FACTOR_LABELS`/`formatSignals`）。

### 4.2 条件表达式与多因子能力

- **条件表达式（自定义筛选）**：
  - 前端表单固定字段集合：行业多选、市值范围（小/中/大）、PE/PB/ROE 上下限、涨跌幅范围、「成交量」档位（映射到成交额 amount，见 §5.5 bug）；技术形态选择项被 `v-if="false"` 隐藏（`Screening/index.vue:198-224`），且不发送任何技术指标条件（注释 `Screening/index.vue:538-539`）。
  - 前端只发扁平 `{logic:'AND', children}`（`Screening/index.vue:556-567`）；后端 `_convert_legacy_conditions_to_new_format` 只遍历顶层 `children`，**完全忽略 `logic` 与嵌套 children**（`app/routers/screening.py:87-166`）；做字段同义词映射（`market_cap→total_mv` 等）与市值单位换算（万元→亿元 `:145-154`）。
  - DB 路径支持操作符 `>` `<` `>=` `<=` `==` `!=` `in` `not_in` `contains` + `between`（`screening_query.py:69-78,667-688`）；传统路径额外支持 `cross_up/cross_down` 与嵌套 AND/OR（`eval_utils.py:34-171`），但前端无法构造这些条件。
  - 策略路径叠加 `extra_conditions` 仅允许因子字段 + `industry` 白名单（`routers/screening.py:179-181`），由 `StrategyService._match` 按 **AND** 全部满足过滤（`strategy_service.py:22-30,141-150`）。
  - 排序：自定义路径固定 `order_by=[{field:'market_cap', direction:'desc'}]`（`Screening/index.vue:568`），用户不可选字段/方向；策略路径按 `score_<style>` 降序（`strategy_service.py:77-81`）；后端策略分支忽略 `offset`（`routers/screening.py:182-184`）。
  - 分页：自定义路径前端一次取 `limit:500` 后本地分页（`Screening/index.vue:569`）；策略路径 `top_n`/limit（默认 30）。
- **多因子打分能力**：
  - 因子引擎 `app/data/factors/engine.py`（约 500 行）：日线/复权/资金/估值/财务批量向量化算 19 因子并写 `factor_scores`（模块头 `:1-10`，`compute_factors` `:198-285`）；行业内百分位排名 + 三风格加权分（`app/data/factors/scoring.py:25-78`），风格权重与因子分组来自 `config/screening/strategies.yaml`（`score_weights` `:6-23`、`factor_groups` `:25-31`，配置校验 `strategy_config.py:54-78`）。
  - 得分 = 组权重 × 组内可用因子均分（覆盖率 ≥30% 才评分，否则 `score=None`，`scoring.py:17,59-78`）；策略模板按 style 选对应分数排序（`strategy_service.py:77-80`）。
  - 自定义筛选路径无评分/排名，仅过滤+单字段排序；不支持用户自定义因子权重/公式。

### 4.3 预设策略模板与解释、结果存储/导出

- **预设模板**（`config/screening/strategies.yaml`，共 6 个，`:33-91`）：
  | id | 名称 | 风格 | 行 |
  |---|---|---|---|
  | `volume_breakout` | 放量突破主升初期 | short_term | `:34` |
  | `trend_pullback` | 强趋势回调买点 | short_term | `:45` |
  | `oversold_rebound` | 超跌反弹 | short_term | `:55` |
  | `high_roe_low_val` | 高ROE低估值 | value | `:63` |
  | `quality_growth` | 质量成长 | value | `:73` |
  | `steady_inflow` | 资金持续流入 | short_term | `:83` |
  - `GET /api/screening/strategies` 返回 id/name/description/style/top_n/is_default/filters（`strategy_service.py:42-50`）；未发现面向用户的策略说明文档（每个模板只有一行 description，无独立「含义/适用场景/风险提示」文档）。
  - 解释性：策略结果返回 `signals`（英文串）+ `signal_items`（结构化 field/op/value）+ `factors` 关键因子子集（`strategy_service.py:33-37,153-178`）；前端展开行展示因子标签与入选信号（`StrategyTab.vue:91-112`）；自定义结果无逐条件命中解释。
- **结果存储**：
  - 每日推荐由 worker 定时任务生成并写入 `screening_recommendations`（`strategy_service.py:111-136`；调度挂点 `app/worker/scheduler_setup.py:141,297`；因子批算任务 `app/data/scheduler/jobs/cn/__init__.py:197` `CNFactorScoreJob`）；`GET /daily` 读最新落库（`strategy_service.py:91-109`）。
  - L1 研判审计写 `screening_insights`（`insight_service.py`）；自定义筛选和策略即时运行结果**不持久化**（除每日推荐外）。
- **结果导出**：
  - 自定义筛选结果页「导出结果」按钮调用 `exportResults`，实现仅为 `ElMessage.info('导出功能开发中...')`（`frontend/src/views/Screening/index.vue:251-254,738-741`）——**未实现**。
  - `StrategyTab.vue`、`DailyTab.vue` 均无导出按钮或导出 API；后端也无筛选结果导出端点。

### 4.4 数据缺失 / 新股 / 停牌 / ST 处理规则

- **因子/策略路径**：因子引擎剔除名称含 `ST` 的股票（`engine.py:215`），并要求日线窗口内记录数 ≥ `MIN_QUOTE_ROWS=60`（`engine.py:90,265`），同时覆盖「上市不足 60 日的新股」与「长期停牌」；可选数据域（资金流/估值/财务）缺失时对应因子置 NaN 不阻塞（`engine.py:5-6,414-430`）；质量因子按 `announce_date <= trade_date` 取最新报告期（`engine.py:433-460`）；风格评分覆盖率 < 30% 时 `score=None`（`scoring.py:17,59-78`），策略过滤中 None 比较为 False，排序时 `(score is not None, score)` 置后（`strategy_service.py:74-79`）。
- **自定义条件路径**：
  - DB 路径无 ST/停牌/新股显式规则（`screening_query.py` 未见 `suspended`/停牌/上市天数过滤；`_BASIC_INFO_FIELDS` 仅用于字段分类）；各集合按 `data_source == 首选源` 取数（`_query_indicators` `:281-317`、`_fetch_basic_info` `:346-360`），缺失字段不满足条件（`_compare`/None 过滤，`:395-409,691-714`）；`total_mv`/`pe_ttm` 等取每股最新一行（`:411-452`），无日期时点选择（`date`/`adj` 参数在 DB 路径未生效，`EnhancedScreeningService._screen_with_database` 未传 date/adj `:183-198`）。
  - 传统路径：每只股票逐个读复权日线，无数据直接跳过（`screening_service.py:82-130`），异常写 DEBUG 跳过（`:215-220`）；基本面缺失时 `passes=False`（`:188-200`）。
  - 缺失说明/提示：结果不返回「因缺失被剔除数量/原因」；`EnhancedScreeningService.screen_stocks` 捕获所有异常并返回 `{total:0, items:[], source:"error", error:...}`（`:164-175`），路由仍 `ok(ScreeningResponse(total=0, items=[]))`（`routers/screening.py:220`），前端提示「筛选完成，找到 0 只股票」（`Screening/index.vue:619`），错误被静默吞掉。
- **与其它模块打通**：
  - 筛选结果可跳转单股/批量分析：`Screening/index.vue:650-700`（`batchAnalyze`/`analyzeSingle` → 路由 query `stocks`/`stock`/`market`），`StrategyTab.vue:270-280`、`DailyTab.vue:129-140` 跳转 `SingleAnalysis`/`StockDetail`。
  - L1 快速研判打 `POST /api/screening/insights`，按用户日配额（`insight_service.py:63-160`，`routers/screening.py:250-280`）。
  - 未迁入工作流体系（`config/seeds/workflows.json` 只有分析流；`workflows` 目录 grep 无 screening 定义）；未与预测验证、知识库、复盘学习打通。

### 差距清单（§4 方向七）

1. 实现完整条件表达式：嵌套 AND/OR、字段-字段比较、通用操作符，贯通前端构造器、DB 路径与传统路径（当前 `routers/screening.py:87-166` 丢弃 logic/嵌套，前端固定表单）。
2. 实现条件式排序、后端分页、结果持久化与导出，替换 `Screening/index.vue:738-741` 占位，并为策略/每日推荐页补导出。
3. 把自定义条件筛选纳入多因子打分与解释（复用 `scoring.py` 与 `strategies.yaml` 权重），支持保存/克隆自定义策略模板与用户权重。
4. 明确并实现新股/停牌/ST/数据缺失规则：返回剔除原因/样本量与数据时效，消除 `EnhancedScreeningService` 吞异常（`:164-175`）导致的「0 条成功」。
5. 修正「成交量」标签映射到成交额（`amount`）的口径（`Screening/index.vue:188-192` vs `:548-557`），并补日期/复权参数在 DB 路径的生效。
6. 补每个预设策略的用户文档（含义、适用场景、风险提示、依赖数据域与更新时效），并在前端展示。
7. 将筛选定义迁移为工作流（或注册为工作流节点），打通筛选 → 历史时点预测验证 → 知识库经验注入。

---

## 5. 方向二：Web 界面与交互重构（问题 5）

### 5.1 `frontend/src/views/` 顶层目录与页面清单

> `frontend/src/views/` 下共有 17 个顶层目录；除 `About`、`AiChat` 外均含页面级组件。文件与行数来自 `find frontend/src/views -type f` 与 `wc -l`。

| 顶层目录 | 文件清单 |
|---|---|
| `About/` | `index.vue`、`constants.ts`、`components/{ContactFooter,FeatureGrid,HeroSection,ProjectInfoSection,TechStackSection}.vue` |
| `AiChat/` | `index.vue`、`components/{InputBox,MessageList,SessionSidebar,StreamingText}.vue` |
| `Analysis/` | `SingleAnalysis.vue`(1606)、`BatchAnalysis.vue`(1349)、`TaskDetail.vue`(584)、`BatchDetail.vue`(618) |
| `Auth/` | `Login.vue` |
| `Dashboard/` | `index.vue` |
| `Data/` | `index.vue`(386) |
| `Error/` | `404.vue` |
| `Favorites/` | `index.vue` |
| `Knowledge/` | `index.vue`(760) |
| `Learning/` | `index.vue`(783)、`Category.vue`(624)、`Article.vue`(1032) |
| `Reports/` | `index.vue`(480)、`ReportDetail.vue`(1265)、`TokenStatistics.vue`(772) |
| `Screening/` | `index.vue`(929)、`StrategyTab.vue`(440)、`DailyTab.vue`(200) |
| `Settings/` | `index.vue`(579)、`AgentManagement.vue`(878)、`CacheManagement.vue`、`ConfigManagement.vue`、`MCPManagement.vue`、`SkillsManagement.vue`、`UsageStatistics.vue`、`WorkflowManagement.vue`(503)、`WorkflowEditor.vue`(1060)、`components/{DataSourceConfigDialog,DataSourceGroupingDialog,LLMConfigDialog,MarketCategoryDialog,MarketCategoryManagement,McpServerFormDialog,ProviderDialog,SortableDataSourceList}.vue` |
| `Settlement/` | `index.vue`(1113) |
| `Stocks/` | `Detail.vue`(1521) |
| `System/` | `DatabaseManagement.vue`、`LogManagement.vue`、`OperationLogs.vue`、`SchedulerManagement.vue`(1189) |
| `Tasks/` | `TaskCenter.vue`(512) |

公共组件（与页面直接相关）：`components/Analysis/{TaskDetailSidebar,LiveReportPanel,TaskReportPanel,ProcessPanel,StreamingBubble,ChatTimeline/*}`、`components/Workflow/{WorkflowSelector,NodeSelectGrid,StageSwitches,RunPlanPreview,BindingEditor,Canvas/*}`、`components/Data/{DataOverview,SyncManager,SourceConfig}`、`components/Settlement/SettlementBadge`。

### 5.2 `frontend/src/router/index.ts` 路由结构（631 行）

- `/` redirect `/dashboard`（`:21-22`）；`/paper/:name.md` redirect 到 `/learning/article/:name`（`:26-29`）
- `/dashboard`（`:32-52`）→ `Dashboard/index.vue`
- `/analysis`（`:54-90`）：children `single`（SingleAnalysis）、`batch`（BatchAnalysis）、`tasks/:taskId`（TaskDetail）、`batches/:batchId`（BatchDetail）
- `/screening`（`:92-113`）→ `Screening/index.vue`
- `/ai-chat`（`:115-136`）→ `AiChat/index.vue`
- `/favorites`（`:138-160`）→ `Favorites/index.vue`
- `/data`（`:162-182`）→ `Data/index.vue`；旧路径 `/settings/data`/`/settings/sync`/`/settings/sources`/`/data/sync`/`/data/quality`/`/data/viewer`/`/data/sources` redirect `/data`（`:184-190`）
- `/knowledge`（`:193-213`）→ `Knowledge/index.vue`
- `/learning`（`:215-253`）：children `''`（index）、`:category`（Category）、`article/:id`（Article）
- `/stocks`（`:255-280`）：child `:code`（Stocks/Detail.vue）
- `/tasks`（`:282-298`）→ `TaskCenter.vue`；redirects `/queue`、`/analysis/history`（`:300-301`）
- `/settlement`（`:303-325`）→ `Settlement/index.vue`
- `/reports`（`:327-365`）：children `''`（index）、`view/:id`（ReportDetail）、`token`（TokenStatistics）
- `/settings`（`:367-501`）：children `''`（Settings/index）、`config`、`mcp`、`skills`、`agents`、`workflows`、`workflows/:slug/edit`、`database`、`logs`、`system-logs`、`cache`、`usage`、`scheduler`
- `/login`（`:503-512`）；`/about`（`:524-533`）；`/:pathMatch(.*)*` → `Error/404.vue`（`:535-544`）
- 全局守卫：`requiresAuth` 跳 `/login`、`requiresAdmin` 等待角色后校验并跳 `/dashboard`（`:556-631` 守卫段）；路由错误统一 `ElMessage.error('页面加载失败，请重试')`。

### 5.3 单股分析全流程（从选股到出报告）

1. **入口**：
   - 筛选页自定义条件结果行「分析」按钮 `analyzeSingle` → 路由跳转 `/analysis/single?stock=代码&market=A股`（`Screening/index.vue:681-700`）；批量按钮 `batchAnalyze` → `/analysis/batch?stocks=...&market=...`（`:650-679`）。
   - 策略选股/今日推荐：`StrategyTab.vue:270-280`、`DailyTab.vue:129-140` 跳 `SingleAnalysis`；`Stocks/Detail.vue`、`Dashboard` 亦可进入。
   - `SingleAnalysis.vue:755-774` `applyRouteQuery` 读取 `route.query.stock/market` 并自动识别市场；`onMounted` 与 `route.query` 变化都会调用（`:824,833-835`）。
2. **配置表单（单页表单，**无向导/步骤条**，未见 `el-steps`）**：
   - 股票代码输入 + 格式校验（`SingleAnalysis.vue:49-68`）
   - 市场类型：A股/美股/港股（`:70-95`）
   - 分析日期（`:98-110`，默认 `analysisDate: new Date()` `:481`，未来日期禁用 `disabledDate` `:679-681`）
   - 投资期限三选一 radio（`:112-126`，默认 `short`；切档时 `onHorizonChange` 提示同步推荐分析师池 `:389,594-620`）
   - 工作流选择 `WorkflowSelector`（`:127-129`），加载 spec 后渲染 `NodeSelectGrid` 智能体选择（`:133-143`）与 `StageSwitches` 阶段开关/轮数（`:169-174`）及 `RunPlanPreview` 运行计划预览（`:178-182`），并通过 `POST /api/workflows/validate-run` 做裁剪依赖校验（`:571-580`）
   - 「分析前获取最新数据（prefetch）」开关（`:156-166`，默认 true `:486`）
   - 右侧「高级配置」：分析师模型、辩论模型下拉（`:202-285`）、语言
   - 提交按钮「开始智能分析」（`:186-199`）
3. **提交**：`submitAnalysis`（`SingleAnalysis.vue:838-930`）构造 `SingleAnalysisRequest`：`symbol`、`stock_code`、`workflow_slug`、`parameters`（`market_type`、`analysis_date`、`selected_analysts`、`selected_nodes`、`stage_overrides`、`horizon`、`language`、`analyst_model`、`debate_model`、旧 `phaseN_*` 兼容映射、`mcp_tools`、`prefetch_data`）→ `POST /api/analysis/single`（`frontend/src/api/analysis.ts:166-168`）。
   - 后端 `submit_single_analysis`（`app/routers/analysis.py:28-86`）：`create_analysis_task` 写 `analysis_tasks`（`app/services/analysis/tasks.py:60-124`），返回 `{task_id}`，用 FastAPI `BackgroundTasks` 调度 `execute_analysis_background`。
4. **跳转详情**：成功后 `router.push({name:'AnalysisTaskDetail', params:{taskId}})`（`SingleAnalysis.vue:912-913`）→ `TaskDetail.vue`：
   - 顶栏：股票代码/名称/状态标签、`SettlementBadge`、已耗时、取消（活动任务，`POST /api/analysis/tasks/{id}/cancel`）、下载报告下拉（Markdown/Word/PDF/JSON，`TaskDetail.vue:28-51`，走 `reportsApi.download(taskId, format)` → `GET /api/reports/{id}/download?format=...`，`app/routers/reports.py:140-280`）、取消后可「重新发起分析」
   - 错误/取消/WS 断连/加载失败提示（`TaskDetail.vue:55-96`，加载失败带重试按钮 `@click="init"`）
   - 左侧 `TaskDetailSidebar`：分析配置（分析师/启用阶段/工作流/分析日期/市场/投资期限/模型/轮数/语言 `TaskDetailSidebar.vue:31-71`）、执行计划（依据当前工作流 spec 推导 `:75-103,241-264`）、股票信息（`:106-135`，最新价来自 overview `:349-350`）
   - 右侧 Tabs：**实时过程** `ProcessPanel`（活动态消费 WS 事件，终态回放 `GET /api/analysis/tasks/{id}/events`）、**实时报告** `LiveReportPanel`（`report_ready` 事件）、**分析报告** `TaskReportPanel`（`GET /api/analysis/tasks/{id}/result`，展示 `structured_summary`/decision/各报告，支持下载 `TaskReportPanel.vue:38-160,249,377-441`）
   - 进度：WS `/api/analysis/ws/task/{task_id}` + 5s 轮询 `/status` 兜底；`/overview` 聚合任务参数与股票信息（`app/routers/analysis.py:994-1055`，`tasks.py:594-645`）。
5. **批量分析**：`BatchAnalysis.vue` 复用同样表单（通过 `WorkflowSelector`/`NodeSelectGrid`/`StageSwitches`/`RunPlanPreview`，`:137,160-200`）→ `POST /api/analysis/batch`（`routers/analysis.py:560-689`，进程内 `asyncio.create_task` 并发执行）→ `BatchDetail.vue`（任务列表、单份/全部下载 `BatchDetail.vue:16-110`）。

### 5.4 加载 / 空状态 / 错误提示现状

- **已有且较完整**：
  - `TaskDetail.vue`：加载中 `v-loading`（`:98`）、加载失败 `el-alert`+重试（`:86-96`）、失败/取消/WS 断连提示（`:57-80`）、状态未加载占位 skeleton（`:12-13`）。
  - `BatchDetail.vue`：加载失败重试（`:16-25`）、空状态 `el-empty`（`:76`）、单份下载失败 toast（`:382`）、批量下载部分失败提示（`:408`）。
  - `StrategyTab.vue`：策略空提示（`:14`）、运行后空结果带策略依赖说明 + 引导去数据中心（`:71-82`）、运行中 loading（`:87`）、错误 toast（`:219`）；配额用完 alert（`:55-61`）。
  - `DailyTab.vue`：loading（`:2`）、空态 `el-empty`（`:11-22`）、错误 toast（`:124`）。
  - `Knowledge/index.vue`：loading block（`:30,75`）、未配置向量模型空态/告警（`:90-92`）、无命中空态（`:200`）、操作/加载错误 toast（`:294,319,337,363`）。
  - `Reports/index.vue`：表格 loading（`:71`）、搜索/刷新、删除确认、下载错误解析（`api/reports.ts` 中 `extractDownloadErrorMessage`）；`TaskCenter.vue`：loading（`:86`）、刷新/分页/错误提示（`:261`）、状态筛选。
  - `Data` 页 `SyncManager.vue`：同步进行中轮询提示、同步记录/事件日志空态（`:102-155`）。
- **薄弱/缺失**：
  - `SingleAnalysis.vue`：分析师加载失败只 `console.error` 并清空选择，无页面级错误提示/重试（`:449-455`）；工作流加载失败走 `runErrors`（`:547-556` 置「工作流加载失败，请刷新重试」，与 `BatchAnalysis.vue:522` 一致）。表单为单页大表单，无分步提示；提交失败仅 toast（`:922-924`）。
  - `Screening/index.vue`：筛选异常统一 `ElMessage.error('筛选失败，请重试')`（`:620-622`）；无查询中骨架/空态组件（空结果直接空表格），无「重置/重试」以外的恢复；导出是占位提示（`:738-741`）。
  - `Reports/index.vue`：批量导出是占位提示（`:366-368`）；列表失败只弹 toast 无重试按钮。
  - `Tasks/TaskCenter.vue`：失败任务「重试」是占位提示（`:328`），无重试 API（`app/routers/analysis.py` 无 retry 端点）。
  - `TaskDetailSidebar.vue`：执行计划按**当前**工作流定义而非任务冻结快照推导（`:241-264`），工作流改名/删除后会显示错误/「工作流已删除或不可访问」（`:98`）。
  - 接口错误处理：`request.ts` 业务错误走 `Promise.reject(new Error(data.message))`（无 `response` 字段），但 `Knowledge/index.vue:294,319,337,363` 统一读取 `e?.response?.data?.detail`，业务错误时只能落默认文案；两套封装（`request`/`ApiClient`）风格不一致。

### 5.5 已发现的明显 bug / 前后端契约不一致（带证据）

| # | 现象 | 证据 | 影响 |
|---|---|---|---|
| 1 | 自定义筛选「导出结果」按钮只弹「导出功能开发中...」 | `frontend/src/views/Screening/index.vue:251-254,738-741` | 结果无法导出（方向七要求结果导出） |
| 2 | 报告页「批量导出」只弹「批量导出功能开发中...」 | `frontend/src/views/Reports/index.vue:53-56,366-368` | 批量导出不可用 |
| 3 | 任务中心失败任务「重试」只弹「重试功能待实现」，后端也无 retry 端点 | `frontend/src/views/Tasks/TaskCenter.vue:112,138,328`；`app/routers/analysis.py` 端点清单无 retry | 失败任务无法一键重试 |
| 4 | 单股分析日期在被选为本地零点后经 `toISOString().split('T')[0]` 转 UTC，UTC+8 时区会**早一天** | `SingleAnalysis.vue:481`（默认 `new Date()`）、`:869-880`（`new Date(analysisForm.analysisDate).toISOString().split('T')[0]`） | 提交的 `analysis_date` 与用户所选日期不一致，历史时点分析偏移一天 |
| 5 | 筛选后端异常被吞：`EnhancedScreeningService.screen_stocks` 内部 `except` 返回 `total=0, items=[], source='error'`，路由仍 `ok()` 200，前端提示「筛选完成，找到 0 只股票」 | `app/services/enhanced_screening_service.py:164-175`；`app/routers/screening.py:220`；`frontend/src/views/Screening/index.vue:619` | 故障被伪装成「0 条结果」，用户误以为无符合条件股票 |
| 6 | 任务详情「执行计划」用**当前**工作流 spec 推导，而非任务冻结的 `workflow_snapshot`；overview 接口也不返回快照 | `frontend/src/components/Analysis/TaskDetailSidebar.vue:241-264`；`app/services/analysis/tasks.py:594-645`（overview 仅返回 task_id/status/symbol/parameters/时间）；快照实际存于 `analysis/reports.py:330-378` | 工作流被编辑/删除后详情页执行计划漂移或误报「工作流已删除」 |
| 7 | 自定义筛选表单「成交量」档位实际映射为成交额 `amount`（元阈值） | 标签 `frontend/src/views/Screening/index.vue:188-192`；映射 `:548-557`（`field:'amount'`，阈值 3 亿/10 亿） | 字段语义与界面文案不一致 |
| 8 | 自定义条件只支持扁平 AND，`logic`/嵌套被后端忽略；策略分支忽略 `offset` 分页 | 前端 `Screening/index.vue:556-569`（固定 AND/order_by/limit 500）；后端 `routers/screening.py:87-166`（只遍历顶层 children）；`routers/screening.py:182-184`（调 `run_strategy` 只传 limit 不传 offset） | 复杂条件不可表达、策略结果无法翻页 |
| 9 | 单股分析分析师列表加载失败静默清空选择，无错误提示/重试（工作流加载失败有 `runErrors` 提示，`:547-556`） | `SingleAnalysis.vue:449-455` | 用户看到空列表但不知失败原因 |
| 10 | 任务详情侧栏「最新价」对历史分析日也显示**当前**最新收盘价（overview 用 `read_latest` 读最新日线） | `app/routers/analysis.py:1035-1040`；`TaskDetailSidebar.vue:349-350` | 历史时点分析下股票信息误导（若做方向四会串未来数据） |
| 11 | `structured_summary.analysis_reference` 提示词要求对象数组、提交 schema 要求字符串数组 | `prompts/parts.py:31-35` vs `submission.py:171-176,282-286` | 摘要字段被拒或序列化为字符串（见 §2.3） |
| 12 | `Frontend` 与后端契约中 `market` 字段使用中文枚举（A股/港股/美股）与后端 CN/HK/US 映射靠字符串比对；多处硬编码「A股」 | `SingleAnalysis.vue:481-486`；`routers/analysis.py:1024-1027` | 新增市场时易漏改（非当前阻塞 bug） |

- 其它观察（非 bug 但影响可用性）：
  - 单股分析页面信息密度高：一屏内同时有智能体网格、阶段开关、预取开关、高级模型、执行计划，新手缺少步骤引导与「默认推荐」说明（`SingleAnalysis.vue:30-200`）。
  - 结果页 `TaskReportPanel` 以 `structured_summary` / `decision` 为核心展示，但缺少数据截止时间、引用来源清单、不确定性说明的显式区块（`TaskReportPanel.vue:38-160`；后端无对应字段）。

### 差距清单（§2 方向二 / Web 界面）

1. 将单股分析改为向导式：选股 → 选择维度/期限/工作流（含推荐默认值）→ 启动 → 实时进度 → 结构化结果解读；高级模型/阶段配置折叠为可选步骤，并为每步补说明与校验（当前 `SingleAnalysis.vue:30-285` 单页长表单、无 `el-steps`）。
2. 统一加载/空态/错误/重试组件并逐页接入；修复错误被吞（`EnhancedScreeningService:164-175`）、占位按钮（筛选导出/报告批量导出/任务重试）、UTC 日期偏移（`SingleAnalysis.vue:880`）、执行计划改用 `workflow_snapshot`、成交量标签误映射。
3. 结果展示先核心结论摘要再分层展开（关键依据、数据引用、风险、辩论过程、最终决策），并落地数据截止时间/新鲜度/不确定性/非投资建议区块与可导出/history 查看（当前仅静态免责声明 `ReportDetail.vue:77-95`）。
4. 补齐方向四/五/六新增界面：预测验证/回测入口与人工审核、经验知识库管理、工作流版本/试运行/运行记录（见 §6）。
5. 按验收要求做真实浏览器 E2E 走查与截图对比，跑通 `type-check`、`lint`、`build` 并检查控制台零错误（本次只读代码未执行）。
6. 统一错误消息提取与请求封装（`request.ts` 业务错误无 `response` 字段与 `Knowledge/index.vue:294` 的读取方式不一致），并把重复的筛选/导出/批量分析入口收敛。

---

## 6. 方向三/四/五/六/七需要的前端页面检查（问题 6）

| 需求项 | 是否存在 | 路径 / 路由 | 现状与差距 |
|---|---|---|---|
| 预测验证（回测）入口、进度、对照、人工审核、统计看板 | **不存在** | 无路由/视图/API；仅 `/settlement` 结算页有「回测」channel radio（`Settlement/index.vue:13-15`）、记分卡/结算记录/错题本（`:27-405`）；后端 `app/routers/settlement.py:23-70` 与 `models/settlement.py:7-14` 定义 `online/backtest` 双通道 | 缺历史时点验证任务创建（选股+历史日）、隔离上下文执行、对照真实走势、人工准确/部分准确/不准确审核与复核、统计看板（方向四整体未落地） |
| 知识库浏览与管理（经验条目审核/编辑/失效） | **部分（对象不是经验知识库）** | `/knowledge` → `Views/Knowledge/index.vue`（760 行）；`app/routers/knowledge.py:18-100`（overview/search/index/rebuild/citations）；`api/knowledge.ts` | 当前是「新闻语料向量化检索」管理（语料概览、索引状态、检索测试、引用计数，页面副标题 `Knowledge/index.vue:15`）；缺经验知识条目的浏览/审核/编辑/失效/冲突治理/来源追溯界面 |
| 学习中心（学习闭环/复盘记录） | **存在静态页，但非学习闭环** | `/learning`（index/Category/Article），`Views/Learning/index.vue:164-165` 仅 import vue/router，文章数据硬编码（如 `Learning/Article.vue:153` 等） | 是产品教程/文档阅读页；无复盘记录生成、经验沉淀、效果对比界面 |
| 工作流管理（查看/新增/编辑/运行） | **存在管理与编辑，缺试运行/运行记录/版本** | 路由 `/settings/workflows`（`router/index.ts:423-430`）→ `Settings/WorkflowManagement.vue`；`/settings/workflows/:slug/edit`（`:432-439`）→ `Settings/WorkflowEditor.vue`；`/settings/agents`（`:414-421`）→ `Settings/AgentManagement.vue`；API `api/workflows.ts` | 列表/新建（复制/空白）/编辑校验/保存/复制/删除/设默认齐全；缺试运行按钮与结果、版本历史/回滚、运行记录列表；「运行」通过跳转分析页完成（`SingleAnalysis` 选择工作流） |
| 报告与人工审核界面 | **部分** | `/reports`（`Views/Reports/index.vue`、`ReportDetail.vue`）、`/tasks`、`/analysis/tasks/:taskId`（`TaskDetail.vue` 含实时报告/下载） | 报告查看/下载/删除存在；无人工审核（准确/部分准确/不准确、理由、可控因素、复核状态）界面 |
| 数据更新状态与手动同步界面 | **存在** | `/data` → `Views/Data/index.vue`（数据总览/同步管理/源配置三个功能 Tab，`:106-131`）；`components/Data/{DataOverview,SyncManager,SourceConfig}.vue`；后端 `app/routers/cn/sync.py:107`（POST `/api/cn/sync/{domain}`）、`:154`（GET `/api/cn/sync/status`）、`:184`（GET `/api/cn/sync/events`）；另有 `/settings/scheduler` → `System/SchedulerManagement.vue`（1189 行） | 具备各域概览、手动触发增量/全量、同步记录、事件日志、定时任务页；数据截止/新鲜度字段与展示需与方向一后端审计交叉确认（本次按前端确认页面存在） |
| 筛选界面 | **存在** | `/screening` → `Views/Screening/index.vue`；`StrategyTab.vue`；`DailyTab.vue`；`api/screening.ts` | 三 Tab（今日推荐/策略选股/自定义条件）齐全；缺导出、复杂条件、排序/分页、并说明见 §4 |
| 智能体库管理 | **存在** | `/settings/agents` → `Settings/AgentManagement.vue`；`api/workflows.ts` 的 `agentApi`；后端 `app/routers/agents.py` | 内置只读、自定义 CRUD、fork、引用计数齐全；缺提示词质量实时校验反馈？有校验错误返回（后端 store `_validate_analyst_entries`） |

### 差距清单（§6 页面清单）

1. 新增预测验证（回测）全链路前端：历史时点验证任务创建（选股/历史日）、进度、时点报告查看、真实结果对照、人工审核表单、统计看板与导出。
2. 新建或重构「经验知识库」管理页（条目浏览/检索/审核/编辑/失效/冲突处理/来源追溯），并把 `/learning` 接入复盘记录或明确区分为静态文档教程。
3. 工作流管理页补版本历史/回滚、试运行、按工作流的运行记录查询；详情页展示任务冻结快照而不是当前 spec。
4. 报告详情/任务详情补数据截止时间、新鲜度、不确定性、证据引用与人工审核状态区块，并落地报告列表批量导出。
5. 数据同步页补各数据域「最近更新时间/新鲜度状态/数据版本」展示（与方向一后端接口对齐后再接入）。
6. 筛选页补导出、条件式排序、复杂条件构造器、自定义策略保存与缺失说明。

---

## 7. 相关测试文件清单与覆盖面（问题 7）

> 以下按目录列出与本次四个方向直接相关的测试文件（行数/用例数以当前文件为准；**本次审计未运行测试**，覆盖描述来自测试文件 docstring 与 `def test_` 名称）。

### 7.1 `tests/engine/workflow/`（13 个测试文件 + golden 基线）

| 文件 | 行数 | 覆盖内容 |
|---|---:|---|
| `test_spec_model.py` | 315 | Spec 模型校验、种子加载、节点↔registry 锚点、frozen/不可变、阶段序列化 |
| `test_store.py` | 283 | 种子加载、DB 降级、内置升级、tombstone、提示词伪统计拒绝与接入、workflow_specs 存取 |
| `test_seeder.py` | 178 | seeder 幂等、内置 hash 升级、旧 YAML 首次迁移保留用户修改 |
| `test_loader_validator.py` | 560 | loader 缓存/错误、结构规则、锚点漂移、输入连线可达性/覆盖、`all_upstream` 限制 |
| `test_compiler_plan.py` | 290 | 4 场景编译计划、total_units、旧参数映射、裁剪拒绝、快照冻结 |
| `test_inputs.py` | 206 | resolve_reports/field/inputs、模板渲染、missing_policy、required_sources fail-fast |
| `test_stage_inputs.py` | 177 | debate/single 阶段输入快照、批阶段无 inputs（现状断言）、分析师/交易员只读声明输入 |
| `test_nside_debate.py` | 569 | 自定义 4 方辩论（2 内置+2 自定义辩手+自定义 terminal judge）：编译/合并公平性/通用视图/真实子类客户端端到端 |
| `test_p4b_terminal_contract.py` | 631 | 终端信号回退链、记忆反思绑定、自定义 N 方反思、端到端信号写回 |
| `test_submission.py` | 248 | submit_report schema（analyst/debater/judge/trader/summarizer/terminal）、字段校验/别名/裁剪、工具 handler、fallback |
| `test_submission_e2e.py` | 429 | 结构化提交事件/黑板/信号/摘要字段/辩论轮次、schema 重试有界、fallback、辩手工具白名单 |
| `test_horizon_prompt.py` | 121 | short/None 零注入、mid/long 各角色锚点、trader 硬文案重解读、state 顶层键集不变 |
| `test_golden_equivalence.py` | 335 + `golden/baseline.json`(1434 行) | 默认工作流 4 场景事件序列/state 形状/reports 键集五层等价；required 输入 fail-fast |

### 7.2 `tests/engine/` 其它相关文件

| 文件 | 覆盖面 |
|---|---|
| `test_registry.py`（257 行，25 用例） | 9 内置节点身份六标识等价、动态分析师段、显示名/标题/进度文案 |
| `test_engine_stage_agents.py`（288 行） | summary 行为、报告收集、JSON 错误兜底、真实 LLM 摘要（需凭据标记） |
| `test_engine_summary_agent.py`（290 行） | summary 提示词构造/注入防护、输入体检、全部无效短路、真实 LLM |
| `test_engine_reflection.py`（235 行） | 反思提示词/LLM 调用/失败不写记忆/真实 LLM |
| `test_engine_dynamic_analyst.py`（98 行） | 分析师 lookup/node mapping/缓存清理 |
| `test_memory_asof.py`（95 行） | 反思记忆 as_of 过滤（无日期/结算前/结算后/截断/边界）、Chroma 元数据 |
| `test_knowledge_injection.py`（106 行） | 知识库注入台账、引用校验（保留有效/剔除无效/年份与链接）、registry spec |
| `test_engine_date_window.py`（78 行） | 日期窗口/防前视校验、`_d8`、新闻 as_of 过滤 |
| `test_tool_layer_states.py`（423 行） | 工具三态/refresh 错误、情绪/基本面渲染、提示词模板具体统计值拒绝、种子文件通过校验 |
| `test_preload_inject_and_payload.py`（89 行） | 预注入 payload 状态分类（error/no_data/success/组合视图） |
| `test_orchestrator_pipeline.py`（139 行） | 节点命名、初始 state 形状、合并、进度/事件顺序（真实 LLM 场景） |
| `test_legacy_state_contract.py`（211 行） | 旧 state 形状、辩论视图、快照透传等兼容契约 |
| `test_debate_merge.py`（140 行）、`test_pipeline_parallel.py`、`test_pipeline_progress_units.py`、`test_event_progress_bridge.py` | 辩论合并与并行/进度事件 |
| `test_engine_signal_processing.py`（126 行）、`test_node_turn_outcome.py`、`test_outcome_reflector.py` | 信号提取、节点轮次结果、结算后反思 |
| `test_engine_tool_registry.py`（196 行）、`test_engine_builtin_*.py` | 工具注册表单例/内置工具（calc 等） |
| `test_engine_toolkit.py`、`test_engine_generic_agent.py`、`test_engine_default_config.py` | toolkit/通用辩手/默认配置 |
| `test_engine_skill_*.py`（installer/manifest） | Skill 安装/校验（与本次方向关系较远） |

### 7.3 `tests/features/` 与 `tests/routers/`

| 文件 | 覆盖面 |
|---|---|
| `tests/features/test_analysis_tasks.py`（83 行） | 未登录提交单股分析/搜索被拒（2 个功能用例） |
| `tests/features/test_auth_and_user.py`（167 行） | 认证与用户（非本次重点） |
| `tests/routers/test_workflows_api.py`（315 行，19 用例） | `/api/workflows` 列表/新建/冲突/校验 400/详情 404/内置 403/更新/软删除/设默认/validate/validate-run（含 required 冲突）——真实路由 + Mongo |
| `tests/routers/test_agents_api.py`（232 行，15 用例） | `/api/agents` 鉴权、builtin 标记与引用计数、create/update/delete/fork 守卫、fork 产物可被工作流引用（仅 API 级，未执行该工作流） |
| `tests/routers/test_screening_strategies_api.py`（123 行，4 用例） | `/api/screening/strategies` 端点、`/run` 策略分支（额外条件、白名单过滤、空因子数据完整响应形状） |
| `tests/routers/test_agent_configs.py`（114 行） | 旧 agent-configs phase 视图（含 horizon_defaults 等，见 `docs/投资期限贯通.md`） |
| `tests/routers/test_reports_access_control.py`（262 行）、`test_datasource_config_guard.py` 等 | 报告访问控制/数据源配置守卫（与本次方向弱相关） |
| `tests/routers/test_registry_api.py`、`test_tools.py`、`test_cache_delete_item.py`、`test_auth*`… | 周边路由（非本次重点） |

### 7.4 其它目录的相关测试

- `tests/data/test_screening_query.py`：四阶段筛选查询（字段/排序/分页/统计）真实 MongoDB 对拍。
- `tests/data/test_screening_repos.py`：筛选推荐/研判仓储。
- `tests/data/factors/test_factor_backfill.py`：因子补算、as_of 估值、复权 ffill、MACD NaN、质量因子按公告日过滤。
- `tests/data/factors/test_prior_adj_factor.py`：期初复权因子。
- `tests/models/test_models_screening.py`：OperatorType/FieldType/ScreeningCondition/BASIC_FIELDS_INFO 模型单元测试。
- `tests/services/test_strategy_service.py`：策略列表/过滤排序/行业追加条件/每日推荐落库。
- `tests/services/test_settlement_service.py`（含 `TestHorizon`）：结算登记/出场/一字板不可成交/停牌顺延/记分卡/分期限统计。
- `tests/core/test_horizons.py`：horizon 映射、天数、等待上限、默认池（`docs/投资期限贯通.md:91` 提及）。
- `tests/scripts/test_repair_data_consistency.py` 等数据修复测试（非本次重点）。

### 7.5 覆盖缺口

- **前端测试为零**：`find frontend -path '*/node_modules' -prune -o \( -name '*.spec.*' -o -name '*.test.*' \)` 无输出；没有组件单测、路由/E2E、`type-check`/`lint` 结果留档（本次未运行）。
- **as-of 覆盖不全**：现有防前视测试只覆盖 `_filter_news_asof`/`validate_date_window`/memory as_of/因子 as_of；没有 `financial_data`、`money_flow`、`margin_trade`、`block_trade`、`sentiment`、`china_market` 工具的历史基准日泄漏测试。
- **工作流扩展性**：无「仅规格新增全新节点/新阶段类型/新报告视图」测试；`test_nside_debate` 仍基于内置 analyst/bull/bear/summary + generic 辩手/judge。
- **筛选**：只有策略 API 与 query 测试，未覆盖前端条件构造、嵌套逻辑、导出、分页排序、缺失/停牌/新股规则、增强服务异常分支。
- **UI bug 回归**：§5.5 中的日期偏移、执行计划快照、占位按钮、筛选异常吞掉、成交量映射等均无测试。

### 差距清单（§7 测试）

1. 建立前端测试（至少组件级 + 关键路径 E2E）：单股分析提交→任务详情→下载、筛选→跳转分析、工作流编辑→运行、报告列表/详情，并纳入 `type-check`/`lint`/`build` 与零控制台错误验收。
2. 为所有数据工具补 as-of 防前视测试：构造含未来日期的财务/资金流/两融/大宗/新闻/实时行情数据，断言历史分析日不返回未来行。
3. 补「仅通过规格/注册/配置新增完整工作流并端到端运行」测试（含自定义 single 节点、自定义分析师/辩手、新阶段类型），以及工作流版本/试运行（功能落地后）。
4. 将提示词「无依据统计数字/伪回测断言」校验从代码块扩到全文并加测试，覆盖 `agents.json` 全部 agent 与自定义保存入口。
5. 补筛选规则边界测试：嵌套 AND/OR、字段-字段比较、新股/停牌/ST/缺失、分页排序与导出，及策略文档与 YAML 一致性校验。
6. 补 summary schema 与提示词一致性测试（`analysis_reference` 类型等）及工作流快照在详情页展示的回归测试。

---

## 8. 附：本次只读命令与基线记录

- `git rev-parse --short HEAD` → `4190aeb6`
- 审计开始前 `git status --short` → ` M docker-compose.dev.yml`、` M docs/ai-progress.md`、`?? docs/research/`（后两项为其他子代理在本次任务内的产出，未读取/修改其文件）；本子代理只新建了 `docs/research/2026-12-17-audit-engine-ui.md`。
- 主要只读命令：`find app/engine ... | xargs wc -l`（17,708 行 engine 代码）、`find frontend/src/views frontend/src/router frontend/src/api -type f`、`wc -l` 关键文件、`grep -n` 关键符号/行号、`python3 -I` 解析 `config/seeds/agents.json`（14 条）与 `config/seeds/workflows.json`（1 条）。
- 未执行：任何测试、前端构建、数据库连接、服务启停、外部网络请求。
