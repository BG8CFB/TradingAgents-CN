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
