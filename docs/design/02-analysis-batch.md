# 批量提交与详情 v1.0

## 问题和证据

2026-12-19 在隔离库用 300750、000001 和快速流程副本实际操作。批次 b8116a27-105f-499a-9df9-116ce04b0b64 提交返回 200，响应含两个子任务。点「前往批次详情」得到 404，重试同样没有批次。对照 `app/routers/analysis.py` 的提交路径和 `app/services/queue_service.py` 的 `get_batch`，前者只创建单任务并返回即时生成的编号，后者只读取旧队列的 Redis hash 和 set。二者不共享批次记录。文案中固定的 3 路并行也与可配置的线程池不符。目标是提交后立刻可查、刷新后仍可查，保留归属约束和原顺序。

## 冻结契约

- POST /api/analysis/batch 仍由服务层创建原有单任务，沿用已有并发执行、工作流与每股独立参数。最多 10 个，参数有错时不发任务。由登录上下文提供唯一用户身份，客户端不能指定所有者。所有子任务在启动前持久化 `batch_id`，保留任务和股票的原始顺序。
- 在已有集合 `analysis_batches` 写入提交清单，以批次号作字符串 `_id`，记录 `batch_id/user_id/title/description/created_at/task_ids`。不得重复向 Redis 投递。持久化完成后才启动实际分析和返回成功。若创建中断，将本批已创建且未启动的任务置为失败并保留原因，不能留下永久待处理或删除历史数据。
- GET /api/analysis/batches/{batch_id} 优先取该用户的清单，返回原对象形状 `id/user/submitted/created_at/tasks/status`，`created_at` 为 Unix 秒，`tasks` 是有序任务号数组。可附加标题和说明，任务进度由每个任务状态接口提供。兼容原 Redis 记录，缺失、无归属和非本人均返回 404。旧直提路径根本没有存过的编号不可猜测重建。清单不存模型输出或访问凭据。
- 详情页以真实任务状态计数，区分排队、执行、完成、失败和取消，未知状态保留重试。不要把某个线程池默认值写成实时承诺。新增字段兼容旧读取，撤回本次代码不会删除历史。无需迁移既有记录。

## 验收

真实 MongoDB 与 Redis 覆盖持久化顺序、工作流继承、所有者和未知批次、历史队列兼容，禁止用模拟任务执行器替代。再从浏览器提交两只股票并查看详情，核对队列、执行、终态与刷新，记录响应和截图。

### 异常与历史入口 v1.1

已有详情页把所有终态都画成绿色成功，`processing` 未计数，轮询期间的请求异常没有捕获。兼容 `processing/running`、`cancelled/canceled`，用失败或取消状态区分全成功与部分完成。切换批次后旧请求不能回填或恢复轮询。清单读取失败且没有旧队列可用时返回 503。读取正常清单不要求 Redis 队列在线。失败原因给用户固定提示，保留内部异常到服务日志。原始提交标题和备注只供本人查看。提交成功后显示真实数量与批次号，明确后台处理取决于服务并发配置。

### 手机布局与真实加载 v1.2

375 宽度中，标题栏纵向布局仍以 260px 作为主轴基础高度，造成近 200px 的空白。切换为按内容定高。详情接口已返回清单而子任务仍在请求时，页面出现 0/0，改为加载提示；轮询继续保留旧数据。优先显示可读步骤名或中文消息，只有内部阶段标识时回退到状态提示。耗时确认前不占位。验证提交后的进入、重载、定时轮询、下载与详情跳转。

## 主控复核与对应关系

- `app/services/analysis/tasks.py` 的 `create_direct_batch`、`fail_unstarted_batch_tasks` 和 `get_batch_manifest` 负责有序持久化、补偿和所有权过滤。`app/routers/analysis.py` 在取得清单后启动后台任务，历史入口兼容 Redis。`frontend/src/views/Analysis/BatchAnalysis.vue` 与 `BatchDetail.vue` 负责跳转、加载、刷新、按任务计数和导出。
- 旧入口真实提交两只股票返回 200，清单读取 404。新入口在 375px 视口用 `check-rapid-1219` 选择市场分析节点，新批次 `23f92c32-48fb-4cf7-bbf7-744b7b9a4a15` 提交、详情、刷新均为 200。先结束的 000001 记录 45 条事件，300750 有 41 条，两个页面始终按提交顺序 300750、000001 排列，最终 2/2。
- 1440、375 两端均无横向溢出或浏览器错误。桌面单份下载和全部下载的 300750 正文均为 12,379 个字符，另一份 000001 为 10,581 个字符，核对了 Markdown 标题、股票代码、正文和查看详情的任务号。这里验收任务和交付路径，报告内容按方向三单独评估。
- 证据见[旧手机布局](../research/screenshots/batch-replay-now-mobile.png)、[调整后的手机布局](../research/screenshots/batch-replay-live-mobile.png)、[桌面执行中](../research/screenshots/batch-replay-live.png)、[手机终态](../research/screenshots/batch-replay-done-mobile.png)、[桌面终态](../research/screenshots/batch-replay-done-downloads.png)。
- `python -m pytest tests/services/test_analysis_batch_manifest.py tests/services/test_analysis_lifecycle.py -q` 实际 12 passed，其中 4 项清单回归均使用真实 MongoDB 和 Redis。前端 `node --test tests/*.test.ts` 69 项通过，`npm run type-check`、只读 ESLint 和 `npm run build` 均通过。
- 观察到线程池只有一个名额时，等待者在进度 5% 已显示分析中。该问题由[任务生命周期](02-analysis-lifecycle.md)负责，不能凭卡片完成状态判定已解决。退回旧版代码不会删除新清单，旧版入口无法展示新清单。
