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
| 方向一 | 数据域补全（公告/分红/股东/研报） | 4 个域 schema/仓储/adapter/读取/as_of/刷新注册/配置/测试 | impl-data-domains-1 | app/data/**、tests/data/test_new_domains_adapters.py、01-data-domains.md | 指挥官复核 130 passed（含 lint），ruff/lint-imports 通过；按需刷新接入，未建定时 Job/HTTP 暴露 | DONE | 见 git log |
| 方向二 | 浏览器 E2E 走查 | 18 页/交互截图 + 新手视角走查 + 控制台 0 错误 + build | 指挥官 | `docs/research/2026-12-17-ui-walkthrough.md`、`docs/research/screenshots/` | type-check/lint/build 通过，Chromium 实测 | DONE | 见 git log |
| 方向三 | 真实端到端分析与 rubric 交叉评审 | 真实 LLM 分析 + 历史 as_of 分析 + 独立评审文档 | impl-real-analysis-review | `docs/research/2026-12-17-analysis-review.md` + 最小修复 | 待验收 | WIP | - |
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
| 全方向 | 设计文档 | 方向一/二/三/四/五/六/七设计 + 数据源选型 + 质量 rubric | 指挥官 | `docs/design/*.md`（9 份） | 含契约/验收/对应表 | DONE（v0.1） | 2610d2fd / 07de611f |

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
