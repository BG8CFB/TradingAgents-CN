# 工作流编辑、执行与分析向导实测

2026-12-19，开发容器提供 MongoDB 和 Redis。浏览器访问本机隔离 API 和前端构建产物，使用一次性验收身份。所有数值都属于隔离场景，复核是功能演示，未由独立人类审核。操作路径和请求示例见[开发者手册](../how-to-add-workflow.md)。

## 从旧模板创建两类新流程

| 复现与操作 | 旧表现 | 复测 |
|---|---|---|
| 设置 → 工作流管理 → 新建并复制快速分析，命名 `check-rapid-1219` | 从画布切到表单报读取空值的 `decision_field` | 来回切换、校验、保存、重开、停用与启用。历史中有 4 个修订，试运行显示 3 组、4 个执行单元 |
| 克隆 `flow-screening` 得到 `check-scan-1219` | 省略终端的业务流同样报错 | 桌面和手机均校验与保存成功，启用后[修订 5 试运行](screenshots/workflow-trial-scan.png)显示 1 组、1 个单元 |
| 编辑页在 375、1440、375 像素间切换，平移、缩放、适应 | 悬浮控件遮挡，小地图和提示叠加 | [小屏操作区](screenshots/workflow-canvas-375.png)能使用完整控件，[五组清单](screenshots/workflow-canvas-builtin-outline.png)保留分析师池、双方发言轮数与裁决人。小屏编辑在表单完成 |
| 输入 600519、600519.SH、300750、xx600519、000001，尝试提交 | [错误计为 5 只且按钮可用](screenshots/batch-before-mobile-submit.png) | [规范为 3 只，错误仍在时禁止提交](screenshots/batch-after-mobile-submit.png)。删除第一只会同时去掉两个等价代码，保留无效行便于纠正。改正后只剩 300750 和 000001 |

两个流程只改变规格。浏览器对有效规格执行校验、保存和启停均返回 200。改后页面没有脚本错误。运行历史原来按无时区字符串显示 UTC，修订时间与当地时间相差 8 小时，已在 API 标明偏移。编辑、保存、运行分开操作，预览不触发执行。

## 三种业务执行

1. 筛选以 2026-11-09 为截止日。桌面运行 `5992f16e-bc62-460f-b793-4b4f11e0745d`，手机运行 `22dde4fa-8831-4a1a-b6c3-ea3933e97c0d`。两次均命中 000001、300750、600519 三只，价格分别为 11.89、248.64、1444.99。原流程丢失截止日与来源，改后[手机结果](screenshots/workflow-screen-mobile-result.png)显示每只日期与 AKShare 来源。样本只有这三只，不能据此判断全市场筛选收益。
2. 复核 `82030351-7bae-4ae2-8fa6-e957b43eaafc` 时查看已保存评分。300750 的 7 个交易日回报为 -4.78%，基准 -8.21%，超额 +3.43 个百分点。最高 253.11，未到目标 258.79。最低 233.70，未触及 225.45。观望规避下跌与持仓承担浮亏应分开评价，演示判定为部分准确。[执行前预览](screenshots/workflow-verdict-preview.png)携带规格与任务版本。运行 `0247cdff-03a3-4c9e-bc38-737dcf07afc4` 保存待复核，随后到验证页确认，刷新后状态为 reviewed，`scored_at` 仍为 2026-12-19T02:55:10.463Z。
3. 复盘学习运行 `12fbe9dc-5923-4886-8243-b2652618e193`，再次运行 `a1847134-9473-4f27-8936-25ef78dd21b3`。两次均关联同一记录 `rr-da94c950ce124069` 和[同一待审核知识](screenshots/workflow-promote-result.png) `kb-idem-faec8d434a1e743a5a7d5ed5`。不因重复点击或重新执行自动批准。

## 单股与批量的真实业务请求

隔离验收用本机 Claude Code 和 deepseek-flash 提供推理，保持应用的任务服务、工具、事件、报告持久化与管理台调用。使用专用客户端并限制在一次一个推理任务，不作为默认模型 SDK 的验收。当天的真实模型请求和回放按时间分别记载。

- 两种宽度均选择 300750、2026-11-09 和快速副本，[首次手机确认画面](screenshots/journey-check-mobile-confirm.png)显示两名分析师。页面 POST 回传 200，任务 `1eacf293-776f-479b-8d45-029b49c01a9c` 在隔离库达到 completed/100，报告 `300750_20261219_043610` 含市场技术、短线资金和交易计划，收盘价 248.64。七条工具结果没有检出更晚的日期字符串。正文中的 11-10 和 11-18 用于界定未来观察窗口，此检查不涵盖未写明日期的事实。校验阶段还发现跨日期写库及超时显示问题，见[数据边界](../design/03-analysis-data-boundary.md)。
- 批量点击确定后返回两个不同的任务号，请求中的两份股票列表一致，工作流为快速副本，仅选市场分析师。提交路径修正后仍复现[批次详情 404](../design/02-analysis-batch.md)，单列验收，不能以 POST 成功代替详情验收。
- 同一时刻用 `list_workflow_runs("check-rapid-1219", is_admin=True)` 读同一个隔离库。原查询返回 0 条，按快照位置修正后返回 3 条，其中已完成 1、执行中 2，完成任务的指纹以 `sha256:ae86c3600c` 开头。归属、冲突与过滤测试另覆盖旧顶层快照和其他用户。

## 文档—代码对应表

| 证据 | 实现与自动化复验 |
|---|---|
| 编辑、试运行、保存、历史 | `frontend/src/views/Settings/WorkflowManagement.vue`、`WorkflowEditor.vue`、`components/Workflow/Canvas/CanvasStage.vue`，`tests/routers/test_workflows_api.py` |
| 执行业务和预览 | `app/services/workflow_runner_service.py::run_service_workflow` 与 `workflow_service_nodes.py` 的五个处理器，`tests/engine/workflow/test_service_workflow_nodes.py`、`frontend/tests/serviceRunParams.test.ts` |
| 向导、批量、记录 | `frontend/src/composables/useAnalysisWorkflow.ts`、`frontend/tests/stockValidator.test.ts`、`app/services/workflow_run_service.py::list_workflow_runs` 与 `test_analysis_runs_include_persisted_result_and_precompile_requests` |

## 联合回归

在主机 Miniconda 的 `tradingagents` 环境使用独立测试库。先单跑 `test_analysis_runs_include_persisted_result_and_precompile_requests` 失败，实查只得到预期五个任务中的一个。修复后以下联合运行得到 556 passed、9 warnings，用时 175.66 秒。其中包含批次清单的 4 项独立回归。前端 69 项、类型检查、只读 ESLint 和构建通过。架构检查保留全部四条契约。

```bash
python -m pytest tests/routers/test_workflows_api.py tests/engine/workflow tests/routers/test_verification_api.py tests/services/test_verification_service.py tests/services/test_learning_loop_e2e.py tests/models/test_models_analysis.py tests/data/test_screening_as_of.py tests/data/test_screening_query.py tests/services/test_screening_dsl.py tests/services/test_strategy_service.py tests/routers/test_screening_api.py tests/routers/test_screening_strategies_api.py tests/services/test_screening_status.py tests/routers/test_screening_knowledge_api.py tests/data/test_screening_repos.py tests/models/test_models_screening.py tests/services/test_insight_service.py tests/services/test_analysis_batch_manifest.py -q -m "not ai" --disable-warnings --tb=short
ruff check app tests scripts
lint-imports
cd frontend
node --test tests/*.test.ts
npm run type-check
npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts
npm run build
```
