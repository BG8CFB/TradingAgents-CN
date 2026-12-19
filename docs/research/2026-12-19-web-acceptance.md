# Web 实测与使用路径复查（2026-12-19）

目标是让第一次使用手机的用户能看到当前页面、找到操作入口、打开通知，并能回到原页面。本次依据为本仓库构建产物和 Playwright 驱动的 Chromium 实测。测试使用独立开发数据库和临时管理员，调度器加载 33 个真实任务后暂停，避免产生额外同步。早期未装配调度器时出现的 500 及开发服务器首次加载空白，均在正确装配和构建预览后重测。

## 巡检范围

桌面 1440 × 960 和移动 375 × 820 分别登录，访问以下 27 个无动态参数的页面。检查页面主体有内容、无全页横向滚动、页面错误提示、未处理异常、控制台 error 和 API 4xx/5xx。修复后均为 27/27，浏览器错误列表均为 `[]`。此处统计页面加载和呈现，具体操作另列实测。

- `/dashboard`、`/analysis/single`、`/analysis/batch`、`/screening`、`/ai-chat`、`/favorites`、`/data`、`/knowledge`
- `/learning`、`/tasks`、`/settlement`、`/verification`、`/reports`、`/reports/token`、`/about`
- `/settings`、`/settings/config`、`/settings/mcp`、`/settings/skills`、`/settings/agents`、`/settings/workflows`
- `/settings/database`、`/settings/logs`、`/settings/system-logs`、`/settings/cache`、`/settings/usage`、`/settings/scheduler`

## 文档—代码对应表

| 初次使用时的问题 | 实现位置 | 主控复测 | 前后截图 |
|---|---|---|---|
| 375 像素下技能空态使整页宽达 432 像素 | `frontend/src/views/Settings/SkillsManagement.vue` 的技能网格、空态文案和操作区 | 页面宽 375，添加与重新扫描均可见 | [修前](screenshots/mobile-skills-before-375.png) / [修后](screenshots/mobile-skills-after-375.png) |
| 智能体页的新增按钮右边界达到 407 像素 | `frontend/src/views/Settings/AgentManagement.vue` 的操作区、阶段筛选和复制弹窗 | 375 宽时右边界为 195，刷新与新增均可见 | [修前](screenshots/mobile-agents-before-375.png) / [修后](screenshots/mobile-agents-after-375.png) |
| 320 像素时标题挤压顶栏，前三个按钮顶部为 −14 像素 | `frontend/src/layouts/BasicLayout.vue` 和 `frontend/src/components/Layout/{HeaderActions,Breadcrumb}.vue`，窄屏保留当前页与四个带名称的操作按钮 | 四个按钮同排，顶部均为 12 像素。320、375、768、1440 四档均在顶栏内 | [修前](screenshots/mobile-header-before-320.png) / [修后](screenshots/mobile-header-final-320.png) |
| 消息中心宽 360 像素，左侧 40 像素出屏，底栏还会遮住抽屉 | `HeaderActions.vue` 的通知抽屉使用视口限宽和页面顶层挂载 | 320 像素时 x 为 0，宽为 320。在 (80, 802) 用 elementFromPoint 命中抽屉，关闭后抽屉消失 | [修前](screenshots/mobile-notice-before-320.png) / [修后](screenshots/mobile-notice-final-320.png) |

两处设置页均在 320、375、768、1440 像素下逐次比较 `document.documentElement.scrollWidth` 与 `innerWidth`，四档相等。宽度相等仍可能存在裁切，所以另检查顶栏所有按钮的矩形边界、抽屉底部命中元素和实际截图。

前端目录下执行 `node --test tests/*.test.ts`、`npm run type-check`、`npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts` 与 `npm run build`。首轮 16 项测试通过，类型检查、只读 ESLint 和构建通过。最后调整的抽屉层级另在开发服务器实测。复现时用 `npm run preview` 预览，按以上视口和路由逐项核对。

## 报告正文与失败提示（375 像素）

实测 `frontend/src/styles/mobile.scss` 将统计卡片的 `.metric-value` 统一设为 22 像素，分析意见整段也被放大。同一份 600519 报告在 [调整前](screenshots/report-integrity-mobile.png) 只能显示很少的正文，[调整后](screenshots/report-integrity-mobile-after.png) 按 16 像素排版。该样本的风险与价格内容均为留存的模型输出，仅用于界面核查。

| 文档—代码对应 | 实现 | 验收 |
|---|---|---|
| 统计数字与分析段落分离，失败提示与指标分开 | `frontend/src/views/Reports/ReportDetail.vue` 的 `.recommendation-value`、`.analysis-integrity` | 正文用独立字号，风险提示只保留一个图标，原风险说明与数值不变 |
| 详情与任务面板识别旧报告失败 | `frontend/src/utils/analysisIntegrity.ts`、`frontend/src/components/Analysis/TaskReportPanel.vue` | 用 375 像素 Chromium 打开报告并滚动到关键指标，页面宽度保持 375，无控制台错误。前端 19 项测试、类型、ESLint 与构建通过 |
