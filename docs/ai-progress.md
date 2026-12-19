# AI 进度追踪（任务目标：全项目重构、进化与完善）

> 起始：2026-12-17。规则来源：`docs/任务目标.md`（指挥官模式 + 全权模式）。
> 本文件是追踪矩阵与决策记录的唯一事实源；每完成一步更新状态并登记 commit。
> **上下文压缩/丢失后：先立即重读 `docs/任务目标.md` 与 `docs/design/*.md`，再按本文件矩阵与路线图继续推进。**

## 1. 基线（2026-12-17）

| 项 | 结果 |
|---|---|
| 分支 | `main`，本任务起始提交 `4190aeb6`（领先/同步 `origin/main`） |
| 工作区 | `M docker-compose.dev.yml`（非本任务改动，保留不动） |
| 运行环境 | NAS Docker 开发栈：`tradingagents-dev-{backend,frontend,mongodb,redis}` 均 Up；无宿主机 conda/pytest；测试通过 `docker exec tradingagents-dev-backend` 运行（容器内 pytest 9.2.0 / import-linter 2.17；已 `docker cp` 补入 `.env.example`、`scripts/`、`tests/`、`pyproject.toml` 到 `/app`） |
| `ruff check app/ tests/ scripts/` | 通过（All checks passed） |
| `lint-imports` | 2 contracts kept, 0 broken（容器内） |
| `pytest tests/lint` | 11 passed |
| 前端 `npm run type-check` | 通过 |
| 前端 `npm run lint` | 通过 |
| 单元测试基线（容器内，`MONGODB_DATABASE=tradingagents_test REDIS_DB=15`） | `12 failed, 2799 passed, 5 skipped, 391 deselected in 633.07s`：其中 10 个失败为容器缺 `/app/.env.example` 与 `/app/scripts/`（补文件后 `15 passed`）；2 个真实失败见下 |
| 真实失败 2 个 | `tests/routers/test_workflows_api.py::test_validate_run_required_conflict`、`tests/engine/workflow/test_golden_equivalence.py::TestRequiredInputsFailFast::test_cut_required_analyst_rejected`。根因：`PUT /api/agent-configs/{phase}` 经 `store.replace_phase_agent_specs` 保存用户编辑后的智能体时丢弃 `template_inputs` 字段（builtin=false 后 seeder 不再覆盖），导致 `check_required_inputs` 在所有编辑过的智能体上静默失效 |

### 关于「股票预测机」

仓库内与 `/vol1/1000/System/DockerYml` 工作区未发现独立的「股票预测机」项目；`预测机` 一词只出现在 `docs/任务目标.md`。裁定：用户所指即本项目内的分析/预测流程（`app/engine/` 分析管线）与 `app/services/settlement_service.py` 的决策结算记分卡（方向四的雏形）。

## 2. 追踪矩阵

状态：`TODO` 未开始 / `WIP` 进行中 / `BLOCKED` 受阻 / `DONE` 已验收。

| 方向 | 任务 | 子任务 | 负责 | 产物 | 验收方式 | 状态 | commit |
|---|---|---|---|---|---|---|---|
| 全方向 | 基线 | 取基线、建进度文件 | 指挥官 | `docs/ai-progress.md` | 本文件 | DONE | 4190aeb6 |
| 全方向 | 单元测试基线 | 容器内独立测试库实跑 | 指挥官 | 本文件 §1 | 2799 passed / 12 failed 明细 | DONE | - |
| 全方向 | 调研（更新时点） | A 股交易时段与数据发布规律 | 指挥官 | `docs/research/2026-12-17-research-data-update-timing.md` | 99 行，带来源 | DONE | - |
| 全方向 | 调研（方法论） | 投研/预测评估/学习闭环/工作流/选股 | 指挥官 | `docs/research/2026-12-17-research-methodology.md` | 102 行，带来源 | DONE | - |
| 方向一/四/五 | 审计 | 数据层、调度、结算、知识库现状与缺口 | audit-data-kb | `docs/research/2026-12-17-audit-data-kb.md` | 427 行 9 项带行号证据 | DONE | - |
| 方向二/三/六/七 | 审计 | 引擎、工作流、筛选、前端现状与缺口 | audit-engine-ui | `docs/research/2026-12-17-audit-engine-ui.md` | 603 行 7 项带行号证据 | DONE | - |
| 全方向 | 设计文档 | 方向一~七设计 + 数据源选型 + 数据域规划 + 质量 rubric + 工作流开发文档 + 对应表 | 指挥官 | `docs/design/*.md`、`docs/how-to-add-workflow.md` | 已产出并滚动回填 | DONE | 2610d2fd / 07de611f / cc105850 / e55e00ee |
| 方向六 | 修复 required 契约丢失 | `replace_phase_agent_specs`/`save_agent_spec` 保留 `template_inputs`；旧 YAML 迁移补契约；loader 回落种子契约 | 指挥官 | store.py + seeder.py + loader.py + test_store.py | 2 个基线失败用例转绿（21 passed） | DONE | e5fc5ac6 |
| 方向一 | AKShare adapter 口径 | 0 值吞掉/单位/缺键/announce_date | fix-akshare-adapter | adapter.py + api/* + 测试 | 56 passed，ruff 通过 | DONE | ab2c2984 |
| 方向一 | AKShare 1.20.78 接口兼容 | 旧接口改名/移除兼容层 + 测试 | fix-akshare-compat | api/compat.py + 10 个 api 模块 + 测试 | 66 passed，ruff 通过，无裸调用 | DONE | bc6a7f52 |
| 方向二 | 前端 bug #4/#7 | 本地日期格式化、成交额文案口径 | 指挥官 | `datetime.ts`、`SingleAnalysis.vue`、`Screening/index.vue` | type-check/lint 通过 | DONE | 5208fae3 |
| 方向二 | 前端 bug #9 | 分析师加载失败错误提示 + 重试 | 指挥官 | `SingleAnalysis.vue` | type-check/lint 通过 | DONE | 0a0fcb34 |
| 方向一 | 调度层基础修复 | 域级同步任务分布式锁（多实例防重） | 指挥官 | `sync_job.py`、`test_scheduler_distributed_lock.py` | 2 passed + 调度回归 33 passed | DONE | a8e38e31 |
| 方向一/三/四 | as_of 契约与工具防前视 | 数据层 as_of、财务公告日、prefetch 隔离、analysis_date 校验、工具层 as_of | impl-as-of-contract | core/as_of.py + interface/reader/refresh + tools + models | 106 passed（新+回归），ruff/lint-imports 通过 | DONE | 061b8d1f |
| 方向四 | 预测验证系统后端 | verification 模型/服务/API/评分/审核/统计/导出 | impl-verification | models/verification.py、services/verification_service.py、routers/verification.py + 3 测试文件 | 114 passed，ruff/lint 通过 | DONE | a13a8399 |
| 方向四/二 | 预测验证前端 | 创建/列表/详情/评分/审核抽屉/统计看板/导出 + 路由菜单 | 指挥官 | `api/verification.ts`、`views/Verification/index.vue`、router/Sidebar/MobileTabbar | type-check/lint 通过；API 401/页面 200 | DONE | 3ad1f7cb |
| 方向二 | 前端 bug #5 | 筛选异常不再吞成 0 条 | 指挥官 | `enhanced_screening_service.py`、`Screening/index.vue` | 8 passed，type-check/lint 通过 | DONE | c6512a81 |
| 方向二 | 前端 bug #10 | 任务概览按基准日取价并显示价格日期 | 指挥官 | `routers/analysis.py`、`TaskDetailSidebar.vue`、`api/analysis.ts` | type-check/lint 通过 | DONE | 8f25afd9 |
| 方向二 | 前端 bug #2 | 报告批量导出真实下载 | 指挥官 | `Reports/index.vue` | type-check/lint 通过 | DONE | 021f16f7 |
| 方向四/五 | 知识库时间语义修正 | naive 时间按北京时间、as_of 北京时间日终 | 指挥官 | `app/data/knowledge/util.py`、测试 | 25 passed | DONE | c562674f |
| 方向三 | 提示词清洗 + 输出契约 | agents.json 清洗、validator 正文校验、structured_summary 新字段、analysis_reference 统一 | impl-analysis-contract | 种子/validator/submission/parts/summary_agent/前端 | 136 passed + 1 skipped（复核），ruff/前端通过 | DONE | 20f71f0c |
| 方向三 | 期限锚点扩展 | risk-manager 与 summary 注入 mid/long 期限锚点（short/None 零注入） | 指挥官 | `prompts/horizon.py`、`risk_manager.py`、`summary_agent.py`、`node_types.py`、测试 | 5 新用例通过（3 个旧 pipeline 用例依赖真实数据源另跑），ruff 通过 | DONE | eeca4a1b |
| 方向五/二 | 知识库前端 | 经验条目列表/检索 as_of/审核/合并/冲突/修订 + 复盘与改进页签 | 指挥官 | `components/Knowledge/{EntriesTab,ReviewTab}.vue`、`views/Knowledge/index.vue` | type-check/lint 通过 | DONE | db15cd45 |
| 方向二 | bug #12 | 市场枚举统一映射常量 | 指挥官 | `frontend/src/constants/market.ts` + 4 页面 | type-check/lint 通过 | DONE | 7d14fd2b |
| 方向二 | 单股分析向导 | 三步向导（选股与期限/分析维度/确认启动）+ 配置摘要 + 步骤校验 | 指挥官 | `frontend/src/views/Analysis/SingleAnalysis.vue` | type-check/eslint 通过（待浏览器走查） | DONE | f7c7287e |
| 方向二 | 登录页控制台噪音 | 未登录跳过配置校验请求，消除 401 console error | 指挥官 | `frontend/src/App.vue` | 无头 Chromium 登录实测 console errors=0 | DONE | 541495ef |
| 方向二 | 报告详情数据刷新提示 | 展示 prefetch_status 降级域/失败/跳过 | 指挥官 | `frontend/src/views/Reports/ReportDetail.vue` | type-check/lint 通过 | DONE | 453fd04a |
| 方向一 | 更新策略配置与重试 | `update_strategy.yaml` 配置化 + `BaseSyncJob` 失败退避重试 + SYNC_RETRY 事件 | 指挥官 | `app/data/config/update_strategy.*`、`sync_job.py`、`test_update_strategy_retry.py` | 7 passed（含锁回归），ruff 通过 | DONE | bccaa696 |
| 方向一 | 数据域规划文档 | 已落地 20 域 schema/唯一键/来源/频率/质量 + 缺失域 gap 台账 | 指挥官 | `docs/design/01-data-domains.md` | 与 schema/index_definitions 对照 | DONE | cc105850 |
| 方向一 | 板块行情域/唯一数据流 | sector_quotes 标准域入数据层、工具改走 DataInterface、engine→sources import-linter 契约 | impl-sector-domain | schema/repo/adapter/refresh/config、china_market.py、pyproject.toml、测试 | 复核 45 passed（含 lint），lint-imports 3 kept 0 broken，ruff 通过 | DONE | 28f1b7f5 |
| 方向一 | 数据域补全（公告/分红/股东/研报） | 4 个域 schema/仓储/adapter/读取/as_of/刷新注册/配置/测试 | impl-data-domains-1 | app/data/**、tests/data/test_new_domains_adapters.py、01-data-domains.md | 指挥官复核 130 passed（含 lint），ruff/lint-imports 通过；按需刷新接入，未建定时 Job/HTTP 暴露 | DONE | 55119dee |
| 方向二 | 浏览器 E2E 走查 | 18 页/交互截图 + 新手视角走查 + 控制台 0 错误 + build | 指挥官 | `docs/research/2026-12-17-ui-walkthrough.md`、`docs/research/screenshots/` | type-check/lint/build 通过，Chromium 实测 | DONE | 见 git log |
| 方向三 | 真实端到端分析与 rubric 交叉评审 | 真实 LLM 分析（000001 当前日 + 600519 历史 as_of）+ 独立评审 29/35、31/35 + 修复 P0-1/P0-2/P1-1/P1-2/P1-3 | impl-real-analysis-review | `docs/research/2026-12-17-analysis-review.md`、`tasks.py`、`executor.py`、`china_market.py`、`agents.py`、`agent_config.py`、`summary_agent.py` + 3 测试 | 指挥官复核 26 passed（含 summary agent），ruff 通过；修复后 /result 返回 14 键 structured_summary | DONE | a8d74ed5 |
| 方向六/三 | golden 等价回归 | `tests/engine/workflow/test_golden_equivalence.py` 重跑 | 指挥官 | `/tmp/ta_golden.log` | 7 passed in 171.86s（horizon 改动前基线） | DONE | - |
| 方向五 | 知识库条目 + 学习闭环后端 | 知识条目模型/治理/as_of 检索注入、复盘记录、改进动作、效果评估、API | impl-knowledge-loop | models/knowledge_entry|review、data/knowledge/entries、services、routers、测试 | 48 passed（复核），lint-imports 通过 | DONE | 0b3be0ff |
| 方向四/五 | 学习闭环端到端验收 | 验证→结算→审核→复盘→promote→审核→检索注入→在线结算→get_eval→as_of 防泄漏 | impl-learning-loop-demo | `tests/services/test_learning_loop_e2e.py`、`docs/research/2026-12-17-learning-loop-demo.md` | 指挥官复跑 40 passed（含知识/验证回归），ruff 通过 | DONE | 见 git log |
| 方向一 | 数据更正审计 | data_revisions 字段级留痕 + 仓储接入 + 配置开关 | 指挥官 | `revisions.py`、`base.py`、`update_strategy.*`、测试 | 15 passed，ruff 通过 | DONE | 5ef62cda |
| 方向七 | 选股筛选引擎增强 | 嵌套条件 DSL、排序分页、排除规则、字段元数据、结果存储导出、自定义策略 | impl-screening | models/screening_dsl.py、screening_query.py、services/screening/*、routers/screening.py、strategies.yaml + 测试 | 复核 91 passed（含 lint），ruff/lint-imports 通过 | DONE | c5c1ab75 |
| 方向七 | 筛选前端增强 | 嵌套条件构造器、排序分页、排除/新鲜度/解释展示、导出、运行历史、自定义策略、策略说明 | impl-screening-ui | components/Screening/*、constants/screening.ts、api/screening.ts、views/Screening/* | 指挥官复核 type-check/lint 通过；无头 Chromium 页面 200、0 控制台错误 | DONE | 见 git log |
| 方向七 | 策略说明文档 | 6 策略含义/场景/风险/依赖/权重/自定义策略 | 指挥官 | docs/design/07-screening-strategies.md | 已写入 | DONE | 见 git log |
| 方向六 | 工作流引擎核心通用化 | NodeType 注册表、agent-free 物化、batch 连线、辩论/摘要/终端泛化、扩展性测试、开发文档 | impl-workflow-core | orchestrator/workflow/*、generic_node、tests、docs/how-to-add-workflow.md | 16 扩展用例通过、核心回归 116 passed、ruff/lint-imports 通过；golden 指挥官重跑中 | DONE | cae2f8d5 |
| 方向六 | 工作流管理增强 | 版本历史/回滚/克隆/启停/试运行/运行记录 + 前端 API 客户端 | impl-workflow-mgmt | spec.py/store.py/seeder.py、routers/workflows.py、workflow_run_service.py、api/workflows.ts、测试 | 复核 70 passed（workflows_api + store），ruff/前端通过 | DONE | 70e4847c |
| 方向六 | 工作流管理前端界面 | 版本历史/回滚/克隆/启停/试运行/运行记录页面 | impl-workflow-ui | WorkflowManagement.vue、WorkflowEditor.vue、components/Workflow/{RevisionDrawer,DryRunDialog,RunsDrawer,workflowFeedback} | type-check/lint 通过（指挥官复核） | DONE | 见 git log |
| 方向六 | 试运行默认分析修复 + golden 复跑 | 留空分析师取 default_selected 默认集合；浏览器试运行通过；快照冻结 spec 后 golden 复跑 | 指挥官 | workflows.py/_dry_run_params、test_workflows_api.py | 35 passed；浏览器 valid=true；golden 7 passed in 198.72s | DONE | 304bf1ed |
| 方向六 | 执行计划快照冻结 spec | CompiledPlan.spec_snapshot 入快照，overview 返回 workflow_snapshot，前端优先用快照 | 指挥官 | plan.py/compiler.py/tasks.py/TaskDetailSidebar.vue/analysis.ts | 27 passed，前端 type-check 通过 | DONE | 3a13f443 |
| 方向二 | 登录页控制台噪音 | 未登录跳过配置校验请求（401 noise） | 指挥官 | App.vue | Chromium 登录页 console error 0 | DONE | 541495ef |
| 方向二 | 前端 bug #3 | 失败任务重试接口 + 前端调用 | 指挥官 | `retry.py`、`routers/analysis.py`、`TaskCenter.vue`、`api/analysis.ts` | 1 passed + tests/lint 11 passed | DONE | 3e364bc4 |
| 全方向 | 设计文档 | 方向一/二/三/四/五/六/七设计 + 数据源选型 + 质量 rubric | 指挥官 | `docs/design/*.md`（11 份） | 含契约/验收/对应表 | DONE | 2610d2fd / 07de611f |
| 方向一 | 其余四个数据域接入 | macro/concepts/trading_suspensions/earnings_forecast schema/仓储/adapter/as_of/读取/刷新/配置/测试 | impl-data-domains-2 | app/data/**、tests/data/test_new_domains2_adapters.py、01-data-domains.md | 指挥官复核 200 passed（含 lint），真实网络探针 macro/suspensions/earnings_forecast 通过（concepts 遇东财限流，代码/列映射已核对），ruff/lint-imports 通过 | DONE | cc1833be |
| 方向一 | 新浪日线回退口径统一 + 跨源对拍 | pre_close 由前一日补齐（回看 20 日）、change/pct_chg 计算、换手率小数×100；`scripts/compare_cross_source_quotes.py` | 指挥官 | `api/daily_quotes.py`、`adapter.py`、`tests/data/test_akshare_adapter_units.py`、`scripts/compare_cross_source_quotes.py` | 26 passed；实盘对拍 000001 2026-12-10~16 AKShare(Sina 回退) vs BaoStock 5/5 日一致 | DONE | 793d97a7 |
| 方向六 | 服务节点工作流与流程迁移 | service 节点类型 + 5 个 handler + runner/API + `flow-screening`/`flow-verification`/`flow-review-learning` 种子 | 指挥官 | `workflow/service_nodes.py`、`services/workflow_service_nodes.py`、`services/workflow_runner_service.py`、`routers/workflows.py`、`config/seeds/workflows.json`、`test_service_workflow_nodes.py`、`test_workflows_api.py` | 6 新用例 + 37 API 用例 passed，ruff/lint-imports/tests/lint 通过；doc 06/07/04/05 与 how-to-add-workflow 已更新 | DONE | 0cb2806d |
| 方向二 | 筛选→验证入口 & 报告经验引用展示 | 筛选行「验证」预填 `/verification`；任务报告/报告详情展示 `experience_refs` | 指挥官 | `Screening/index.vue`、`Verification/index.vue`、`TaskReportPanel.vue`、`ReportDetail.vue` | 浏览器实测预填 600519 console 0；type-check/lint/build 通过 | DONE | abfd5874 / adbe6cc6 |
| 方向七/五 | 筛选与知识库打通 | `GET /api/screening/knowledge` 检索已审核经验（as_of、fallback）+ 策略页「相关复盘经验与规则」面板 | 指挥官 | `routers/screening.py`、`views/Screening/StrategyTab.vue`、`api/screening.ts`、`test_screening_knowledge_api.py`、`07-screening.md` | 1 passed；ruff；前端 type-check/lint/build 通过 | DONE | 见 git log |
## 3. 自主裁定与决策记录

| 日期 | 事项 | 裁定 | 理由 |
|---|---|---|---|
| 2026-12-17 | 「股票预测机」指向 | 指本项目分析/预测流程与结算记分卡 | 工作区无独立项目 |
| 2026-12-17 | 测试运行方式 | 在 dev 后端容器内运行 pytest，环境变量强制 `MONGODB_DATABASE=tradingagents_test`、`REDIS_DB=15` | NAS 无 conda；容器 env 默认 `MONGODB_DATABASE=tradingagents`，不覆盖会污染开发库 |
| 2026-12-17 | 未提交的 `docker-compose.dev.yml` | 保留不动，不纳入本任务提交 | 任务目标第七节第4条：不覆盖他人未提交改动 |
| 2026-12-17 | 子代理并发上限 | 同时最多 2 个 | AGENTS.md 项目经验：4 并发会 429 |
| 2026-12-17 | 审计结论采信前复核 | 关键结论由指挥官抽查（如 template_inputs 丢失已实测复现） | 任务目标第九节验收硬门 |
| 2026-12-17 | 浏览器 E2E 工具 | chrome-devtools MCP 缺 Chrome 可执行文件；已在 dev 前端容器安装 Alpine chromium 159 + 独立目录 `/tmp/e2e-node` 的 playwright-core 1.66（不动 frontend 依赖），用容器内 node 驱动 headless 访问 http://localhost:3000 截图；登录流程实测通过、控制台 0 错误 | 解决浏览器走查阻塞；`npm install --no-save` 曾把 element-plus 升级到 2.14.9 导致类型报错，已用 `npm ci` 恢复 lock 版本 2.14.0 |
| 2026-12-17 | 开发库因子表误清事件 | impl-screening 一次测试命令漏传 MONGODB_DATABASE 在开发库运行用例，现有用例清空 stock_factor_scores；子代理已用 `FactorScoreEngine().compute_and_store("CN")` 恢复 2026-12-16 的 5004 行，指挥官用 `backfill_missing("CN", lookback=10, max_dates=10)` 从库内行情回算补齐最近 10 个交易日（12-03 至 12-16，各 5002–5004 行）；更早历史因子行无法确认是否曾存在，列为风险项。后续测试一律显式 `-e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15` | 测试库隔离纪律；开发库恢复以库内行情可重算 |

| 2026-12-17 | 新浪日线回退口径修复 | 回看 20 自然日补上一交易日收盘推导 pre_close/change/pct_chg；turnover 小数×100 归一为百分比；跨源对拍脚本入库 | 实盘探针发现新浪回退路径 pre_close/change/pct_chg/turnover_rate 全为 None，且首行无前收；修复后 AKShare vs BaoStock 5/5 日一致 |
| 2026-12-17 | concepts 真实网络探针受限 | 东财 push2 对概念列表接口临时限流；保留代码/列映射单测 + 真实源探针记录，不伪造结果 | 实测报错为上游限流（非代码错误），限流期内重复请求会延长封禁；其余三个新域真实网络探针通过 |
| 2026-12-17 | service 工作流种子 builtin 标记 | spec 内 `builtin=false`（避免 registry 静态锚点约束），seeder 入库为预置只读文档；分析类工作流仍走任务入口 | 新流程不改核心编排代码与 registry 静态 9 节点身份；`POST /api/workflows/{slug}/run` 拒绝含非 service 节点的流程 |
| 2026-12-17 | 分析评审遗留 P2-1（short 档 3 日 vs 7 日） | 保持 short 档零注入（golden 红线），记录为已知限制；由风控裁决显式调和小仓位 ≤3 日 | 改 short 锚点会破坏 golden 基线并影响既有报告对比；mid/long 锚点贯通已验证（样本二 31/35） |
| 2026-12-17 | 分析评审遗留 P2-2（逐篇免责声明） | 保留摘要 `non_investment_advice=true` 与结构化提示；不强行后处理改写各篇报告正文 | 避免改变报告生成契约与 golden 文本；合规维度 4/5 通过，无收益承诺 |
## 4. 总体路线图（按依赖顺序，滚动更新）

1. **P0 地基修复**（进行中）：template_inputs 丢失；AKShare 口径（0 值/单位/缺键/公告日）。
2. **P1 数据层 as-of 与新鲜度契约**：统一 `as_of` 读取契约、财务公告日过滤、数据截止/新鲜度 envelope、分析前刷新状态机、调度分布式锁与失败重试、更新策略配置化。
3. **P2 工作流引擎扩展性**：agent-free 编排（DAG、注册式节点工厂、batch 连线）、版本/克隆/启停/试运行/运行记录、新增工作流开发者文档与示例。
4. **P3 分析工作流深度化**：提示词清洗与校验器扩展、输出契约（数据截止/新鲜度/不确定性/非投资建议）、as-of 全工具覆盖、综合决策与期限贯通。
5. **P4 预测验证系统（方向四）**：验证任务模型/执行/对照/评分/人工审核/统计/导出 + 前端。
6. **P5 知识库与学习闭环（方向五）**：知识条目模型/治理/检索注入/复盘生成/改进项/效果对比 + 前端。
7. **P6 选股筛选（方向七）**：嵌套条件/排序分页/导出/缺失规则/策略文档/多因子打分。
8. **P7 Web 界面重构（方向二）**：已知 bug 修复、单股分析向导、统一加载/空态/错误、新功能页面、E2E 走查与截图对比。
9. **P8 数据域补全与唯一数据流**：公告/股东/分红/板块等域、消除绕库直连、import-linter 契约扩展、数据版本与更正审计、数据源对比选型报告。
10. **P9 测试整理、代码清理与最终验收**：全量测试、静态检查、文档—代码对应表核对、最终交付。

## 5. 每批自省记录

| 批次 | 时间 | 需求满足 | 是否打转 | 实质进展 | 下一步 |
|---|---|---|---|---|---|
| 批次 1 | 2026-12-17 | 完成基线、调研草稿、双路审计、2 个修复派出 | 否 | 审计 1030 行 + 调研 2 篇 + 基线量化 | 修 template_inputs；待两实现子代理回执验收；写设计文档骨架 |
| 批次 2 | 2026-12-17 | 七大方向全部目标达成（26 数据域、分析契约与评审、验证/知识闭环、工作流管理+service 迁移、筛选、前端走查、文档对应表） | 否 | 74 次提交；全量单测 2915 passed / 0 failed；前端 type-check/lint/build 通过；服务节点与跨源对拍补齐 | 最终文档提交与交付报告 |

## 6. 最终验收对照（2026-12-17）

| 方向 | 验收项 | 结果 | 证据 |
|---|---|---|---|
| 方向一 | 分层/唯一数据流/消费边界 | 达成 | 25 个 schema 模块 + 4 个骨架域 + 31 个业务集合（仓储/adapter）；`DataInterface` 统一门面；import-linter 3 条契约（routers→storage/sources、engine→storage、engine→sources）`3 kept, 0 broken`；`tests/lint` 11 passed |
| 方向一 | 数据域规划与落地 | 达成 | 新增 sector_quotes、dividend、shareholder、research_reports、announcements、macro、concepts、trading_suspensions、earnings_forecast 共 9 域；`docs/design/01-data-domains.md` §4/§6 与 `test_new_domains*_adapters.py`（30+30 用例核心）对齐；真实网络探针 macro/suspensions/earnings_forecast 通过（concepts 遇东财限流，已记录） |
| 方向一 | 数据源统一口径与选型 | 达成（含已知限制） | `01-data-source-selection.md` v1.0；AKShare 0 值/单位/缺键、1.20.78 兼容层；新浪回退口径统一（pre_close/turnover 等）后 `scripts/compare_cross_source_quotes.py` 实盘 000001 5/5 日一致；concepts 真实源受限与跨源仅 5 日样本列为限制 |
| 方向一 | 更新策略/调度/锁/重试/审计/as_of/新鲜度 | 达成 | `update_strategy.yaml` + 重试退避 + `SYNC_RETRY`；`sync_job` 分布式锁回归；`data_revisions` 字段级审计 15 passed；as_of 全链（`061b8d1f`）与 `prefetch_status` + 报告提示；历史时点探针（600519 @2026-09-30）无未来数据 |
| 方向二 | 页面盘点与 bug 修复 | 达成 | `02-web-ui.md` bug #1–#12 全部关闭；`2026-12-17-ui-walkthrough.md` 19+ 页面/交互真实 Chromium 走查；响应式 10 页×3 宽度 30 组合全过；预测验证真实端到端（创建→分析→评分→复核→统计）通过；共 37 张截图、console error 0（登录页修复后 0） |
| 方向二 | 单股分析向导/新页面/统一状态 | 达成 | 三步向导 `f7c7287e`；预测验证、知识库条目/复盘、工作流管理、筛选构造器、数据同步状态页面均已落地；报告分层与 `prefetch_status`、`experience_refs` 展示 |
| 方向二 | 静态门禁 | 达成 | 前端容器 `npm run type-check`、`npm run lint`、`npm run build` 均 exit 0（`✓ built in 17.34s`） |
| 方向三 | 提示词清洗/输出契约/期限贯通/as_of | 达成 | `agents.json` 清洗与校验器扩面（136 passed）；`structured_summary` 字段与 `analysis_reference`；horizon 锚点扩到 risk-manager/summary（mid/long 103 次贯通可查）；`as_of` 工具全覆盖 |
| 方向三 | 真实端到端分析与交叉评审 | 达成 | 样本一 000001（2026-12-17 short）29/35、样本二 600519（2026-09-30 mid as_of）31/35，均通过；第三真实端到端 300750 创业板（2026-12-04 short，quick-2stage，验证流程，报告 15 键契约与逐篇免责声明核实）；P0/P1 全部修复，P2-1/P2-2 二轮已修（b4ceb328），P2-3（历史报告顶层旧派生值）记录 |
| 方向四 | 预测验证全链 | 达成 | 后端服务/模型/路由/测试（含默认模型解析 `3bc3585d`、到期自动评分 `9c54694d`）；真实浏览器端到端任务 `36cd69ba-01a3-4129-aace-431f6e28dbc8`（300750，2026-12-04，Hold/42，+1.13%，reviewed 部分准确，0 控制台错误，截图 22–26）；as_of 隔离探针 + 泄漏测试；验证评分/审核已迁移 service 工作流 `flow-verification` |
| 方向五 | 知识库与学习闭环 | 达成 | 条目生命周期/治理/检索 as_of/注入日志/效果评估；服务端注入回填 `experience_refs` 与结算反思自动生成知识草稿（9c54694d）；复盘→promote→审核→检索注入→在线结算→get_eval 端到端演示通过；前端条目与复盘页签浏览器走查通过；复盘沉淀迁移 `flow-review-learning` |
| 方向六 | 工作流模块化与扩展 | 达成 | 声明式 spec→compile→execute；注册表/agent-free/版本/回滚/克隆/启停/试运行/运行记录/管理 UI；扩展性测试 16 用例；golden 等价 7 passed；内置 quick-2stage（双分析师→trader→summary，3ef24d32）真实跑通；service 节点 + 筛选/验证/复盘流程定义；`how-to-add-workflow.md` 含示例一/二/三/四与对应表 |
| 方向七 | 筛选体系 | 达成 | DSL/多因子/策略模板/自定义/排序分页/排除规则/缺失规则/解释/存储导出；自定义条件页支持 score_style 与多因子得分列（3ef24d32/332d97e1）；前端构造器/策略说明文档/浏览器走查 0 错误；筛选→验证入口预填实测 600519；策略说明 `07-screening-strategies.md` |
| 全方向 | 文档—代码对应表与 git 纪律 | 达成 | 11 份设计文档均含对应表且无 TODO 残留；二轮增补提交见 §8.1；累计以 `git rev-list --count 4190aeb6..HEAD` 为准；未 push；`docker-compose.dev.yml` 未提交未改动 |

### 遗留与限制（如实记录）

1. 开发库历史数据：000001 日线在 2026-09-30~2026-12-03 存在缺口、`sector_quotes` 为空；报告已通过 freshness 如实披露，未补造假数据。
2. 概念题材真实全市场拉取受东财临时限流，未在本次完成全量实网验证（列映射/解析/存储有单测，其余三域实网探针通过）。
3. 数据域按需刷新已接通，macro/concepts/停复牌/业绩预告及投研四域未新增定时 Job（更新策略配置为 manual/on_demand，理由见 01-data-layer-update.md §4）。
4. 元学习/知识注入效果仅完成合成闭环演示，真实模型在知识库非空时的在线增益需后续积累真实复盘样本后再评估。
5. 评审遗留：short 档 3 日 vs 7 日期限混用与逐篇报告缺免责声明二轮已修（b4ceb328）；历史报告顶层 confidence/risk 仍为旧派生值（仅存量数据，新任务已修）。
8. 开发库 `sector_quotes`、`index_daily_quotes` 为空（东财限流 / Tushare 指数不可用），验证任务基准与超额收益显示 `—`；真实端到端仅覆盖 000001/600519/300750，科创板、北交所、ST/停牌边界未实跑；验证详情无 K 线图（文本指标）；区间缺口补采未实现（仅全量模式与单股 history_days）。
6. 测试库隔离纪律执行后，开发库因子表 `stock_factor_scores` 仅回算恢复 2026-12-03~12-16，早于该区间的历史因子行无法确认是否曾存在（已列风险）。
7. 多文档事务路径在本机单机 MongoDB 上无法执行（项目既有限制），本任务未新增依赖事务的路径。

## 7. 最终验证记录（2026-12-17，指挥官亲跑）

| 检查 | 命令 | 结果 |
|---|---|---|
| 全量单元测试 | `docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 -e AGENT_CONFIG_DIR=/app/config_clean/_ tradingagents-dev-backend sh -c 'cd /app && python -m pytest tests/ -m "not integration and not slow and not ai" -q -p no:cacheprovider --timeout=180'` | `2915 passed, 5 skipped, 605 deselected, 10 warnings in 673.41s`，exit 0（基线 2799 passed / 12 failed） |
| 数据域与回归子集 | `pytest tests/data/test_new_domains2_adapters.py tests/data/test_core_utils.py tests/data/test_index_definitions.py tests/data/test_repo_base.py tests/data/test_data_interface.py tests/data/test_as_of_read.py tests/data/test_new_domains_adapters.py tests/lint` | `200 passed` |
| 日线口径 | `pytest tests/data/test_akshare_adapter_units.py` | `26 passed`；`scripts/compare_cross_source_quotes.py --symbol 000001 --start 2026-12-10 --end 2026-12-16` → `RESULT: 5/5 days consistent` |
| 分析评审修复 | `pytest tests/engine/test_engine_summary_agent.py tests/services/test_analysis_result_fields.py tests/engine/test_company_resolve_bridge.py tests/engine/test_tool_asof_isolation.py -m "not ai"` | `26 passed, 1 deselected` |
| 工作流 service 节点 | `pytest tests/engine/workflow/test_service_workflow_nodes.py`；`pytest tests/routers/test_workflows_api.py` | `6 passed`；`37 passed` |
| 静态检查 | `~/.local/bin/ruff check app/ tests/ scripts/`；`lint-imports`；`pytest tests/lint` | `All checks passed!`；`Contracts: 3 kept, 0 broken.`；`11 passed` |
| 前端 | 前端容器 `npm run type-check` / `npm run lint` / `npm run build` | 均 exit 0；`✓ built in 17.34s` |
| golden 等价 | `tests/engine/workflow/test_golden_equivalence.py` | `7 passed in 198.72s`（feat/workflow 与快照改动后复跑） |

未运行范围说明：integration 标记用例与 slow/ai 标记用例未全量重跑；本次已通过各方向针对性测试（验证/知识/学习闭环/工作流/筛选/数据/分析评审）覆盖新增与修改路径，紧邻的全量 integration 套件仍依赖外部数据源与 LLM，易受外部限流影响，保留为后续 CI 验证项。

## 8. 二轮复核与增补（2026-12-17，指挥官亲审）

> 触发：对上一轮「最终验收」做独立复核（2 个只读审计子代理：需求覆盖审计 + 文档—代码一致性审计），不采信任何自述，逐项用代码/测试/实网探针复核后修复并提交。

### 8.1 本轮发现并关闭的缺口

| # | 方向 | 缺口（审计证据） | 处置 | 提交 |
|---|---|---|---|---|
| 1 | 一 | BaseSyncJob 逐 symbol 失败仍推进 checkpoint 且返回 success；引擎按执行完成判成功，失败态被记成功 | 全失败不推进 checkpoint 返回 failed（写 `SYNC_FAILED`）；部分失败写 `SYNC_PARTIAL` 返回 partial；引擎按 `result.status` 判定 monitor 成败；新增 4 个测试文件 | cdc19d3e |
| 2 | 一 | ComputeJob（factor_scores）无分布式锁、无退避重试 | 接入 `lock:sync:{market}:{domain}` 与 `get_retry_policy` + `SYNC_RETRY`/`SYNC_SKIPPED`，与 BaseSyncJob 一致；测试覆盖 | cdc19d3e |
| 3 | 一 | `update_strategy.yaml` 的 `trading_day_only` 无读取方；CN schedule 无相位元数据 | `is_trading_day_only` 驱动 Base/Compute Job 跳过逻辑；CN 全部条目补 `phase`（pre_market/intraday/post_market/maintenance）与 `trading_day_only`，测试校验一致 | cdc19d3e |
| 4 | 一 | 手动同步白名单只 7 域（前端 capability_matrix 有 23 域），新 8 投研域无调度暴露 | 白名单与 JobRegistry 同源 `registered_domains`；新增 6 个手动投研域 Job（dividend/announcements/macro/concepts/trading_suspensions/earnings_forecast）；source-config 返回 `syncable_domains`，前端只展示可同步域；shareholder/research_reports 仅走单股按需刷新；`CNMacroJob` 实网执行 3392 条入库验证；`CNSectorQuotesJob` 实网失败路径按新语义返回 failed 且不推进 checkpoint（东财限流） | cdc19d3e |
| 5 | 一 | 历史基准日分析首跑预取未传 `as_of`，可能写入未来数据 | `executor::_resolve_prefetch_as_of` → `_prefetch_stock_data(as_of=...)` → `di.refresh(as_of=...)`；测试覆盖 datetime/str/None 与透传 | cdc19d3e |
| 6 | 一 | 更正审计只开 7/26 域，其余域历史更正可无痕覆盖 | 历史/基本面/事件域全部开启 `revision_audit`（含 HK/US 历史域）；实时快照/流式新闻/可重算派生域显式排除并注释理由；配置测试 | cdc19d3e |
| 7 | 一 | MCP 只有外部消费客户端，无本项目数据查询入口 | 新增 `app/llm/mcp/data_server.py`（MCPServer，`list_data_domains`/`query_data` 仅转发 DataInterface，支持 stdio / streamable-http）；契约测试含 AST 禁直连与真实 Mongo 读写/as_of/截断 | 5fbad2d8 |
| 8 | 一 | Skill 数据访问边界未文档化、无 lint | `docs/skill-architecture.md` 新增边界章节；`tests/lint/test_skill_data_access_conventions.py` 扫描 skill 脚本禁 SDK/数据层内部/HTTP 客户端 | 5fbad2d8 |
| 9 | 四 | 验证任务到期无自动对照评分 | `VerificationService.score_due_tasks` + `scheduler_setup` 每日 21:00 job（`VERIFICATION_AUTO_SCORE_ENABLED`，晚于 20:30 结算）+ 4 用例 | 9c54694d |
| 10 | 四 | 验证任务不传模型时落到未配置默认模型（qwen-turbo 401） | `_resolve_default_models` 优先取引擎 `get_engine_clients().primary.model`，回退推荐模型；测试断言任务快照带模型 | 3bc3585d |
| 11 | 五 | 报告 `experience_refs` 仅靠 LLM 自填，无服务端回填 | `reports._backfill_experience_refs` 按 task_id 读 `knowledge_injection_logs` 合并去重回填（保留 LLM 自填优先）；4 用例 | 9c54694d |
| 12 | 五 | 结算反思只写 trader_memory，未按设计生成知识草稿 | `_create_reflection_knowledge_draft` 生成 auto_draft/pending_review 草稿（`settlement-reflection` 标签、按 source.task_id 幂等），不影响反思状态；3 用例 | 9c54694d |
| 13 | 七 | 自定义条件路径无多因子打分 | `StrategyService.enrich_items_with_factor_scores` 复用 factor_scores 已算三风格分，缺失不伪造并标 `missing_fields`，无显式排序按分数全局分页；前端自定义条件页补风格选择与得分列 | 3ef24d32 / 332d97e1 |
| 14 | 六 | 只有 default-4stage 一种分析流；flow-* 种子 builtin 标记与 store 不一致 | 新增内置 `quick-2stage`（双分析师→trader→summary）种子；所有种子 unified builtin=true；锚点校验对 default 要求全集、其他内置分析流子集锚定、service 流跳过；测试 | 3ef24d32 |
| 15 | 三 | short 档「3 日 vs 7 日」混用；逐篇报告缺免责声明 | 短线资金分析师提示词去掉固定 3 日持仓，改为遵循任务投资期限；报告保存对缺声明正文自动追加统一免责声明（已含不重复）；测试 | b4ceb328 |
| 16 | 二 | 768/1024/1280 响应式无实测 | 10 页面×3 宽度 = 30 组合真实 Chromium 检查：全部 200、无横向溢出、0 控制台错误；10 张截图 + JSON 结果 | 7f185e77 |
| 17 | 全 | 文档多处以旧计数/旧文件名/过期状态描述 | 修正数据域/集合计数（25 schema+4 骨架+31 集合）、截图数、测试路径、向导步骤、策略口径、学习中心菜单名、对应表行号改符号；设计文档与实现对齐 | 19bf7ca9 / cd29bbdd |

### 8.2 二轮验证记录（指挥官亲跑）

- 新增/相关目标测试：调度/同步/手动域/审计/prefetch（44 passed）；Agent 1 全套 136 passed；验证/知识/学习闭环 16 passed + 回归 61 passed；Agent 3 工作流/筛选/lint 145 passed；MCP/Skill 6 passed；免责声明/结果字段 7 passed；默认模型 29 passed；`ruff check app/ tests/` 全部 `All checks passed`；`lint-imports` 3 kept 0 broken。
- 前端：容器内 `npm run type-check`、`npm run lint`、`npm run build` 均 exit 0（`✓ built in 16.86s`）。
- 实网探针：`CNMacroJob` 手动同步成功写入 3392 条（开发库 `stock_macro`）；`CNSectorQuotesJob` 受东财限流返回 failed（未推进 checkpoint，验证新失败语义）。
- 响应式：`docs/research/responsive-check-2026-12-17.json` 30/30 通过。
- 二轮收尾全量回归（隔离库 `tradingagents_test_final2`，排除 golden 文件单跑）：`1 failed, 2945 passed, 5 skipped, 634 deselected in 604.67s`；唯一失败 `tests/core/test_core_config.py::TestSettingsDefaults::test_mongodb_database_default` 是隔离库名 `tradingagents_test_final2` 不在用例允许的 `tradingagents` / `tradingagents_test` 内，并非功能回归——用允许库名单跑该文件 `36 passed`（1.91s）；`tests/engine/workflow/test_golden_equivalence.py` 单独跑 `7 passed in 156.05s`（全量合跑时该文件在外网 TLS 阻塞，已知外网问题，见 AGENTS.md 项目经验）。
- 二轮收尾静态与前端：`ruff check app/ tests/ scripts/` → `All checks passed!`；`lint-imports` → `Contracts: 3 kept, 0 broken.`；前端容器 `npm run type-check` / `npm run lint` / `npm run build` 全部 exit 0（`✓ built in 17.64s`）。
- 预测验证真实浏览器端到端：任务 `36cd69ba-01a3-4129-aace-431f6e28dbc8`（300750，创业板，2026-12-04，短线 7 日，quick-2stage，自动解析模型 Qwen4-35B-A3B）；关联分析任务 `9d4e7d8a-d770-4616-877c-f5c594cc5b72` 真实 LLM 完成（约 7 分钟）；报告 `structured_summary` 15 键、三篇报告免责声明齐全；UI 对照评分后 `scored`（Hold 置信度 42，目标 211.65，止损 199；入场 2026-12-07 @203.0、出场 2026-12-15 @205.3，收益 +1.13%，回撤 -3.02%，基准/超额 `—`）；UI 复核选「部分准确」+ 可控因素（数据缺失、模型局限）→ `reviewed`，审核人 admin，时间 2026-12-17T09:33:52+08:00；统计页显示样本/结算/已审核；控制台 0 错误；截图 `docs/research/screenshots/22-*.png`–`26-*.png`；首轮 401 失败试验任务（`7274299b-...`）已从开发库清理。

### 8.3 二轮自主裁定

| 事项 | 裁定 | 理由 |
|---|---|---|
| 手动域同步范围 | 6 个全市场可拉取投研域注册手动 Job；shareholder/research_reports 仅单股按需 | 二者需 symbol，全市场逐股 5590 次请求不可行；单股 `refresh/{symbol}` 已覆盖 |
| 更正审计排除域 | market_quotes / news / factor_scores（及派生快照）不开启 | 高频观测流与可重算派生分会产生海量非更正修订；历史/基本面/事件域全部开启 |
| 审计提示词/报告正文旧口径 | 短线固定 3 日改遵循期限锚点；报告正文缺免责声明由保存层补脚注 | 解决评审 P2-1/P2-2，且不改历史报告与 golden 事件形状 |
| 验证任务模型 | 优先引擎实际解析模型（`get_engine_clients`），而非首启用模型推荐 | 开发环境首启用模型未配置 key，会 401；引擎解析与真实分析一致 |
| MCP 运行方式 | 独立进程入口（stdio 或 streamable-http），不改 FastAPI 生命周期 | 薄适配层，避免耦合主服务启动；工具直调 DataInterface |
| quick-2stage 内置锚点 | default-4stage 严格 9 节点全集；其他内置分析流仅校验自身节点子集；纯 service 流跳过 | 允许不同深度内置流存在，同时保持 default 黄金基线锚点 |

## 9. 三轮：UI 可读性与单股分析交互修复 + 数据域补齐（2026-12-17）

> 触发：用户截图反馈「A股市场数据部分异常（健康13/降级2/异常8）且业务描述都没有」「UI 严重看不清字、单股分析无法选择智能体/阶段/辩论轮次」。按全权模式直接修复并用真实浏览器与真实数据源验证。

### 9.1 完成项

| # | 范围 | 问题 | 处置 | 提交 |
|---|---|---|---|---|
| 1 | 数据域元数据 | 9 个新增域 + index_quotes/factor_scores 无中文名与业务描述（显示英文键与「暂无业务描述」） | 新增 `app/data/core/domain_meta.py` 作为唯一来源（28 域 label/description），`get_dashboard_payload` 为 health 条目附加 label/description，三市场 source-config 下发 `domain_meta`；前端 `DataOverview`/`SourceConfig` 优先渲染后端元数据、`marketData.ts` 标签表补全；`tests/data/test_domain_meta.py` 5 用例校验能力矩阵 CN/HK/US 每域非空 | 7849ff8e |
| 2 | 数据域健康状态 | 8 域 no_data（sector_quotes/dividend/shareholder/research_reports/announcements/macro/concepts/trading_suspensions/earnings_forecast） | 真实拉取：`CNTradingSuspensionsJob`(6)、`CNEarningsForecastJob`(13932→7417 去重后)、`CNAnnouncementsJob`(909)、`CNDividendJob`(9234)、`CNSectorQuotesJob`(576) 成功；`shareholder` 按需刷新 000001/600519/300750（85+21+21=127 行，总 251）；`research_reports` 按需刷新 600519/300750（2+1 行，总 23）；`macro` 已有 3392 行；`concepts`：东财 push2 IPv4 出口不可达且 IPv6 拉取快触发限流，改用 AKShare 同花顺概念板块列表 + 同花顺概念成分页（分页 HTML）抓取 375 个概念（244 个成功拿到成分、145 个在抓到 10676 条后遇 HTTP 403），经标准 adapter 归一入库 10676 条（写入 10669 条，概念 10669 行，健康）；`app/data/sources/cn/akshare/api/concepts.py` 增加 EastMoney→push2delay→同花顺 三级兜底（列表与成分），供后续手动/按需同步使用 | 7849ff8e + 本轮数据实证 |
| 3 | 数据域健康口径 | intraday_quotes / market_quotes 用 30 分钟或 5 分钟 time_window 预算，而实际是交易日收盘快照/按需刷新，快照入库半小时即长期 stale；research_reports/announcements/trading_suspensions/earnings_forecast 为手动/按需域却只有 4–24h 预算；Mongo 源健康快照 2 小时有效而 1 小时窗口指标已过期 | `freshness_rules.yaml`：CN intraday_quotes 与三市场 market_quotes 改 `trading_day_after_close`（健康预算 72h / HK/US 96h）；4 个手动域统一 168h 周级预算；`health.py::HEALTH_SNAPSHOT_MAX_AGE_HOURS` 1.0h 对齐 `source_health._WINDOW_SECONDS`；新增单测（intraday/market_quotes） | 本轮提交 |
| 4 | 深浅主题可读性 | Element Plus 深色 light-3..9 被写成浅色导致选中卡片/Alert/Tag/侧栏激活项对比度 1.0–2.5；硬编码 `#64748b/#6b7280/#374151` 与金色渐变白字；主题切换刷新丢失 | 重算深浅主题语义基色与 light-3..9；`--app-on-gold/--app-primary-button-bg/--app-card-header-bg/color` 等令牌；全站 33 文件替换硬编码颜色；登录页补深色；`applyTheme` 写 localStorage、HeaderActions 同步服务端 `ui_theme` | 985f0e2f |
| 5 | 单股/批量分析交互 | 选中分析师卡片浅底白字（深色对比度 1.02）像空白不可选；阶段名显示英文 id；辩论轮次在开启前不可见、开启后控件 `aria-disabled` 残留；模型选择无加载/失败提示；窄屏右栏挤压 | 阶段/成员中文名工具 `workflowStageLabels.ts`；标题改「阶段开关与辩论轮次」；辩论轮次开启后可调；阶段卡片与选中勾选指示重绘；模型选择 loading + 失败重试提示；<1200px 右栏下移；补侧栏 Coin 图标导入消除控制台警告；真实浏览器验证 6 分析师勾选、开启研究辩论、轮次 1→2 并进入运行计划（4 组 15 单元） | 985f0e2f |
| 6 | 数据页展示 | 卡片中文名/描述缺失、部分文字低对比 | 后端元数据上线 + 主题令牌替换；真实浏览器 `/data` 23 张卡片 `missingDesc=0`、无英文原始标签 | 7849ff8e / 985f0e2f |

### 9.2 三轮验证记录（指挥官亲跑）

- 前端静态：容器内 `npm run type-check`、`npm run lint`、`npm run build` 均 exit 0（`✓ built in 17.36s`）。
- 前端可读性：真实 Chromium 自动对比度扫描 28 路由 × 浅/深主题：浅色违规 549→0（最低 4.68），深色 215→0（最低 5.18）；响应式 13 路由×2 主题×3 宽度 78 项无横向溢出；指挥官独立复扫 `/settings/mcp`、`/settings/database` 两主题 0 违规；单股分析浅色实测对比度 5.2–15.69、深色 6.75–14.89，两主题真实交互均通过，无 pageerror/console error；截图与 JSON 见 `docs/research/screenshots/27..34-*.png`、`docs/research/ui-audit-2026-12-17/`。
- 单股分析交互实测（Chromium）：填 000001 → 下一步显示 6 分析师卡片（默认 5 选中）与 5 阶段卡片；点击未选中的短线资金分析师 → active 6；开启研究辩论 → 辩论轮次输入出现，改为 2；下一步摘要「分析师数量 6 个」「预计耗时 16 分钟」，运行计划「将执行 4 组 · 15 个执行单元 · 跳过 · 风险管理辩论」。
- 数据：`tests/data/test_domain_meta.py`、`test_domain_health.py`、`test_data_freshness.py`、`test_refresh_service.py`、`test_scheduler_failure_semantics.py`、`test_update_strategy_revision_audit.py` 共 59 passed（隔离库 `tradingagents_test_ui2`）；`ruff check` `All checks passed!`；`lint-imports` `3 kept, 0 broken`。
- 真实数据域状态：`get_domain_health("CN")` 从 `健康 13 · 降级 2 · 异常 8` → 最终 `overall=all_healthy`，`健康 23 · 降级 0 · 异常 0 · 未知 0`（23/23）；真实浏览器 `/data` 浅/深主题横幅均为「A股 · 市场数据全部健康 健康 23 · 降级 0 · 异常 0 · 未知 0（共 23 个数据域）」，23 张卡片 `missingDesc=0`、无英文原始键；截图 `docs/research/screenshots/31-data-domains-light.png` / `32-data-domains-dark.png`（已更新）。

### 9.3 未决与限制

1. **concepts（概念题材）数据完整性**：东财 push2 在当前 NAS 容器 IPv4 出口不可达（主机 IPv6 可达但短时间多次请求即被限流/断连）；改用同花顺概念成分页抓取，375 个概念中 244 个成功（10676 条，入库 10669 条，健康），145 个在抓取过程中遇同花顺 HTTP 403（反爬），未完成全量；不伪造数据。`concepts.py` 已补 EastMoney→push2delay→同花顺 三级兜底，同花顺刚被高频抓取后临时返回反爬页，待冷却后可经界面/接口手动增量同步补齐。
2. **HK/US 市场数据**：本次用户截图范围为 A 股；HK 4/11、US 4/10 健康（`daily_quotes`/`adj_factors`/`daily_indicators`/`market_quotes` 等开发库无数据），属既有开发库数据稀疏，不在本次修复范围，保持如实显示。
3. 其余 22 域已通过真实拉取/刷新或口径对齐恢复健康，未修改业务数据造假；`shareholder`/`research_reports` 为按需域，按代表性标的真实拉取入库。
4. 全量后端测试在三轮未重跑（仅跑受影响子集 + 静态检查）；已提交改动不动分析引擎/调度核心路径。
## 10. 四轮：单股/批量分析自由选择分析师与阶段（2026-12-17）

> 触发：用户反馈「想要让用户可以自己决定选择哪些分析师和阶段」，深度复盘发现三处阻塞：`check_required_inputs` 在编译点直接抛 `CompileError` 拦截裁掉市场/短线资金分析师的组合；编译器禁止关闭非 optional 阶段（analysts/trader/summary）；前端仅 optional 阶段有开关且默认关闭、stage_overrides 只覆盖 optional 阶段。

### 10.1 完成项

| # | 范围 | 处置 | 提交 |
|---|---|---|---|
| 1 | 编译器 | 任意阶段可显式 `enabled=false` 跳过，全部关闭才报「至少需要启用一个阶段」；pool 批空 selected 语义保持 | 本轮提交 |
| 2 | 输入契约降级 | `render_template` 空 dict 走 missing_policy；`pipeline.run_pipeline` 将 `check_required_inputs` 改为 warning 日志不中断；`POST /api/workflows/validate-run` 返回 `warnings` 而非 `errors`（`valid` 仍为 true） | 本轮提交 |
| 3 | 前端 | 单股向导由 3 步合并为 2 步（「选股与分析配置」+「确认启动」），智能体选择与阶段开关/辩论轮次直接显示在第 1 步，不再藏在需先填代码才能进入的第 2 步；`StageSwitches` 全阶段开关（分析师阶段由上方勾选决定并禁用单独开关）、关闭时保留/隐藏轮次提示；`SingleAnalysis`/`BatchAnalysis` 全阶段状态、v2 记忆键、已启用/已跳过摘要、非阻断警告、`buildStageOverrides` 发送全部阶段且 analysts 不发 enabled；`NodeSelectGrid` 支持 `validationWarnings`；`RunPlanPreview` 与警告文案去掉「校验拦截」旧口径；`api/workflows.ts` 类型补 warnings | 本轮提交 |
| 4 | 测试与文档 | 新增 `tests/engine/workflow/test_stage_selection.py`；更新 `test_workflows_api.py`、`test_compiler_plan.py`、`test_golden_equivalence.py`（改为降级验证）、`test_horizons.py` 注释；文档 `03-analysis-workflow.md` §9、`06-workflow-engine.md`、`02-web-ui.md`、`ui-walkthrough.md` §10；截图 35–38 | 本轮提交 |

### 10.2 验证记录

- 后端（隔离库 `tradingagents_test_stage/_wf/_sel2/_wf2/_golden`）：`test_stage_selection.py` 5 passed；`test_workflows_api.py` 41 passed；`test_compiler_plan.py + test_loader_validator.py` 60 passed；`test_inputs.py + test_spec_model.py + tests/core/test_horizons.py` 61 passed；`tests/engine/workflow/`（排除 golden/stage_selection）266 passed；`TestRequiredInputsGracefulDegradation` 2 passed。
- 前端：容器内 `npm run type-check`、`eslint`（6 个改动文件）、`npm run build` exit 0（`✓ built in 17.65s`）。
- 真实浏览器：单股页只选 2 位新闻/情绪分析师 → valid + 黄色契约警告可继续；关闭交易员/风险辩论/总结 → 计划 2 组 7 单元、摘要正确、提交 payload 中 `selected_nodes` 与 `stage_overrides`（含 `rounds:2`、三个 `enabled:false`）正确；批量页同样通过；0 pageerror、0 业务控制台错误；截图 `docs/research/screenshots/35..38-*.png`。

### 10.3 说明

- 未选市场技术/短线资金分析师时，研究辩论/交易员提示词中的对应报告以缺失占位/缺失提示降级，不再拒绝执行；这符合“用户自由决定”的目标，但产出质量取决于所选分析师覆盖度。
- 旧版阶段开关记忆键（仅 optional 阶段、默认关闭）已丢弃，本次升级为 `workflow_stage_toggles:v2:`，避免旧状态导致阶段被意外关闭。
## 11. 五轮：单股分析配置区 UI 重构（2026-12-17）

> 触发：用户反馈新版首屏「不好看，也不好操作」。重构为紧凑可扫读布局并真实浏览器验证。

- `NodeSelectGrid.vue`：只显示可勾选分析师网格；已选计数 + 全选/清空；警告聚合摘要（新增 `frontend/src/utils/workflowWarnings.ts`）；卡片支持键盘操作。
- `StageSwitches.vue`：列表式阶段编排（一行一阶段，左描述右开关/状态，辩论轮次内联），分析师阶段显示「由上方勾选决定」；跳过项虚线弱化；去重说明文字。
- `SingleAnalysis.vue` / `BatchAnalysis.vue`：确认页/批量页警告使用摘要、删重复警告块、文案精简、批量阶段摘要样式补齐。
- 验证：`npm run type-check`、`eslint`、`npm run build`（`✓ built in 17.19s`）通过；宿主 Chromium 实测首屏可见卡片与阶段编排、关闭 3 个阶段后计划 2 组 9 单元、浅色对比度最低 4.78、无控制台错误；截图 `docs/research/screenshots/39..42-*.png`。
## 12. 六轮：分析任务卡死排障与真实报告验证（2026-12-17）

> 触发：用户点击「开始分析」后界面一直停在初始进度。排查任务 `5c7f3f5b-2433-4219-ad26-d8b7e8f1ac94`（603997 继峰股份，default-4stage，5 分析师/两轮辩论 1 轮），发现进度 15%、日志反复 `openai._base_client Retrying` / `LLMError Connection error`。

### 12.1 根因与修复

- 根因：前一轮重建后端容器后，`/etc/hosts` 的 `nas.aonas.cn` 映射丢失，容器 DNS 解析回 `192.168.5.100`（被 NAS 防火墙拦截），CLIProxyAPI 实际监听在宿主桥接网关 `172.23.0.1:11434`。直连测试：加 hosts 前容器内 LLM 请求 Connection error；追加 `172.23.0.1 nas.aonas.cn` 后同配置 `POST /v1/chat/completions` 返回 200；卡住的任务在 17:03:37 自动恢复调用并最终完成。
- 持久化：`docker-compose.dev.yml` 后端服务新增 `extra_hosts: ["nas.aonas.cn:172.23.0.1"]`（dev 网络子网 172.23.0.0/16）；当前容器已实时写入 `/etc/hosts` 并完成任务，后续重建后端容器自动带上映射。
- 顺带修复任务详情展示：`TaskDetailSidebar.vue` 阶段标签补全（analysts/summary 不再显示英文 id）；`TaskReportPanel.vue` 将 `Buy/Hold/Sell` 映射为 `买入/持有/卖出`（此前显示英文 Buy 且标签颜色未命中）。

### 12.2 真实分析运行结果与报告验证

- 任务：`5c7f3f5b-2433-4219-ad26-d8b7e8f1ac94`，603997 继峰股份，2026-12-17，短线，default-4stage，5 位分析师（缺 fundamentals-analyst），研究/风险辩论各 1 轮，模型 Qwen4-35B-A3B；17:03:53 恢复执行 → 17:20:19 完成（约 16.5 分钟；总 execution_time 2085s 含卡住等待）；276 条事件（19 agent_start / 19 agent_end / 17 report_ready），2,202,319 tokens。
- 结果：`status=completed`，`progress=100`；`decision={action:"买入", target_price:11.51, confidence:0.62, risk_score:0.6, submission_source:"structured"}`；`structured_summary` 14 键齐全，`final_signal=Buy` ↔ 决策「买入」，`model_confidence=62` ↔ `confidence_score=62.0`，`risk_assessment={level:Medium, score:6.0}` ↔ 顶层 `risk_level=中等`，`non_investment_advice=true`，`data_cutoff=2026-12-17`，`freshness` 14 项、`data_sources` 8 项、`uncertainty` 327 字，`degraded=false`。
- 报告：`analysis_reports.reports` 16 篇（5 分析师 + 多空 2 + 研究裁决 + 交易员 + 风险三方 3 + 风控裁决 + 别名文档 3），全部 ≥4.5KB 且 16/16 含免责声明；无「必需输入/占位」串。`get_task_result_data` 返回完整 14 键 `structured_summary` + 16 篇 reports；真实浏览器打开任务详情页显示已完成、分析倾向「买入」、模型置信度 62.0%、风险评分 Medium、数据截止 2026-12-17、无 pageerror/控制台错误；截图 `docs/research/screenshots/43-task-603997-completed.png`。
- 报告披露的已知数据限制（未伪造）：603997 日线缺 2026-10-01~12-02 约 40 个交易日（完整度 68%），MA60 缺失、分钟线无数据、大宗交易接口失败；用户本次未选基本面分析师，报告如实写明「基本面报告完全缺失」并按占位降级——验证了自由选择分析师/阶段的降级路径在真实任务中生效。
- 说明：界面侧栏「执行计划 0 / 6 个分析师」是任务恢复/展示沿用旧参数形态的计数差异（报告侧实际执行 5 位分析师并齐全产出 5 篇报告），不影响分析与报告；后续可单独对齐 id 归一化。

### 12.3 外部域名访问 3000 端口修复（2026-12-17）

- 现象：经 `nas.aonas.cn:3000` 访问被 Vite 6 拒绝：`Blocked request. This host ("nas.aonas.cn") is not allowed.`。
- 修复：`frontend/vite.config.ts` 的 `server.allowedHosts` 增加 `nas.aonas.cn`、`.bg8cfb.cn`，并支持 `VITE_ALLOWED_HOSTS` 逗号分隔追加；保留默认 Host 校验，未放开任意 Host。
- 验证：重启前端容器后，`Host: nas.aonas.cn:3000` / `nas.bg8cfb.cn:3000` / `192.168.5.110:3000` 均 200，未知 Host `evil.example` 仍 403；`/api` 代理可达后端（未登录返回 401）。

## 13. Windows 工作区续作（2026-12-18）

起点 main 3d9fc039。沿用本地开发栈与既有七方向设计，不操作 NAS。保留开工前 9 处同步时序、界面、测试及文档修改。Claude Code 使用本机 DeepSeek 配置，最多两路。前端基线 type-check 和只读 ESLint 无报错，lint-imports 3 kept，MongoDB 与 Redis healthy。全量 pytest 使用独立测试库。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 二、六 | 历史执行计划 | 概览快照恢复 | Claude Code 查因、主控实现 | tasks.py、06-workflow-engine.md | 快照测试修前 1 failed，修后连同 overview API 共 4 passed | 通过 | 8c740028 |
| 二、六 | 历史执行计划 | 侧栏按冻结参数计数 | Claude Code 前端 | TaskDetailSidebar | 8 项 Node 测试、type-check、ESLint、build、375/1366 组件检查 | 通过 | 见下 |
| 四、五 | 历史评估 | 验证与在线结算可知日 | Claude Code 限额后主控接管 | knowledge_entry_service | 修前 4 failed，修后知识、复盘与学习闭环 32 passed | 通过 | — |

本批确认旧任务计数错误跨越概览与界面。采用读取兼容，避免每个任务另存一份完整规格。回滚仅需还原对应提交，无数据库变更。
概览恢复提交 `8c740028`。
浏览器单组件检查用默认工作流与 5 位种子分析师，以 Vue 服务端渲染模式检查无池数据的归档状态，375/1366 均无横向溢出、交易员跳过。检查页报一条资源 404，未定位 URL。未据此认定已登录整页通过。
侧栏修复提交 `4284ca52`。
两路知识派单遇到 DeepSeek 429，提示 20:15 重置。未改模型，主控接管。历史评估改用出场日与全量注入台账，修正跨天即失败的日期断言。复跑 tests/services 下 test_knowledge_eval_cutoff、test_learning_loop、test_learning_loop_e2e、test_knowledge_entries 及 tests/routers 下 test_knowledge_api、test_review_api，共 32 passed。闭环用例的受控样本中，注入组命中 2/2，对照组 0/1，仅验证计算。未改数据库结构。下一步处理全量回归发现的 AKShare 兼容问题。
历史评估修复提交 `a3050fff`。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 一、三 | 数据质量 | 接口兼容、财务错期 | 主控接管 | compat.py、financial.py、01-data-source-selection.md | 修前 4 failed，修后含真实网络 57 passed，另调度与 lint 19 passed，ruff 通过，架构 3 kept | 已验证 | 见下 |

Windows 网络测试恢复后发现 THS 的 1998 年摘要排在首行。按报告期对齐后 600519 首期为 2025 年末；不改历史库。自主裁定：缺项留空，避免跨期填充。组件检查 404 同时段 Vite 日志显示依赖重新优化后旧 chunk 缺失，关联为推断。下一步复核全量基线的其他失败。
AKShare 修复提交 `5227ccae`。

## 14. 续查全量回归失败（2026-12-18）

按用户给定 ID deepseek-flash 复测。普通调用多次 502，精简调用返回 OK，随后两路派单核查模型测试及历史评估。主控处理上轮 pytest 失败缓存中可复现的问题。原镜像下载被取消，已重新启动开发构建。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 七 | 聊天选股 | 未知模板异常恢复 | 主控 | chat/tools.py、07-screening.md | 真实数据库测试校验失败模板名及恢复指引 | 通过 | 见下 |
| 一、六 | 测试环境 | MCP HTTP 测试进程与独立库名 | 主控 | mcp_http_test_server.py、test_core_config.py | 与聊天工具合跑修前 2 failed、2 errors，修后 56 passed、1 skipped（需 ARK 模型） | 通过 | 见下 |
聊天策略提交 `056eadaa`。开发前端挂载空依赖卷后，原脚本误跳过安装并反复重启。修复见 deployment.md。冷启动安装 356 包，热启动 384 ms，healthz 正常；浏览器登录页 375/1366 像素均无横向溢出。此项只验收开发启动，不代表业务页面全部通过。

开发启动提交 `c51ddf2b`。Claude Code 文件读取派单多次 502，改为精简文本评审，实际返回模型 ID 为 deepseek-flash。主控复核源码和运行测试。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 四、五 | 时间隔离 | 排除迟到结算和补评分 | Claude Code 文本评审、主控复现实现 | 05-knowledge-learning.md、verification_service、knowledge_entry_service | 复现 1 failed 3 passed，修后截止日、学习闭环、评分服务、自动评分与隔离 43 passed | 通过 | 见下 |

迟到结果修复提交 `1f44c4a5`。Claude Code 使用 deepseek-flash 完成真实 Read/Edit 派单，主控复核 `tests/services/test_learning_loop_e2e.py`。在评分、人工复核两处读取 verification_tasks，验证 scored_at 首次等于 updated_at 且审核后不变。复跑 `python -m pytest tests/services/test_learning_loop_e2e.py tests/services/test_knowledge_eval_cutoff.py -q`，5 passed。

评分复核端到端断言提交 `82746d7a`。测试环境的两项修正均不改变生产配置。

| 设计 | 代码 | 验收 |
|---|---|---|
| MCP SDK 2.3.0 实测旧 FastMCP 导入失败，测试 HTTP 服务改用项目已有 MCPServer | `tests/llm/mcp_http_test_server.py` | `tests/llm/test_mcp.py` 真进程、带请求头工具调用、缺头拒绝均通过 |
| 区分声明默认值与测试库覆盖 | `tests/core/test_core_config.py::test_mongodb_database_default` | 校验声明默认值与实际环境变量，测试启动器 tests/conftest.py 始终设置隔离库名 |

基础设施提交 `39ab43a9`。模型测试由 Claude Code 复核 diff 并实现 MissingModelKeyError，主控补工厂和远端错误断言，修正测试前置数据。原本通过 Tushare 配置猜测模型可用性的做法已撤销。未修改任何模型凭据。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 三、七 | 测试完整性 | 模型缺配、远端鉴权、因子准备 | Claude Code 与主控 | 03-analysis-workflow.md、LLM 工厂及测试 | 重试、协议、MCP、聊天工具、配置、编排、因子补采和 lint 非 AI 组合 102 passed 2 deselected；空库聊天按预期跳过；ruff 通过，lint-imports 3 kept | 本地契约通过，远端未通过 | 见下 |

真实模型组合曾返回 2 failed、63 passed、2 skipped。编排和手动研判请求均遇到远端 401，未通过端到端验收。错误分类细化后未反复请求无效凭据。上轮中断后未取得全库完整输出，针对失败缓存复跑，不据此认定全库通过。

模型缺配分类提交 `932bfb34`。续作经验：本机 Claude Code 用 `--model deepseek-flash` 成功完成两次 Read/Edit 派单。遇到流式 502 时，先精简任务和工具范围，检查实际回执、文件 diff 和测试；单次 OK 不代表可稳定读写，502 也不能推断额度耗尽。开发容器四项运行中，前端代理 /api/healthz 返回 ok。原有九处数据时序相关改动未纳入本轮提交。

## 15. 指定 deepseek-flash 续作（2026-12-18）

从 82f2d2fb 续作，开工前九处时序改动归原作者。主控维护契约、进度和最终验收，Claude Code 双路滚动派单。全量非 AI 组使用独立测试库 tradingagents_test_1218r，定向回归另库。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 四、二 | 预测验证 | 冻结评分区间、展示日 K 线、隔离详情响应 | Claude Code 后端、前端分开 | verification_service、Verification 页面 | 评分等 41 项通过，类型、ESLint、构建通过，截图 45、46 | 组件验收通过 | f607580f |
| 一、二 | 数据质量 | 单股区间检查与补采 | Claude Code 实现与复核、主控定契约 | 日线仓储、数据门面、数据中心 | 实库、调度及规范 41 项及路由 7 项通过，实网补采 9 条、重试 0 条 | 截图 47、48 通过 | 68c5f4dd |
| 七 | 停牌剔除 | 因子日和行情日一致 | Claude Code 实现、主控修正 | strategy_service、策略测试 | 选股与接口 40 项通过 | 通过 | 5ebc2cc7 |
| 一、三 | 预加载行情长时间等待 | 东财请求超时与回退 | Claude Code 实现与诊断、主控抓栈修正 | AKShare 适配器与测试 | 15 passed，实网取回 22 条 | 通过 | aa26b6a2 |
| 一、六 | 编排验证 | 读库回放与工作线程桥接 | Claude Code 两路、主控集成 | 数据门面、工作流夹具、回归测试 | 281 passed，复跑 44.47 秒 | 通过 | 09f71b58 |

两路只读核查均返回 deepseek-flash。确认 _load_window_quotes 结果未持久化，history_days 无法修复中间缺口。先完成验证窗口，再复用数据层补齐能力。保留原始价格展示与复权收益的区别，不把当前行情倒灌历史任务。

主控复验 `python -m pytest tests -m "not ai" -q --disable-warnings --tb=line --no-header --durations=6`，最终独立库 3629 passed、3 skipped、24 deselected，用时 716.72 秒。此前运行中途启动的重复分段已终止，较早的全量组也跑完了，3590 passed、3 skipped、24 deselected，用时 2322.18 秒，两个结果的收集范围不同，不能据此量化性能提升。ruff 通过，lint-imports 3 kept。前端类型、只读 ESLint、构建及任务计划 8 项通过。真实模型排序用例在空测试库因缺模型配置跳过。开发库只读统计有 5583 条股票基础资料，日线、验证、分析任务为空。

## 16. 继续核验七个方向（2026-12-19）

附件与上一轮内容一致。保留 Windows 工作区中原有的九处用户改动。主控负责契约、集成、复测和按主题提交。前段按当时指定的 Claude Code 与 deepseek-flash 分工执行；用户补充停用指令后立即停止该通道，改为主控与最多两个原生子智能体协作。真实分析通过隔离库的本机只读推理进程验收，不改部署默认模型。已分别核验历史时点、审核版本和页面。

| 方向 | 任务 | 子任务 | 负责人 | 产物 | 验收 | 状态 | 提交 |
|---|---|---|---|---|---|---|---|
| 三、四、五 | 历史时点 | 时钟、公司资料、主动工具与知识版本 | Claude Code 双路审查，主控核实 | 引擎、知识检索与测试 | 跨日冲突、审批前后、无前视测试 | 已分项验收 | ac50cd75、ee2c9c77、e1d424ee |
| 二、四、五 | 真实交互 | 登录、评分、确认、知识晋升 | Claude Code 分模块实现，主控验收 | 前后端与记录 | 隔离库、桌面与手机 | 已双端复核 | abf9736d、501b61a3、e2e8bed8 |
| 三、四 | 隔离时间 | 系统提示、相对日期、新闻查询时间 | Claude Code、主控复核 | agents、news、test_historical_clock | 298 passed，ruff 通过 | 通过 | ac50cd75 |
| 二、四 | 人工审核 | 保存、确认、并发重评与冻结评分证据 | Claude Code、主控集成 | VerificationService、Verification 页面、设计 04 | API 与服务 44 passed，类型检查、ESLint、构建通过 | 回归及整页联调通过 | 73d89f3a |
| 一、三、四 | 公司资料 | 数据层时点裁剪、全阶段日期和工具透传 | Claude Code、主控集成 | as_of、reader、agents、工具、设计 03 | 341 passed，ruff 通过 | 通过 | ee2c9c77 |
| 一、四、七 | 免费数据回退 | SSE 日历和带后缀的指数行情 | Claude Code、主控集成 | AKShare、路由、设计 01 | 87 passed，真实库回读日历 231 行与指数 155 行 | 通过 | 8a73a6b7 |
| 一、二 | 真实界面补采 | 登录检查、补采、跨视口复验 | 主控 | 设计 01、截图 49–51 | 实网缺口 9→0，146 条存量校验值不变 | 通过 | 82f94eda |
| 三、四、六 | 历史工具 | 时点标记、限制全链路工具、保留本地计算 | Claude Code、主控集成 | 设计 03、编排与验证请求 | 355 passed，3 条依赖约束通过 | 通过 | dc566782 |
| 四、五、七 | 知识闭环 | 复盘晋升幂等、历史发布区间、报告注入快照 | Claude Code、主控集成 | 设计 05、知识服务与报告 | 90 passed，复现旧版泄漏并验证修正 | 通过 | 26c89283 |
| 二 | 移动可用性 | 技能、智能体、顶栏与通知抽屉 | Claude Code、主控复测 | 12-19 Web 验收记录与 8 张截图 | 27 页双视口无报错，四档宽度确认 | 通过 | c74b75e9 |
| 二、五 | 报告来源 | 两个报告入口区分注入证据与额外引用 | Claude Code、主控修正 | 设计 05、报告组件与解析测试 | 8 项通过，类型、ESLint、构建通过，实测旧报告 | 通过 | c37d1863 |
| 三、四、五 | 有效结论 | 失败输入、占位信号与报告、登记、导出、知识统计 | Claude Code、主控校正 | 设计 03、04 与引擎、服务、前端 | 134 passed，2 deselected，前端 19 项及构建通过 | 通过 | f3e6066d |
| 三、六、二 | 报告可追溯性 | 名单与计时关联、旧快照判读、列表及两种导出 | Claude Code、主控补测 | 设计 03 与报告头部前后截图 | 32 passed，前端 19 项、静态检查与构建通过 | 通过 | 9b189786 |
| 二、四、五 | 审核至知识 | 验证转复盘、动作证据、晋升与审批回读 | Claude Code、主控浏览器复验 | 设计 04、05 和 12-19 验证记录 | 14 passed，三格式下载复核，重复晋升只关联 1 条，证据可回读 | 通过 | 7761f533 |
| 二、三 | 手机阅读 | 修复报告正文套用大号数字样式的问题 | 主控 | 12-19 Web 验收记录与前后截图 | 375 像素无溢出，类型、前端 19 项、构建均通过 | 通过 | d2da0e58 |
| 三、六 | 分析期限 | 七日窗口、触发条件、风险辩手、基线评审 | Claude Code、主控复验 | 期限文档与 12-19 独立评审 | 79 passed，2 deselected，样本 25 与 23 分均需复评 | 组装通过，质量待复评 | cd8d1676 |
| 七、二、四 | 高级筛选 | 条件更新、组嵌套、命中解释和导出跳转 | Claude Code 浏览器脚本、主控修复核验 | 设计 07、ConditionBuilder 和 3 张截图 | 真实 3→2 条，CSV/JSON 各 3 条，验证预填正确，双视口与构建通过 | 通过 | 83abf275 |
| 三、二、四 | 行情引用 | 公开快照、各报告引用状态、指纹复核 | Claude Code 与主控 | 设计 03、质量记录、双入口和 3 张截图 | 371 passed、1 deselected，补测 49 passed。前端 28 项、静态和构建通过 | 证据通过，报告质量打回 | f9966f2f |
| 三、二 | 无效正文 | 模型纠正、提交校验、旧报告与评审前置检查 | Claude Code、主控 | runner、工作流、量表和两张截图 | 374 passed，2 deselected，前端 29 项、类型、静态、构建与两端旧报告通过 | 拦截通过，待复测模型 | 20ae7218 |
| 一、二、七 | 筛选时效 | 区分实际来源、未标日期、缺失与读取异常 | Claude Code、主控 | 设计 07、状态服务、统一查询和结果说明 | 后端 52 项、前端 29 项、静态与构建通过，双视口核对实库 | 通过 | d56f8d3d |
| 二、四、六 | 工作流选择 | 分离纯业务入口，批量继承流程，验证可按期限配置并预览 | Claude Code、主控 | 设计 04、06 与三张实测图 | 后端 418 项通过，前端 29 项、静态、构建与双视口预览通过 | 预览通过，待实际建单 | a4e6020c |
| 一、四 | 指数单域补采 | 代码隔离、历史窗口和重评分 | Claude Code、主控 | 设计 01、300750 真实验证与两张截图 | 64 passed、静态通过，159 条再次刷新免写，基准和超额从空值恢复 | 通过 | b6d3a83c |
| 一、二、四、七 | 历史筛选 | 公告、行情、排名、知识、下载和验证统一时点 | Claude Code、主控 | 设计 07、查询和 4 张截图 | 116 后端、32 前端、静态和构建通过。桌面手机各两条路径，真实下载与表单比对 | 通过 | c4f2d087 |
| 二、三 | 真实报告交叉评审 | 分开均值与收益区间，约束交易点位，修正四个角色 | Claude Code、主控 | 设计 03、样本报告与桌面手机截图 | 444 passed、2 deselected；42 前端、静态与构建通过，000001 四阶段 164 条持久事件，五个期限复算一致 | 量价通过，指数引用另补 | 37ebc39b |
| 一、五、七 | 数据消费边界 | 行业聚合、新闻统计、问答因子日收归领域入口 | Claude Code、主控 | 01-consumer-boundaries 与实库用例 | 85 项通过，ruff、lint-imports 通过，移除 3 项历史豁免 | 通过 | c42a2abe |
| 一、七 | 统一应用记录入口 | 问答、历史、洞察、模板和推荐不直接导入存储 | Claude Code、主控 | 01-consumer-boundaries v1.1、DataInterface、5 个真实用例 | 73 passed、1 deselected，门面重建、归属、历史和额度实库回读通过，移除 5 项豁免 | 通过 | f20d2d05 |
| 一 | 共享连接和导入约束 | 服务读取当前应用连接，内存缓存按能力注册，移除 2 项豁免 | 主控 | 01-consumer-boundaries v1.1、连接与实际 TTL 回归、pyproject.toml | 101 passed；4 条导入约束全部通过；服务层直接导入来源与存储归零 | 通过 | 725c461b |
| 二、三、五 | 真实复盘知识召回 | 可见版本内同市场同股优先，同号模型改写与台账分列 | Claude Code、主控 | 05 v1.3.1、真实学习验收与桌面手机截图 | 76 后端、49 前端通过；同参数 0→1，历史和跨市场均为零；质量评审 31→28，未到期 | 召回与引用通过，准确率待观察 | e1d424ee |
| 二、三 | 指数快照可追溯 | 标准化四字段、报告归属、中文窄屏字段与原文 | Claude Code、主控 | 03 v1.5.1、300750 证据双端截图 | 112 后端、69 前端，D61175b40 与实库一致，实际未引用 | 证据通过，正文失败另行处理 | 43349895 |
| 二、三 | 报告可用性 | 两处统一发射报告失败事件，兼容旧任务回放和事件乱序 | Claude Code、主控 | 03-report-events、真实库事件回归、桌面手机回放 | 521 passed、3 deselected，69 前端及静态与构建通过，正常任务 9 个报告页签 | 通过 | 49605f54 |
| 二、六、七 | 工作流管理与分析向导 | 业务预览和执行、筛选统一入口、版本与个人历史、双端编辑、单股与批量输入一致 | Claude Code、主控 | 06 v1.6.2、07 v1.2、开发手册、[实测与截图](research/2026-12-19-workflow-run.md) | 联合 556 passed（含下一项批次清单 4 例）、前端 69、构建与 4 项契约通过。真实历史记录 0→3 | 管理及向导通过，批次详情和预取另列 | 4a4e12a6 |
| 一 | 调度与补采 | 六域按实际交易日、旧检查点、混源拒收与空批 | Claude Code、主控 | [调度契约 v1.1](design/01-scheduler-integrity.md) | 111 passed、Ruff 和 4 契约通过，实采两次均 11763 行，均标记北证 50 部分失败 | 调度通过，北证 50 另跟 | ccc65490 |
| 一、二、三 | 历史分析预取 | 日期校验、对齐线程预算、缺项可读、兼容历史空结果 | Claude Code、主控 | [历史读取 v1.3](design/03-analysis-data-boundary.md) | 联合 263 passed、前端 69、双端 23 域，截止后 128 行三次摘要不变 | 取数及可见性通过，本次市场节点失败保留 | 716234d5 |
| 一、三、四 | 指数与历史可见性 | 北证 50、概览三指数、基准公开时点、只读锁验证 | Claude Code、主控 | [指数 v1.3](design/01-index-availability.md) | 321 passed，真实六只 30,369 行，重复无新增，2,151 条回填行在发布前不可见 | 通过 | e05f9a3d |
| 二、六 | 批量分析 | 清单持久化、本人读取、失败补偿、批量下载和双端回放 | Claude Code、主控 | [批量 v1.2](design/02-analysis-batch.md) | 清单 4 项、前端 69 项，双端 2/2，真实下载三份及详情跳转 | 清单通过，等待状态单列 | c9fd7848 |
| 一 | 元数据多源隔离 | 同域不同来源唯一键冲突、健康记录串源、历史升级 | Claude Code、主控 | [兼容契约 v1.0](design/01-metadata-sources.md) | 49 passed，原库从 E11000 到连续成功，旧记录未改，双检查点独立 | 通过 | 19e19c77 |
| 三、六 | 证据与总结 | 摘录日期、指纹、计划交集、重跑旧报告隔离 | Claude Code、主控 | [证据 v1.3](design/03-evidence-order.md) | 397 passed、1 deselected，ruff、4 条依赖检查通过 | 通过，离线导出另验 | 03981caf |
| 二、三、四 | 分析任务生命周期 | 取消、租约回收、执行权与报告发布、验证关联 | Claude Code、主控 | [取消契约 v1.6](design/02-analysis-lifecycle.md) | 135 passed，另 19 项预取专项通过，ruff 与 4 条依赖检查通过 | 后端通过，交互单列 | 06b465ab |
| 一、三 | 指数行情与证据归属 | 修正个股与指数撞码，统一基准映射并截断历史窗口 | Claude Code、主控 | [指数路由](design/03-index-tool-routing.md) | 130 passed、实库 5 组各 7 日、与三指数概览一致 | 通过 | fe3ee9c9 |
| 二、三 | 任务中心和详情取消 | 二次确认、等待时间、活跃任务保护、折叠筛选和首屏 | Claude Code、主控 | [浏览器与数据库](design/02-analysis-lifecycle.md) | 69 passed、类型、ESLint、构建通过，双端确认取消与数据库互证 | 通过 | 15c81995 |
| 四、五 | 复盘价格与计分 | 条件观察位不计目标，按原快照复核旧价 | Claude Code、主控 | [价格与重评 v1.0](design/04-verification-price.md) | 116 passed，实库重评、三格式、手机确认与桌面重载，审核后快照不变 | 通过，演示非真人盲评 | abf9736d |
| 一、三 | 报告离线证据 | 统一 Markdown、Word 和 PDF 正文、预取说明、截止声明与快照附录 | Claude Code、主控 | [导出 v1.4](design/03-evidence-order.md) | 95 passed、真实文件复读与 PDF 渲染、Ruff 及依赖检查通过 | 通过 | 4b9b176c |
| 二、三 | 报告下载与窄屏 | 四入口复用，离线反馈与恢复，标题操作分行 | Claude Code、主控 | [双端断网验收](design/03-evidence-order.md) | 69 passed，类型、ESLint 与构建通过，320/375/1440 真下载与重试 | 通过 | bdf781ee |
| 一、三 | 同区间价格复算 | 个股与指数基末日相同才相减，异股或日期冲突不合并，修正调用示例 | Claude Code、主控 | [复算窗口 v1.1](design/03-comparable-windows.md) | 169 后端、74 前端，实库 80 根双序列与双端、三格式核验，其他域另追踪 | 通过 | f99302d6 |
| 一、二 | 龙虎榜刷新与明细边界 | 指定股票、日期、无数据和整域健康分开，修复 Redis 跨事件循环和单股截止日 | Claude Code、主控 | [龙虎榜范围](design/01-dragon-tiger-scope.md) | 240 源与路由、73 健康、48 区间、75 连接组合及 74 前端，独立库 0/1 行、双端实测，Tushare 实网未验 | 通过 | bf6ce7b8 |
| 一、二、七 | A 股每日估值日期 | 已知休市日不进入新写入、最新值、筛选、因子分位和同步水位 | Claude Code、主控 | [估值日期 v1.1](design/01-indicator-trading-dates.md) | 9 项失败复现后 190 项通过，300750 实库 21 自然日收敛到 15 个交易日，缺日历保留未知 | 通过 | a9be95e8 |
| 一、二、三 | 大宗逐笔恢复 | 按股票与窗口、单位、分页取全，同营业部多笔按原键存储，分开显示笔数和写入组数 | Claude Code、主控 | [逐笔 v1.2](design/01-block-trade-detail.md) | 241 源与路由、156 数据与调度、74 前端，双端检查与 8,484 笔分段；44 笔两轮量额一致，历史报告未改 | 通过 | c8243538 |
| 一 | 多域截止日真库回归 | 交易明细展开和截止条件同时执行，保留原断言 | 主控 | [逐笔补验](design/01-block-trade-detail.md) | 40 项通过，四域同股排除截止日后记录 | 通过 | d1655d93 |
| 一、二 | 三市同步事件 | 全量计数、稳定翻页、中文原因及加载失败重试 | Claude Code、主控 | [事件 v1.0](design/02-sync-events.md) | 63 后端、74 前端，真库 14 条翻页及筛选、双端切市场与手机离线重试 | 通过 | b7226645 |
| 一、三、七 | 财报合并与质量因子 | 先按股、期和更正版本配对，使用实际参与行最晚公告日，回填仅取已披露数据 | Claude Code、主控 | [财报 v1.3](design/01-financial-factor-cutoff.md) | 217 项，实库回填和跨股多期转换探针；Tushare 未连通 | 本地通过，外采未验 | 7b88a24d |
| 一、三、七 | 历史财报统一读取 | 报告期和披露日校验先于限量、筛选分组和因子选行 | Claude Code、主控 | [历史财报 v1.1](design/01-financial-history.md) | 139 通过，1.6 万行真库探针、三入口同股同期对照 | 通过 | 3ef41911 |
| 七、一、二 | 筛选字段与缺失状态 | 统一流通市值单位、保留最新季度市净率、量比缺失时回退因子，显示缺数和可重试错误 | Claude Code、主控 | [筛选 v1.1](design/07-screening-field-parity.md) | 150 后端、74 前端、双端补采与断网恢复 | 通过，样本覆盖见文档 | f14fc957 |
| 三、一 | 大宗金额核验、摘要与预加载 | 标出样本边界，拦截确定的两笔金额矛盾，贯穿提交、降级、结构化总结 | Claude Code、主控 | [核验 v1.3](design/03-block-amount-review.md)、[六份评审](research/2026-12-19-analysis-quality.md) | 319 通过、1 缺凭据跳过，新网页报告三日 8 笔逐日对账及三种导出通过 | 通过，部分源不可用、存在重复提交 | be03289b |
| 四、六 | 验证与试运行默认名单 | 按规格区分固定成员与期限池，两份快照和执行计划逐项对照 | Claude Code、主控 | [默认名单 v1.1](design/06-workflow-default-selection.md) | 两份实库记录从 5 人改为 2 人，含无并行阶段的联合测试 294 通过 | 通过 | dd0a0f5d |
| 三、六 | 提交成功即结束 | 同轮保留、失败可改、身份匹配、仅调整 g5 事件 | Claude Code、主控 | [提交结束 v1.0](design/03-submit-stop.md) | 联合 294 通过。网页相同任务参数四节点成功后共 5 次追加请求降至 0，插话另测 | 通过 | 2d1f2d6d |
| 一、三 | 同次行情与基准 | 两个分析师复用相同窗口的成功日线，跨任务、异常与等待取消隔离 | Claude Code、主控 | [预加载 v1.0](design/03-analyst-preload.md) | 70 通过。第七份实跑两节点指纹和各窗口完全一致，双端、三格式通过。MA 百分比口径另列 | 通过 | 50d0078d |
| 三 | 均线比较分母 | 确定错用时返回两种正确口径，降级不展示错值 | Claude Code、主控 | [均线比较 v1.0](design/03-mean-comparison.md) | 联合 436 通过，17 份 104 段复核命中 2 份已知错误。第八份网页结果因市场正文缺失打回 | 口径通过，工具标记另修 | 9fc6ab98 |
| 二、三、六 | 多竖线工具标记 | 生成、提交、旧回放、正文、下载统一判定，保留历史原始记录 | Claude Code、主控 | [完整性 v1.1](design/03-report-tool-markup.md) | 后端 489 通过 1 跳过、专项 36 通过、前端 75 通过、双端与三格式实测均剔除伪正文 | 通过 | 12296ec6 |
| 三、四 | 第九份真实分析复评 | 伪工具修复后重跑，独立评分并用日线与工具事件核对日期 | Claude Code、主控 | [复核](research/2026-12-19-analysis-quality.md#工具标记修正后的第九份报告) | 38 条事件，4 次成功，30/35，确认 RSI 区间和第 5 日错写 | 已复现，跟进时点 | b08396da |
| 二、四、六 | 运行中留言、重连与进度 | 区分入队/加入/未送达，按节点实时能力与任务时点限制，断线追补并清理残片 | Claude Code、主控 | [消息契约及八张截图](design/02-analysis-messages.md) | 后端两组 178 与 28，前端 97 和构建，300750 重连回放、000001 两端全文匹配真实模型输入 | 通过，进程内投递 | 5de76129 |
| 三、四 | 日线复算和交易日序号 | 证据增加简单 RSI 的基日、14 次变化与合计，纠正不可能的区间与观察日，模型、网页和三格式同源 | Claude Code、主控 | [指标验收](design/03-indicator-windows.md)、[样本记录](research/2026-12-19-analysis-quality.md#实时留言复测及第十份历史报告) | 后端 313、前端 98、构建、两份三格式文件、27 份回放、第十份历史报告 58 个事件 | 窗口通过，另查反弹百分比、截止日与 MACD 口径 | a591b3f3 |
| 一、二 | A 股公司行为 | 真实双源核对、批量重试、时点版本、管理员补采和分项查询 | Claude Code、主控 | [契约与截图](design/01-cn-corporate-actions.md) | 联合 389 项、前端 104 项及构建，实网 81 条/增量 35 条，99 条重排复写 0 变动 | AKShare 通过，Tushare 实网未通，首采前改写不可恢复 | becbafb7 |
| 四 | 核对期内公司行为 | 结算后展开除息和实施明细，按出场日过滤、保留覆盖说明 | Claude Code、主控 | [复盘与两端截图](design/04-verification-events.md) | 54 项及联合复测 389 项，300750 八月七日验证，4 次成功提交，评分 200，双端三格式 | 核对通过，保留已评分，未自动确认审核 | bd83c482 |
| 一、二、四 | 生命周期仓储与实时进度 | 收敛任务写入条件、校验握手前后返回值，移除该组模拟连接 | Claude Code、主控 | [实现与回归](design/02-analysis-lifecycle.md#v17-任务存储边界与连接关闭码) | 全仓暴露的架构、握手两处失败复现，专项两轮各 56 项通过，4 条架构契约通过 | 已通过，不新增豁免 | 7b5131e2 |
| 一 | 回退源分类 | 分开实际故障、业务空与未执行，全部跳过不推进事件水位 | 主控 | [来源与汇总](design/01-data-source-selection.md#无成功记录时的来源分类-v11) | 不支持能力 2 项复现，联合 424 passed、1 warning | 已通过，BaoStock 超时治理单独提交 | 2a5cae8a |
| 一 | BaoStock 限时读取 | 进程隔离、超时与连续取消、回退故障、设置探测 | Claude Code、主控 | [协议与实网](design/01-baostock-requests.md) | 427 passed、1 warning，日线/复权各 5，取消无残留，清单 20.02 秒超时 | 进程回收通过，清单实网仍失败；下一步核验报告数字 | 981168a4 |
| 三、四 | 真实研判与报告提交 | 修复均线基数、跨日价格、指数截止与观察日，拦截错误发布 | Claude Code、主控 | [回放与契约](design/03-price-consistency.md) | 30 份 156 段消除 3 处误报，专项 368、引擎 1260 passed | 原样本保留，下一步核对动量口径与新任务 | efbcd107 |
| 四 | 自动评分轮转 | 未到期或异常记录让出首批位置，跨重启持久化 | 子智能体、主控 | [轮转规则与索引](design/04-prediction-validation.md#自动评分轮转-v11) | 原实现 4 项失败，专项 9、联合 122 项通过 | 保留 200 上限，排队字段内部使用；随后接续新模型的结果复核 | 586916f5 |
| 二、三 | 研判 MACD | 共享首段均价算法，按原始 60 根预载，页面与三格式解释起点、末两日和交叉 | 子智能体、主控 | [真实输入、双端与导出](design/03-macd-evidence.md) | 后端 267、前端 114 通过，下载与两屏实核 | 指标通过，新模型交易员文本未正式提交，单独纠正 | d3454efa |
| 二 | 问答审计 | 按会话与状态查验真实审计字段，时间相同不影响验证 | 主控 | [复现和回归](design/02-analysis-messages.md#问答审计记录回归) | 非模型联合 86 通过；含模型额外 1 项 HTTP 401 | 不变更应用写入与凭据；继续复盘来源核对 | b9acfd88 |
| 三 | 观望与三值决策统一 | 终态提交提示、工具描述、工作流与直传 | 子智能体实现及独立复评，主控验收 | [提交约定](design/03-submit-stop.md#观望决策的提交约定-v12) | 引擎 1279 通过，真实 3/4→4/4，32/35，双端 | 保留空仓语义，后续单独处理置信度缺值 | c4c2fce3 |
| 四、五 | 已确认审核到复盘 | 空判定、版本绑定、幂等、冲突与来源显示 | 主控后端及网页，子智能体前端与盲审 | [来源版本](design/05-review-sources.md#网页与数据核对) | 13 后端、125 前端，平安银行第十四份 32/35，双端重复生成仅 1 条 | 不改变原审核与历史草稿，另查收益归因 | 501b61a3 |
| 五、二 | 可核算的知识效果对照 | 按时间过滤、别名去重、两类分母和效果页 | 主控后端与验收，子智能体前端 | [效果对照](design/05-knowledge-effect.md#对应与验收) | 32 后端、125 前端、两端切换日期 | 1 条注入待匹配，5 条无记录组收益，无方向分母；继续完善归因 | 8514ccfe |
| 五 | 复盘归因与行情分离 | 纠正观望或卖出时按标的涨跌推断对错，保留审核证据 | 子智能体模板，主控两端及复核 | [归因 1.1](design/05-review-sources.md#复盘归因-v11) | 18 后端、132 前端，跨端重评新旧两版本并存 | 不重写旧复盘；跨上海午夜的历史用例另做修正 | e2e8bed8 |
| 五 | 跨上海午夜回归 | 审核后取检索日期，避免跨日把新审批当作未来信息 | 子智能体修改测试，主控复验 | [审批时间](design/05-knowledge-effect.md#审批时点回归-v11) | 全量 5162 通过、8 失败，其中 7 个跨日；本组 53 通过，另 1 实网重跑通过 | 生产门槛不变，待最新全量复验 | 9196877e |
| 三、二 | 批算分项状态 | 一次调用多项结果，计算、双协议、实时与历史回放 | 子智能体分后端前端，主控联调，独立复核 | [三态契约](design/03-calc-batch-status.md) | 107 后端、137 前端，真实事件 10 仅 1/2 失败，双端回放和 60 根行情复算 | 保留原有成功项，不从旧文本追认错误 | f298d514 |
| 三、四、二 | 评分来源和决策 | 去除默认分与伪观望，统一任务、报告、结算、验证 | 子智能体分领域，主控集成 | [分数和双端证据](design/03-score-origin.md) | 531 后端、143 前端，真实单分析师另验 16 项计算、11 条事件、零结算 | 已验收，旧档不推断，进入用户追加退役清理 | edeab001 |
| 二、七 | 退役前端孤立实现 | 清理重复注册、旧搜索、恒假分支、未消费 API，修复零宽输入 | 子智能体盘点与删除，主控复核与修正 | [清理范围](design/09-retirement.md) | 净减 448 行，143 项测试和构建通过，双端跳转、三条筛选、桌面导出 | 旧搜索无调用，保留现用市场选择；核对今日统计 | 30b48709 |
| 一、三 | 清理旧基础设施 | 移除重复限流、已迁移服务转发及失效厂家初始化脚本，改正测试索引 | 主控核对运行入口，子智能体检查替代测试 | [后端清单](design/09-retirement.md) | 104 项通过，应用 Ruff 与四个依赖契约通过 | 旧模块导入迁至 analysis 包，未运行旧脚本，真实配额独立验收 | 1e0be3f7 |
| 一 | 真实限流与连接生命周期 | 退役内存 Redis 替身、统一滑动窗口，池满时不额外发放本地额度 | 子智能体并发实测，主控修正复验 | [滑动窗口](design/09-retirement.md#滑动窗口与真实连接) | 真实 100 并发 20→10；单/多实例、池满恢复、故障恢复等 60 项通过 | 真实断线后进程内限流仍不能保证跨实例总量；继续退役数据库模拟 | 8e84d9b8 |
| 一、三 | 清理内存 MongoDB 测试依赖 | 数据契约、仓储、同步及三组服务改用真实隔离库 | 子智能体迁移，主控重跑 | [测试对应表](design/09-retirement.md#数据与服务测试去替身) | 21 文件净减 270 行，两次各 247 项通过，Ruff 和四项依赖契约通过 | 保留检查点和真实错误断言，继续清理路由与根夹具 | 4510915d |
| 二、三、四、六 | 清除空报告成功状态 | 分析与验证共用内容判定，失败保留计划和回放，不产生结算 | 子智能体分工，主控实测 | [完成契约与截图](design/06-report-completion.md) | 独立 104 项与扩展 213 项通过，前端 147 项通过，真实超时留 4 事件、零报告 | 不回写既有错误档案；接续进度和统计去重 | 1a48b642 |
| 二、三 | 工作台统计同源与旧查询退役 | 归属、上海日界、分页及执行成功率 | 子智能体前端，主控后端和双端 | [代码与验收](design/09-retirement.md#工作台统计与历史筛选) | 四条任务原统计 0/历史 2，修复均为 4，97 项通过；前端 150 项通过，真实 0→1→完成 | 移除不完整的内存回退，数据库失败明确报错；继续清进度注册 | a121a424 |
| 三、六 | 进度事件归属 | 删除按日志猜任务的全局处理器和重复跟踪表 | 子智能体实施，主控复验 | [进度归属](design/09-retirement.md#进度归属) | Redis 与文件回退各 20 项通过，双任务 25/75→失败 25/运行 92，净减 144 行 | 保留结构事件与终态检查；继续核验旧节点映射替代 | dad8f78e |
| 一、三、六 | 清除旧节点映射和重复读取 | 进度文字复用注册表，动态断言改用隔离库 | 子智能体实施，主控复验 | [节点身份表](design/09-retirement.md#节点身份表) | 27 项等价核对、82 项通过，净减 84 行 | 不把结构回放当实模，保留市场扩展；继续清根测试替身 | 0de2f7f7 |
| 一、二、三、七 | 删除全局模拟数据库和重复客户端 | 实际路由、用例独立数据库、并发写入及用例级文件 | 子智能体路由，主控集成 | [数据库迁移及验证](design/09-retirement.md#旧-mongodb-替身彻底退役) | 含两次数据库真实写冲突，228 项两次通过，扩展 108 项通过，净减 959 行 | 原组合失败已修复，未采集港美；接续报告、用量及外部依赖替身清理 | 500c2f80 |
| 一 | 退役数据源测试替身 | SDK 本地调用、连接错误、缺配与分类独立验证 | 子智能体实施，主控复验 | [调用模板](design/09-retirement.md#tushare-调用模板) | 24 项通过，净减 16 行 | 未发港股请求，业务码只验证分类；接续双协议计量修正 | e332d676 |
| 三、五 | 统一双协议缓存计量 | 删除重复解析与手写流，分开缺项和显式零 | 子智能体与主控 | [协议转换](design/09-retirement.md#双协议用量归一) | SDK 对象和通道，联合 67 通过 | 保留历史计量，接续账页及同任务记录核查 | 27253f35 |
| 二、三 | 退役重复用量页与统计逻辑 | 查询归属、记账时间、旧缓存异常和清理边界 | 子智能体与主控 | [双入口](design/09-retirement.md#两个用量入口共用报表) | 后端 59、前端 153、双入口双尺寸及构建通过 | 历史价与历史缓存不可反推，继续查任务档案归属 | 8f75a52c |
| 二、三、六 | 清除按股票日期猜报告的旧链 | 任务归属、归档回连、旧正文与缺决策状态 | 子智能体与主控 | [按归属读任务结果](design/09-retirement.md#按归属读任务结果) | 203 项通过，双尺寸回放旧档再查新分析，业务源码净减 415 行 | 仅剩无归属磁盘文件的旧任务不猜正文，继续核对每次模型调用与任务 | 0c98205f |
| 三、六 | 退役脚本化模型与记账捕获器 | 实际调用与同一任务关联 | 子智能体实施，主控复验 | [每次响应](design/09-retirement.md#单次响应单次入账) | 联合 67 项及实模 2 响应对 2 笔，双端查回原任务 | 不推断上游实付；接续多线程真实 HTTP 的测试库隔离 | 77c5c4f5 |
| 三、四、七 | 真实路由和跨线程测试 | 删除依赖替身及重复连接绑定 | 子智能体与主控 | [跨线程测试库](design/09-retirement.md#跨线程测试库契约) | 初次失去执行权已定位并修复，83 项非模型及本机模型 HTTP 1 项通过 | 固定样本仅验证链路，继续股东和知识截止日核查 | 539f0820 |
| 一、四 | 股东历史隔离与重复查询退役 | 最新一条、公告日及 8 个仓储 | 子智能体和主控 | [股东时点](design/01-shareholder-cutoff.md) | 修前 8 失败，主控两批 140 及 153 项通过，含测试净减 86 行 | 上游前十无公告时历史读不到，保留普通查询；继续查知识归因 | 980b88d6 |
| 三、五 | 去掉重复经验正文与过期读取 | 版本一致性、错位与预算 | 子智能体与主控 | [归因与回放](design/05-knowledge-effect.md#归因与回放验收) | 版本冲突用例先失败后通过，主控 76 项通过，业务源码净减 11 行 | 无新收益结论；接续历史资产池和工作流执行契约 | 0a223767 |
| 一、四、七 | 时点资产池 | 行业和日线去重、资金缺日、当日估值 | 子智能体与主控 | [因子截面](design/07-screening-field-parity.md) | 主控复现四日被算作五日，修正重跑 75 项通过，四条导入契约通过 | 只重算测试样本，未迁移旧截面；继续查板块过滤 | b8b92569 |
| 三、四、六 | 退役默认占位模型 | 空库注册、旧库选路、主备解析统一 | 主控 | [运行配置退役](design/09-retirement.md) | 修前备用选到空值，修后 89 通过，真实研判和完整事件流 2 通过 | 不触碰外部凭据；继续核查设置生效与无信号报告 | 72522699 |
| 二、四 | 无信号不参与评分 | 旧占位隔离、队列、统计和报告 | 子智能体与主控 | [真实无信号报告](design/04-prediction-validation.md#无交易信号的报告) | 后端 160 通过、前端 160 通过，网页提交 000001 单分析师，1440 与 375 统计均只记 1 份无信号 | 只测隔离库，不改旧档；继续核对业务工作流入口 | a0e0076e |
| 一、二、三、七 | 退役无效设置并打通配置 | 18 项控件、队列、问答、研判、批量模型 | 子智能体和主控 | [生效设置](design/01-runtime-settings.md#设置保存与消费验收) | 实测 Worker 配置 4 曾为 3；修后两次 131 通过，前端 160 通过，双端单字段保存并重读成功 | 仅专属库，未改部署；继续验证调度与默认模型 | 24fff0f6 |
| 一、三、四、七 | 统一日线观察日 | 隔离其他周期，兼容底层全周期查询 | 主控 | [日线唯一性](design/04-prediction-validation.md#日线观察的唯一性) | 修前读到 7 行，预期 3 行。修正底层兼容性后 180 通过。另本地模型大组 25 通过 | 旧库未迁移，继续三市场调度与筛选核验 | c4a12171 |
| 一、二 | 三市场路由去重与 A 股采集边界 | 调度、巡检、队列、只读、管理触发和质量范围 | 子智能体与主控 | [触发验收](design/01-runtime-settings.md#三市场入口与触发验收) | 真实调度器、Mongo、管理员与普通账号，主控重跑 181 通过；40 条路由对照 | 未发港美外部请求。下一步收敛旧辅助采集和优先级逻辑 | cc36cf71 |
| 一、二、七 | 资产池、成交量及技术路径统一 | 合并历史投影和日线查询，移除旧筛选分支 | 子智能体与主控 | [板块与行业](design/07-screening-field-parity.md#板块行业和日线的交集) | 主控 191 项通过，5,600 只选价符合预期，网页、两种导出及跳转实测 | 旧板块证据不全时保留空值，逐股取数据耗时待优化 | dc63888e |
| 四、五、六 | 业务流程按启用阶段预览和执行 | 清理闲置定义引起的错误参数、错序写入和无信号假成功 | 子智能体与主控 | [执行与预览](design/06-workflow-engine.md#执行和预览共同约束) | 主控 413 和前端 160 通过，双端重复晋升一条待审核，无信号零写入 | 存量混合流程须停用互斥阶段。继续调度回归 | 43597894 |
| 一 | 统一三市场调度和本地日历 | 删除港美重复采集服务，改用真实锁和真实任务 | 子智能体与主控 | [星期与时区](design/01-runtime-settings.md#调度单一入口和星期边界) | 308 项及补充日期后 133 项通过，周五后周六误触已纠正，港美未联网 | 自定义数字星期须核对旧写法，继续验证配置与同步反馈 | fa69862e |
| 一、二 | 配置页与执行器使用相同的优先级 | 去掉单域循环和内存集合分支，兼容旧配置 | 子智能体与主控 | [读写一致性](design/01-runtime-settings.md#数据源优先级的读写一致性) | 实库五项先红后绿，主控 243 项，三市场各查一次 | 进程缓存最多 30 秒，继续清理无效来源 | ae3d450c |
| 一 | 撤销未接入的盘前盘后同步 | 删除空实现、任务和跳过豁免，保留历史查询 | 主控 | [只读边界](design/01-runtime-settings.md#美股盘前盘后仅保留历史读取) | 391 项通过，截止日查询与实际能力注册一致 | 未请求港美网络，继续检查重复采集与旧模型回退 | 6812004d |
| 一、二、六、七 | 减少技术筛选往返与重复代码 | 分批读价和因子，共用求值及解释，修正混合日期 | 子智能体与主控 | [窗口和实测](design/07-screening-field-parity.md#技术筛选的批量窗口) | 229 项、两端筛选、导出和工作流，日线查询 5583 → 28，业务净减 356 行 | 密集测试限 600 股，后续统一角色模型和新闻同步 | 97094739 |
| 二、三、四、七 | 用户所选模型与分析快照一致 | 清理重复选择器、旧推荐及闲置工具请求和角色回退 | 子智能体与主控 | [权限与交互](design/01-runtime-settings.md#模型选择与执行快照) | 后端 346、前端 160，桌面手机共 8 次切换，业务净减 998 行 | 认证需实际执行验证，继续核对结算反思和新闻 | 95a05efd |
| 一、二 | 统一新闻同步和详情页时间窗 | 删除重复直写，纠正假成功和公告误分类 | 子智能体与主控 | [新闻与公告](design/01-consumer-boundaries.md#新闻时窗与个股公告) | 后端 132、前端 160、两端 15 条去重公告 | 不触发全市场采集，继续清理重复调度 | 7d6e8b31 |
| 一 | 恢复刷新积压，保护停用市场 | 移除重复取连接和全局空队列假设 | 子智能体与主控 | [真实 Redis](design/01-scheduler-integrity.md#刷新队列的跨实例与恢复) | 75 项扩大回归、恢复红绿后 90 项 | 进程降级不跨重启，下一步整合基础资料 | 0bb497b2 |
| 三、四 | 不依赖本机模型配置的参数持久化 | 拆开空配置与角色配置，保留精确断言 | 主控 | [三处快照](design/01-runtime-settings.md#省略-parameters-的两种快照) | 1 失败后重跑 30 项通过 | 修正测试隔离，不改任务执行，继续核对真实反思 | e656d8d2 |
| 三、六、七 | 模型重试与中断 | 消除两协议内层叠加，流式事件只交付一次 | 快照子任务、主控 | [每轮次数](design/01-runtime-settings.md#模型重试次数与流式中断) | 主控 240 通过、2 跳过，真模型另验 25 通过覆盖两跳过项 | 单轮预算不限制后续工具轮，继续核对审核旁路 | 46dc3437 |
| 四、五、三 | 反思审核闭环 | 移除交易员直写与假客户端，只有草稿入库才算完成 | 反思子任务、主控 | [审核边界](design/05-knowledge-learning.md#结算反思的审核边界) | 常规 240，真模型修前 2 失败后 2 通过，复核与失效前后检索 | 原文保留且隔离，脚本审批未代替真人，接续调度去重 | bf5e44e2 |
| 一、七 | 日指标口径 | 修正三源完整证券后缀，滚动市销率与年报分离 | 快照子任务、主控 | [适配契约](design/01-indicator-trading-dates.md#三源证券后缀和市销率) | 原适配器复现 13 失败，主控合跑 81 通过，MongoDB 回读 | 不改历史库，继续核对实时快照单位与交易时间 | c91fab5f |
| 一 | Redis 生命周期 | 删除空重置钩子和十二次无操作调用 | 快照子任务、主控 | [连接边界](design/01-dragon-tiger-scope.md#redis-客户端生命周期复查) | 35 项通过，未遗留 Redis 重置引用 | MongoDB 和知识库有状态钩子保留，续验额度拒绝路径 | 待登记 |
