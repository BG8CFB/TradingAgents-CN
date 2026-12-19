# 知识注入效果对照 v1.1

## 依据与判读

[知识治理](05-knowledge-learning.md)要求展示使用后的效果。[人工复核](04-prediction-validation.md)将观望样本与有方向的预测分开。已有 GET /api/knowledge/eval 只在前端声明，网页没有入口，经验条目页把写入注入日志时增加的计数叫作“引用”。`app/data/knowledge/entries.py::record_injection` 只能证明该条经验被提供给智能体。报告正文是否引用需另看报告证据。

在知识库增加“效果对照”标签页 `/knowledge?tab=effect`，面向初次使用者，用同一截止日期展示有经验注入记录和无经验注入记录两组。统计来自同一环境内已结算分析与已评分验证；展示观察差值，不声称因果改善或保证收益。未命中、日志缺失或未启用知识库均可能无注入记录。样本、标的、期限及模型不同会造成偏差。小样本判读只提示分母，不能自动晋升知识。

## 增量契约

API 原路径与现有字段兼容，`as_of` 可选 YYYY-MM-DD（上海自然日终点），缺省取当前可见内容。按注入发生时间、任务分析日、实际退出日与结算/首次评分可知时间限制。晚结算不能写回早期评估。历史未知的当前经验不填入历史正文。

- has_data、note、as_of、log_count 维持原义。新增 injected_task_n（去重注入任务标识数）、unmatched_task_n（仍未匹配有效结果的注入任务标识数，含未到期、缺失、失败等，不可一概断定为未到期）。仅非空 entry_ids 的日志为一次实际注入，同一条日志内相同条目只计一次。无注入也应允许查看已结算对照基数。
- injected 和 not_injected 各有 n、hit_n、hit_denominator、hit_rate（0 到 1）、return_n、avg_return_pct（百分数值）。hit_rate 只计有布尔方向结论的样本，观望或无方向时分母可为 0。lift.hit_rate_diff 是比值差，乘 100 后显示百分点，avg_return_diff 是收益率差，直接显示百分点。缺分母时用“暂无可比样本”或破折号，不可补零。收益仅指底层标的在验证区间内的变动。
- entries 每行含 entry_id、lesson_preview、review_status、injection_count、task_n、hit_n、hit_rate、avg_return_pct，增补 hit_denominator 与 return_n。旧 cited_count 保留兼容，不展示为正文引用。一个结果的验证与分析 ID 即使分别命中同一经验，也只给该经验增加一个结果。历史版本缺摘要时只列编号与统计，禁止展示当前版替代。前端对旧响应缺增量字段要降级。
- 只读，允许筛选日期、重查、还原到当前视角。处理加载、真实空数据、已注入未结算、无对照、失败重试、快速切换、窄屏。禁止用假统计填空。默认不发送日期，日期筛选禁止选择未来。

## 所有权与回退

主控负责 `app/services/knowledge_entry_service.py` 与真实 MongoDB 回归、网页验收和文档。界面负责 `frontend/src/views/Knowledge/index.vue`、`components/Knowledge/EntriesTab.vue` 的计数名称、新增同目录 `EffectTab.vue`、`api/knowledgeEntries.ts`，以及相关前端测试和纯格式化函数。运行 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_learning_loop_e2e.py`、前端 node 测试、类型检查、ESLint、构建并实测 1440 与 375 两种屏宽。没有数据迁移，撤回界面与新增字段即可恢复原读法。

## 对应与验收

| 规则 | 文件 | 证据 |
|---|---|---|
| 非空注入日志、任务别名去重，按实际结算/评分时间截断，两个分母独立 | `app/services/knowledge_entry_service.py` | `tests/services/test_knowledge_eval_cutoff.py`，首次 5 通过 1 失败，修正后联合回归 32 通过 |
| 展示注入次数，区分引用、命中率与收益样本和差值 | `frontend/src/api/knowledgeEntries.ts`、`src/utils/knowledgeEffect.ts`、`src/components/Knowledge/EntriesTab.vue` | `frontend/tests/knowledgeEffect.test.ts` 回归，前端合计 125 通过，类型、ESLint、构建通过 |
| 效果对照页，选择日期、恢复当前、重新查询 | `frontend/src/views/Knowledge/index.vue`、`src/components/Knowledge/EffectTab.vue` | 当前[桌面](../research/screenshots/kb-effect-desktop-current.png)与[手机](../research/screenshots/kb-effect-mobile-current.png)，历史[桌面](../research/screenshots/kb-effect-desktop-past.png)与[手机](../research/screenshots/kb-effect-mobile-past.png) |

在隔离库运行 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_knowledge_entries.py tests/services/test_learning_loop_e2e.py tests/services/test_learning_loop.py tests/routers/test_knowledge_api.py -q`，全仓 Ruff 及四项导入约束通过。网页对照真实响应与同库独立读取，当前注入日志、去重编号、尚未匹配的编号均为 1。无注入记录组有 5 个收益样本，标的平均涨跌幅 −0.164%，方向可判定 0。两组没有可比命中率，差值显示空。切到 2026-11-09，两组各 0 条，未显示之后的注入与结算；恢复当前后数据一致。1440 和 375 像素下均无页面溢出或浏览器异常。这只能确认观测链路工作，不能断言注入带来准确性改善。

## 审批时点回归 v1.1

全量测试在上海时间 12 月 19 日 23:59:19 启动。收集模块时写死当天，实际执行知识审批已过零点。检索请求仍以 19 日为截止，日期门控正确排除了 20 日刚审批的记录。分类依据为 7 条返回空结果的用例均依赖模块常量 TODAY，同库规则单独在 20 日启动可通过。

测试在真实审批完成后按上海交易日历的自然日取检索截止日，工具请求和对应落库断言共享同一天。多次审批、日志与评分的取值点各自对应实际动作。明确指定的历史日期仍固定，保留审批前不可见、审批后可见、日志时间与效果窗口断言。范围仅为知识 API、条目服务、同标的召回和学习闭环这五个测试模块，生产时点过滤不能放宽。

| 时间规则 | 验收代码 | 验证证据 |
|---|---|---|
| 审批完成后再取检索日 | `tests/routers/test_knowledge_api.py` 的 `test_search_and_eval_endpoints`、`tests/services/test_knowledge_entries.py` 的 `TestSearchEntries`、`tests/services/test_knowledge_symbol_recall.py` | 使用 `app.models.verification.today_shanghai`，已无模块级 TODAY |
| 工具调用与日志使用同一天，评估在结果落库后重新确定截止日 | `tests/services/test_learning_loop.py`、`tests/services/test_learning_loop_e2e.py` | 保留历史不可见、确认时间、命中和可控验证结果的断言 |

主控执行 `python -m pytest tests/routers/test_knowledge_api.py tests/services/test_knowledge_entries.py tests/services/test_knowledge_symbol_recall.py tests/services/test_learning_loop.py tests/services/test_learning_loop_e2e.py tests/services/test_knowledge_publication_history.py tests/services/test_knowledge_eval_cutoff.py -m "not ai" -q`，53 通过，Ruff 与改动范围空白检查通过。修复后本轮执行在同一个自然日内，未修改系统时钟，也未把查询日预设到未来。原全量另有技能市场连接失败，原样重跑 `python -m pytest tests/integration/test_skill_marketplace_integration.py::TestMarketplaceReadOnly::test_ambiguous_bare_slug_raises_or_disambiguates -q`，1 通过，不改网络或失败判定。

## 版本与正文预算收口

先用注入后编辑、混合版本、缺快照、重复正文复现，再按已冻结的 [学习设计](05-knowledge-learning.md) 核对输入。旧评估按条目号回查最新版会把早期成绩配给后来编辑的文字，旧工具同时输出 lesson、summary 和拼接正文会重复消耗预算。

| 契约 | 文件与调用点 | 验收 |
|---|---|---|
| 同一条目参与统计的日志都有对齐、有效且一致的版本及摘要时，展示日志里的摘要。缺失、歧义或冲突只显示编号和成绩。用户检查现时效果同样适用，继续按编号统计和按结果去重 | `app/services/knowledge_entry_service.py::get_eval`、`app/data/knowledge/entries.py::record_injection` | `tests/services/test_knowledge_eval_cutoff.py` 在真实库验证修改后、多个版本及旧记录 |
| 经验正文只传一次，前三条共用实际 1500 字预算。保留编号、命中依据与独立新闻编号，日志只登记真正进入输入的经验 | `app/engine/tools/datasources/knowledge.py` 历史经验工具输出与 `app/data/knowledge/entries.py` 筛选 | `tests/services/test_knowledge_symbol_recall.py` 核查真实工具返回和日志，不只看计数字段 |

运行 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_knowledge_symbol_recall.py tests/services/test_learning_loop_e2e.py`。无迁移，不替旧日志补记内容。按提交撤回可恢复旧展示和输出，存在归因错版风险。

### 归因与回放验收

- `app/data/knowledge/entries.py::frozen_injection_snapshot` 严格检查版本、摘要、编号数组及有效值。`build_experience_refs` 与效果页共用规则，同一任务中的多个版本相互冲突时只留编号。旧报告没有快照字段时仍按日志时点查已发布历史修订，绝不使用后来正文。效果聚合不推测缺失快照。已归档的旧报告不重写。
- `app/engine/tools/datasources/knowledge.py::get_knowledge_base_brief` 保留单份经验正文，标题、编号、分数、版本、命中依据与四个短来源字段单列。1500 字限额计入正文行首编号，JSON 键与附属元数据单列。原来 900 个相同字符经完整输入统计出现 1960 次，现只出现 900 次。主控抽查日志与报告构建，另发现错位日志影响报告，补 `tests/services/test_knowledge_injection_versions.py` 修前失败，修后通过。清理无调用的 `load_all_entries_sync` 及重复版本解析。
- 主控 `python -m pytest tests/services/test_knowledge_eval_cutoff.py tests/services/test_knowledge_symbol_recall.py tests/services/test_learning_loop_e2e.py tests/services/test_learning_loop.py tests/services/test_knowledge_entries.py tests/services/test_knowledge_publication_history.py tests/routers/test_knowledge_api.py tests/routers/test_screening_knowledge_api.py tests/services/test_report_injection_snapshots.py tests/services/test_settlement_reflection_knowledge.py tests/services/test_knowledge_injection_versions.py -m "not ai" -q`，76 项通过，含真实库的注入、回放、效果及学习闭环。测试覆盖发给模型的实际输入字符串，不据此推断经验改善了预测。
