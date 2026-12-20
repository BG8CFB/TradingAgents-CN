# 设计：Web 界面与交互重构（方向二）

> 版本：v0.1（2026-12-17，设计先行）。
> 依据：`docs/任务目标.md` 方向二；审计 `docs/research/2026-12-17-audit-engine-ui.md` §5、§6。

## 1. 目标

Web 界面清晰、可靠、好操作：新手能完成单股分析全流程；页面状态统一、错误明确可重试；全部已发现 bug 修复；方向四/五/六/七的新能力有对应界面；视觉/组件统一，适配不同屏幕；真实浏览器走查 + 截图对比 + `type-check`/`lint`/`build` 通过 + 控制台零错误。

## 2. 已知 bug / 契约不一致清单（关闭台账）

来源：审计 §5.5（逐条在 ai-progress 或本表登记修复 commit）：

| # | 问题 | 定位 | 修复方案 | 状态 |
|---|---|---|---|---|
| 1 | 自定义筛选「导出结果」占位提示 | `Screening/index.vue:251-254,738-741` | 后端导出端点（CSV/JSON）+ 按钮真实调用 | 已修复（656c5c1c） |
| 2 | 报告页「批量导出」占位 | `Reports/index.vue:53-56,366-368` | 前端逐个下载合流 | 已修复（021f16f7） |
| 3 | 任务中心失败任务「重试」占位、无 retry API | `Tasks/TaskCenter.vue:112,138,328` | 新增 `POST /api/analysis/tasks/{id}/retry` + 前端调用 | 已修复（3e364bc4） |
| 4 | 分析日期 UTC 偏移（UTC+8 早一天） | `SingleAnalysis.vue:481,869-880` | 用本地日期格式化（`YYYY-MM-DD` 本地构造）替代 `toISOString()` | 已修复（5208fae3） |
| 5 | 筛选异常被吞成「0 条成功」 | `enhanced_screening_service.py:164-175`、`routers/screening.py:220`、前端 `:619` | 异常返回明确错误响应并前端展示 | 已修复（c6512a81） |
| 6 | 任务详情执行计划用当前 spec 而非 `workflow_snapshot`；overview 不返回快照 | `TaskDetailSidebar.vue:241-264`、`tasks.py:594-645` | 快照冻结 spec（`plan.py:CompiledPlan.spec_snapshot`/`compiler.py`），overview 返回 `workflow_snapshot`（`tasks.py:get_task_overview`），前端优先用快照反之回退拉取 | 已修复 |
| 7 | 筛选表单「成交量」映射成交额 `amount` | `Screening/index.vue:188-192,548-557` | 改标签为成交额或改映射为成交量字段，口径统一 | 已修复（5208fae3） |
| 8 | 自定义条件只支持扁平 AND（logic/嵌套被忽略）；策略忽略 offset | `Screening/index.vue:556-569`、`routers/screening.py:87-166,182-184` | 方向七条件构造器 + 后端嵌套支持 + offset | 已修复（c5c1ab75 + 656c5c1c） |
| 9 | 单股分析师加载失败静默清空 | `SingleAnalysis.vue:449-455` | 显示错误 + 重试 | 已修复（0a0fcb34） |
| 10 | 任务详情「最新价」对历史分析日显示当前价 | `routers/analysis.py:1035-1040`、`TaskDetailSidebar.vue:349-350` | 按任务分析日期取价并标日期 | 已修复（8f25afd9） |
| 11 | `analysis_reference` 提示词与 schema 类型不一致 | `parts.py:31-35` vs `submission.py:171-176,282-286` | 统一为对象数组并兼容归一（见方向三 §3.2） | 已修复（20f71f0c） |
| 12 | `market` 中文/英文枚举靠字符串比对硬编码 | 多处 | 统一映射常量与类型：`frontend/src/constants/market.ts`，更新 Knowledge/TaskDetailSidebar/Verification/DataOverview | 已修复 |

## 3. 信息架构与关键流程

### 3.1 单股分析向导（`/analysis/single`）

Step 1 选股与期限（代码/市场/快捷从筛选/自选带入，格式校验、示例提示、分析日期默认今天、投资期限三档含说明）
第 1 步统一展示股票信息、工作流、分析师选择（任意子集至少 1 位）、阶段开关（全部阶段可启停且默认启用）与辩论轮次、prefetch 开关说明、模型选择（折叠高级项；缺失输入契约以非阻断警告展示）
Step 3 确认并启动（配置摘要、运行计划预览、校验结果、预计耗时提示）
→ 任务详情：实时进度（阶段/节点状态）→ 结果报告（结论摘要优先：信号/置信度/核心依据 → 分层展开：关键指标、数据引用与来源、风险、不确定性、辩论过程、最终决策、历史经验引用、数据截止/新鲜度、非投资建议）。

### 3.2 统一样式规范

- 统一 Loading 骨架/空状态/错误提示+重试/表单校验提示；统一 `el-empty`/`el-alert`/`ElMessage` 用法；错误消息提取统一（兼容 `request.ts` 与 `ApiClient` 两种错误结构）。
- 去占位按钮：全部按钮要么真实可用，要么移除。
- 响应式：1280 / 1024 / 768 宽度下无横向滚动溢出（关键页面走查）。

## 4. 新增功能页面（依赖各方向后端）

| 页面 | 路由 | 依赖 |
|---|---|---|
| 预测验证 | `/verification`（列表/创建/详情/审核/统计） | 方向四 API |
| 经验知识库 | `/knowledge` 增「经验条目」「复盘与改进」页签；`/learning` 改名「学习中心（教程）」 | 方向五 API |
| 工作流管理增强 | `/settings/workflows` 版本历史/回滚/克隆/启停/试运行/运行记录 | 方向六 API |
| 数据更新状态 | `/data` 增各域最近更新时间/新鲜度/健康状态/手动触发同步 | 方向一 API |
| 筛选增强 | `/screening` 嵌套条件/排序分页/导出/缺失说明/策略文档 | 方向七 |
| 报告审核/详情增强 | `/reports/view/:id`、任务详情增数据截止/新鲜度/不确定性/证据引用 | 方向三 |

## 5. 验收

1. 真实浏览器走通关键端到端路径（chrome-devtools 驱动）：登录 → 单股分析向导 → 任务详情/报告/下载；筛选 → 跳转分析；工作流编辑/校验/保存 → 运行；验证任务创建 → 审核；知识库条目审核。
2. 改动前后截图对比：新增页面在改造前不存在，只保留现状截图；既有页面的修复（登录页 401 噪音、筛选错误提示等）以走查文档中的文本证据/交互记录为准（见 `ui-walkthrough.md` §4）。后续视觉改动再补齐前后对比。
3. `cd frontend && npm run type-check && npm run lint && npm run build` 通过；页面无控制台错误。
4. 以「第一次使用的新手」视角做可用性走查并记录结论（`docs/research/2026-12-17-ui-walkthrough.md`）。
5. 全部已知 bug 清单关闭（有修复 commit）。

## 6. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| bug #1–#12 修复 | 见 §2 表（#1/#8 随筛选前端原提交，其余原列 commit） | 已修复 |
| 单股分析向导 | `frontend/src/views/Analysis/SingleAnalysis.vue`：三步向导（选股与期限 / 分析维度 / 确认启动）含步骤条、上一步/下一步校验与配置摘要 | 已落地（f7c7287e；type-check/lint/build 通过；浏览器走查见 `ui-walkthrough.md` 第 2 步/第 3 步截图 02/03） |
| 统一状态组件 | 各页统一 Element Plus loading/el-empty/el-alert + 重试（单股分析/报告/筛选/工作流/知识库） | 已落地（按页复用现有组件） |
| 新功能页面 | `frontend/src/views/{Verification,Knowledge,Settings,Data,Screening}`、`components/{Knowledge,Workflow,Screening}` | 已落地 |
| 走查记录与截图 | `docs/research/2026-12-17-ui-walkthrough.md`、`docs/research/screenshots/01-*.png`–`34-*.png`、`14b-*.png` 及响应式 `resp-*.png` 10 张（共 45 张）；21 页/交互 200、控制台 0 错误；预测验证创建→分析→对照评分→人工复核→统计真实端到端通过（任务 `36cd69ba-01a3-4129-aace-431f6e28dbc8`）；响应式 10 页×3 宽度 30 组合均 200 无横向溢出；type-check/lint/build 通过 | 已落地（现状截图 + 文本证据；新增页无改版前旧截图，见下） |
| 数据域卡片中文名与业务描述 | 后端 `app/data/core/domain_meta.py` 经 dashboard / source-config 下发；前端 `DataOverview.vue`、`SourceConfig.vue` 渲染，`marketData.ts` 标签表补全 10 个新域 | 已落地（不再出现英文域名或「暂无业务描述」） |
| 响应式走查 | `docs/research/2026-12-17-ui-walkthrough.md` §7、`docs/research/responsive-check-2026-12-17.json`、`docs/research/screenshots/resp-*.png`（10 张） | 已落地（30 组合 200/无溢出/0 控制台错误） |
| 深浅主题对比度与可读性 | `frontend/src/styles/{theme,dark-theme}.scss`（语义基色 + `light-3..9` 深色混色 + `--app-*` 令牌）、`frontend/src/stores/app.ts`（主题持久化）、`frontend/src/components/Layout/HeaderActions.vue`（服务端偏好同步）、全站 33 个页面/组件硬编码颜色替换；明细 `docs/research/2026-12-17-ui-walkthrough.md` §9、`docs/research/ui-audit-2026-12-17/*.json` | 已落地（28 路由×2 主题对比度违规 0，最低 4.68 浅 / 5.18 深；响应式 78 项无溢出） |
| 单股/批量分析交互修复 | `frontend/src/views/Analysis/{SingleAnalysis,BatchAnalysis}.vue`、`frontend/src/components/Workflow/{NodeSelectGrid,StageSwitches,RunPlanPreview}.vue`、`frontend/src/utils/workflowStageLabels.ts`（阶段/成员中文名）、`frontend/src/components/{ModelConfig,RoleModelSelect}.vue`（[按角色加载与重试](01-runtime-settings.md#模型选择与执行快照)） | 已落地（真实浏览器：6 分析师可勾选、可选阶段可开关、辩论轮次可调并进入运行计划；浅/深截图 27–30） |
| 配置区视觉重构 | `frontend/src/components/Workflow/{NodeSelectGrid,StageSwitches}.vue`、`frontend/src/utils/workflowWarnings.ts`、`SingleAnalysis.vue`/`BatchAnalysis.vue` | 已落地（分析师区只放可勾选卡片+全选/清空+已选计数；阶段改为紧凑列表编排；缺失报告警告聚合为一条摘要；浅/深截图 39–42，对比度最低 4.78，控制台 0 错误） |
| 自由选择分析师与阶段 | `StageSwitches.vue`（含 trader/summary 在内全部阶段可开关）、`SingleAnalysis.vue`/`BatchAnalysis.vue`（已启用/已跳过阶段摘要、非阻断契约警告、v2 记忆键）、`api/workflows.ts`（warnings） | 已落地（真实浏览器：只选 2 位新闻/情绪分析师 → valid + 警告可继续；关闭交易员/风险辩论/总结 → 计划 2 组 7 单元，提交 payload 含 `stage_overrides` 与 `rounds=2`；批量页同样可用；截图 35–38） |
| 数据域业务描述与中文名（前端） | `app/data/core/domain_meta.py` 经 dashboard/source-config 下发；`frontend/src/components/Data/DataOverview.vue`、`SourceConfig.vue`、`frontend/src/api/marketData.ts` | 已落地（23 域卡片中文名与描述齐全，`missingDesc=0`；浅/深主题横幅均为「市场数据全部健康 健康 23 · 降级 0 · 异常 0」；截图 31–32） |
| 学习中心菜单区分 | `frontend/src/components/Layout/{SidebarMenu,MobileTabbar}.vue`、`frontend/src/router/index.ts`、`frontend/src/views/Dashboard/index.vue`（「学习中心（教程）」） | 已落地 |
| 全量同步文案与实际语义一致 | `frontend/src/components/Data/SyncManager.vue`、`app/data/scheduler/jobs/base/sync_job.py::_execute_once` | 已落地（「全量重拉」按唯一键幂等覆盖、不删除已有数据；移除「危险操作/清空/强制初始化」误导） |
