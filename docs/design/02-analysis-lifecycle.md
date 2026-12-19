# 分析排队、取消与报告发布 v1.0

## 本机实证与目标

单线程隔离服务上，移动端创建批次 `23f92c32-48fb-4cf7-bbf7-744b7b9a4a15`，两个任务均显示“分析中”。`5655168a…` 长时间处于 5%，没有事件，直到 `5e88e91a…` 完成后才开始预取。实际线程池前先标记运行，界面无法区分排队。队列取消更新 MongoDB，读接口优先用进程内存，完成写回又可能覆盖取消。旧 Worker 会用另一个队列号创建同一笔业务，完成时还试图读取没有返回的 `execution_time`。需要一次只能由一个执行者领取，取消后不可重新启动，不再发布报告，完成后不可重写成取消。

## 冻结契约与分工

1. `app/services/analysis/lifecycle.py` 负责单文档条件更新。异步函数使用现有 `get_mongo_db().analysis_tasks`，时间沿用 `now_utc`。不新增对外状态。仅 pending/queued 可由 `claim(task_id: str, run_id: str) -> bool` 认领为 processing，写 run_id、started_at、updated_at、current_step=initialization、progress=5、message。重试使用另一个任务编号；重复领取、旧执行者均不成功。`begin_save(task_id, run_id) -> bool` 只允许该运行中的执行者一次进入保存，标记 current_step=saving、progress=95、updated_at 和说明。该阶段仍为 processing。
2. `finish(task_id, run_id, *, success: bool, error: str | None = None) -> bool` 仅该运行者可落完成或失败终态，完成仅限已获保存权，失败允许保存前后，写 status、progress、message、current_step、completed_at、updated_at 及失败说明。不能直接展示底层异常。`cancel(task_id) -> bool` 仅限 pending/queued/processing/running，排除已进入 saving 者，写 cancelled、cancel_requested_at（Unix 秒，兼容旧字段）、completed_at、updated_at、message、current_step。重复取消返回 False。不存在、终态和条件冲突返回 False，存储异常抛出。权限由调用者先校验。单库互斥适用于多进程，不能承诺跨集合事务。
3. 主控集成线程池准入、保存前后的互斥、状态读取与取消通知。直接提交必须先持久化任务记录。运行中允许协作式停止，已发出的外部请求可能仍有成本。阻断后续计算、报告、结算和通知，不能把取消写成成功。先获保存权时拒绝取消，不删除已发布结果。执行者不得因丢失状态重新取得保存权。旧记录兼容，无数据迁移，回退时先等待在途任务结束。
4. 旧队列按同一个真实任务 ID 入队。只在旧记录缺失时补建等待记录，禁止覆写已存在记录。取消、确认及过期重排均需识别终态。队列只作调度和投影，MongoDB 为权威，显示层不使用过期的内存或 Redis 进度覆盖终态。前端提示等待和终态冲突，用户只能操作自己的任务，管理员沿用既有权限。
5. 通过真实开发容器、独立 MongoDB 与 Redis 测试同号竞争、取消先到、保存先到、失败收尾与不允许覆盖。浏览器用受控的真实任务复核等待取消、运行取消、结束后重开与报告下载。不得用模型或存储替身。

### 执行边界 v1.1

一个服务实例的异步准入上限与分析线程池一致。进入准入区之前保持 pending，获得名额后才竞争领取，失败者不创建 tracker、不预取、不触发模型。后台入口返回 bool 供旧 Worker 确认，直接提交由状态接口呈现实际结果。执行者将 run_id 传入工作线程，进度写入同时匹配 task_id、run_id、processing 且非 saving。取消或超时后，普通线程内已发出的外部请求不承诺远端撤销。图运行期间在正常事件循环检查持有权，丢失时取消异步图并等待收尾，阻止下一轮请求。保存前争取独占权，已取消不落报告。数据库异常不得被标为成功，成功落库后才提交完成状态，然后补充进度、结算与通知。临时结果文件写入独立于主报告的成功判断。测试包括真实任务等待、运行取消、超时和无数据失败。

### 状态显示与交互 v1.2

- GET /api/analysis/tasks/{task_id}/status 以任务持久记录为准。保留 status（processing 与 running 均表示已领取）、progress、message、current_step、stock_name、elapsed_time 秒，兼容 progress_percentage。pending 和 queued 不计算执行时长。已取得保存权时 current_step 为 saving，按钮不可取消。任务列表与单任务接口均不得让内存中旧进度覆盖保存中或终态。历史无任务记录时兼容原有归档报告。
- POST /api/analysis/tasks/{task_id}/cancel 保留所有权校验，未找到或他人 404，竞态冲突或状态不可撤销 409，服务异常 503，成功返回 success=true。单任务与批次任务卡片都能在等待或运行时确认取消。冲突后刷新，不在本地假设成功。取消只中止后续步骤，已经发出的请求可能仍计费。手动标失败同样不能覆盖已保存和终态。
- 工作线程中断或超时必须按 run_id 条件结束。已经取得保存权时完成本次保存及状态收尾再退出。持久报告写入或任务引用写入失败禁止标为完成。存量队列使用原 Mongo 任务编号，旧 Redis 独立任务补录后必须使用同一领取规则。

### 关联验证任务 v1.3

历史验证会创建专属 analysis_tasks。VerificationService.run_analysis_task 不得继续调用原无条件更新方法。验证任务以条件更新从 pending 进入 running，重复执行读取当前状态，原任务已失败后如需重跑应新建关联编号。关联分析和普通分析共用 AnalysisService.execution_slot() 返回的异步信号量，先获名额、再 lifecycle.claim(task_id, run_id)，仅默认执行器向 _execute_analysis_sync 传 run_id，外部已有调用约定维持三参。保存前必须取得 begin_save，再向 _save_analysis_result_web_style 传 run_id 关键字参数，最后 lifecycle.finish。失败使用 lifecycle.safe_failure_reason 过滤，固定的 LLM 连接超时可保留。任何取消或保存失败均不发布预测、不登记回测结算、不覆盖已取消关联任务。验证集合现有失败状态对取消显示明确原因。

### 队列执行 v1.4

独立审查指出 `qa:visibility:` 若在到期时自动删除，清理扫描根本看不到超时任务；续租和晚到确认也未绑定领取次数。将队列可见性和工作进程心跳分开管理。每次成功领取产生随机 `lease_id`，作为 Mongo 的 run_id。可见性条目只在确认、取消或成功重排时清理。重排时对比生成的领取号、到期时间和 Mongo 终态，不能复活已取消的任务。Redis 的 ready 入队、去重、占用名额、续租与确认分别原子完成，满额用户不能阻塞其它用户。旧任务只在没有 Mongo 文档时按所属用户和股票补录。处理器须校验归属并沿用 workflow_slug。

工作进程按实际布尔结果确认任务，失败与取消不广播完成，超时必须等正在保存的任务落定。处理期间按不超过可见性三分之一的间隔续租。队列端提供 `prepare_execution(task_data: dict) -> bool`、`renew_lease(task_id: str, lease_id: str) -> bool`、`ack_task(task_id, success, *, lease_id: str)`，兼容没有领取号的旧记录。执行器接口为 `execute_analysis_background(task_id, user_id, request, *, run_id=lease_id) -> bool`。失败时以真实 Mongo 状态收尾，重复提交不能覆盖已运行或终态任务。

### 中断与补偿 v1.5

- 任务的唯一编号和归属取自队列信封，参数只保存模型、工作流等分析输入。日期用模型自己的 JSON 序列化规则，出队时再做参数校验。老队列补录与取消并发时，已取消任务不得重新执行。处理器已看到终态或参数校验失败时立即归还名额，旧领取号不得归还新名额。
- 领取后只有关联验证的实际执行者可以写失败。等待名额期间中断不影响另一名执行者。在已取得保存权后应用收到停止信号，要等结果、关联、终态和结算尝试完成。进度通知异常不得阻断结算或完成通知。
- 队列丢失心跳时，有结果引用的保存任务只补终态。没有引用时再保留至少一个配置的任务超时周期和一个可见性周期（取较大值），避免把正常写入判为中断。超过宽限期，仅对同任务、同用户且已完成的持久报告补瘦身引用，无法确认报告则用原时间戳、阶段、领取号和缺失引用条件标记失败。不能再次执行原分析或凭空生成报告或结算。
- 手动终止以 MongoDB 中的归属和状态为准，保存期间禁止删除。仅补偿任务状态和索引，不回填旧决策、清理旧数据或更改用户配置。

等待和执行中若直接删除任务，Redis 中仍在排队的副本会被老任务补录流程再次创建。删除接口对本人活跃任务统一返回 409，先取消或等待结束再删除。终态删除仍按原始归属过滤。手动标记失败在 MongoDB 确认后同步归还 Redis 名额。原有按秒生成的分析号不改变，若同一股票同秒并行落库发生唯一键碰撞，仅自动生成的编号追加随机后缀后重试一次，外部明确给出的编号不得被替换。

任务中心沿用 `GET /api/analysis/user/history?status=processing`，进行中包含 pending、queued、running、processing。只对等待中、执行中显示取消和原有手动终止入口，保存中隐藏这些入口。桌面表格和手机卡片只对终态提供删除，成功或冲突后重新加载列表。

### 实机复查 v1.6

连续批次中，e2a4dd45… 在数据预取阶段取消，9f5b6195… 创建后两个任务仍在等待。证据为第二批页面 API 返回、数据库 started_at 及旧 Worker 的实际结束时刻。原预取只在 55 秒整体超时或者全部域返回后再查任务状态。工作线程调用 `run_async` 时改为把实际 refresh 工厂交给同一 `_while_owned`，每两秒检查归属，丢失则取消子协程并等待数据层解锁，不再发起后续模型调用。已提交到第三方的调用可能继续返回，不再写本次分析。无执行上下文的独立预取保留原契约。

375 像素任务中心原筛选和四张纵向统计卡把第一条记录挤到页面 1000 像素以下。移动布局收起辅助筛选，显示已选条件数量，统计在一屏内紧凑排列。每个操作仍须可触达，桌面保留筛选。当前页的数量和全局总数分别标明。

## 执行与持久化对应表

| 契约 | 生产调用点 | 真实回归 |
|---|---|---|
| 单次领取、执行与发布 | `app/services/analysis/lifecycle.py` 的 claim、begin_save、finish、cancel，`executor.py` 的 _while_owned，`prefetch.py` 预取守卫 | test_analysis_lifecycle、test_analysis_execution_ownership，含持有 Redis 锁时失去所有权、延迟完成及同秒报告冲突 |
| 用户操作与持久状态 | `app/routers/analysis.py`，`app/services/analysis/tasks.py`、`service.py`、`reports.py` | test_analysis_batch_manifest、test_report_ownership、test_analysis_status_messages |
| 关联预测验证 | `app/services/verification_service.py`，与普通任务共用执行名额与领取条件 | test_verification_lifecycle、test_verification_isolation、test_verification_auto_score |
| 队列、租约和保存中断 | `app/services/queue_service.py`、`queue/transitions.py`、`queue/helpers.py`，`app/worker/analysis_worker.py`，lifecycle.recover_interrupted_save | test_analysis_queue_transitions、test_queue_service、test_worker_task_ownership、test_queue_save_recovery |

2026-12-19 主控验收使用 Miniconda tradingagents、开发 MongoDB、Redis。初次集成发现唯一键碰撞用例未通过，核对真实索引并用新进程重跑，128 项通过。加上预取取消后在独立测试库执行如下命令。

```powershell
$env:MONGODB_DATABASE = 'tradingagents_test_1219_life08'
$env:REDIS_DB = '11'
python -m pytest tests/services/test_analysis_queue_transitions.py tests/services/test_analysis_lifecycle.py tests/services/test_queue_service.py tests/services/test_analysis_batch_manifest.py tests/services/test_verification_lifecycle.py tests/services/test_verification_service.py tests/services/test_verification_isolation.py tests/services/test_verification_default_models.py tests/services/test_verification_auto_score.py tests/routers/test_verification_api.py tests/analysis/test_analysis_service.py tests/analysis/test_analysis_status_messages.py tests/services/test_report_ownership.py tests/services/test_report_injection_snapshots.py tests/services/test_worker_task_ownership.py tests/services/test_queue_save_recovery.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_prefetch_status.py -q --disable-warnings --tb=short
# 135 passed, 37 warnings in 260.99s
python -m pytest tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_prefetch_status.py tests/services/test_report_prefetch_visibility.py tests/services/test_reports_service.py -q --disable-warnings --tb=short
# 19 passed, 11 warnings in 142.10s
ruff check app tests scripts
lint-imports
# All checks passed! / Contracts: 4 kept, 0 broken.
```

两组用例有交集，不能相加计数。回退前先暂停接单并等待执行和保存中的任务完成，成套回退 Web、Worker 和前端。既有终态及报告保留，不重排取消任务，不删除库或重写旧编号。执行中的第三方请求可能继续计费。

## 浏览器与数据库联合验收

| 实现 | 实际动作与观察 |
|---|---|
| `frontend/src/api/analysis.ts`、`views/Analysis/TaskDetail.vue` | 开发隔离账号从批量页提交两只股票。批次 f800a6dd… 在 [手机执行中](../research/screenshots/batch-launch-go-cancel-mobile-running.png) 取消，进入 [取消终态](../research/screenshots/batch-launch-go-cancel-mobile-cancelled.png)。74ddfba0… 在 [桌面模型请求已开始](../research/screenshots/batch-launch-go-cancel-inference-stage.png) 后取消，[终态页](../research/screenshots/batch-launch-go-cancel-inference-cancelled.png) 重载一致。每批分别取消等待和执行中任务，均返回 200。|
| `frontend/src/views/Tasks/TaskCenter.vue` | 连续两批 00e07642… 和 bcb09c69…。[桌面 1440×930](../research/screenshots/batch-launch-go-center-desk-top.png) 第一行顶边 572px，[手机 375×812](../research/screenshots/batch-launch-go-center-mobile-top.png) 第一卡顶边 500px，页宽与视口相等。展开筛选、填代码、重置，计数 0→1→0。点再想想无请求，确认两次各发一次取消，活动任务不可删除，终态可删除。 |
| `frontend/src/views/Analysis/BatchDetail.vue` | [手机批次详情](../research/screenshots/batch-launch-go-center-mobile-batch.png) 显示已取消 2、等待与执行均为 0、全部任务已取消，等待项无耗时，下载不可用。 |

第二批第一项 UTC 06:40:34.922 创建，06:40:34.926 领取，间隔 4ms。对照前一版等待到预取整体超时，本轮在前批取消后约 15 秒再次提交时名额已经可用。此观察不能推断释放精确耗时。任务中心四条记录分别由两条执行中和两条等待中转为取消，数据库逐条确认无结果、模型事件、报告或结算，等待者无 started_at。另行在已发出推理请求后取消的任务 689f8e17… 保留既有模型事件，未生成报告与结算。

前端目录实跑 `node --test tests/*.test.ts`（69 passed）、`npm run type-check`、`npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts`、`npm run build`（built in 17.70s）。四组浏览器动作均无页面异常。

## v1.7 任务存储边界与连接关闭码

全仓回归发现 `app/services/analysis/lifecycle.py` 自行获取 MongoDB 句柄，违反 `tests/lint/test_data_access_conventions.py`。沿用已有 chat 和 screening_runs 的无连接状态仓储。由 `app/data/core/interface.py` 暴露 analysis_tasks，`app/data/storage/mongo/repositories/analysis_tasks_repo.py` 封装 claim、end_active、begin_save、finish、completed_report 和 resolve_save 等条件更新与持久化查询。状态和值由服务给出，仓储拥有租约、run_id、阶段、更新时间和报告归属条件。不新增数据库白名单，不引入先读再写竞争。旧服务入口和返回值、命令、队列重试、取消及恢复流程不变。无需数据迁移，回退可恢复原服务和入口。

另一个旧用例只注入了模拟行情库，实际任务查询仍走未初始化的应用数据库，返回 1011。验证采用应用本身的 WebSocket 路由和真实测试库，在同一事件循环建立连接，用测试账户核对不存在的任务先同意握手再以 4404 关闭，不吞掉服务不可用时的 1011。不得通过改状态码预期或扩大可见范围使测试通过。

| v1.7 契约 | 代码入口 | 主控复测 |
|---|---|---|
| 原子流转和保存恢复 | `app/services/analysis/lifecycle.py` 负责提示、时间和恢复决策，`app/data/core/interface.py` 装配，`app/data/storage/mongo/repositories/analysis_tasks_repo.py` 的 AnalysisTasksRepo 持有原子条件，并从操作类型确定目标状态与步骤，避免重复传入互相冲突的状态 | `test_analysis_lifecycle.py`、`test_analysis_queue_transitions.py`、`test_queue_save_recovery.py`、`test_queue_service.py` |
| 真实进度握手 | `app/routers/analysis.py` 的 websocket_task_progress，`tests/security/test_pr3_auth_details.py` 的 TestWebSocketAuthCodes 使用应用路由、测试库和临时用户，同一 TestClient 生命周期内运行并清理 | 缺少或无效认证在握手前关闭，正常用户请求不存在的任务在握手后返回 4404，日志使用指纹。4 项通过 |

`python -m pytest tests/lint/test_data_access_conventions.py tests/security/test_pr3_auth_details.py tests/services/test_analysis_lifecycle.py tests/services/test_queue_save_recovery.py tests/services/test_analysis_queue_transitions.py tests/services/test_queue_service.py tests/features/test_analysis_tasks.py tests/services/test_verification_isolation.py -q` 两轮各 56 项通过，最后一次 27 条警告、93.14 秒。Ruff 通过，lint-imports 四份契约通过。未修改测试白名单。
