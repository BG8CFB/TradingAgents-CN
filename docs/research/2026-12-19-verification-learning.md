# 从七日历史验证到审核、复盘与改进证据

## 目的与边界

本次在独立 MongoDB、Redis 和本地 Chromium 中验证同一任务能否贯穿分析、事后评分、审核、经验晋升、改进动作和导出。使用真实开发服务代码与隔离测试账号。页面里的“部分准确”由主控根据行情填写，用于演示人工复核流程，没有真实投资者或独立分析师签名。样本仅作软件验收，不能据此判断收益能力。

## 真实输入与复算

- 任务使用 600519，分析截点为 2026-11-09，短线 7 个交易日，工作流为 `quick-2stage`。通过验证页发起并调用引擎。模型由临时验收客户端接入 Claude Code 的 `deepseek-flash`，服务器 SDK 的认证问题另行记录。本次验收不需要将密钥写入项目。
- 行情来自已落库的 AKShare 日线、交易日历与沪深 300 指数。分析阶段只读截止日前数据，事后评分另读未来区间。报告 `600519_20261219_005141` 中市场节点明确返回失败，其他节点生成了结论。这是触发完整性修复的旧报告，证据保留原样。
- 2026-11-10 按开盘价 1438.23 入场，11-18 按收盘价 1442.66 出场。复算 `1442.66 / 1438.23 - 1` 为 +0.31%。基准 `3983.767 / 4089.052 - 1` 为 -2.57%，相差 +2.88 个百分点。区间最高价 1461.60 未达目标 1480，最低价 1388.11 低于风险线 1400。盘中触线与期末回报是两个不同问题。Hold 不按方向预测计分，页面三处空结果显示“未判定”。
- [持有期、对照结果和复核](screenshots/verify-proof-quote.png) 与 [375 像素详情](screenshots/52-verify-mobile-locked.png) 来自同一记录。评分完成后保存判定，再确认，重新登录检查文本、保存与确认均锁定，评分记录未被刷新覆盖。
- 真实点击三种下载，按文件后缀和内容解析 Markdown 1946 字节、CSV 1670 字节、JSON 4490 字节。字节数只描述这个样本，验收依据是标的、基准日、持有期、判定和行情等字段。

## 复盘过程

1. 点击“生成复盘”进入知识库的复盘页，自动填入验证编号。取消、刷新后复盘数仍为零。确认后创建草稿，再次生成复用记录。
2. 在复盘中说明主要输入缺失和单独记录风险触线的必要性。提交并通过复盘，连续晋升两次，均只关联 1 条知识。接口返回 `entry` 和 `review_record`，前端直接采用后者的关联集合。确认条目最初为待审核，在知识条目页单独通过。
3. 新增一项流程改进动作，验收条件为部分失败保留有效方向、双重占位不登记、旧报告显示缺失提示。测试通过并提交后，在界面补录 `f3e6066d` 及 `app/services/verification_service.py`，显式记录验证时间，最后改为已完成。重新登录后，隔离库内仍为 1 条复盘关联、1 条知识和 1 个改进动作。
4. [桌面回读](screenshots/learn-evidence-write.png) 与 [手机端改造前](screenshots/learn-evidence-mobile-before.png)、[手机端改造后](screenshots/learn-evidence-mobile.png) 展示同一动作。原表在手机上要横向寻找状态，现按动作分块显示，文件路径可换行。

## 文档—代码对应表

| 目标 | 实现与定位 | 验收依据 |
|---|---|---|
| 历史对照和锁定 | `app/services/verification_service.py::score_task`、`review_task`、`confirm_review`、`export_task`，`frontend/src/views/Verification/index.vue` | 七个交易日、独立结算、三种下载、确认后锁定 |
| 从验证进入复盘且不隐式写入 | `frontend/src/layouts/BasicLayout.vue`、`frontend/src/components/Knowledge/ReviewTab.vue`、`ReviewService.create_from_verification` | 预填与生成相互独立，刷新不重建草稿 |
| 晋升与改进证据 | `app/services/review_service.py::get_review_record`、`promote`、`update_improvement_action`，`frontend/src/api/review.ts` | 详情隔离、并发新增不覆盖、晋升幂等、审核通过、时间单独保存 |
| 信号计分与经验可见时间 | [验证设计](../design/04-prediction-validation.md)、[知识设计](../design/05-knowledge-learning.md) | 已批准的经验按发布时间可见，不把本次批准时间提前到 11 月 |

在项目根目录用独立测试库执行 `python -m pytest tests/services/test_review_promotion_idempotency.py tests/routers/test_review_api.py tests/services/test_learning_loop.py tests/services/test_learning_loop_e2e.py -q`，14 项通过。前端目录执行 `node --test tests/*.test.ts`、`npm run type-check`、只读 ESLint 和 `npm run build`，19 项测试、类型检查、静态检查与构建均通过。浏览器复现需使用同等条件的隔离数据和可用模型，先执行历史分析，再按以上顺序评分、审核、建复盘和晋升。

## 第二个验证样本与基准补采

在 1440 像素页面创建 300750 的 2026-11-09 历史验证，短线 7 交易日，选择快速分析并核对计划和请求。隔离库验证任务 `82030351-7bae-4ae2-8fa6-e957b43eaafc`，关联分析 `ab9856db-d92d-4e86-93f5-de5012cb5889`。当时结论为持有或观望，置信度 35，目标 258.79，止损 225.45。11-10 开盘 253.11，11-18 收盘 241.01，持有期最高 253.11、最低 233.70，回报 −4.78%，最大回撤 −6.09%。观望不计入有方向的命中率。事件栏 0 条只能说明本库没有匹配记录。

| 环节 | 代码 | 观测结果 |
|---|---|---|
| [补采前](screenshots/verify-cat-score.png) | `app/data/core/index_universe.py::resolve_benchmark` 与验证页真实结果对照 | 缺少创业板指，基准、超额均以空值呈现 |
| [补采后重新评分](screenshots/verify-cat-rescore.png) | [按需刷新设计与验收](../design/01-daily-gaps.md)和 `frontend/src/views/Verification/index.vue` | 399006.SZ 同窗开盘 2518.439、收盘 2311.621，基准 −8.21%，超额 +3.43 个百分点，个股结果不变 |

两个画面来自同一任务，评分和重新评分均经页面操作，未编辑预测或回填审核，浏览器未捕获错误。单个样本的超额不能证明模型有效。
