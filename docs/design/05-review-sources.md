# 验证复盘与人工确认版本 v1.1

## 问题与范围

[学习闭环](05-knowledge-learning.md)要求先由人确认验证，再从确认过的结果生成复盘。原先 `ReviewService.create_from_verification` 按验证号取最早的草稿，找不到时用机器命中值或默认“部分准确”补齐判定。复盘页允许手输任务号，因此先创建草稿、再改判也会一直复用旧草稿，两个并发请求还可能各自插入。原验证页默认值会进一步放大人工判断偏差。本次把入口、草稿和对应版本联动起来；不修改源任务的判定、现有历史记录或知识审批。

## 冻结契约

1. 仅在验证任务已完成评分、`review.review_status=reviewed` 且人工 verdict 有效时，允许关联生成。老任务外层可能仍为 scored，内层确认有效则兼容。未确认、撤回、缺判定使用现有状态冲突（HTTP 409），不存在用 404。独立手工复盘和结算反思保留原入口。
2. 以验证号、分析任务号和已确认的审核内容（判定、理由、因素、审核者、审核时间）为来源版本。写入 `review_records.source_review_version` 和可选 `source_reviewed_at`，以同一确认版本生成稳定 record_id，用 MongoDB 唯一键与原子插入保证并发幂等。重复生成不回写手工编辑；审核人重新确认后可获得新记录，旧记录保留。原始审核信息仍以验证任务为准，不把内部版本串解释成准确率。
3. 关联复盘提交、审核通过、提出待审知识前复核确认版本。旧版记录无可核对版本时保留阅读、编辑和历史知识链路，若继续流转需从已确认验证重新生成。不能通过手工指定 verification_id 或旧状态绕过。并发编辑和流转需按原状态及版本条件写入。复盘编辑不直接发布知识，知识仍需单独人工审批。
4. 验证页的新人工评价必须主动选择判定，已有草稿允许回显。生成框说明只接收已确认任务，窗口显示来源版本与确认时间，既有记录按原状态打开，冲突展示可操作原因。新字段均为增量，回退无需迁移；若回退旧读法会重新出现按最早记录命中的风险。

后端由主控负责 `app/services/review_service.py`、`app/models/review.py` 和相应真实库回归，界面单独派单。验收至少覆盖 `python -m pytest tests/services/test_learning_loop.py tests/services/test_learning_loop_e2e.py tests/routers/test_review_api.py` 与补充的并发生命周期，另用前端类型、测试、ESLint、构建、两种屏宽下的真实 API 操作核验。

## 网页与数据核对

| 行为 | 源码 | 证据 |
|---|---|---|
| 新审核判定为空，保存与确认分离 | `frontend/src/views/Verification/index.vue`、`src/utils/reviewSource.ts` | [初始](../research/screenshots/verify-source-score.png)、[桌面保存](../research/screenshots/verify-source-draft.png)、[手机确认](../research/screenshots/verify-source-confirm-mobile.png) |
| 并发只创建同一份复盘，流转前复核确认版本 | `app/services/review_service.py`、`app/models/review.py` | `tests/services/test_review_source_revision.py`、`tests/routers/test_review_api.py`，旧逻辑曾在 8 次并发创建中生成 7 份 |
| 复盘展示来源和时间，旧记录保留阅读路径 | `frontend/src/api/review.ts`、`src/components/Knowledge/ReviewTab.vue` | `frontend/tests/reviewSource.test.ts`、[桌面](../research/screenshots/verify-source-generate-desktop.png)、[手机](../research/screenshots/verify-source-generate-mobile.png) |

[第十四份分析](../research/2026-12-19-analysis-quality.md#第十四份复核)经过评分、保存、确认三个真实请求，均为 HTTP 200。11 月 11 日入场参考 11.83，19 日收 12.04，标的 +1.78%，基准 −1.60%，相差 +3.38 个百分点，最大回撤 −2.11%。Hold 不判方向、超额方向和区间命中。本次由验收脚本显式选“部分准确”并说明证据缺口，不作为独立真人评价。桌面与手机重复生成均打开 `rr-v-750266f4b090…`，数据库只查到一份草稿，完整版本号一致且来源确认时间与原审核相同，未批准知识。两种视口均无横向溢出和浏览器错误。截图留存了初稿将观望后的标的上涨列为优点的问题，需单独纠正归因，历史内容不回写。

主控在独立测试库运行 `python -m pytest tests/services/test_review_source_revision.py tests/services/test_learning_loop.py tests/services/test_learning_loop_e2e.py tests/routers/test_review_api.py -q`，13 通过。前端 125 项通过，类型、ESLint、构建和四项后端架构约束通过。
