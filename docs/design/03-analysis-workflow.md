# 设计：股票分析工作流深度化（方向三）

> 版本：v0.1（2026-12-17，设计先行）。
> 依据：`docs/任务目标.md` 方向三；`docs/真人投研团队参考.md`；审计 `docs/research/2026-12-17-audit-engine-ui.md` §2；方法 `docs/research/2026-12-17-research-methodology.md` §1。
> 参考现状：`docs/智能体工作流程.md`、`docs/投资期限贯通.md`、`docs/superpowers/specs/2026-09-14-workflow-generalization-design.md`。

## 1. 目标

依据真实买方投研流程重构多智能体分析体系：每个角色职责清晰、只通过数据层工具取数、输出结构有机器契约、结论有证据链、带数据截止时间/不确定性/非投资建议；按指定截止时间只读此前公开数据（as_of）；投资期限贯通；建立质量 rubric 与独立交叉评审。

## 2. 角色与阶段（对照真人投研团队）

| 阶段 | 节点 | 投研对应 | 输入（只经数据层工具/上游报告） | 输出契约 |
|---|---|---|---|---|
| 分析师（parallel_batch） | financial-news-analyst 财经新闻 | 新闻/事件研究 | news、knowledge_base | `content` Markdown + 数据来源声明表 + 引用标记 |
| | china-market-analyst 中国市场 | 主题/市场结构 | daily_quotes、china_market、market_quotes、dragon_tiger、block_trade、money_flow、margin_trade、basic_info | 同上 |
| | market-analyst 市场技术 | 交易/技术面 | daily_quotes、intraday_quotes、market_quotes、daily_indicators | 同上 |
| | social-media-analyst 新闻舆情情绪 | 情绪/舆情 | sentiment、news、knowledge_base | 同上 |
| | fundamentals-analyst 基本面 | 行业/财务研究 | daily_quotes、fundamentals、financial_data、daily_indicators、basic_info | 同上 |
| | short-term-capital-analyst 短线资金 | 资金/交易行为 | daily_quotes、intraday_quotes、money_flow、margin_trade、dragon_tiger、block_trade、china_market | 同上 |
| 研究辩论（debate） | bull-researcher / bear-researcher / research-manager | 多空研究员 + 研究部主管复核 | 分析师报告快照 | 辩手 content；研究经理裁决 content + 建议 |
| 交易 | trader | 主研究员/投资经理 | 研究裁决 + 分析师报告 | content + action(买入/持有/卖出) + target_price/confidence(0-1)/risk_score(0-1)/reasoning |
| 风险辩论（debate） | risky/safe/neutral-analyst + risk-manager | 风险管理部评审 | 交易计划 + 报告 | 首席风控裁决 content + 最终信号 |
| 总结（single） | summary | 投研汇总报告 | 全部报告 | structured_summary（见 §3） |

角色定义在 DB `agent_specs`（种子 `config/seeds/agents.json`）；工作流拓扑在 `workflow_specs`（种子 `config/seeds/workflows.json`）。

## 3. 输出契约（冻结 v1）

### 3.1 结构化摘要 `structured_summary`（`submission.py` summarizer schema）

保留现有字段：`key_indicators`(entry_price/target_price/stop_loss/support_level/resistance_level)、`model_confidence`(0-100)、`risk_assessment`(level/score/description)、`analysis_summary`、`investment_recommendation`、`analysis_reference`、`final_signal`(Buy/Hold/Sell)。
**新增必填/可选字段：**
| 字段 | 类型 | 说明 |
|---|---|---|
| `data_cutoff` | str | 数据截止时间（ISO 日期/时间；来自数据层 envelope） |
| `freshness` | object | 各数据域新鲜度汇总 `{domain: fresh/stale/missing/timeout}`（缺失/失败域必须列出） |
| `uncertainty` | str | 不确定性说明（关键未知、假设、置信度理由） |
| `non_investment_advice` | bool | 固定 `true`；前端同时渲染静态免责声明 |
| `experience_refs` | object[] | 引用的历史经验/规则条目 `[{entry_id, summary}]`（无则 `[]`） |
| `data_sources` | object[] | 实际使用的数据域/来源清单 `[{domain, source, as_of/cutoff}]` |

### 3.2 `analysis_reference` 统一

现状不一致：`SUMMARY_SYSTEM_PROMPT`（`app/engine/prompts/parts.py:31-35`）要求对象数组 `{"title","url","summary"}`，而 `submission.py` schema 为字符串数组并 `[str(item) for item in reference]`。**统一为对象数组** `[{title, url, summary}]`；提交校验接受字符串并归一为 `{"title": s, "summary": s, "url": ""}`（兼容旧模型输出），提示词由同一 schema 生成；前后端读取处兼容两种形态（序列化前已归一）。

### 3.3 报告内容要求（所有节点）

- 关键数值必须带来源（工具名/数据域/日期）；引用历史经验用 `experience_refs`；引用新闻语料沿用 `[n]` 引用校验。
- 末尾固定包含：数据截止时间、不确定性说明、非投资建议提示。**执行口径**：摘要/结构化字段强制 `non_investment_advice=true` 并在前端渲染静态免责声明；各节点正文除提示词引导外，报告保存路径 `app/services/analysis/reports.py::_save_analysis_result_web_style` 会对缺少「不构成投资建议/非投资建议」字样的报告自动追加统一免责声明脚注（已含则不重复，测试 `tests/services/test_report_disclaimer.py`）。
- `app/engine/prompts/horizon.py` 根据明确选择的 short、mid、long 在各角色提示中给出 7、20、60 个交易日的持有期，包括三方风险辩手、风控裁决和汇总。未传期限的旧请求不追加指令。见 [投资期限贯通](../投资期限贯通.md)。

## 4. 提示词清理与校验

1. 清除 `config/seeds/agents.json` 正文中无依据概率/伪回测表述（审计 §2.2 点名 4 处 + 全量正则扫描）：概率加百分比、平均/超额收益与回撤、胜率、样本量、置信区间断言、要求填写「历史回测准确率」的占位。规则阈值、评分加减分、信号阈值保留（属分析规则）。
2. `validator.validate_analyst_prompt` 从「只查 ``` 围栏代码块」扩展到**整段 roleDefinition 正文**；对合法规则阈值设白名单/排除规则（如「≥3%」「>12%」这类无概率语义的阈值不算违规），并补测试覆盖种子全部 6 个分析师与 `/api/agents`、`/api/agent-configs` 保存入口。
3. 测试 `tests/engine/test_tool_layer_states.py` 中「种子全部通过校验」继续通过。

## 5. 历史时点隔离（as_of）

- 依赖方向一 §5.1 契约：数据层 `as_of`、财务 `announce_date`、新闻 `publish_time`、refreshed 不写未来数据。
- 分析前预拉取（`prefetch._prefetch_stock_data`）在 `analysis_date` 给定时把该日期作为 `as_of` 传给 `DataInterface.refresh`（`executor._resolve_prefetch_as_of`），历史基准日首跑不会写入晚于基准日的记录；验证任务另以 `prefetch_data=False` 双保险。
- 工具层统一从 `current_date`（`state["trade_date"]`）取基准日：`financial_data`、`fundamentals`、`money_flow`、`margin_trade`、`block_trade`、`basic_info`、`sentiment`、`china_market` 全部接入 as_of 过滤；`get_china_market_overview` 不再使用实时板块抓取（历史基准日）。
- `AnalysisParameters.analysis_date` 后端校验不得晚于当日；统一校验测试。
- 泄漏测试套件：`tests/data/test_as_of_read.py`、`tests/engine/test_tool_asof_isolation.py`、`tests/services/test_memory_asof.py`、`tests/services/test_verification_isolation.py` 覆盖行情/财务/公告/新闻/资金/两融/大宗/知识库/记忆在历史基准日下无未来数据。

## 6. 质量评审（rubric + 交叉评审）

- 文档 `docs/design/03-analysis-quality-rubric.md`：维度与 1–5 分锚点：
  1. 数据与证据充分性（是否调用并引用真实数据、有无无来源断言）；
  2. 引用可追溯（来源表/`[n]`/`experience_refs` 有效）；
  3. 逻辑一致性（结论与数据、期限一致）；
  4. 风险与不确定性披露；
  5. 可执行性（交易计划明确、价格锚点完整）；
  6. 合规（非投资建议提示、无收益承诺/概率保证）；
  7. 期限贯通（horizon 锚点在结论中体现）。
- 独立审查：由独立子代理按 rubric 评审真实分析报告（至少 1 个完整端到端报告与 1 个历史时点报告），评审结论与修复记录写入 `docs/research/2026-12-17-analysis-review.md`。

## 7. 验收

- 端到端真实分析覆盖代表性标的（已跑样本 000001 深主板、600519 沪主板，以及经预测验证流程运行 quick-2stage 的 300750 创业板真实端到端任务 `9d4e7d8a-d770-4616-877c-f5c594cc5b72`；科创板/北交所/ST·停牌边界样本列为待补，见 `ai-progress.md` 遗留项），输出结构完整、可读、可追溯；
- 事件流与结果可复现（golden 等价测试通过；重跑同样输入一致）；
- rubric 交叉评审通过并闭环（问题已修或记录）；
- 提示词校验器全量通过；泄漏测试通过。

## 8. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| structured_summary 新字段 | `app/engine/orchestrator/workflow/submission.py`、`app/engine/prompts/parts.py`、`summary_agent.py`；前端 `TaskReportPanel.vue`/`ReportDetail.vue` 展示 | 已落地（20f71f0c） |
| 逐篇报告免责声明后处理 | `app/services/analysis/reports.py::_save_analysis_result_web_style`（缺声明时追加统一脚注）、`tests/services/test_report_disclaimer.py` | 已落地 |
| 短线期限口径统一 | `config/seeds/agents.json`（短线资金分析师去掉固定「3 日内」持仓周期，改为遵循任务投资期限锚点） | 已落地 |
| analysis_reference 归一 | `submission.py:normalize_analysis_reference`、`parts.py`、前端 `normalizeReferences` | 已落地（20f71f0c） |
| 提示词清洗 + 校验扩面 | `config/seeds/agents.json`（7 条 roleDefinition）、`validator.validate_analyst_prompt`（正文全文 + 规则白名单） | 已落地（20f71f0c） |
| as_of 工具全覆盖 | `app/engine/tools/datasources/*` | 已落地（061b8d1f） |
| 期限锚点扩到 risk-manager/summary | `app/engine/prompts/horizon.py`（risk_manager/summary 角色）、`stage_3/risk_manager.py:build_risk_manager_system_prompt`、`stage_4/summary_agent.py:build_summary_system_prompt`、`workflow/node_types.py` 透传 horizon；测试 `tests/engine/workflow/test_horizon_prompt.py` | 已落地（eeca4a1b） |
| rubric 文档与评审 | `docs/design/03-analysis-quality-rubric.md`、`docs/research/2026-12-17-analysis-review.md` | 已落地（真实端到端 000001/600519 各 1 次，独立评审 29/35、31/35 通过；修复 P0-1/P0-2/P1-1/P1-2/P1-3） |
| 自由选择分析师与阶段 | `app/engine/orchestrator/workflow/{compiler,inputs}.py`、`app/engine/orchestrator/pipeline.py`、`app/routers/workflows.py`、`frontend/src/components/Workflow/{StageSwitches,NodeSelectGrid,RunPlanPreview}.vue`、`frontend/src/views/Analysis/{SingleAnalysis,BatchAnalysis}.vue`、`frontend/src/utils/stageToggleMemory.ts` | 已落地（见 §9） |
## 9. 用户自由选择分析师与阶段（2026-12-17）

目标：单股/批量分析中，用户可自由勾选任意分析师子集（至少 1 位），并自由开启/关闭任意阶段（分析师阶段由所选分析师决定；其余阶段均可开关，至少保留 1 个启用阶段；辩论阶段可调轮次）。

- **编译层**（`app/engine/orchestrator/workflow/compiler.py`）：移除「非 optional 阶段不可关闭」限制，任意阶段 `stage_overrides[stage_id].enabled=false` 均编译跳过；所有阶段都被关闭时抛 `CompileError("至少需要启用一个阶段")`。pool 批阶段空 `selected_nodes` 语义保持不变（留给装配层）。
- **输入契约降级**（`inputs.py::render_template`、`pipeline.py`、`routers/workflows.py::validate_run`）：`check_required_inputs` 不再阻断任务；缺失报告键由 `missing_policy` / 占位文本降级（空 dict 报告集合也走缺失占位），`validate-run` 返回 `warnings` 而非 `errors`，任务照常执行。
- **前端**（`StageSwitches.vue`、`NodeSelectGrid.vue`、`SingleAnalysis.vue`、`BatchAnalysis.vue`、`stageToggleMemory.ts`）：全部阶段默认启用并均有开关（分析师阶段随上方分析师勾选控制并禁用单独开关）；开关记忆升级为 v2 键；确认页展示已启用/已跳过阶段；输入契约提示以非阻断警告呈现，提交仅被结构性编译错误拦截。
- **测试**：`tests/engine/workflow/test_stage_selection.py`（任意分析师子集、关闭 trader/summary、关闭 risk_debate、全部关闭拒绝、编译不含 trader）；`tests/routers/test_workflows_api.py`（validate-run 警告语义与阶段关闭）；`tests/engine/workflow/test_golden_equivalence.py::TestRequiredInputsGracefulDegradation`；`tests/engine/workflow/test_compiler_plan.py::test_any_stage_can_disable_except_all`。

### 区分模型缺配与真实认证错误（2026-12-18）

之前使用行情源令牌判断是否能运行模型测试，部分测试还会把真实鉴权错误跳过。改为调用实际客户端工厂，并按异常类型区分。本次沿用 AuthError 继承关系，现有捕获方不需迁移，远端 401/403 继续失败。

| 契约 | 代码位置 | 验收 |
|---|---|---|
| 客户端创建时本地缺少密钥，未发起网络调用 | `app/llm/core/errors.py::MissingModelKeyError`、`app/llm/core/factory.py::create_client` | 两种协议的空配置均抛专用子类，禁止重试 |
| 只对专用子类跳过 | `tests/conftest.py::require_model_config`、`tests/llm/test_retry_policies.py` | 远端 401 抛出 AuthError，保持失败 |
| 模型实测依赖 | `tests/engine/test_orchestrator_pipeline.py`、`tests/services/chat/test_conversation_runner_ai.py`、`tests/services/test_insight_service_ai.py`、`tests/services/conftest.py` | 实际选模，研判前按样本日期计算因子，失败后清理测试审计行 |

执行 `python -m pytest tests/llm/test_retry_policies.py tests/llm/test_provider_protocol.py -q`。配置好应用测试模型后按上表对模型实测文件执行 `python -m pytest -m ai -q` 并指定对应路径。Claude Code 的派单模型独立于应用配置。

### 分析基准日（2026-12-19）

旧提示在交易日后附加运行时的 UTC 时钟，新闻摘要也显示今天的查询时刻。历史分析只能以输入的交易日为时间依据。沿用现有工具日期规范，不新增请求字段，不改变数据库中的抓取时间或任务计时。

| 对象 | 代码位置 | 核查方式 |
|---|---|---|
| 分析日期约束及回看天数 | `app/engine/orchestrator/agents.py::_build_context_prefix`、`_resolve_inject_args` | 给定交易日时仅使用该日回推，未提供日期时才读系统时钟 |
| 个股和市场新闻 | `app/engine/tools/datasources/news.py::_format_news_list`、`get_stock_news` | 历史查询时间显示基准日，发布时间缺失时不伪造当前日期。数据层先按公开时间过滤，再限量 |

复验 `python -m pytest tests/engine/test_historical_clock.py tests/engine/test_tool_asof_isolation.py tests/engine/workflow -m "not ai" -q`，主控实测 298 项通过。时间文本隔离与外部工具的访问范围是两项独立约束。

### 历史公司资料

基础资料是覆盖式快照。若直接使用后来更新的名称、行业、估值或退市状态，会把后来的信息放到早期分析中。显式指定截止日后，按上海时间判断该快照是否已知。早于上市日的标的整行不可见，截止日后才更新或缺失更新时间的快照只保留代码、市场、交易所和已知上市日期，显示名称回退到代码。可见快照也要移除未来退市日。未指定日期的普通查询维持实时口径。

| 契约 | 实现 | 验收依据 |
|---|---|---|
| 单条与列表读取执行相同的时点投影 | `app/data/core/as_of.py::project_basic_info_for_as_of`、`app/data/core/reader.py` | `tests/data/test_basic_info_point_in_time.py`，含跨时区、未上市与缺快照 |
| 各阶段和工具共用分析日期 | `app/engine/agents/utils/agent_config.py::read_basic_info_sync`、`app/engine/orchestrator/agents.py::_resolve_company`、`app/engine/tools/datasources/fundamentals.py::get_stock_basic_info` | `tests/engine/test_basic_info_asof.py`，主循环与工作线程真实读库、日期无效拒绝读取 |
| 交易员时钟只展示历史分析日 | `app/engine/agents/stage_2/trader.py::build_trader_system_context` | 同一测试模块覆盖当日与历史提示 |

主控运行 `python -m pytest tests/data/test_basic_info_point_in_time.py tests/data/test_as_of_read.py tests/engine/test_basic_info_asof.py tests/engine/test_tool_asof_isolation.py tests/lint tests/engine/test_company_resolve_bridge.py tests/engine/test_engine_generic_agent.py tests/engine/workflow -m "not ai" -q`，341 项通过。此保护只裁剪可见字段，历史名称能否恢复取决于是否保存了当时的版本。消费层已移除查询公司名称时直连外部行情源的路径。

### 历史任务的工具范围

日期裁剪只能约束经数据层读取的内容。允许代理调用实时网页、脚本或外部服务时，任务仍可能取得日后的信息。因此业务日期早于上海当天，或任务显式标为历史验证时，应在工具装配和执行之前限制外部入口。当日普通分析沿用用户的工具设置。模型已训练到的内容无法由工具范围控制，评审时仍需逐条对照数据证据。

| 约束 | 代码位置 | 验收依据 |
|---|---|---|
| 验证任务单独标记，即使截止日为今天也生效。关闭预取本身不改变权限 | `app/models/analysis.py::AnalysisParameters.historical_mode`、`app/services/verification_service.py::_build_parameters_snapshot` 和 `_build_analysis_request`、`app/engine/tools/common/date_window.py::is_historical_analysis` | 任务参数与实际执行请求均保留标记 |
| 任务开始前停用 MCP 管理器、发现和分派 | `app/services/analysis/executor.py::_run_analysis_sync`、`app/engine/orchestrator/pipeline.py::run_pipeline` | 标记保存在本次运行状态内，批量节点由 `workflow/executor.py` 透传 |
| 分析师仍能获得按基准日预取的数据和知识 | `app/engine/orchestrator/agents.py::build_analyst_specs`、`filter_historical_tools` | 本地计算同时匹配名称和函数，提交工具由框架另行创建，同名外部函数不能进入 |
| 辩论、决策与单个分析师复用任务标记 | `app/engine/agents/generic_node.py::build_tools_for_agent`、`create_analyst_single_node`、`debaters/generic.py::_extra_tools_for` | 不装配外部工具、技能和子代理，保留原有关闭工具选项与结构化提交 |

主控执行 `python -m pytest tests/engine/test_historical_stage_tools.py tests/engine/test_historical_tools.py tests/engine/test_historical_clock.py tests/engine/test_knowledge_injection.py tests/engine/test_tool_asof_isolation.py tests/engine/workflow tests/services/test_verification_service.py tests/routers/test_verification_api.py -m "not ai" -q`，355 项通过。另执行 `ruff check app tests scripts` 和 `lint-imports`，3 条依赖契约均通过。

## 失败输入和终端方向的区分（2026-12-19）

在隔离库的真实短线样本 `600519_20261219_005141` 中，市场报告只有 67 个字符，正文已写明分析失败，其他阶段有有效输出，旧摘要却仍标为完整。直接将空字段也算作失败又会误判用户关闭的阶段。由服务端在拼接汇总前按报告逐项分类，再标注汇总结果。历史文档保持原样，读取旧报告时可根据明确的失败前缀提醒用户。

### 文档—代码对应表

| 业务规则 | 实现位置 | 验收 |
|---|---|---|
| 空槽、失败、有效输入分开，正文里的个别失败不否定整篇报告 | `app/engine/agents/stage_4/summary_agent.py` 的 `classify_summary_input`、`assess_summary_inputs` | 未选节点不计入缺失清单，显式失败按项目名展示，失败说明不进入推理素材 |
| 标记由程序写入，模型不能抹掉缺失项。摘要无方向时标记 `summary_fallback`，预留的 Hold 只供兼容 | 同文件 `_ensure_required_fields`、`create_summary_agent` | 有效方向仍可评，失败摘要单独标记 |
| 终点字段按工作流优先级读取，跳过已标注的占位摘要。默认观望和无法识别的方向附 `decision_fallback` | `app/engine/runtime.py::_extract_final_signal`、`_no_terminal_decision`，`app/engine/agents/postprocess/signal_processor.py::_resolve_action`、`SignalProcessor.process_signal` | 未生成信号与模型明确选择持有有不同结果 |
| 两种报告视图共用解释，不在提示中回显异常详情 | `frontend/src/utils/analysisIntegrity.ts`，`frontend/src/components/Analysis/TaskReportPanel.vue`，`frontend/src/views/Reports/ReportDetail.vue` | 在 frontend 运行 `node --test tests/analysisIntegrity.test.ts` |

复验用 `python -m pytest tests/engine/test_engine_summary_agent.py tests/engine/test_engine_signal_processing.py tests/engine/workflow/test_p4b_terminal_contract.py -m "not ai" -q`。这些检查覆盖程序分支，真实生成质量另按独立评审量表记录。

## 报告中分析师名单的证据（2026-12-19）

同一份旧报告 `600519_20261219_005141` 有五名候选人。快速工作流明确安排市场技术与短线资金两名分析师。即使完成计时，节点仍可能输出失败说明，因此分别报告参与情况与内容完整性。

同一版页面分别读取更改前后的服务，见 [旧接口返回五名候选](../research/screenshots/report-head-before.png) 和 [新接口核定两名计划参与者](../research/screenshots/report-head-after.png)。该报告生成早于执行名单字段，不能凭计划将其标为实际执行。

### 文档—代码对应表

| 数据口径 | 实现 | 验收 |
|---|---|---|
| 新任务保存执行过的分析师 | `app/engine/orchestrator/pipeline.py::run_pipeline` 用编译后批阶段和节点计时填充 `workflow_snapshot.executed_analysts` | 空数组明确表示没有执行记录，保留 `params.selected_nodes` |
| 新报告、旧报告与任务还原 | `app/services/analysis/reports.py` 两条保存路径和 `app/services/reports_service.py::resolve_report_analysts` | `analysts_basis` 依次取 executed、planned、selected。旧快照只按冻结的显式节点、开关和选择核定计划。动态池或信息不足保留候选口径。日期字符串兼容读取，原记录不改写 |
| 列表、详情、导出 | `ReportsService.download_report`、`app/routers/reports.py`、`frontend/src/views/Reports/ReportDetail.vue` | Markdown 与 JSON 使用同一名单。结算信息使用任务编号，路由中的报告编号只用于取报告 |

回归命令 `python -m pytest tests/services/test_report_analyst_participation.py tests/engine/workflow/test_golden_equivalence.py tests/services/test_report_injection_snapshots.py tests/services/test_experience_refs_backfill.py tests/routers/test_reports_access_control.py -q`，32 项通过。浏览器分别在 1440 和 375 像素宽度复核旧报告，没有控制台报错或页面横向溢出。

### 行情引用和原始片段的追溯（2026-12-19）

此前报告只能给出来源名，读者无法区分智能体拿到的日线、正文实际使用的日线和模型自己描述的来源。继续沿用工作流的报告键与 `structured_summary`，数据库是数据源，报告保留一份有限长度的证据。无此字段的旧记录按原格式读取。

| 数据流 | 实现 | 契约和验证 |
| --- | --- | --- |
| 获取 | `app/engine/orchestrator/agents.py::build_tool_data`、`data_evidence.py::build_data_evidence` | 日线、每日指标、资金流、融资融券、龙虎榜、大宗交易的成功预加载结果才可入表。仅取公开数据主体，剔除嵌套元信息及敏感字段。完整标准化正文取 SHA-256，再用工具、标的、基准日和完整指纹生成 `D` 加 8 位十六进制短编号。长表片段限 1000 字符，保留表头及末尾数据 |
| 校验 | `agents.py`、`data_evidence.py::validate_data_citations`、`app/engine/prompts/parts.py` | 分析师只可引用当次收到的编号，按报告键记录 `cited`。知识库的数字序号独立。正文仅出现编号不能证明计算正确 |
| 合并 | `app/engine/orchestrator/pipeline.py`、`finalize_data_evidence` | 覆写报告时替换该报告原引用，失败时不继承。最终由服务端写入 `structured_summary.data_evidence[]`，模型自行声明的快照不采信。片段不替代历史全量数据 |
| 阅读 | `frontend/src/utils/reportDataEvidence.ts`、`components/Analysis/ReportDataEvidence.vue`、`TaskReportPanel.vue`、`views/Reports/ReportDetail.vue` | 短编号与完整指纹同时相同才合并，逐份显示已引用或仅提供。内容为纯文本，不产生外链。参见[质量复核](../research/2026-12-19-analysis-quality.md) |

复验时在 Miniconda 的 tradingagents 环境用独立开发测试库运行 `python -m pytest tests/engine/test_data_evidence.py tests/engine/test_tool_asof_isolation.py tests/engine/workflow/test_golden_equivalence.py -m "not ai" -q`。前端目录运行 `node --test tests/reportDataEvidence.test.ts`。

### 日线量价复核契约 v1.2（2026-12-19）

真实报告中两位分析师为同日给出不同的 20 日成交量比，交叉评审后按库内原始成交量复算，确认有一方混用了指标。证据的 `ref`、`sha256` 和原始节选向后兼容。仅对有序、日期不晚于截止日且字段有效的标准日线计算可选 `daily_stats`。每个完整窗口写入 `days/start_date/end_date/mean_close/mean_volume/latest_volume_ratio`。收盘价沿用原始价格，成交量沿用原始单位，量比明确为末行成交量除以含当日在内的窗口均量。缺值不补齐，均量为零时比值为空。汇总交给分析师，随证据落库并供报告核验。

### 交易计划一致性契约 v1.3（2026-12-19）

实测发现旧交易员指令在无依据时仍要求逐日给价，且以固定百分比偏移支撑位，生成了低于止损触发线的分日买入区。内置角色改为一套有证据的条件方案。对明确的做多计划，`submit_report` 使用同一组本币价格，`stop_loss < entry_low <= entry_high < target_price`，其中止损价是实际触发线，目标价是第一目标。四个值均须为正、有限值。动作不成立或依据不足时明确观望或写出缺失条件，不臆造入场区间。保留只提交动作或原有单一目标价的旧客户端兼容性，传入任一新点位字段即校验完整性及顺序。数值校验只覆盖结构化计划，报告正文仍需复核。

#### 收盘价窗口与收益期 v1.4

交叉评审实测两位分析师用同一个“20 日”标签分别代表 20 个收盘价和 20 段收盘收益，导致两项都可由原价算出、区间却不同。均值仍使用截至末日的 N 根有效日线。N 期涨跌幅使用这 N 根的最后收盘价与窗口前一根收盘价，明确基期、基价、末价及百分数，不能用均值窗口的首日冒充基期。使用未复权价格，不含分红，不能解释为持仓回报。如历史不足 N+1 根，原有均价、均量仍有效，涨跌幅留空。按可见有效日线根数计，不推测停牌或缺失交易日。仅在 `daily_stats` 内新增可选的 `price_change`（`base_date/base_close/end_close/pct`），百分数保留四位小数。保持原始行情指纹与旧报告可读性，不改稿，不回填。

#### 文档—代码对应表与验证

| 约束 | 实现 | 验证 |
|---|---|---|
| 日线、均量口径、独立基期、缺失值 | `app/engine/orchestrator/data_evidence.py::compute_daily_stats`、`agents.py::build_tool_data` | `tests/engine/test_daily_evidence_stats.py`、`test_tool_asof_isolation.py`，含真实日线工具和 MongoDB |
| 四个角色的证据约束和交易计划 | `config/seeds/agents.json` 中市场、基本面、短线资金、交易员的角色定义，`app/engine/prompts/horizon.py::build_horizon_anchor`、`app/engine/orchestrator/workflow/submission.py::validate_submission` | `tests/engine/workflow/test_horizon_prompt.py`、`test_submission.py`，包含缺失、倒置及非有限数值 |
| 两处报告显示相同量价口径 | `frontend/src/utils/reportDataEvidence.ts::parseReportDataEvidence`、`frontend/src/components/Analysis/ReportDataEvidence.vue` | `frontend/tests/reportDataEvidence.test.ts`、[真实样本与交叉评审](../research/2026-12-19-analysis-quality.md) |

运行 `python -m pytest tests/engine/test_daily_evidence_stats.py tests/engine/test_data_evidence.py tests/engine/test_tool_asof_isolation.py tests/engine/test_tool_layer_states.py tests/engine/workflow tests/llm/test_tool_markup.py tests/engine/test_engine_summary_agent.py tests/engine/test_engine_signal_processing.py -m "not ai" -q`，另在前端执行 `node --test tests/*.test.ts` 和 `npm run build`。存量报告没有基期时只显示原有证据。新角色通过现有种子更新流程进入内置库，不覆盖自定义角色。撤回代码后旧消费者忽略新增的可选汇总字段。

### 指数可核对输入 v1.5

在 000001 的短线稿中，创业板指收盘价可在标准库中核对，却没有输入快照。市场概览含执行耗时和可变板块描述，直接对整段正文留档会导致相同行情产生不同指纹。注册工具 `china_market` 声明实际依赖的 `index_quotes` 和 `sector_quotes`。保留原来的 `data` 文本，在确有有效指数时额外返回 `index_snapshot`。每行只取指数代码、真实交易日、有限正收盘价和可验证的来源标识。行情只能来自本次调用实际读到的 000001.SH、399001.SZ 或 399006.SZ，展示实际交易日，即使该日早于查询日。无有效行时不留指数证据。

指数证据仅由这份结构化白名单生成，按代码稳定排序，沿用 D 编号、报告归属和原始指纹展示。标签指明仅覆盖指数，不证明板块和其他行情。重复、未来、错误、非有限数据均不能生成有效证据。旧工具文本维持原状，不回填旧稿。

#### v1.5.1 指数摘录窄屏可读性

375 像素实测看得到指数与数值，但四列原表末尾的来源要横向滚动。保留可核对的原文和指纹，在原文前以中文字段显示指数代码、交易日、收盘点位和数据来源。只解析 `china_market` 的固定四列快照，校验表头、日期上限、代码、重复项、来源和有限正数，任一行异常回到原文。数值和日期使用原始文字，不四舍五入，不扩大引用范围。保留现有日线窗口与长表滚动。

#### v1.5 与 v1.5.1 实现对照

| 约定 | 文件 | 验收 |
| --- | --- | --- |
| 返回值兼容，标准化指数交易日与来源 | `app/engine/tools/common/{tool_result,index_snapshot}.py`、`datasources/{china_market,registry}.py` | `tests/engine/test_tool_asof_isolation.py` 检查日期、来源与可用工具 |
| 固定列、去除耗时、绑定报告 | `app/engine/orchestrator/{agents,data_evidence}.py` | `tests/engine/test_data_evidence.py` 覆盖重复代码、坏数据、异常来源和不同正文相同快照 |
| 手机与桌面核对同一快照 | `frontend/src/utils/reportDataEvidence.ts`、`components/Analysis/ReportDataEvidence.vue` | `frontend/tests/reportDataEvidence.test.ts` 验证日期、字段、重复及原文回退。见[真实样本](../research/2026-12-19-analysis-quality.md#指数证据回读) |

原表仍可展开。已保存报告不重新生成编号。撤回这组更改仅取消附加快照和可读视图，不改变原工具的 `data` 文本。
