# 设计：预测验证与复盘系统（方向四）

> 版本：v0.1（2026-12-17，设计先行）。
> 依据：`docs/任务目标.md` 方向四；`docs/research/2026-12-17-audit-data-kb.md` §7、`2026-12-17-audit-engine-ui.md` §6；方法依据 `docs/research/2026-12-17-research-methodology.md` §2。

## 1. 目标与流程

选一个历史时点 → AI 只用该时点之前已公开的数据完成分析并出报告 → 对照真实结果 → 人工审核并评价准确性 → 复盘沉淀（方向五）。

```
创建验证任务(股票,市场,as_of_date,horizon)
  → 时点隔离分析（analysis_date=as_of_date, as_of 读取, 不写未来数据）
  → 生成当时视角报告 + 冻结数据截止时间/快照引用
  → 到期后对照真实走势/事件，自动初步评分（复用 settlement_service 规则）
  → 人工审核（准确/部分准确/不准确 + 理由 + 可控因素归类 + 复核状态）
  → 形成最终评测结论 → 复盘记录（方向五）
```

## 2. 数据模型（MongoDB）

### 2.1 `verification_tasks`（Pydantic 模型 `app/models/verification.py`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str (ObjectId) | 主键 |
| `user_id` | str | 创建人 |
| `symbol` / `market` | str | 标的与市场（CN/HK/US） |
| `as_of_date` | date | 历史分析截止日（不得晚于今天-1 或今天；建议要求 `<= today`，未来日期拒绝） |
| `horizon` | str | short/mid/long（→ horizon_days 7/20/60） |
| `parameters` | dict | workflow_slug、selected_nodes、stage_overrides 等分析参数 |
| `status` | enum | `pending` / `running` / `analyzed` / `scored` / `reviewed` / `failed` |
| `analysis_task_id` | str | 关联分析任务（隔离上下文执行） |
| `report_id` | str | 报告引用 |
| `decision` | dict | 当时视角结论（signal/target_price/confidence/…） |
| `data_cutoff` | str | 分析数据截止时间 |
| `outcome` | dict | 真实结果对照：entry_date/entry_price/exit_date/exit_price/return_pct/benchmark_return_pct/alpha_pct/max_drawdown_pct/actual_direction；`events`：区间内公告/新闻/除权节点摘要 |
| `prelim_score` | dict | 自动初步评分：direction_hit、direction_hit_vs_benchmark、range_hit、confidence_calibrated |
| `review` | dict | 人工审核：`verdict`(accurate/partial/inaccurate)、`reason`、`controllable_factors`(str[] 枚举)、`uncontrollable_factors`(str[])、`review_status`(pending/reviewed)、`reviewer`、`reviewed_at` |
| `channel` | str | 固定 `backtest`（同步写一条 `decision_settlements` 记录供记分卡复用） |
| `created_at`/`updated_at` | str | ISO 时间 |

### 2.2 评分指标口径（调研结论）

- 方向命中率：非 Hold 且已结算样本中，预测方向（Buy/Sell）与持有期真实收益方向一致的比例；附 Wilson 95% 置信区间（复用 `settlement_service`）。
- 超额方向命中：相对基准（沪深300/中证500/对应市场基准，见 `core/index_universe`）的超额收益方向一致。
- 区间命中率：`range_hit` 定义（二选一，按任务参数 `range_mode`）：
  - `target_based`：实际持有期最高价/最低价是否触及 `target_price`（Buy）或 `stop_loss`（Sell）；缺目标价时不参与分母；
  - `return_band`：实际收益是否落在任务声明区间（±X%，默认 ±5%）。
  分母与缺失处理写入报告模板。
- 置信度校准：按置信度分桶（<60/60-70/70-80/80+）实际命中率 vs 平均置信度；Brier Score（`p = confidence/100`, `y = direction_hit`）；ECE。
- 样本汇总：总数/已结算/未到期/不可成交/Hold/已审核；样本选取规则记录于任务参数（禁止只挑命中案例：列表展示全部任务）。
- 止损/目标价/交易规则保持与 `settlement_service.py` 一致（T+1 开盘入场、N 交易日收盘出场、涨跌停不可成交、停牌顺延、复权收益）。

## 3. 时点隔离约束（硬要求）

1. 创建任务时 `as_of_date <= today`（Asia/Shanghai），后端校验。
2. 分析执行复用分析管线，`analysis_date = as_of_date`，强制 `prefetch` 不得写入 `> as_of` 的数据（依赖方向一 as_of 契约 §5.1）。
3. 所有工具按 `current_date` 传 `as_of`；知识库/记忆检索按 `as_of` 过滤（`publish_ts <= as_of`、`created_at <= as_of`）。
4. 系统提示词注入截止日声明：只能使用 ≤ 截止日公开信息。
5. 时间字段时区统一：计划时间戳 `publish_time`/`announce_date` 以带偏移的 Asia/Shanghai 或 UTC 存储；方向一 §5.2 修复知识库 UTC 截断缺口（`data/knowledge/util.py`）。
6. **测试**：`tests/services/test_verification_isolation.py` —— 构造已知可核算样本（固定 K 线/财务/公告/新闻，含未来行），断言：
   - 历史 as_of 任务报告/工具调用输出不出现未来数据（财务未披露、未来行情、未来新闻、未来知识条目、未来结算教训）；
   - 自动评分数值与手工核算一致；
   - 人工审核状态流转与统计口径正确。

## 4. API（`app/routers/verification.py`，prefix `/api/verification`，tags=["Verification"]）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/tasks` | 创建验证任务（symbol/market/as_of_date/horizon/parameters），创建后排队执行 |
| GET | `/tasks` | 列表（分页/状态筛选/股票/日期范围） |
| GET | `/tasks/{id}` | 详情（报告摘要、对照结果、初步评分、审核） |
| POST | `/tasks/{id}/score` | 到期后对照真实结果+初步评分（亦可由调度自动执行） |
| POST | `/tasks/{id}/review` | 提交人工审核（verdict/reason/factors/review_status） |
| POST | `/tasks/{id}/review/confirm` | 复核（可选，二次确认） |
| GET | `/statistics` | 统计看板（方向命中率/区间命中率/校准/样本汇总；按期限/置信度/判定） |
| GET | `/tasks/{id}/export?format=md|csv|json` | 导出报告/对照数据 |

调度：每日结算任务后，对到期 `analyzed` 任务自动执行对照评分——`app/worker/scheduler_setup.py` 注册每日 21:00 `verification_auto_score_daily`（开关 `VERIFICATION_AUTO_SCORE_ENABLED`，排在 20:30 `decision_settlement_daily` 之后），调用 `VerificationService.score_due_tasks`（逐条复用 `score_task`，幂等、单条失败不中断）。
与结算页关系：`decision_settlements.channel="backtest"` 写入路径打通；`/settlement` 页显示记录。

## 5. 前端（方向二联动）

- 路由 `/verification`：创建表单（选股/市场/历史日期/期限/工作流参数）→ 任务列表与状态 → 详情页（当时报告、数据截止时间、真实结果对照指标、事件对照、初步评分、人工审核表单）→ 统计看板页签 + 导出按钮（走势图表为后续增强项，当前展示对照数值与事件摘要）。
- 工作流定义：分析阶段通过验证任务 `parameters.workflow_slug` 指定分析工作流（缺省 `default-4stage`，as_of 隔离由任务分析日期保证）；评分与审核阶段注册为种子工作流 `flow-verification`（`verification-score` → `verification-review`，service 节点），可经 `POST /api/workflows/flow-verification/run` 传 `service_params.task_id` 等执行（`app/services/workflow_service_nodes.py`）。
- 审核字段：判定（准确/部分准确/不准确单选框）、理由文本域、可控因素多选（数据缺失/信息滞后/推理偏差/规则缺陷/外部事件/模型局限/其他）、复核状态。
- 复现要求：页面可完整完成「创建 → 查看进度 → 读报告 → 审核 → 统计」。

## 6. 验收

- 已知可核算样本验证时点隔离与评分正确（测试）；
- 未来数据泄漏测试通过；
- 端到端通过界面完成一次历史时点分析 → 对照 → 人工审核全流程（浏览器走查 + 截图）；
- 报告可复现（同参数重跑一致）、可追溯（任务→报告→结算→审核→复盘记录 id 链）。

## 7. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| verification 数据模型 | `app/models/verification.py`（`CreateVerificationRequest` L98、`ReviewRequest` L129、`VerificationTaskOut` L243、`VerificationStatisticsOut` L329） | 已落地（a13a8399） |
| verification 服务与路由 | `app/services/verification_service.py`（create_task L380、run_analysis_task L483、score_task L727、review_task L871、get_statistics L1012、export_task L1399）、`app/routers/verification.py`（prefix /api/verification，注册 `app/main.py`） | 已落地（a13a8399） |
| 时点隔离执行 | `app/data/core/as_of.py`、`reader.py`、`refresh_service.py`；`verification_service` 固定 `analysis_date=as_of_date`、`prefetch_data=False`；`tests/services/test_verification_isolation.py` | 已落地（061b8d1f + a13a8399） |
| 自动评分/对照 | `verification_service.score_task` 复用 `settlement_service.evaluate_outcome`（L565）/`register_backtest`（L591）与 `_compute_settlement`；结算 SSE 已有基准/复权/涨跌停/停牌规则 | 已落地（a13a8399） |
| 前端页面 | `frontend/src/views/Verification/index.vue`、`frontend/src/api/verification.ts`、路由 `/verification`、侧栏/移动导航入口 | 已落地（3ad1f7cb） |
| 泄漏与评分测试 | `tests/services/test_verification_service.py`、`tests/services/test_verification_isolation.py`、`tests/routers/test_verification_api.py` | 已落地（a13a8399） |
| 验证→复盘→知识→评估闭环演示 | `tests/services/test_learning_loop_e2e.py`、`docs/research/2026-12-17-learning-loop-demo.md` | 已落地 |
| 到期自动对照评分 | `app/services/verification_service.py::score_due_tasks`、`app/worker/scheduler_setup.py::_run_verification_auto_score`、`app/core/config.py::VERIFICATION_AUTO_SCORE_ENABLED`、`tests/services/test_verification_auto_score.py` | 已落地 |
| 验证任务默认模型解析 | `app/services/verification_service.py::_resolve_default_models`（优先引擎 `get_engine_clients().primary.model`，回退推荐模型；避免落到未配置默认模型报 401）、`tests/services/test_verification_default_models.py` | 已落地 |
| 真实界面端到端闭环 | `docs/research/2026-12-17-ui-walkthrough.md` §8、`docs/research/screenshots/22-*.png`–`26-*.png`、任务 `36cd69ba-01a3-4129-aace-431f6e28dbc8`（300750，2026-12-04，quick-2stage） | 已落地（创建→真实 LLM 分析→对照评分→人工复核→统计，控制台 0 错误） |
| 验证评分/审核工作流定义 | `config/seeds/workflows.json`（`flow-verification`）、`app/services/workflow_service_nodes.py::{verification_score_handler,verification_review_handler}`、`POST /api/workflows/flow-verification/run`、`tests/engine/workflow/test_service_workflow_nodes.py` | 已落地（方向六 service 节点迁移） |

### 评分窗口契约 v1（2026-12-18）

`app/services/verification_service.py::_load_window_quotes` 已经为回撤与区间命中读取持有期行情。评分时保存同一批日线，防止复盘时重查修订后的数据。根据 `app/data/core/adjusted.py` 的展示约定，`outcome.window_quotes` 为按日期升序的原始价格数组，每项含 trade_date、open、high、low、close。仅展示入场至出场闭区间内的有效记录。旧任务没有该字段时不补造历史快照，收益计算口径不变，无需数据库迁移。

| 设计 | 对应位置 | 验收 |
|---|---|---|
| 评分时冻结，人工审核保留 | `app/models/verification.py::OutcomeOut`、`app/services/verification_service.py::score_task` | `python -m pytest tests/services/test_verification_service.py -q` |
| 详情负责加载，图表只接收日线数据 | `frontend/src/views/Verification/index.vue`、同目录 `WindowQuotesChart.vue`、`frontend/src/api/verification.ts` | 前端目录 `npm run build`，移动和桌面端检查实际 K 线与空状态 |
| 列表省略快照，切换任务后丢弃过期的详情与审核响应 | `VerificationService.list_tasks`、`index.vue` 的 openDetail、submitReview、confirmReview | 详情加载失败清空表单并可重试，不能提交上一条记录 |

主控运行评分、API、自动对照、时点隔离、学习闭环共 41 项通过。组件验收使用隔离库 600519 的 9 条实网日线，[手机截图](../research/screenshots/45-window-375.png)和[桌面截图](../research/screenshots/46-window-1366.png)均无横向溢出。无快照时不渲染画布。此处验证的是实际组件，未重新登录完成整条人工审核流程。

### 保存判定与确认复核

审核人依据当时展示的 K 线和评分作出判定。只要任务已有人工判定，后续评分请求就返回已存证据，避免人工结论和对照行情错位。未提交判定时允许重新评分。页面先保存待复核判定，确认使用最后一次保存的内容。变更表单后需先保存，确认后仍可显式重新编辑。API 保留原有直接提交 reviewed 的能力。

| 场景 | 代码位置 | 结果 |
|---|---|---|
| 保存或重评 | `app/services/verification_service.py` 的 `review_task`、`score_task` | 按原状态、评分时间和判定条件写入。已有判定返回 `scored=false`、`reason=already_reviewed`，不改结算与评分时间。其他并发评分冲突返回 `concurrent_update` |
| 重复或并发确认 | 同文件 `confirm_review` | 保留首次确认时间与审核人。并发修改内容则要求重新读取 |
| 编辑、保存、确认 | `frontend/src/views/Verification/index.vue` 的 `submitReview`、`isReviewDirty`、`confirmReview` | 表单变更时禁用确认，保存后从服务端取回标准化结果，已有判定时停用重评 |

回归命令为 `python -m pytest tests/services/test_verification_service.py tests/routers/test_verification_api.py tests/services/test_verification_auto_score.py tests/services/test_verification_isolation.py -q`，44 项通过。前端目录运行 `npm run type-check`、ESLint 和 `npm run build` 均通过。

## 缺失输入如何影响评分（2026-12-19）

复现和分类依据见 [分析工作流](03-analysis-workflow.md#失败输入和终端方向的区分2026-12-19)。先检查结果来源，再登记可验证假设。遗漏单份市场报告会降低证据完整性，仍有独立方向时不删除整条记录。摘要和终端均无有效方向时不把默认观望计入样本。

### 文档—代码对应表

| 步骤 | 实现位置 | 数据与验收 |
|---|---|---|
| 持久化输入信息 | `app/models/verification.py` 的 `normalize_strict_bool`、`normalize_degraded_inputs`，`app/services/verification_service.py::extract_decision` | 决策保存 `degraded`、`degraded_inputs`、`summary_fallback` 和 `signal_source`。仅布尔真值表示占位。旧记录没有这些字段不能反推为完整 |
| 结算、评分、知识效果统计 | `app/services/settlement_service.py::register_from_result`、`VerificationService.score_task`、`app/services/knowledge_entry_service.py::_load_outcomes` | 真实摘要优先，失败摘要可回退独立决策。无有效方向时不登记、评分返回 `no_signal`，不计入知识效果 |
| 导出 | `app/services/verification_service.py` 中的 Markdown、CSV、JSON 构建逻辑 | 三种格式均保留标志和缺失清单。Markdown 说明无信号及缺少历史标志的含义 |

复验用 `python -m pytest tests/services/test_verification_service.py tests/services/test_settlement_service.py tests/services/test_knowledge_eval_cutoff.py tests/services/test_learning_loop_e2e.py tests/routers/test_verification_api.py tests/engine/test_engine_summary_agent.py tests/engine/test_engine_signal_processing.py tests/engine/workflow/test_p4b_terminal_contract.py -m "not ai" -q`，134 项通过，2 项 AI 用例不在该命令范围。

验证页的 `frontend/src/views/Verification/index.vue` 与 `frontend/src/api/verification.ts` 同步完整性标志、未判定结果与审核状态。确认后可前往复盘页，验证编号只用于预填。见 [真实浏览器验收和文档—代码对应表](../research/2026-12-19-verification-learning.md)。

### 工作流预览与历史验证参数（2026-12-19）

此前验证页只能选流程名，无法在创建前核查使用的分析师、辩论阶段和工作量。现在先根据投资期限装载推荐名单，用户可改选、调整阶段与轮次。保留默认关闭辩论的验证配置。改动时立即作废旧预览，校验通过才解锁提交。切换期限重算推荐名单。界面按可用宽度显示三列、两列或单列。

| 契约 | 文档—代码对应 | 浏览器验收 |
| --- | --- | --- |
| 只允许股票分析流程，显示参与者与真实编译计划 | `frontend/src/views/Verification/VerificationWorkflow.vue` 的 `runPreview` 请求 `POST /api/workflows/validate-run` | [桌面默认](../research/screenshots/verify-plan-overview.png)及[手机快速流程](../research/screenshots/verify-plan-mobile-quick.png)，后者两位分析师、3 组 4 个执行单元 |
| 成员为空、校验进行中或失败时阻止提交，用序号舍弃过期响应 | 同组件的 `invalidatePreview`、`schedulePreview`、`emitChange` 和 `frontend/src/views/Verification/index.vue` 的 `createTask` | 1440 与 375 宽度下实测长短线切换、清空禁用、5 人减至 4 人、[开启阶段并增加一轮辩论](../research/screenshots/verify-plan-mobile-stages.png)，计划单元数依次为 7、6、18、20，无浏览器错误 |
| 绑定流程、选中节点与阶段覆盖，拒绝业务流程 | `app/services/verification_service.py::create_task` 及[工作流引擎设计](06-workflow-engine.md) | 联合后端 418 项通过，前端 29 项、类型、ESLint、构建通过 |

## 自动评分轮转 v1.1

`score_due_tasks` 原先按创建时间仅查看最早 200 条。只要这批任务均未到期或数据暂缺，后续已到期的短期任务也可能每天都无法得到评分。不能靠调大批量上限掩盖这一问题。沿用每日 21:00 的任务、单批默认最多 200 条、人工复核和原有四项计数。只动 `app/services/verification_service.py` 的自动评分排队逻辑与相关测试，不改实际评分、模型、工作流或审核条件。

- 在 verification_tasks 增加内部日期 auto_score_queue_at。进入 analyzed 时取实际入队时间。老记录无该字段，按现有创建时间与唯一任务号排在有字段记录之前。增加按 status、auto_score_queue_at、created_at、task_id 的升序索引。时间使用与现有记录一致的时区保存。每次先固定当批候选，不在同一批中重复扫描。
- 尝试后仍为 analyzed 的未到期及失败记录按实际检查时间移至队尾，确保同一毫秒内也能让出位置。更新只匹配本次记录和原状态，不写 updated_at、scored_at、审核、结论或其他业务字段。已转为 scored 或 reviewed 的记录不重新入队。进程重启不丢位置。上限限制每次工作量，不保证过载下全部任务当天完成。
- 新字段为内部实现细节，不加入 API 或导出，不批量迁移旧数据。回退时旧版忽略字段与索引。用真实 MongoDB、已有交易日与历史行情走完先有长周期待定、后有短周期到期、limit=1 重复执行和跨实例重启，含旧记录、异常、同时间并列，禁止用替身评分函数。

| 队列与实现 | 验收 |
| --- | --- |
| `app/services/verification_service.py` 的 _AUTO_SCORE_ORDER、_ensure_indexes、_publish_analysis、score_due_tasks | 取队尾与实际时钟较大值，保留毫秒间隔。用文档 ID、原位置和 analyzed 状态限制轮转写入 |
| `tests/services/test_verification_auto_score.py` 的 limit=1、旧任务、同毫秒、异常与重启 | 旧逻辑 `4 failed, 4 passed`，修正并补充确认态不动后 9 项通过。移除该文件里的替身 runner，使用归档分析字段与真实结算逻辑 |
| 与现有评分、验证页面 API 协同 | `python -m pytest tests/services/test_verification_auto_score.py tests/services/test_verification_prices.py tests/services/test_verification_lifecycle.py tests/services/test_verification_service.py tests/services/test_verification_isolation.py tests/services/test_verification_workflow_selection.py tests/services/test_verification_default_models.py tests/routers/test_verification_api.py -q --disable-warnings -rs` 返回 `122 passed in 67.78s`。两处 Python 文件 Ruff 通过。无需新开定时器 |

### 无交易信号的报告

实测有效分析正文未生成方向后，人工评分返回 no_signal，却计为未到期，连续两轮自动评分各消耗一个检查名额。保持已分析 analyzed 和原始报告可读。方向以 `_scoreable_signal` 为准，真实 Hold 仍有收益和原有分母口径。新任务无信号不入队，既有无信号记录与旧占位不占用 limit，缺日期等损坏任务保留失败可见性。不因清队列更新业务时间或改写存量文档，不改变已评分及已审核的历史结论。

| 契约 | 文件与位置 | 验收 |
|---|---|---|
| 发布、规范方向、队列及统计 | `app/services/verification_service.py` 的发布、输出、score_task、score_due_tasks 和统计；`app/models/verification.py` 统计新增 no_signal_count，not_due_count 不含无信号 | `python -m pytest tests/services/test_verification_lifecycle.py tests/services/test_verification_auto_score.py tests/services/test_verification_service.py`。含两轮原样重跑、混排占位及真实 Hold、缺日期损坏行 |
| 区分无预测和待到期 | `frontend/src/api/verification.ts`、`frontend/src/views/Verification/index.vue` 统计与评分动作 | 兼容旧响应，在 1440 和 375 宽度检查无信号和正常评分 |

按提交回退可恢复旧计数，无数据迁移。

主控通过浏览器发起平安银行 000001，截止 2026-11-11，短线 7 个交易日，验证编号 `56d01aa1-8411-4cfe-8f1c-b52adcbf5ee8`，关联分析 `e718417b-0b7b-4094-af78-f66b4dd2cf65`。仅启用市场技术分析师，跳过交易员与总结。实际模型完成分析，验证状态 analyzed，方向、自动评分排队时间、对照均为空。抽屉说明原因和重试方式，评分按钮禁用。[375 详情](../research/screenshots/verify-ns-mobile.png) 与 [1440 统计](../research/screenshots/verify-ns-desktop-stats.png) 由同一任务验收，双端无控制台错误及页面横向溢出。隔离库统计已结算 5、待评分 10、无信号 1、待执行 0，其他状态另计。旧接口缺少 `no_signal_count` 时沿用原标签。主控运行验证任务、生命周期、行情、隔离、基准、知识截止日期与 HTTP 套件，非模型 160 项通过，另 1 项进入模型套件。全前端 160 项、类型、ESLint、构建通过。

### 日线观察的唯一性

一、三、四、七共享日线。实库同股同日可能有显式日线、未标周期旧记录及周月线。观察日数、收益区间、因子和技术筛选均以交易日计数。消费入口 `app/data/core/reader.py::get_data` 默认指定 period=daily。底层仓储调用没有指定周期时仍可检查多周期原始行。指定日线的 `app/data/storage/mongo/repositories/daily_quotes_repo.py::get_by_symbol_and_range` 先在数据库限定候选，后经 `app/data/core/domain.py::daily_quote_rows` 每股每天仅保留一行，明确日线整行优先，不能从旧版本填补缺列。周月线只能显式请求其周期。未标周期包括缺字段和 null，不含空字串。既有同键资料不删，不写库。回退相应提交会恢复旧混读。用 `python -m pytest tests/data/test_adjusted_quotes.py tests/services/test_verification_prices.py tests/services/test_settlement_benchmark.py` 对照原价、复权、历史截止与周期选择。

对照数据中三个交易日价格为 10、11、12，同日旧版 78、周线 88、另一日月线 89 和无效周期 90 不能混入。修前在复权入口实得七行。第一次改动在底层未指定周期时一并过滤，`test_range_filters_and_extra_query` 发现运维读原始行的契约受损，已将默认日线规则收回到消费入口，原测试不变。重跑 `python -m pytest tests/data/test_adjusted_quotes.py tests/data/test_repo_base.py tests/data/test_database_reads_only.py tests/data/test_indicator_calendar_consumers.py tests/services/test_verification_prices.py tests/services/test_settlement_benchmark.py tests/services/test_verification_service.py tests/data/test_screening_as_of.py -m "not ai"`，180 项通过，Ruff 与四条导入约束通过。同一轮完整的本机 `-m ai` 25 项另跑通过（1184.08 秒，含历史验证 HTTP），该轮开始早于日线修改，不能充当此修复的模型复验。
