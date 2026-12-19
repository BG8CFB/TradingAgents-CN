# 有效设置与预留市场

## 事实与边界

按 [任务目标](../任务目标.md) 方向一，本轮只采集 A 股；港美保留枚举、适配器、仓储、已有库只读、扩展配置及接口。当前 `app/core/config.py` 中 HK_UNIFIED_ENABLED 和 US_UNIFIED_ENABLED 默认关闭。旧实现仅暂停 `app/worker/scheduler_setup.py` 的辅助任务，另一套引擎从港美时间表注册定时任务，巡检也可能触发同步。本次不打开任何外部采集开关，也不清空或改写已有行情。

设置方面，`app/services/config_provider.py` 向 API 返回含 config、version 和 cached_at 的对象，但启动、队列和批量分析曾尝试直接在外层读取业务字段，导致默认值盖住实际配置。十个历史数据源间隔与缓存控件已无实际消费者。

## 统一规则和顺序

1. 保留配置和接口的既有包裹结构。真实消费者取得扁平配置，优先级与缓存行为保持一致，清理没有消费路径的开关和无用转发。新库不再添加退役字段，旧库不迁移，设置页保存不回传退役字段。
2. 复用已有两个市场级开关，默认仅 CN。注册能力与是否允许采集分开。关闭的市场不跑自动注册的同步、巡检补偿或后台采集。显式触发和自动补数不发外部请求，返回可识别的未启用原因，旧行情只读仍可用。保留既有港美扩展代码和语义。本次只验证默认关闭与内存配置决定的任务清单，禁止外部港美请求。
3. 自动调度、巡检、手动入口和前端状态均验证，不修改生产环境。回退按逻辑提交撤回，无数据库迁移。撤回调度修复后旧 cron 会恢复，停用时应保持已有两级开关的有效性。

## 文档—代码对应表

| 范围 | 文件与入口 | 验收 |
|---|---|---|
| 注册与巡检 | `app/data/scheduler/engine.py`、`freshness_patrol.py` 和市场设置 | 真实 APScheduler 仅检查登记清单、运行条件，独立 MongoDB 核对未触发港美同步 |
| 触发与反馈 | `app/data/core/refresh_service.py`、`app/data/sync/`、`app/routers/{hk,us}/` 消费同一判定 | 关闭时无上游访问、已有库仍可读、A 股不变 |
| 生效范围 | `app/services/config_provider.py`、`app/main.py`、`app/worker/analysis_worker.py`、`app/services/analysis/tasks.py` | 测试库实际保存与回读、缓存失效、工作线程及批量默认模型 |
| 设置入口 | `frontend/src/components/Settings/SystemConfigTab.vue`、`app/services/config/system_service.py` | Vue 类型、构建及 1440/375 浏览器核对 |

主控执行 `python -m pytest tests/data tests/services tests/routers -m "not ai"` 相关集合以及整仓回归，检查 Ruff、导入契约、前端 Node 测试、类型和构建。

### 同步触发与只读边界

2026-12-20 核对 `rg -n 'SYNC_START|sync_trigger_callback' app tests`，没有生产回调注册或事件消费逻辑，写开始事件后即返回成功会留下未执行的任务。移除未用的构造回调，`DataInterface.trigger_sync` 保留成功时返回字符串标识的约定，新增仅关键字 `with_status=True` 供三市场路由读取实际状态。未启用的市场拒绝调度，不访问上游、不入队。引擎缺席或派发失败时记录 `SYNC_SKIPPED` 与原因，简单调用抛 RuntimeError，状态调用返回 failed，业务响应码 503，界面允许稍后重试。既有域任务已运行时复用标识。域刷新和底层派发也检查市场开关，显式刷新返回 skipped 及 market_disabled，查询既有资料不受影响。只读上下文禁止缺失补数和过期通知入队，历史查询仍不发送实时通知。通过 `tests/data/test_data_interface.py` 和 `tests/routers/test_sync_market_routes.py` 的独立库、真实 Redis 或进程锁和权限路径核对。

### 设置保存与消费验收

系统设置页退役 18 个没有消费方的控件和隐藏的供应商默认值。新库不再初始化十项 ta_ 间隔及开关、enable_cache 和 cache_ttl，盘点采用后端全仓按字段名查调用及运行时回读，旧库其他字段通过合并写保留。敏感项和环境覆盖项只读，只提交用户实际修改的字段。队列租约、心跳、执行超时分别管理，部署使用的 DEFAULT_USER_CONCURRENT_LIMIT、GLOBAL_CONCURRENT_LIMIT 和 QUEUE_VISIBILITY_TIMEOUT 在原设置对应键缺少环境覆盖时生效。问答及研判开关也经配置服务按布尔值读取。

| 契约 | 对应实现 | 实测 |
|---|---|---|
| 有效设置与元数据同源，ENV 白名单含 20 个业务项 | `ConfigProvider.get_runtime_settings`、`get_system_settings_meta`、`app/services/{chat/chat_service,screening/insight_service}.py` | 原有不含开关的配置仍尊重显式关闭，未设置的未知环境项不进入响应 |
| 用户并发、全局并发和租约分别回退 | `AnalysisWorker._configure_queue`、`app/services/queue_service.py` | 全仓源码字符串检查失败后改以同一真实 Worker、Redis 实测。部署覆盖 4、19、370 曾读成默认值，修后与空配置、DB 覆盖 2、9、720 均逐项核对。配置异常不影响其他项 |
| 直接批次与 Redis 子任务 | `app/services/analysis/tasks.py`、`tests/services/test_runtime_settings.py` | 显式单角色保留，另一角色从设置补齐。验证用例从共享库迁到真实隔离库，逐项断言解析与落库的具体模型 |
| 表单与提交 | `frontend/src/utils/runtimeSettings.ts`、`SystemConfigTab.vue`、`frontend/tests/runtimeSettings.test.ts` | 在专属库，1440 单改租约 300→301，[375 单改心跳](../research/screenshots/process-rt-mobile.png) 30→31。每次 PUT 只含一个字段，二者均 200，重开读回且保存按钮禁用，控制台错误 0 |

主控重复两轮 `python -m pytest tests/services/test_runtime_settings.py tests/services/test_system_config_save.py tests/services/test_config_service.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_batch_manifest.py tests/services/test_insight_service.py tests/services/chat/test_chat_service.py tests/routers/test_chat_api.py tests/services/test_verification_default_models.py tests/lint/test_env_access_conventions.py tests/security/test_review_fixes_v3.py tests/models/test_models_analysis.py -m "not ai"`，每轮 131 项通过。前端首次并行改动期间出现模块尚未生成和解包类型错误，修正后 160 项通过，类型、ESLint、生产构建通过。恢复本提交前的代码会重新暴露退役项，不需修改用户数据库。

### 三市场入口与触发验收

原先港美两个目录的 data.py 及 sync.py 各只有 7 行差异，A 股还独立维护同构的同步、配置和质量接口。保留三市场注册文件及原有 URL，通用逻辑归入 `app/routers/market_data.py`、`market_sync.py`，CN 专用库存、补缺和强刷参数保留。旧调度器无实例时写开始事件的反例已先复现。三市场域触发共用同一个数据门面。确认运行中时返回 already_running，既未启动也没有排队时记录原因，绝不捏造任务标识。旧上层回调没有生产注册方，移除。默认关闭市场的强刷与管理接口返回业务码 400，已有资料仍可读取。单域质量检查覆盖全部历史记录，全域巡检沿用近 30 日范围。应用层日志不展示底层原始错误。

| 边界 | 实现 | 实测 |
|---|---|---|
| 开关与调度 | `is_market_sync_enabled`、`SchedulerEngine`、`freshness_patrol`、`refresh_consumer`、`app/services/scheduler_service.py` 和 `app/routers/scheduler.py` | 暂停态 APScheduler 四组合，旧任务恢复与手动触发、已关闭市场消息保留，CN 和维护任务不受影响 |
| 只读和二次保护 | `Reader.get_data`、`DataRefreshService.refresh`、`FallbackRouter.fetch`、`BaseSyncJob.execute` | 真实过期数据只读不入队，关闭市场缺失、强制补数与直接调度均无上游请求 |
| 三市场 HTTP | `market_data.register_market_data_routes`、`register_quality_routes`、`market_sync.register_sync_routes`、`MetadataRepo` | 子任务核对 40 条 URL、操作名和鉴权依赖，主控复跑真实权限、失败映射、持锁、运行中防重、优先级、单域全量与全域抽查 |

主控运行 `python -m pytest tests/data/test_disabled_market_jobs.py tests/data/test_database_reads_only.py tests/data/test_data_interface.py::TestDataInterfaceSync tests/data/test_scheduler_engine.py tests/data/test_freshness_patrol.py tests/data/test_market_overview_readonly.py tests/routers/test_sync_market_routes.py tests/security/test_router_auth.py tests/lint/test_router_conventions.py tests/data/test_sync_event_pagination.py tests/data/test_quality_check.py tests/routers/test_cn_corporate_actions.py tests/routers/test_cn_sync_history_days.py tests/routers/test_cn_daily_gaps.py -m "not ai"` 共 181 项通过。Ruff 和四条导入约束通过。消息保留测试使用项目原生进程内队列，未消费用户 Redis 中的排队任务。历史优先级顶层 sources 可回显，实际执行时旧格式的优先级兼容另验。

### 调度单一入口和星期边界

`SchedulerEngine.load_schedule` 按市场和域唯一登记。港美沿用总开关、市场时区和 YAML，显式的子开关、用户 Cron 在原域任务上生效，Cron 覆盖沿用项目时区。只保留 `hk_basic_info`、`us_basic_info`、`hk_daily_quotes`、`us_daily_quotes`，去掉重复的四个 `*_sync` ID 和三份旧服务。管理操作若仍使用旧 ID，应换成对应域 ID。停用市场不会登记或恢复任务，也不能经依赖递归启动采集。独立的状态检查只读本地统计、行情日和来源健康，不探测上游。

| 约束 | 依据及落地 | 实测 |
|---|---|---|
| 五字段配置的星期 | [crontab(5) 时间字段表](https://man7.org/linux/man-pages/man5/crontab.5.html) 中 0、7 为周日，[APScheduler 3.x CronTrigger.from_crontab](https://apscheduler.readthedocs.io/en/3.x/modules/triggers/cron.html) 的数字星期从周一 0 开始。`app/data/scheduler/cron.py` 先把数字、名称、范围和步长转为去重的星期名。由调度引擎和 `app/worker/scheduler_setup.py` 共用 | 3.11.2 实测周五 23 时后的 A 股任务从 2026-01-03 周六纠正至 01-05 周一 16:15。三市场均核对 1 月和 7 月，不改变交易日历过滤 |
| 市场本地日 | `app/data/core/market.py` 默认交易日及最近交易日按交易所时区取日期，显式日期保持原值 | 独立库写入三个市场相邻三天日历，旧实现纽约跨日用例失败。修正后均通过，无港美外部请求 |
| 并发与状态 | `app/data/scheduler/engine.py`、`tests/data/test_disabled_market_jobs.py` 与 `test_scheduler_distributed_lock.py` | 以 Redis 实锁和应用的日线、复权任务替换固定成功的记录器。验证同域拦截、跨域放行到休市检查、同名不同市场锁并存、停用市场无执行事件 |

主控在独立开发库完成 308 项调度相关检查，补市场日期后执行 `python -m pytest tests/data/test_disabled_market_jobs.py tests/data/test_scheduler_distributed_lock.py tests/data/test_sync_checkpoint_fix.py tests/data/test_freshness_patrol.py tests/data/test_scheduler_engine.py tests/data/test_scheduler_schedule_phases.py tests/data/test_sync_job_integrity.py tests/data/test_scheduler_compute_job.py -m "not ai"` 共 133 项通过，范围有重叠。Ruff 和四项导入契约通过。未改 YAML、市场总开关或生产数据。若自行按旧 APScheduler 数字语义配置过星期，更新前宜改用星期名。回退本提交会恢复旧触发偏差。

### 数据源优先级的读写一致性

先前管理页逐域读取顶层 `sources`，而执行只识别 `value.sources`。现在 `app/routers/market_data.py` 通过 `DataInterface.get_source_config` 一次取本市场能力域。`MetadataRepo.get_priority_configs` 只选同市场、同域且键为 default、缺省或 null 的记录。优先显式 default，再按 UTC 更新时间和文档标识排序。保留 ISO 时间的微秒精度，不把不同时间折算到同一毫秒。无需迁移旧数据。

`app/data/core/registry/priority.py` 由页面和回退路由共用。嵌套来源优先，保存空列表恢复 YAML，不能复活旧顶层值。保存时清该域缓存。管理页强制读库并回填 30 秒进程缓存。数据库异常对页面返回失败，执行端仅本次使用默认顺序，不缓存失败。不同进程的旧缓存最迟在自然到期后更新。已移除测试内存集合专用的计数分支，统计仍按 MongoDB 元数据估算。

`tests/routers/test_sync_market_routes.py` 的实库回归先失败 5 项，另复现毫秒内两条 ISO 时间排序错误。测试专用索引的访问计数显示，在本次能力表下 CN 24、HK 11、US 10 个域各用一次查询，紧接着逐域取优先级没有增加查询。数量仅为本次样本，停用来源后可变。主控运行 `python -m pytest tests/data/test_disabled_market_jobs.py tests/data/test_database_reads_only.py tests/data/test_data_interface.py tests/data/test_scheduler_engine.py tests/data/test_freshness_patrol.py tests/data/test_market_overview_readonly.py tests/routers/test_sync_market_routes.py tests/security/test_router_auth.py tests/lint/test_router_conventions.py tests/data/test_sync_event_pagination.py tests/data/test_quality_check.py tests/routers/test_cn_corporate_actions.py tests/routers/test_cn_sync_history_days.py tests/routers/test_cn_daily_gaps.py tests/data/test_consumer_read_boundaries.py tests/data/test_scheduler_distributed_lock.py tests/data/test_scheduler_compute_job.py tests/data/test_sync_job_integrity.py -m "not ai"`，243 项通过，包括 000001 强制刷新入口的返回契约。该断言只验证刷新请求与返回类型，不保证外部数据完整。Ruff 和四项导入契约通过。回退还原配置读路径即可，风险是旧版页面和执行顺序再次不一致。

### 美股盘前盘后仅保留历史读取

旧模块无条件返回空值，未连接到实际获取逻辑。移除 Finnhub 空实现、导出符号、美股手动任务、来源能力与默认优先级，保留 `DataInterface.read`、`PrePostMarketRepo`、集合、索引和时点过滤。数据域由本地能力决定，不推断供应商产品范围。缺配置测试使用独立 MongoDB 和进程内临时空白配置，执行真正的参数检查。没有调用港美上游。

`tests/data/test_manual_sync_domains.py` 在两天的记录上验证截止日与同步禁用。修前读数正确但手动列表仍列出未实现域。修后主控运行 `python -m pytest tests/data/test_manual_sync_domains.py tests/data/test_pr5_hk_us_sources.py tests/data/test_capability_registry.py tests/data/test_disabled_market_jobs.py tests/data/test_core_utils.py tests/data/test_repo_base.py tests/routers/test_sync_market_routes.py tests/data/test_scheduler_engine.py -m "not ai"` 共 391 项通过，没有原占位跳过。Ruff 和导入契约通过。回退若恢复按钮会再次出现无效任务，恢复采集须另有可验证的适配器。

### 模型选择与执行快照

单股页此前在显示一个模型的同时报空，批量页首屏重复获取推荐，两页还请求了已从表单移除的 MCP 选项。验证任务指定单个角色时另一角色留空。新用户在 403 的管理员配置接口上无法得到模型清单。

| 验证边界 | 实现与结果 |
| --- | --- |
| 普通用户只读 | `app/routers/model_capabilities.py` 的 `GET /api/model-capabilities/options` 只返回两组名称、展示名、厂家、能力等级和有效默认。管理员列表仍然 403。空配置返回两组空列表与 null，兼容推荐接口返回 400，厂家查询故障 503，带斜杠的聚合模型名可查询。选项是启用配置，外部认证和联网状态须在真实执行时判断。 |
| 决策与执行 | `app/services/model_capability_service.py`、`app/llm/providers.py`、`app/services/analysis/{tasks,executor,providers,lifecycle}.py` 和 `app/services/verification_service.py` 按角色保留显式选择，其余依次按有效设置、适用对话模型优先级、合格环境配置补齐。创建时固化实际名称。无可用配置及缺少凭据在预取前单独报错。已指定的模型退役不能改用另一厂家，远端认证错误也不按本地缺配跳过。问答和筛选研判只取所需分析师。 |
| 页面 | `frontend/src/components/{ModelConfig,RoleModelSelect}.vue` 共用目录与选择器。[单股改前](../research/screenshots/process-role-before-desktop-single.png) → [改后](../research/screenshots/process-role-after-desktop-single.png)，[批量改前](../research/screenshots/process-role-before-mobile-batch.png) → [改后](../research/screenshots/process-role-after-mobile-batch.png)。两种视口各页首次只请求一次选项，8 次指定后恢复自动均未改变另一角色。临时库停用唯一模型时[两项禁用并提示重试](../research/screenshots/process-role-empty-mobile-single.png)，两端各页重试均返回真实空列表。 |
| 设置 | `SystemConfigTab.vue` 在自动与指定之间切换，每次只写对应角色一项，刷新回读一致。独立试改租约 300 → 301 和心跳 30 → 31 都没有提交模型名，验证结束清理专用配置。 |

主控在隔离库运行 `python -m pytest tests/services/test_runtime_settings.py tests/services/test_system_config_save.py tests/services/test_config_service.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_batch_manifest.py tests/services/test_insight_service.py tests/services/chat/test_chat_service.py tests/routers/test_chat_api.py tests/services/test_verification_default_models.py tests/lint/test_env_access_conventions.py tests/security/test_review_fixes_v3.py tests/models/test_models_analysis.py tests/services/test_analysis_lifecycle.py tests/llm/test_provider_protocol.py tests/llm/test_limits.py tests/integration/test_task_parameters_persist.py tests/engine/test_engine_default_config.py tests/engine/test_orchestrator_pipeline.py tests/engine/test_engine_signal_processing.py tests/analysis/test_analysis_service.py tests/lint/test_data_access_conventions.py tests/services/test_verification_workflow_selection.py tests/lint/test_router_conventions.py tests/routers/test_workflows_api.py -m "not ai"`，346 通过、2 项真实模型用例另验。前端 Node 160 通过，类型检查、ESLint、生产构建、Ruff 和 4 条导入契约通过。涉及共享客户端工厂，退回本提交需前后端一起退回。未改历史任务、供应商凭据和生产环境。

#### 省略 parameters 的两种快照

存在默认模型时，旧测试把正常冻结的两个名称当成异常。实配本机模型运行原 `tests/integration/test_task_parameters_persist.py` 得到 1 失败、3 通过。改为使用 `threaded_mongo_db`，空库空环境继续断言严格空字典，分别启用两个角色时只允许这两个实际名称。两种情况下数据库、内存任务和详情响应必须相同，原请求仍未指定 parameters。移除每例重建整套应用连接的重复夹具。主控在设有本机模型的进程重跑 `python -m pytest tests/integration/test_task_parameters_persist.py tests/services/test_verification_default_models.py tests/lint/test_data_access_conventions.py tests/services/test_runtime_settings.py`，30 项通过。Ruff 和 4 条导入约束通过，不改运行代码。

### 模型重试次数与流式中断

[OpenAI 1.109.1](https://github.com/openai/openai-python/blob/v1.109.1/README.md#retries) 与 [Anthropic 0.102.0](https://github.com/anthropics/anthropic-sdk-python/blob/v0.102.0/README.md#retries) 均有 SDK 内置重试。对未监听的本机独占端口计数，旧实现设 0/1/3 次重试会尝试 3/6/12 次建连。两个聊天协议客户端现显式关闭内层重试。一个逻辑请求允许首次发送加配置的重试次数，保留 0。按 `runner.open_stream` 首次迭代的结果确定能否重试，开始输出后的中断或用户取消直接上抛，避免重复文字与工具副作用。工作流节点、备用模型、工具后的下一轮请求与向量服务有各自边界。

| 契约 | 实现与验证 |
|---|---|
| 双协议每次请求只发一次 | `app/llm/protocols/{openai,anthropic}_client.py`。按独占回环端口统计实际 TCP 请求，0/1 次重试对应 1/2 次连接。 |
| 普通流、收尾流、取消 | `app/llm/runner.py`、`app/llm/retry.py`。在真实模型输出到达后向已关闭的写端发送首段内容，确认异常向上返回且没有再次发送。 |
| 透传配置 | `app/engine/orchestrator/agents.py`、`app/llm/compact/auto_compactor.py`、`app/llm/orchestration/subagent.py`、`app/services/screening/insight_service.py`、`app/services/config/system_service.py`。未指定时保留各调用入口原有默认次数。 |
| 主控复验 | `python -m pytest tests/llm tests/services/test_config_service.py tests/services/test_insight_service.py tests/services/test_insight_service_ai.py -m 'not ai' -q` 得 240 通过、2 个需模型的压缩测试跳过、18 未选。在隔离库与本地真实模型下另跑 `python -m pytest tests/llm/test_client_retries.py tests/llm/test_compact.py -q`，含上述两项共 25 通过。 |
