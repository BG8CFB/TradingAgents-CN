# 设计：学习进化机制与知识库（方向五）

> 版本：v0.1（2026-12-17，设计先行）。
> 依据：`docs/任务目标.md` 方向五；`docs/research/2026-12-17-audit-data-kb.md` §8；`docs/research/2026-12-17-research-methodology.md` §3。

## 1. 目标

从"预测/验证结论 + 人工审核"生成结构化复盘记录，沉淀可审核、可检索、可失效、有版本的经验知识条目；后续分析/验证按场景检索并注入（带可追溯记录）；通过对照评测验证学习效果。知识检索同样受 as-of 时点隔离约束。

## 2. 知识条目模型（`knowledge_entries` 集合，`app/models/knowledge_entry.py`）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 主键 |
| `source` | dict | `{type: analysis|verification|review, task_id, verification_id, review_record_id, symbol, market, as_of_date}` |
| `scene` | dict | 场景：`market_regime`（可选）、`industry`、`horizon`、`strategy`、`tags` |
| `attribution` | dict | 归因：`category`(枚举见下)、`sub_category`、`detail` |
| `lesson` | str | 结论与教训（正文） |
| `applicability` | dict | 适用范围：`markets`[]、`industries`[]、`horizons`[]、`strategies`[] |
| `valid_from` / `valid_until` | str | 有效期（ISO 日期；过期自动失效） |
| `confidence` | float | 置信度 0-1 |
| `tags` | str[] | 标签 |
| `version` | int | 条目版本（编辑递增，保留历史快照 `knowledge_entry_revisions`） |
| `review_status` | enum | `draft` / `pending_review` / `approved` / `rejected` / `expired` / `merged` |
| `superseded_by` | str? | 冲突裁决后被替代条目 id |
| `conflict_with` | str[] | 冲突条目 id |
| `origin` | enum | `auto_draft` / `human` |
| `citation_count` | int | 被注入/引用次数 |
| `created_at` / `updated_at` / `reviewed_by` / `reviewed_at` | str | 审计字段 |

**归因分类枚举**（`ErrorCategory` / `SuccessCategory`）：`data_missing`（数据缺失）、`info_lag`（信息滞后）、`reasoning_bias`（推理偏差）、`rule_defect`（规则缺陷）、`external_event`（外部事件）、`model_limitation`（模型局限）、`other`。
**可控因素**：`data` / `prompt` / `role` / `rule` / `flow` / `screening` / `other`；**不可控因素**：`external_event` / `market_regime` / `other`。

## 3. 复盘记录与改进动作（`review_records`、`improvement_actions`）

- `review_records`：由验证任务人工审核或真实分析结算后生成/编辑：
  `{id, verification_id?, task_id?, symbol, market, as_of_date, horizon, verdict(accurate/partial/inaccurate), why_right, why_wrong, controllable_factors[], uncontrollable_factors[], summary, knowledge_entry_ids[], improvement_action_ids[], status(draft/submitted/approved), created_by, created_at}`
- `improvement_actions`：`{id, review_record_id, type(data_gap|prompt|role|rule|flow|screening|other), target, description, acceptance, status(open/in_progress/done/rejected), linked_commit, linked_file, verified_at}`
  - 每项改进必须有可验证落点（代码/配置变更 + 验证命令或测试），状态由人工更新。

## 4. 检索与注入（`app/data/knowledge/entries.py` + `retrieval.py`）

- 语义检索：Chroma 集合 `kb_entries`（与 `kb_news_*` 分开），embedding 复用 `app/data/knowledge/config.py` 配置；过滤条件：`review_status == approved`、`valid_until >= today`（或 as_of 时点）、market/industry/horizon/attribution 标签过滤。
- **as-of 防前视**：检索时只返回 `created_at <= as_of`（且来源任务 `as_of_date <= 当前分析 as_of`）的条目；条目生效日 `valid_from <= analysis_date`。
- 注入控制：`top_k`（默认 3，可配）+ 每域最大字符数（默认 1500）+ 相似度阈值（默认 0.35）；拼装进分析师提示词为"历史经验参考"区块，只读；命中记录写入 `knowledge_injection_logs`/分析结果字段 `{entry_ids, scores, injected_chars}`。
- 报告展示：分析师报告与最终摘要必须列出「引用的历史经验/规则」章节（区别于新闻语料 `[n]` 引用）；报告数据契约中新增 `experience_refs`。
- 结算反思只写 `knowledge_entries` 待审草稿（`origin=auto_draft`、`review_status=pending_review`、`attribution.sub_category=settlement_reflection`）。按来源任务与股票复用，不允许写旧交易员记忆。审核通过的版本由统一入口按可见时间召回。
- 报告 `experience_refs` 服务端回填：`app/services/analysis/reports.py::_backfill_experience_refs` 在保存报告时按 `task_id` 读取 `knowledge_injection_logs`（`app/data/knowledge/entries.py::{list_injections,build_experience_refs}`），把实际注入过的条目按 `{entry_id, summary}` 合并进 `structured_summary.experience_refs`，不依赖模型自填。

## 5. 学习闭环

1. 人工审核（方向四）或结算错题 → 生成 `review_records` 草稿（规则+LLM 生成，人工可改）。
2. 高价值经验 → `knowledge_entries`（`pending_review`）→ 人工审核 `approved` → 后续分析/验证检索注入（记录命中）。
3. 效果评估：`knowledge_effect_eval` —— 对比命中条目的任务 vs 未命中任务的方向命中率/校准/收益；提供按时间的注入命中率、命中条目有效率；`GET /api/knowledge/eval`。
4. 闭环验收演示：构造一条"错误→复盘→入库→下次命中→指标对比"的可复现测试/脚本（`tests/services/test_learning_loop.py`）。

## 6. API（`app/routers/knowledge.py` 扩展 + 新 `app/routers/review.py`）

- 知识条目：`GET /api/knowledge/entries`（分页/过滤）、`POST /entries`、`GET /entries/{id}`、`PUT /entries/{id}`、`POST /entries/{id}/review`（approve/reject/reopen）、`POST /entries/{id}/expire`、`POST /entries/{id}/merge`、`GET /entries/{id}/revisions`、`POST /entries/{id}/conflict`。
- 复盘与改进：`POST /api/review/records`、`GET /api/review/records`、`GET /api/review/records/{id}`、`PUT /api/review/records/{id}`、`POST /api/review/records/{id}/promote`（生成知识条目）、改进动作 CRUD + 状态更新。
- 评测：`GET /api/knowledge/eval`。

## 7. 前端

- `/knowledge` 页新增「经验条目」与「复盘/改进」页签（列表、检索、详情编辑、审核通过/驳回、失效、合并、冲突标记、来源跳转、修订历史）。
- `/learning` 保持静态教程但菜单改名为「学习中心（教程）」，与「投研知识库」区分。
- 分析报告/验证详情展示引用的历史经验条目（id/摘要/评分）。

## 8. 验收

- 知识条目全生命周期（草稿→待审→通过/驳回→过期→合并→修订）可运行并有测试；
- 至少一轮闭环演示（测试或脚本）并有指标对比结果；
- as-of 检索防前视测试：历史时点不检索到之后创建/生效的条目；
- 前端页面可用、type-check/lint 通过；
- 文档—代码对应表完整。

## 9. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| 知识条目模型 | `app/models/knowledge_entry.py`（`KnowledgeEntry` L188 等） | 已落地（0b3be0ff） |
| 条目存储/检索/as-of | `app/data/knowledge/entries.py`（`search_entries` L439、`record_injection` L595）、`app/services/knowledge_entry_service.py`（生命周期/审核/合并/冲突/revisions/eval） | 已落地（0b3be0ff） |
| 复盘记录/改进动作 | `app/models/review.py`（`ReviewRecord` L66、`ImprovementAction` L169）、`app/services/review_service.py`（create_from_verification L361、promote L630）、`app/routers/review.py`（/api/review） | 已落地（0b3be0ff） |
| 注入与可追溯 | `app/engine/tools/datasources/knowledge.py`（`_search_experiences` 独立「历史经验参考」章节 + `knowledge_injection_logs`）；现有引用校验不受影响 | 已落地（0b3be0ff） |
| 效果评估 | `app/services/knowledge_entry_service.py:get_eval`（L731）+ `GET /api/knowledge/eval` | 已落地（0b3be0ff） |
| 前端页面 | `frontend/src/views/Knowledge/index.vue`（entries/review 页签）、`components/Knowledge/EntriesTab.vue`、`ReviewTab.vue`、`api/knowledgeEntries.ts`、`api/review.ts` | 已落地（db15cd45） |
| 测试 | `tests/services/test_learning_loop.py`、`tests/services/test_knowledge_entries.py`、`tests/routers/test_review_api.py`、`tests/routers/test_knowledge_api.py` | 已落地（0b3be0ff） |
| 学习闭环端到端演示 | `tests/services/test_learning_loop_e2e.py`、`docs/research/2026-12-17-learning-loop-demo.md` | 已落地（1 passed + 回归 62 passed，指挥官复核 40 passed） |
| 复盘沉淀工作流定义 | `config/seeds/workflows.json`（`flow-review-learning`）、`app/services/workflow_service_nodes.py::{review_create_handler,review_promote_handler}`、`POST /api/workflows/flow-review-learning/run`、`tests/engine/workflow/test_service_workflow_nodes.py` | 已落地（方向六 service 节点迁移） |
| 结算反思→知识草稿 | `app/services/settlement_service.py::_create_reflection_knowledge_draft`、`tests/services/test_settlement_reflection_knowledge.py` | 已落地 |
| 报告经验引用服务端回填 | `app/data/knowledge/entries.py::{list_injections,build_experience_refs}`、`app/services/analysis/reports.py::_backfill_experience_refs`、`tests/services/test_experience_refs_backfill.py` | 已落地 |

### 评估可知日与样本分组（2026-12-18）

原有查询只限制预测日或决策日，会计入当时还未知的结果。沿用 `app/services/settlement_service.py` 的 exit_date 可知日语义与 `app/data/knowledge/util.py` 的上海时区。无库表迁移，原 GET /api/knowledge/eval 响应结构不变。

| 规则 | 代码位置 | 验收 |
|---|---|---|
| 日期截至上海日终，时间戳按精确时点。验证 outcome.exit_date、在线 exit_date 需为有效日，不早于起点，且日终已到。非法 as_of 拒绝查询 | `app/services/knowledge_entry_service.py::_eval_cutoff/_resolved_by/KnowledgeEntryService._load_outcomes` | 跨日、日内、偏移、缺失、倒序、无截止 |
| 流式读取全部台账，历史引用数按当时记录统计。无法证明版本时隐藏正文与审核状态，不回填未来修订 | 同文件 `get_eval` | 1001 条注入，最早记录仍进注入组 |

执行 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_learning_loop_e2e.py -q`。日终为保守约定，不能还原盘中收益或已覆盖的历史版本。分组只描述样本差异，不作因果解释。

### 迟到结算（2026-12-18）

仅判断出场日会将后来补算的结果提前计入历史评估。保留原出场日日终限制，同时增加实际落库时间限制。

| 场景 | 代码位置 | 验收 |
|---|---|---|
| 评分与人工复核分开计时 | `app/services/verification_service.py::score_task` 把本次结果的 scored_at 与 updated_at 一起写入，复核不改 scored_at | 复核晚于截止时点时仍可见当时的评分 |
| 历史评估 | `app/services/knowledge_entry_service.py::_load_outcomes` 以 UTC 比较 BSON 日期 | 仅纳入已评分或已结算样本，缺少 settled_at 的在线记录排除 |

验证任务旧记录没有 scored_at 时用 updated_at 保守估计，可能低估后续复核的旧样本。重新评分会覆盖旧结果，无法重建被覆盖的评分。无截止日期的统计不变，无需迁移。复验 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_learning_loop_e2e.py tests/services/test_verification_service.py -q`。

## 复盘晋升与历史知识的时间边界（2026-12-19）

目标是让同一次复盘重试只产生一份候选知识，并能解释历史报告当时收到了哪个版本。依据为本仓库 MongoDB 真实写入、检索和重放测试。回归先复现了两类错误，缺失部分注入快照时取到 v2 而非 v1，损坏的审批日期仍让正文进入了历史搜索。以下行为在修正后均有真实库断言。

| 步骤与验收标准 | 文档—代码对应 | 验证位置 |
|---|---|---|
| 草稿复盘也可提出待审知识。同一复盘及标准化内容重复或并发晋升只创建一次，内容不同可分别提交，重试不降级已批准条目 | `app/services/review_service.py::promote` 按稳定 ID 创建，唯一约束冲突后核对已有记录，关联使用集合追加 | `test_review_promotion_idempotency.py` |
| 直发从创建时起可见，待审从审核时起可见。编辑已发布内容、失效、到期与合并源条目时保留旧版本的可见区间 | `app/services/knowledge_entry_service.py` 的 `create_entry`、`approve_entry`、`update_entry`、`_archive_update` 和 `merge_entry`，`publication_history` 记录版本及左闭右开的 `[from_at, until_at)` | `test_knowledge_publication_history.py` |
| 历史日期按可见版本检索。损坏或无法证明的时间不回填为今天的版本，未来向量不得挤占可见名额 | `app/data/knowledge/entries.py::publication_start` 与历史检索逻辑按 MongoDB 的可见 ID 和版本筛选，用修订快照还原旧内容，向量不可用的历史正文保留关键词检索 | `test_knowledge_historical_search.py`、`tests/routers/test_knowledge_api.py` |
| 注入时按条目顺序冻结版本和摘要预览。旧台账或不完整快照只在分析时点与写入时点较早者以前寻找证据，无法证明时留空 | `app/engine/tools/datasources/knowledge.py` 与 `app/data/knowledge/entries.py::record_injection`、`_injection_replay_bounds` | `test_knowledge_injection_versions.py` |
| 报告保留模型自述顺序，单列 `injected_experiences[]` 的 `entry_id`、`version`、`summary`。实际注入记录由服务端读取，忽略模型填写的同名字段 | `app/services/analysis/reports.py::_backfill_experience_refs` | `test_report_injection_snapshots.py`、`test_experience_refs_backfill.py` |

表中未带目录的用例在 `tests/services/`。旧版 v2 以上没有独立发布时间时，使用审批或创建时间与更新时间中更晚的有效时点。单条知识的状态和版本条件更新受单文档原子性保护。修订集合和复盘关联跨集合操作可能分别失败，重试时核对既有记录。缺失修订快照的历史文本无法完整重建。新增字段可增量读取，无批量迁移。

主控在独立测试库运行 `python -m pytest tests/services/test_knowledge_entries.py tests/services/test_knowledge_publication_history.py tests/services/test_knowledge_historical_search.py tests/services/test_knowledge_injection_versions.py tests/services/test_review_promotion_idempotency.py tests/routers/test_knowledge_api.py tests/routers/test_review_api.py tests/services/test_learning_loop.py tests/services/test_learning_loop_e2e.py tests/engine/test_knowledge_injection.py tests/engine/workflow/test_service_workflow_nodes.py tests/services/test_knowledge_eval_cutoff.py tests/services/test_experience_refs_backfill.py tests/services/test_report_injection_snapshots.py tests/routers/test_screening_knowledge_api.py -q`，90 passed，3 warnings，90.48 秒。另执行 `ruff check app tests scripts` 与 `lint-imports`，静态检查通过，三条依赖契约均满足。

### 报告中的经验来源

任务详情和独立报告按同一规则分组。只有服务端的 `injected_experiences` 能证明当时提供了哪些知识，不能据此推断模型采纳了它。报告文本额外提到的经验标明来源未核实。旧报告没有快照时只呈现原引用，缺失的历史摘要不以当前版本补齐。同一编号、同一摘要的回填记录只显示一次。有编号且编号不同的引用即使同文也分别保留。匿名引用按摘要去重。

| 文档要求 | 代码对应 | 验收 |
|---|---|---|
| 区分来源、缺失值与版本，兼容字符串和对象 | `frontend/src/utils/reportExperiences.ts::resolveReportExperiences` 和 `frontend/src/types/analysis.ts::ReportExperienceItem` | 跨组编号不同、空摘要等两项曾失败，修正后 `node --test frontend/tests/reportExperiences.test.ts` 为 8 passed |
| 两个入口采用相同的分组、出处、版本和缺证据提示 | `frontend/src/components/Analysis/ReportExperiences.vue`，由 `TaskReportPanel.vue` 和 `frontend/src/views/Reports/ReportDetail.vue` 渲染 | 真实旧记录在报告详情打开，控制台无错误，缺台账不额外展示实际注入 |

## 复盘动作与验证证据（2026-12-19）

[验收步骤、样本和截图](../research/2026-12-19-verification-learning.md) 记录了界面中的实际动作。旧版只回填动作编号，详情刷新后无法看到动作。复盘与知识条目有独立的审批步骤。

### 文档—代码对应表

| 设计 | 实现位置 | 约束 |
|---|---|---|
| 输入验证编号只预填，显式确认后才生成 | `frontend/src/views/Verification/index.vue`、`frontend/src/layouts/BasicLayout.vue`、`frontend/src/components/Knowledge/ReviewTab.vue` | 查询参数消费后清除，取消与刷新不产生写入 |
| 详情附 `actions`，并保留兼容编号 | `app/services/review_service.py::get_review_record`、`create_improvement_action` | 依据复盘外键读取，按创建时间与主键稳定排序，新增 ID 原子去重，不混入其他复盘 |
| 晋升回填，改进动作可更新和核验 | `frontend/src/api/review.ts::ReviewPromotion`、`ReviewTab.vue::promoteDetail`、`submitActionEvidence` | 使用服务端返回的复盘关联关系，按动作编号更新。状态变更不自动证明已验证，验证时间由操作人明确记录 |

## v1.3 分析时优先召回同股复盘（2026-12-19）

隔离库 600519 的已审核复盘在 12 月 19 日按全文检索只得 0.3077，低于 0.35，导致财经新闻节点未获得该经验。11 月 9 日回放则应当看不到它。通用关键词与日期稀释了股票本身的相关性。

分析工具在同一次历史可见版本筛选后，先按规范化的市场和来源证券精确匹配，再以已有语义或关键词检索补足其他条目。按条目编号去重，同股优先不改变文本分数。精确匹配单独标识依据，通用搜索原阈值保持不变。统一执行前三条和 1500 字预算，未进入实际输入的条目不得登记。发布、失效、版本区间与时间截断均保持原判定。分析后的经验证据分为实际注入、正文引用、到期验证三层。注入不证明已被引用，也不等于结果改善。无需修改已有知识或审核时间。

### v1.3.1 区分同一条目的模型表述和未知来源

实测发现同一编号的摘要被模型改写后，原有界面把它列为另一条来源不明的知识，容易被读成两次命中。保持原始台账和模型输出不变，解析时把同号、异文的模型表述列在该条目下，并明确标注“模型表述，内容未核实”。模型声明的版本若与台账不一致，或台账没有对应版本可核对，保留在未核实组并展示声明版本。编号相同但仅有编号、不含文字的记录不重复显示。无编号或编号未命中的记录仍按原规则处理。相同台账不证明模型采用，也不能用模型表述更新历史快照。两个报告入口共用同一解析函数和展示组件，无数据迁移。

### v1.3 与 v1.3.1 文档和代码对应表

| 目标 | 落地位置 | 可复核结果 |
| --- | --- | --- |
| 同一可见版本集内按来源命中 | `app/data/knowledge/entries.py::search_entries`、`_matches_prioritize_source` | `tests/services/test_knowledge_symbol_recall.py` 覆盖市场、审批、版本、时间、相关度、去重和裁剪。截断后摘要与实际提供的字数保持一致 |
| 分析时开启，通用搜索不变 | `app/engine/tools/datasources/knowledge.py::_search_experiences`、`get_knowledge_base_brief` | 保留分数与命中理由，经验仅作为可选参考。实际采用时提示模型标注编号 |
| 区分可核实版本、模型改写和未核实引用 | `frontend/src/utils/reportExperiences.ts`、`types/analysis.ts`、`components/Analysis/ReportExperiences.vue` | `frontend/tests/reportExperiences.test.ts` 覆盖同号异文、不同版本同文、缺失版本、匿名引用、空摘要和旧格式。台账缺原文或有效版本时不将改写并入台账 |
| 完整对照 | [真实后续分析的知识对照](../research/2026-12-19-verification-learning.md#真实后续分析的知识对照) | 两份独立报告、两种浏览器宽度、时间与市场负对照和七维评审。保留结果限制 |

主控在独立测试库运行 `python -m pytest tests/services/test_knowledge_symbol_recall.py tests/services/test_knowledge_publication_history.py tests/services/test_knowledge_historical_search.py tests/services/test_knowledge_injection_versions.py tests/services/test_knowledge_entries.py tests/services/test_knowledge_eval_cutoff.py tests/engine/test_knowledge_injection.py tests/services/test_learning_loop_e2e.py tests/routers/test_knowledge_api.py tests/services/test_experience_refs_backfill.py -q`，76 项通过。前端运行 `node --test tests/*.test.ts`，49 项通过，类型、ESLint 与构建均通过。初版将无有效版本的旧引用并入了台账，原测试失败。保留该断言后修正版本条件并新增同文多版本测试。此改动不修改历史条目或报告。

### 结算反思的审核边界

旧路径先写 `trader_memory`，即使创建草稿失败也会计为反思成功。仅用退出日过滤会让未审批、后来失效或迟结算的原文绕过审核。以本地真实模型重现两个失败，一项查到未审核原文，另一项来源日期无效却返回成功。

| 操作 | 路径与结果 |
|---|---|
| 生成与记账 | `app/services/settlement_service.py` 异步解析辩论模型，`app/engine/agents/postprocess/reflector.py` 携带任务、用户记录用量，拒收空白和未执行工具标记。未配置模型不消耗单条重试次数。 |
| 入库与再处理 | `_create_reflection_knowledge_draft` 保存后才更新 `reflection_entry_id`、`reflected_at` 与完成状态。并发复用条目，保留人工修订及审批版本。模型调用或草稿入库失败计一次，最多三次。原有结算收益和命中结果不被改动，已完成记录不自动重新入库。 |
| 兼容与回放 | `app/services/analysis/providers.py` 关闭 Web 任务的手工记忆通道，审核检索保持开启。`app/engine/agents/utils/memory.py` 隔离带信号的旧结算行，保留本地存档和脚本的手工记忆能力。通过日之前不注入，批准后可检索，失效后当前检索为空。 |
| 复验 | 独立数据库运行 `python -m pytest tests/services/test_settlement_service.py tests/services/test_settlement_rules.py tests/services/test_settlement_reflection_knowledge.py tests/services/test_settlement_reflection.py tests/services/test_settlement_benchmark.py tests/engine/test_outcome_reflector.py tests/engine/test_memory_asof.py tests/engine/test_memory_brief.py tests/engine/test_knowledge_injection.py tests/engine/workflow/test_p4b_terminal_contract.py tests/analysis/test_analysis_service.py tests/services/test_knowledge_entries.py tests/services/test_knowledge_publication_history.py tests/services/test_knowledge_symbol_recall.py tests/services/test_knowledge_injection_versions.py tests/services/test_knowledge_historical_search.py tests/services/test_knowledge_eval_cutoff.py tests/routers/test_knowledge_api.py -m 'not ai' -q`，240 通过。以本机模型运行 `python -m pytest tests/services/test_settlement_reflection_knowledge.py -m ai -q`，两项修前失败、修后通过。Buy 与 Sell 两位用户分开记账，分别生成待审条目。批准与失效由隔离用例调用真实服务，未代替真人评价预测。 |
