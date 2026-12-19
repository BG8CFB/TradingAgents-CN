# 验证任务的区间事件 v1

## 范围与依据

[预测验证](04-prediction-validation.md)的审核需要能够复查价格和事件发生时点。原有对照以价格和事件计数为主，验收发现同一天可能同时有年度分红和特别分红，且公告日和除权日不同。采用[标准库实施口径与来源核对](01-cn-corporate-actions.md)，由数据层处理源差异。新增观察明细和读取覆盖说明，旧任务无迁移。

## 验证任务观察窗

验证对照结果的事件是从分析日到出场日（含首尾）的标准库资料。两域统一以出场日为 as_of 只读，晚公告、缺失实施日或公告日的 A 股记录不得在结算对照中出现。收益和方向评分公式不变，事件只供审核复盘，不能把股息再加到复权收益中。查询失败和数据未覆盖不能解读为“没有发生”。不回写历史已审核任务。

- outcome.events 延续现有 type/date/title/summary/detail/source_domain 结构。公司行为 type=corporate_action，顶层 action_type、data_source，detail 中保留 action_type、amount、currency、ratio_from、ratio_to、announce_date、ex_date、record_date、pay_date、components（若有）。新闻和公告保留来源。按日排序，最多 50 条。截取优先公司行为、公告、新闻，同类时间从早到晚。超过上限后按时间重排。新增 outcome.events_total 为截取前可见总条数，outcome.event_errors 为读取失败的域名列表（corporate_actions/news）。旧记录字段可缺，不能据缺失断定已完整覆盖。
- 验证详情在已结算的区间行情图旁支持展开浏览事件，显示日期、来源与实施日/金额，含截断、读取失败与空状态。禁止在页面渲染来源 HTML。导出 Markdown 在现有事件段追加关键明细、截断、未覆盖提示。JSON 保留结构，CSV 现有 events_count 仍表示保存的条数。无需重新评分或重新发布知识。

## 文档—代码对应表

| 场景 | 路径和入口 | 证据 |
|---|---|---|
| 时点读、空态与截断 | `app/services/verification_service.py` 的 _collect_events、score_task，`app/models/verification.py` 的 events_total 和 event_errors | `tests/services/test_verification_isolation.py` 的真实事件、晚公告及 50 条上限断言 |
| 详情和分项 | `frontend/src/api/verification.ts`、`frontend/src/views/Verification/index.vue`、同目录 WindowEvents.vue，复用 `frontend/src/utils/corporateActions.ts` | [手机](../research/screenshots/verify-div-export-mobile.png)、[桌面](../research/screenshots/verify-div-export-desktop.png) |
| 下载与保留审核 | `app/services/verification_service.py` 的 _render_markdown、_flatten_task、export_task | `tests/services/test_verification_service.py`、`tests/routers/test_verification_api.py`、`tests/services/test_verification_auto_score.py` 与页面下载 |

## 2026-12-19 独立库复测

1. 在预测验证页选 300750、2026-08-03、7 个交易日、快速研判副本 check-rapid-1219。实测任务 f29ca747-2fc8-413f-bd4c-2a781bdba738 关联 bb080bcf-d503-4a0c-ae73-9f209f0b45b8，报告 300750_20261219_135016。配置明确关闭研究辩论与风险辩论，实际完成市场、短线资金、交易员和总结，4 次成功提交。5 条证据的 as_of 都为 08-03。正文与非提交工具输出未包含该次分红、后续成交价或 08-10 除息事实。摘要查到的相同数字片段来自指数点差 −41.411。正文推断交易日出现 08-04 与 08-12，均线口径另有问题，转后续价格和日期复核跟进，不能据此宣布预测准确。
2. 从已分析状态点击对照评分，返回 200。08-04 开盘 395，08-12 收盘 393.93，标准库复权因子从 1.9497770648934 变为 1.9568463393274。独立计算原价变动 −0.2709%，复权后 +0.0907%，页面 +0.09%。399006.SZ 同段 +7.41%，超额 −7.32 个百分点。Hold、置信度 45、无目标价止损价，不算方向或区间命中。仅保留已评分状态，未自动审核。
3. 375 和 1440 宽展开 1 条事件。公告 08-04、登记 08-07、除息和派息 08-10、每股税前 1.411 元，来源 AKShare。详情无横向溢出，三种文件均在两端下载。Markdown 和 JSON 核对公告日、除息日和金额，CSV 核对标的和分析日。行情与事件均来自本机隔离标准库，模型经本地 Claude Code 的 deepseek-flash 执行，未验证原生 SDK 的鉴权能力。

主控重跑 `python -m pytest tests/services/test_verification_service.py tests/services/test_verification_isolation.py tests/routers/test_verification_api.py tests/services/test_verification_auto_score.py -q`，54 项通过，并参加[389 项联合验收](01-cn-corporate-actions.md#实测与运维)。前端 104 项通过，类型、ESLint 与构建通过。需要回退时先关闭新增展示并恢复原有评分代码，保留已结算和已审核数据。
