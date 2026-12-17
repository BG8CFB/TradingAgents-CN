# Web 界面真实浏览器走查记录（方向二验收）

> 日期：2026-12-17
> 环境：Docker 开发栈（`tradingagents-dev-frontend` / `tradingagents-dev-backend` / `tradingagents-dev-mongodb` / `tradingagents-dev-redis`），前端 `http://localhost:3000`，后端 `http://localhost:8000`。
> 工具：Alpine `chromium 159.0.8154.58` + 独立目录 `/tmp/e2e-node/node_modules/playwright-core@1.66.0`（不写入 `frontend/package.json`，不改动项目依赖），容器内 `node` 脚本驱动截屏与点击。安装 CJK 字体 `font-noto-cjk` 用于截屏渲染中文。
> 说明：环境此前缺少 Chrome 可执行文件，本记录是首次可运行真实浏览器走查后的现状截图；新增页面没有更早的「改动前」页面可对比，登录页在修复前的现象以文本证据记录在 §5。

## 1. 方法

走查脚本 `/tmp/ta_walkthrough.cjs`（临时脚本，不进入仓库）与交互脚本 `/tmp/ta_interact.cjs`：

1. 打开 `/login`，用开发环境默认管理员账号登录（账号密码取自项目 `CLAUDE.md` 开发说明，不在本文记录密码），等待跳转 `/dashboard`。
2. 按页面清单逐页 `goto`，监听 `console`（error）与 `pageerror`，等待数据加载后全页截图，记录 HTTP 状态、页面标题、正文摘要、控制台错误数。
3. 交互走查：
   - 单股分析：填入 `000001` → 点击「下一步」进入第 2 步 → 再点击「下一步」进入第 3 步确认页；
   - 筛选：切换「策略选股」「自定义条件」「运行历史」标签；
   - 工作流管理：打开「版本历史」「试运行」「运行记录」抽屉/对话框；
   - 知识库：打开「经验条目」的「新建条目」对话框。
4. 静态与构建检查（容器内）：`npm run type-check`、`npm run lint`、`npm run build`。

## 2. 页面走查结果（2026-12-17，控制台错误均 0）

| # | 页面 | 路由 | HTTP | 标题 | console error | 截图 |
|---|---|---|---|---|---|---|
| 1 | 工作台 | `/dashboard` | 200 | 仪表板 - TradingAgents-CN | 0 | `screenshots/01-dashboard.png` |
| 2 | 单股分析（向导第 2 步） | `/analysis/single` | 200 | 单股分析 - TradingAgents-CN | 0 | `screenshots/02-analysis-wizard-step2.png` |
| 3 | 单股分析（向导第 3 步确认） | `/analysis/single` | 200 | 单股分析 - TradingAgents-CN | 0 | `screenshots/03-analysis-wizard-step3.png` |
| 4 | 股票筛选（今日推荐） | `/screening` | 200 | 股票筛选 - TradingAgents-CN | 0 | `screenshots/04-screening-daily.png` |
| 5 | 股票筛选（策略选股） | `/screening` tab | 200 | 股票筛选 - TradingAgents-CN | 0 | `screenshots/05-screening-strategy.png` |
| 6 | 股票筛选（自定义条件） | `/screening` tab | 200 | 股票筛选 - TradingAgents-CN | 0 | `screenshots/06-screening-custom.png` |
| 7 | 股票筛选（运行历史） | `/screening` tab | 200 | 股票筛选 - TradingAgents-CN | 0 | `screenshots/07-screening-runs.png` |
| 8 | 数据中心 | `/data` | 200 | 数据中心 - TradingAgents-CN | 0 | `screenshots/08-data.png` |
| 9 | 知识库·经验条目 | `/knowledge?tab=entries` | 200 | 知识库 - TradingAgents-CN | 0 | `screenshots/09-knowledge-entries.png` |
| 10 | 知识库·复盘与改进 | `/knowledge?tab=review` | 200 | 知识库 - TradingAgents-CN | 0 | `screenshots/10-knowledge-review.png` |
| 11 | 预测验证 | `/verification` | 200 | 预测验证 - TradingAgents-CN | 0 | `screenshots/11-verification.png` |
| 12 | 工作流管理 | `/settings/workflows` | 200 | 工作流管理 - TradingAgents-CN | 0 | `screenshots/12-workflows.png` |
| 13 | 工作流·版本历史抽屉 | 同上交互 | 200 | 工作流管理 - TradingAgents-CN | 0 | `screenshots/13-workflow-revisions.png` |
| 14 | 工作流·试运行对话框（点击「开始试运行」返回 valid=true、5 阶段、19 执行单元） | 同上交互 | 200 | 工作流管理 - TradingAgents-CN | 0 | `screenshots/14-workflow-dryrun.png`、`screenshots/14b-workflow-dryrun-result.png` |
| 15 | 工作流·运行记录抽屉 | 同上交互 | 200 | 工作流管理 - TradingAgents-CN | 0 | `screenshots/15-workflow-runs.png` |
| 16 | 任务中心 | `/tasks` | 200 | 任务中心 - TradingAgents-CN | 0 | `screenshots/16-tasks.png` |
| 17 | 分析报告 | `/reports` | 200 | 分析报告 - TradingAgents-CN | 0 | `screenshots/17-reports.png` |
| 18 | 知识库·新建条目对话框 | 同上交互 | 200 | 知识库 - TradingAgents-CN | 0 | `screenshots/18-knowledge-entry-dialog.png` |
| 19 | 知识库·条目创建→提交审核→通过 | `/knowledge?tab=entries` 交互 | 200 | 知识库 - TradingAgents-CN | 0 | `screenshots/19-knowledge-entry-approved.png` |
| 20 | 筛选·高级条件构造器（添加条件/条件组） | `/screening` tab 交互 | 200 | 股票筛选 - TradingAgents-CN | 0 | `screenshots/20-screening-builder.png` |
| 21 | 真实端到端分析任务详情（000001，2026-12-17，task_id `240be4f4-ab51-4a46-932d-a0b0e7195ec2`） | `/analysis/tasks/240be4f4-...` | 200 | 任务详情 | 0 | `screenshots/21-real-analysis-report.png` |

交互结果摘要（脚本真实输出）：

- 策略选股页展示 6 个内置策略卡片：名称/描述/适用场景/风险提示/数据依赖/筛选条件；顶部 `交易日 2026-12-16`、`132 只`、`导出 CSV`、`导出 JSON`。
- 自定义条件页展示「简单条件 / 高级条件构造器」切换、排序字段/方向、每页条数、排除规则（剔除 ST / 停牌 / 新股天数）与运行历史入口。
- 工作流管理打开「试运行 · 默认四阶段分析」成功，显示分析师留空默认、可选阶段开关、试运行说明与「开始试运行」按钮。
- 单股分析三步向导可前进：第 1 步填代码校验后进入第 2 步（分析师网格 + 阶段配置 + 预拉取开关），再进入第 3 步（配置确认描述表 + 运行计划预览 + 开始按钮）。
- 知识库经验条目页展示过滤栏（语义/关键词检索、as_of、状态、归因分类、新建条目）与空态；点击「新建条目」弹出完整表单对话框。
- 高级条件构造器真实交互：切换到「高级条件构造器」，添加条件与嵌套条件组成功，界面显示字段单位/新鲜度/数据域标签及 5 层嵌套说明，控制台 0 错误。
- 真实分析报告页面：打开 000001 真实端到端分析任务详情，页面展示核心结论、关键指标、数据来源与不确定性、完整各阶段报告与交易计划，控制台 0 错误；任务报告契约字段见 `docs/research/2026-12-17-analysis-review.md`。
- 预测验证入口：`/verification?symbol=600519&market=CN` 打开后创建表单股票代码预填为 `600519`，控制台 0 错误。
- 知识库真实交互闭环（`/tmp/ta_knowledge_ui.cjs`）：新建条目（填写教训）→ 保存后列表出现该条目 → 点击「提交审核」状态变「待审核」→ 点击「通过」状态变「已通过」，全程控制台 0 错误；走查数据随后从开发库清理，不污染后续知识注入。

## 3. 静态与构建验证

```bash
docker exec tradingagents-dev-frontend sh -c 'cd /app/frontend && npm run type-check && npm run lint'
# vue-tsc --noEmit 通过；eslint 通过（exit 0）

docker exec tradingagents-dev-frontend sh -c 'cd /app/frontend && npm run build'
# ✓ built in 18.07s（exit 0）
```

## 4. 问题清单与处置

| 问题 | 证据 | 处置 |
|---|---|---|
| 登录页未登录时调用 `/api/system/config/validate` 返回 401，浏览器控制台报 6 条 error | 首轮 `/login` 走查：`Failed to load resource: 401`、`检查配置失败: AxiosError ... /api/system/config/validate` | 修复 `frontend/src/App.vue:checkFirstTimeSetup`：无 `auth-token` 时直接返回、失败改 `console.debug` 不输出 error；修复后 `/login` 控制台错误 0（提交 `541495ef`） |
| 首次 `npm install --no-save playwright-core` 使容器 `node_modules` 的 element-plus 升到 2.14.9，触发全站表格 slot 类型报错 | `vue-tsc` 报 `DefaultRow is not assignable to ...`（涉及 Knowledge/EntriesTab、TaskCenter、Verification 等） | 用 `npm ci` 恢复 `package-lock.json` 锁定版本（element-plus 2.14.0）；E2E 依赖改装到 `/tmp/e2e-node` 独立目录，与项目依赖隔离；恢复后 type-check 通过 |
| 容器无 CJK 字体导致截图中文显示为空白 | 首轮截图中文全部不可见 | 在 dev 前端容器安装 `font-noto-cjk` 字体后重拍；不影响代码与构建产物 |
| 工作流试运行留空分析师被后端判缺必需输入（12 条错误）与界面「留空 = 使用默认分析师集合」不符 | 浏览器点击「开始试运行」返回 12 条必需输入缺失 | 修复 `app/routers/workflows.py:_dry_run_params`：无 body/留空分析师时取 phase1 中 `default_selected` 默认集合；更新 `tests/routers/test_workflows_api.py`，35 passed；重跑浏览器试运行通过（valid=true） |
| 开发后端在走查首轮期间恰逢 HK 数据补同步，选中「AI」板块时报「后端服务连接失败」 toast（请求超时） | 首轮 `/screening` 截图 toast；随后 `GET /api/screening/strategies` 200 0.017s，重拍正常 | 非页面缺陷；重拍截图正常，未改代码。列为运行期注意：后台同步抢占时前端超时提示需可重试（现有 NetworkStatus 带「重试连接」） |

## 5. 第一次使用的新手视角走查

- **可理解性**：单股分析三步向导每步有标题与说明；第 3 步集中展示股票代码、市场、日期、期限、工作流、分析师数量、预取开关与预计耗时，并有运行计划预览与错误提示，新用户不需要理解「阶段/spec」即可确认。筛选页把「排除规则」显式列出并显示各策略的适用场景、风险提示与数据依赖，降低对术语的误解。
- **默认值与说明**：期限三档有说明；分析师网格默认选中并标记工作流必选节点；筛选「今日推荐」默认展示可直接查看的结果。
- **空态与错误**：知识库经验条目空态有插画与「暂无知识条目」；报告加载失败有「重试」；知识库顶部提示「未配置向量模型」（说明当前检索降级为关键词）。
- **仍可改进处（未阻塞验收）**：部分页面标题 emoji 依赖系统字体（无 emoji 字体时显示为方框，不影响文字）；工作流编辑页信息密度较高，适合高级用户；预测验证与知识库的数据需要真实任务/条目后才有列表内容，当前 dev 库为空态；建议后续为筛选结果增加走势图缩略与一键跳转分析。

## 6. 文档—代码对应表

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| 前端静态检查与构建 | `frontend/package.json`（type-check/lint/build 脚本） | 通过（18.07s build） |
| 登录页控制台噪音修复 | `frontend/src/App.vue:checkFirstTimeSetup` | 已落地（541495ef） |
| 单股分析向导 | `frontend/src/views/Analysis/SingleAnalysis.vue` | 已落地（f7c7287e） |
| 筛选页增强 | `frontend/src/views/Screening/*`、`frontend/src/components/Screening/*` | 已落地（656c5c1c） |
| 知识库经验条目/复盘页 | `frontend/src/views/Knowledge/index.vue`、`components/Knowledge/{EntriesTab,ReviewTab}.vue` | 已落地（db15cd45） |
| 工作流管理前端 | `frontend/src/views/Settings/Workflow*.vue`、`components/Workflow/*` | 已落地（5cc186fe） |
| 预测验证前端 | `frontend/src/views/Verification/index.vue` | 已落地（3ad1f7cb） |
| 走查截图 | `docs/research/screenshots/01-*.png` 至 `34-*.png`、`14b-*.png` 与响应式 `resp-*.png` 10 张（共 45 张；22–26 为预测验证真实端到端走查，27–34 为深浅双主题可读性与单股/批量分析交互） | 已保存 |

## 7. 响应式走查（2026-12-17 二轮补充）

- 脚本（前端容器内 `/tmp/ta_responsive.cjs`，Chromium headless 159 + playwright-core）：登录后对 10 个关键页面（`/dashboard`、`/analysis/single`、`/screening`、`/data`、`/knowledge?tab=entries`、`/knowledge?tab=review`、`/verification`、`/settings/workflows`、`/tasks`、`/reports`）分别在 1280 / 1024 / 768 宽度下访问，记录 HTTP 状态、`document.documentElement.scrollWidth > clientWidth`（横向溢出）与控制台错误。
- 结果：30 个页面×宽度组合全部 HTTP 200、0 横向溢出、0 控制台错误（明细 `docs/research/responsive-check-2026-12-17.json`）；1024/768 宽度截图 10 张：`docs/research/screenshots/resp-{1024,768}-{dashboard,single-analysis,screening,verification,knowledge-entries}.png`。
- 结论：关键页面在 1280/1024/768 三档宽度下无横向滚动溢出与错误；满足方向二「适配不同屏幕」验收。

## 8. 预测验证真实端到端走查（2026-12-17 二轮补充）

- 脚本（前端容器内 `/tmp/ta_verification_e2e.cjs`，Chromium headless 159 + playwright-core）：登录后进入 `/verification`，在创建表单真实提交：股票 `300750`（创业板）、市场 CN、决策日 `2026-12-04`、期限 短线(7日)、工作流 `quick-2stage`；未手选模型，由后端解析引擎默认模型（修复 `3bc3585d`）。
- 创建结果：验证任务 `36cd69ba-01a3-4129-aace-431f6e28dbc8`，`parameters` 快照自动带 `analyst_model=Qwen4-35B-A3B`、`debate_model=Qwen4-35B-A3B`；关联分析任务 `9d4e7d8a-d770-4616-877c-f5c594cc5b72` 经 4 次定时轮询后状态 `analyzed`、进度 100（约 7 分钟，真实 LLM 分析）。
- 报告契约复核（开发库只读探针）：`structured_summary` 含 15 键（`analysis_reference`/`data_cutoff`/`experience_refs`/`final_signal`/`non_investment_advice` 等），`final_signal=Hold`、`non_investment_advice=true`、`data_cutoff=2026-12-04`；`reports` 三篇（`market_report`/`short_term_capital_report`/`trader_investment_plan`）全部含免责声明（`disclaimer_missing=[]`）。
- UI「对照评分」：状态变 `scored`；决策 Hold、置信度 42、目标价 211.65、止损 199；结果结算：入场 2026-12-07 @203、出场 2026-12-15 @205.3、收益 +1.13%、最大回撤 -3.02%；基准/超额收益显示 `—`（开发库 `index_daily_quotes` 为空，如实展示缺失而非伪造）；事件 0；方向/区间初判 `—`（Hold 不判方向）。
- UI 人工复核：审核结论选「部分准确」，填写理由（Hold 与实际小幅上行 +1.13% 偏离轻微、目标价未触及、数据缺口与模型局限影响），可控因素勾选「数据缺失」「模型局限」，保存后点「确认复核」→ 状态 `reviewed`，审核人 `admin`，`reviewed_at=2026-12-17T09:33:52+08:00`，列表行显示「已审核 / 部分准确」。
- 统计页签：显示样本总数 2、已结算 1、Hold 1、已审核 1、平均收益 +1.13%（走查后清理了首轮 401 失败试验任务 `7274299b-9f49-4ed2-88fb-23cde90e97da` 及其分析任务 `3ade7528-07cc-47bb-a3be-f1338c514f5e`，开发库保留本次成功闭环 1 条）。
- 截图 5 张：`screenshots/22-verification-create-form.png`（创建表单）、`23-verification-scored-list.png`（已对照评分列表）、`24-verification-detail-scored.png`（评分详情）、`25-verification-reviewed-drawer.png`（人工复核抽屉）、`26-verification-stats.png`（统计页签）。
- 控制台 0 错误。说明：验证详情页当前为文本指标展示（无 K 线图），与 `docs/design/04-prediction-validation.md` 一致；创业板样本已通过 quick-2stage 真实端到端覆盖。

## 9. 深浅双主题可读性与单股分析交互修复（2026-12-17 三轮补充）

问题来源：用户截图反馈深色主题下文字看不清、数据域卡片缺业务描述、单股分析无法选择智能体/阶段/辩论轮次。

- 根因（已实测定位）：
  1. `frontend/src/styles/theme.scss` 的 `html.dark` 段把 Element Plus `light-3..light-9` 写成了浅色值，深色下这些变量被当作浅底使用（标签/提示/选中卡片/侧栏激活项），与浅色文字叠加后对比度 1.0–2.5；组件内还有大量硬编码 `#64748b/#6b7280/#374151/#909399` 与金色渐变配白字（表头 2.2）。
  2. 单股分析第二步的选中卡片 `.node-card.active` 使用 `--el-color-primary-light-9` 作背景 + 浅色文字，深色下实测对比度 1.02，卡片像空白，用户无法辨认/勾选；阶段标题此前显示英文 stage id（`analysts`/`research_debate` 等），辩论轮次输入只在开启后用普通 `el-input-number` 且禁用态 aria 状态存在残留。
  3. 数据域卡片名与描述由前端本地映射，9 个新增数据域（sector_quotes、dividend、shareholder、research_reports、announcements、macro、concepts、trading_suspensions、earnings_forecast）及 index_quotes/factor_scores 缺条目，显示英文键和「暂无业务描述」。
  4. `toggleTheme()` 未写 localStorage，刷新后主题丢失；HeaderActions 切换主题未同步服务端偏好。
- 修复：
  - 主题令牌与全站替换：深浅主题重算语义基色与 `light-3..light-9`（深色为与暗底混色），新增 `--app-on-gold`、`--app-primary-button-bg`、`--app-card-header-bg/color` 等令牌；33 个前端文件将硬编码浅色/白色替换为语义变量；登录页补齐深色模式；主题切换持久化并同步用户偏好。详见 `docs/design/02-web-ui.md` 对应表与 `docs/research/ui-audit-2026-12-17/`。
  - 单股/批量分析：卡片表头改用 `--app-card-header-*`；阶段名与成员展示中文化（`frontend/src/utils/workflowStageLabels.ts`，覆盖分析师团队/研究辩论/交易员决策/风险管理辩论/总结报告）；阶段区块标题改为「阶段开关与辩论轮次」，辩论轮次在开启可选阶段后可用；选中卡片增加圆形勾选指示；模型加载失败给出可见提示与重试；窄屏（<1200px）右栏自动下移；修复侧栏 `Coin` 图标未导入的控制台警告。
  - 数据域元数据：`app/data/core/domain_meta.py` 作为 label/description 后端唯一来源，dashboard 与 source-config 下发；前端优先渲染后端元数据。
- 浏览器验证（Chromium 159 + playwright-core，前端容器内真实登录）：
  - 自动对比度扫描（28 路由 × 浅/深两主题，可见文本节点，最近非透明背景）：浅色违规（<4.5）549 → 0（最低 4.68），深色 215 → 0（最低 5.18）；`/settings/mcp`、`/settings/database` 两个设置页指挥官独立复扫两主题均 0 违规。扫描明细 `docs/research/ui-audit-2026-12-17/{audit-before,audit-final-verified,audit-extra}.json`。
  - 响应式：13 路由 × 2 主题 × 3 宽度（1280/1024/768）共 78 项，全部 `scrollWidth <= clientWidth`，无横向溢出（`docs/research/ui-audit-2026-12-17/responsive-results.json`）。
  - 单股分析交互（浅/深各跑一遍）：填 000001 → 第二步显示 6 个分析师卡片（默认 5 选中）与 5 个阶段卡片；点击未选中的「短线资金分析师」后 active 6；开启「研究辩论」开关后辩论轮次输入出现并可改为 2；下一步摘要显示「分析师数量 6 个」「预计耗时 16 分钟」，运行计划显示「将执行 4 组 · 15 个执行单元」且跳过风险管理辩论；阶段标题中文可读，无 pageerror/console error。浅色实测对比度：选中卡片名称 15.69、描述 5.2，阶段描述 5.45，提示 Alert 6.14，模型标签 9.38，主色选中单选 5.4；深色实测（独立脚本）：卡片名称 13.69、描述 7.68，阶段标题 14.89，Alert 6.75，单选 9.83。
  - 数据页 `/data`：23 张域卡片全部显示中文名称与业务描述（`missingDesc=0`，无英文键原始标签）；截图 `screenshots/27..34-*.png`（单股浅/深、批量浅/深、数据域浅/深、工作台浅/深）。
  - 静态：前端容器 `npm run type-check`、`npm run lint`、`npm run build` 均 exit 0（`✓ built in 17.36s`）。
- 最终数据状态：`get_domain_health("CN")` 与 `/data` 页面横幅均为 `all_healthy`（健康 23 · 降级 0 · 异常 0 · 未知 0，共 23 域），23 张卡片中文名与业务描述齐全（`missingDesc=0`）；concepts 经同花顺概念成分页真实抓取入库 10669 条（244/375 概念，其余 145 个遇同花顺 HTTP 403 未完成，详见 `docs/ai-progress.md` §9.3）。
- 仍知晓的限制：东财 push2 在容器 IPv4 出口不可达、同花顺高频抓取后短暂反爬；HK/US 开发库数据稀疏（4/11、4/10 健康）属既有状态；火狐/Safari 未实测；ECharts 图表系列色未纳入文本扫描。
## 10. 单股/批量分析自由选择分析师与阶段（2026-12-17 补测）

- 单股 `/analysis/single`（1440×1000，Chromium 真实浏览器；页面已改为两步「选股与分析配置 → 确认启动」，分析师勾选与阶段开关/辩论轮次在首屏直接可见）：
  - Step 2 默认 5 个阶段卡片全部启用，分析师阶段开关禁用并提示由上方勾选决定，其余 4 个开关可点；两个辩论阶段轮次输入可见且可编辑。
  - 取消市场技术/中国市场/短线资金，仅保留财经新闻 + 新闻舆情情绪两位分析师：`validate-run` 返回 `valid=true` 与 `warnings`（提示 bull/bear 缺 `market_report`、`short_term_capital_report` 将在下游占位降级），界面显示黄色「输入契约提示（可继续提交，缺失的报告将在下游按缺失占位降级）」，下一步可进入确认页。
  - 关闭交易员决策、风险管理辩论、总结报告：卡片显示关闭态，「风险管理辩论」轮次控件隐藏并提示开启后可调；底部摘要「已启用阶段：分析师团队、研究辩论（多空对抗） · 已跳过阶段：交易员决策、风险管理辩论、总结报告」；确认页摘要与运行计划预览「将执行 2 组 · 7 个执行单元 · 跳过 · 交易员决策/风险管理辩论/总结报告」；研究辩论轮次设为 2。
  - 提交请求（浏览器拦截记录，页面拦截后返回假 task_id 仅验证 payload）：`selected_nodes=["financial_news","social_media"]`、`stage_overrides={"analysts":{},"research_debate":{"enabled":true,"rounds":2},"trader":{"enabled":false},"risk_debate":{"enabled":false,"rounds":1},"summary":{"enabled":false}}`、`phase2_enabled=true`、`phase3_enabled=false`；无 pageerror / 控制台业务错误（仅假 task_id 详情页 404 预期报错）。
  - 截图：`docs/research/screenshots/35-single-free-selection-step1.png`（仅 2 位分析师 + 契约提示）、`36-single-free-selection-stages-off.png`（关闭 3 个阶段）、`37-single-free-selection-step2.png`（确认页与计划预览）。
- 批量 `/analysis/batch`：默认 5 阶段全开；仅保留 2 位新闻/情绪分析师并关闭交易员、总结后，出现契约提示、已启用/已跳过摘要与计划预览「将执行 3 组 · 14 个执行单元」，控制台无错误；截图 `38-batch-free-selection.png`。
- 后端对应验证：`tests/engine/workflow/test_stage_selection.py` 5 passed（104.95s）；`tests/routers/test_workflows_api.py` 41 passed；`tests/engine/workflow/test_compiler_plan.py + test_loader_validator.py` 60 passed；`tests/engine/workflow/test_inputs.py + test_spec_model.py + tests/core/test_horizons.py` 61 passed；`tests/engine/workflow/`（排除 golden 与新增 stage_selection）266 passed（300.72s）；`TestRequiredInputsGracefulDegradation` 2 passed（99.56s）；前端 `npm run type-check` / `eslint` / `npm run build` 通过（`✓ built in 17.65s`）。
## 11. 单股分析配置区视觉与交互重构（2026-12-17 用户反馈「不好看、不好操作」后）

- 问题复盘：分析师区只应展示可勾选分析师，却把辩论/单智能体阶段重复铺成不可点灰块；阶段卡片高矮不一、大段说明占空间；缺失输入警告逐节点重复铺满屏幕；分析师卡片 4 列导致名称截断。
- 重构：
  - `NodeSelectGrid.vue`：只渲染 `parallel_batch` 智能体网格，移除重复阶段块；头部显示「已选 N / M 位」并提供「全选 / 清空」；分析师卡片 3 列（名称完整换行、support 键盘 Enter/Space）；提示警告经 `workflowWarnings.ts` 聚合为一条可读摘要（按缺失报告归类受影响节点）。
  - `StageSwitches.vue`：改为单列紧凑列表式编排，顶部「阶段编排 · 已启用 N / M · 全部启用」；每行左侧序号/名称/类型标签/一句描述，右侧「已启用/已跳过」+ 开关；分析师阶段显示「由上方勾选决定」不重复给开关；辩论轮次内联显示；跳过项虚线弱化；底部一行脚注替代大段说明。
  - `SingleAnalysis.vue` / `BatchAnalysis.vue`：确认页警告同步紧凑摘要；批量页移除重复警告块；文案精简。
- 验证（宿主 Chromium + playwright-core 真实浏览器）：首屏直接可见 6 张分析师卡片与 5 行阶段编排（4 个开关、2 个辩论轮次输入）；清空后只选 2 位新闻/情绪分析师→计数「已选 2 / 6 位」、警告压缩为 2 行（87px）；关闭交易员/风险辩论/总结后列表行高 75/109/104px、摘要与计划正确；浅色主题新元素对比度最低 4.78（警告标题）、5.2（选中卡片描述），深色主题视觉正常；无 pageerror / 控制台错误；截图 `docs/research/screenshots/39-single-redesign-dark-analysts.png`–`42-single-redesign-dark-step2.png`。
