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

## 复盘归因 v1.1

[平安银行初稿实测](../research/screenshots/verify-source-generate-desktop.png)中，观望后的标的涨幅、相对基准涨幅被写为优点。部分准确时，原结论同时进入优点和不足。若没有人工因素，旧代码还会自动把误差归为市场环境。这会把观测值误当作原因。

冻结以下规则，仅对新建草稿生效。标的涨跌、基准、超额（百分点）、结算失败、当时结论和审核理由在中性摘要中各保留一次。优点与不足仅使用可判定的方向、区间、校准结果，保持已有明确判定含义。没有可判证据时允许空，审核者可以补录。不可成交和 Hold 的未判定项不得由涨跌推断，卖出后标的下跌不能自动记为错误。缺值不加单位，不展示伪造数值。人工已选因素照录，无人填写时不得擅自指派市场、提示词或规则等成因。保持原有版本绑定、幂等与人工编辑，回退不改已保存记录。

界面保持可编辑。对没有可判证据的草稿，两栏显示简短提示，说明可填写对应依据或保留空白。提示只写入占位属性，不保存为审核内容。

| 归因约束 | 代码与测试 | 实测 |
|---|---|---|
| 标的收益与预测质量分离，单个样本不推断总体校准，审核因素按选择保存 | `app/services/review_service.py` 的 `_build_draft_fields`、`_format_change`，`tests/services/test_review_source_revision.py` 与两份学习闭环回归 | 新增用例首次 4 项失败。主控重跑上节四个文件，共 18 通过，静态检查及四项导入契约通过 |
| 空项保留可编辑，编辑后重新确认生成新版本 | `frontend/src/components/Knowledge/ReviewTab.vue` 的复盘详情 | [1440 像素](../research/screenshots/verify-source-generate-attribution-desktop.png)、[375 像素](../research/screenshots/verify-source-generate-attribution-mobile.png)，前端 132 项通过，类型、ESLint、构建通过 |

沿用本页平安银行样本，在桌面重新编辑，补充收盘与量比证据，保存待复核时未提供生成入口。手机确认后，两端生成与重开均得到 `6bffccf0c6ae…`。数据库内 `750266f4b090…` 和新版共两份独立草稿。新记录的两栏均为空，数据缺失归类保留，审核意见只在摘要出现一次。原记录两栏仍各 144、255 个字符，两份均未晋升。此记录来自隔离环境的显式验收操作。
