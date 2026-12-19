# P9 废弃实现清理与回退 v1.0

## 清理前的依据和范围

用户要求按 [任务书](../任务目标.md) 清理旧实现。Windows 续作从 `82f2d2fb` 到 `f298d514`，`git diff --numstat --no-renames` 的新增/删除行数为后端 17798/5251，前端源码 13018/2754，测试 30401/734，文档 2534/41，另有 152 个截图文件。新增功能不能同时保留两套实现。先处理无入口和重复功能，再收敛仍在运行的兼容链。只用 Git 跟踪的源码统计，构建产物和数据不在清理范围。

## 裁定与分工

1. 主控按 `git ls-files`、Python 静态导入图与 `git grep` 核对入口、注册表、任务装配、插件、脚本、文档与测试。前端独立查路由、懒加载、自动组件注册和 npm 脚本。再按运行路径交叉核对，不能依据单次全文搜索认定死代码。
2. 首批可退役项为数据层外的旧三源限流器、分析服务空转发模块和旧模型厂商初始化脚本。前两者均无生产导入。限流已在回退路由中统一调度，分析服务直接使用包入口。旧脚本依赖不存在的 `init_db`，其清空并重新插入厂商的逻辑不再需要，禁止执行该脚本。已有配置走管理服务。
3. 删除纯旧实现的专属测试前先核对替代路径的真实覆盖。任何仍被使用的业务断言要迁移。独立 CLI、动态工厂、迁移工具、历史快照读取、有外部调用的契约均按实际使用判断。压缩重复兼容逻辑时保留旧数据可读性，不为减行数改字段语义、删异常处理或折叠代码。
4. 每批主控复查差异和工作区，执行对应 pytest、Ruff、`lint-imports` 或前端单测、类型、ESLint、构建、浏览器。按职责单独提交。变更仅触及仓库代码和文档。已跟踪原件可从各提交父版本逐文件取回；对同名后续改动按补丁反向合入，保留用户现场。旧 Python 导入方需迁至 `app.services.analysis`。不改运行库、账户或生产配置。

## 文档与代码对应表

| 范围 | 现行实现与验收 |
|---|---|
| 三源限流 | `app/data/processor/fallback_router.py` 的 `FallbackRouter`、`rate_limiter.py` 的 `RateLimiter`，核对分桶和并发扣减 |
| 分析入口 | `app/services/analysis/__init__.py` 暴露 `get_analysis_service` 和 `AnalysisService`，检查任务查询、报告和工作流提交 |
| 厂商管理 | `app/services/config/llm_service.py` 的 `get_llm_providers` 与写入路径，检查服务与接口测试 |
| 前端入口 | `Dashboard/index.vue` 局部引用 `MarketSelector`。去掉全局重复注册、无人使用的旧跨市场搜索和 `types/config.ts` 空转导，删除筛选页恒假分支和从未走到请求体的技术形态状态。只清理无消费的 API 包装，不动服务端契约，不影响现有筛选条件、有效接口与自动导入。 |
| 真实测试 | 用 `tests/conftest.py::real_app_redis` 和每用例独立的 Docker MongoDB 取代 `tests/test_infra.py` 内存替身。使用本次创建的独有前缀，只清理本次测试创建的键和临时库。区分原生内存降级路径和 Redis 路径，后者核对实际 Redis 计数。保留既有行为断言和测试类型。 |
| 进度与统计 | 用绑定任务的事件及生命周期进度替代根据全局日志关键字猜任务。用量页按所选筛选条件一次请求取汇总与分组，禁止用无过滤重复查询覆盖图表。保留原有后端查询协议。 |
| 用量口径 | `/api/usage-statistics` 的明细、统计、每日费用统一为普通用户本人，管理员全量。保留 days 滚动时间窗，statistics 允许可选 ISO end_date 对齐明细，按上海日历日归组。时间无效返回 4xx，读取失败交路由报告。币种独立展示，历史总额仅兼容读取。合并重复分组代码，不改现存账目。 |
| 协议用量 | `Usage.input_tokens` 统一代表包含缓存的输入。Anthropic Messages 按未缓存输入、读缓存、写缓存求和（[消息用量定义](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)），OpenAI 按已含缓存的 prompt_tokens 读取（[缓存说明](https://developers.openai.com/api/docs/guides/prompt-caching/)）。同步生成与流式回调共用各协议的转换。保留原账，逐笔检测不可能的缓存占比，汇总中明确无法计算。费用取本地定价估算，未配置定价时的历史零值不能证明免费。 |
| 统计入口 | `/reports/token` 和管理员 `/settings/usage` 共用一份视图。保留后者 7 天默认值、明细任务号精确查询与只在管理员设置可见的 90 天清理确认，前者默认 30 天。任务归组最多列最近 200，超限不得当作精确总量；缓存读占比须有明确分母。界面只验取消，不删除用户或验收库数据。清理的时间条件只用自建独立测试库核对，兼容 ISO 与 BSON 日期，保留无法判断的记录，失败显式报告。 |
| 任务结果 | `GET /api/analysis/tasks/{id}/result` 保留响应结构和已归属的历史正文，优先已归档报告，其次同归属任务结果。禁止从仅同标的同日的目录猜测报告。旧状态报告还原方式收敛至 `ReportsMixin._extract_reports_from_state`，去掉固定假日期、无效二次解析和原始决策日志。 |
| 工作台 | 今日任务与任务列表均按本人、创建时间的上海自然日查询，可按市场筛选。完成率分母为已完成和失败，暂无结果留空，不按历史分析日或报告创建日替代。旧任务保留可读。 |

### 实测补充与契约冻结

- 默认 20 个 Redis 连接，100 并发、分钟上限 10，主控与复核人均复现 `Too many connections` 80 次、实际 20 次通过。旧计数器把每次失败直接写入另一套本地额度，外层故障计数看不到异常。保留未启动时进程内限流，以及真实连接连续故障前两次退避、第三次切内存、定期探测的现有约定。**池满只退避，不启用另一套额度**。只在数据层收口，其他 Redis 消费者不变。真实池满、释放后恢复、跨实例分桶和日级配额均须验收。
- 仪表板浏览器实测桌面选择框占满整排，股票输入可见宽度为零，`locator.fill` 超时。切回固定选择器宽度和可伸展输入框，手机上两项独占一行。验证切换市场、清空输入、A 股预填及筛选导出。

### 已验收的入口清理

- 前端 14 文件共增 16、删 464 行。删除未渲染的 `MultiMarketStockSearch`、全局组件注册表、`types/config.ts` 转导、筛选恒假块，以及 `api/{stocks,analysis,stockSync,agentConfigs,config,knowledge,news,skills}.ts` 十个无消费包装和六个专有类型。API 路由不变。工作台局部注册 `MarketSelector`，固定桌面宽度 120px，手机独占一行。[手机实测](../research/screenshots/process-retire-mobile.png)。
- `cd frontend` 下 `node --test tests/*.test.ts` 143 个通过，`npm run type-check`、ESLint 检查和 `npm run build` 通过。1440 和 375 宽均验证一个选择器三个选项、转市场清空、000001 跳转的 CN 参数。两端都用 2026-11-09 收盘价和 MA20 过滤，600519、300750、000001 返回 1444.99、248.64、11.89，验证入口按日期和 600519 预填，桌面 CSV 及结构化导出均为三条。未采集港美行情。统计卡片日期与总数问题另行核对。

### 后端清单

从 `30b48709` 的父链可取回完整原件。`git grep` 与模块引用图均确认 `app/core/rate_limiter.py` 只有其专属测试依赖，`app/services/analysis_service.py` 没有入口，`app/scripts/init_providers.py` 未注册且与现行配置不兼容。删除这三份实现和旧三源单例专属测试，去掉包入口的六个私有转导。登录限流与多源回退入口不变。测试索引改用真实收集命令，不再引用不存在的测试目录或固定通过率。

主控用 `python -m pytest tests/analysis tests/integration/test_llm_config_thinking.py tests/llm/test_provider_protocol.py tests/services/test_analysis_result_fields.py tests/services/test_analysis_execution_ownership.py tests/engine/test_event_progress_bridge.py tests/data/test_fallback_router*.py -m "not ai"`（在 Windows 将末项展开为三个文件）实跑 104 项通过。Ruff 应用检查及四条依赖契约通过。真实配额另表，未把旧单例的断言计入现行限流通过数。

### 滑动窗口与真实连接

- `app/data/storage/redis/counters.py::SlidingWindowCounter` 统一滑动窗口和内存互斥，删除无消费者的令牌反查表、重复计数实现及逐条异常转内存。回退最近配额改为按时间移除最近一条，先排除过期项。阈值拒绝按最早有效项计算等待时间。Redis 的 [5.0.0 异步连接池](https://github.com/redis/redis-py/blob/v5.0.0/redis/asyncio/connection.py#L1064) 与 [7.4.0 连接池](https://github.com/redis/redis-py/blob/v7.4.0/redis/asyncio/connection.py#L1367) 有相同的池满说明，异常层次不同。仅对这一类拒绝返回 0.1 秒退避，其他命令错误不能启动本地额度。
- `app/data/processor/rate_limiter.py::RateLimiter` 使用单个短临界区保护进程状态，网络调用在锁外。池满四次不启用内存额度，归还连接后继续用共享额度。实际不可连接时前两次建议等待 5 秒，第三次用本地滑窗，10 秒后实测连接恢复并读回原有额度。服务中断降级仍是进程内限流，不能提供跨进程总量保证。不同来源的阈值由各来源配置决定，不替账号推断阈值。
- `app/core/database.py::DatabaseManager.close_connections` 优先异步关闭接口，保留 redis-py 5.0.0 的旧调用。[5.0.1 客户端](https://github.com/redis/redis-py/blob/v5.0.1/redis/asyncio/client.py#L500) 与本机 7.4.0 具备 `aclose`。仅实跑本机版本。
- `tests/conftest.py` 增加每例独立的 `isolated_mongo_db`，恢复全局与数据层连接，自动归入集成测试。删 `tests/test_infra.py` 的 Redis 与管线替身。测试内存路径只使用服务尚未初始化的真实分支。主控在真实 Redis 上先复现 80 次池满及 20/10，再验收单实例、双实例 100 并发均 10/10，释放后共享计数、过期、日配额与命令错误。运行 `python -m pytest tests/data/processor/test_rate_limiter_atomic.py tests/data/test_rate_limiter_token_key.py tests/data/test_pr4_data_platform.py::TestRateLimiterLockScope tests/security/test_review_fixes.py::TestSlidingWindowCounterRedisAware tests/security/test_review_fixes.py::TestRateLimiterFailClosed tests/security/test_review_fixes_v3.py::TestQueueConfigSingleSource tests/security/test_review_fixes_v3.py::TestNoDunderImport tests/core/test_core_database.py tests/core/test_core_redis_client.py tests/data/test_p0_p1_fixes_review.py -m "not ai" -q`，60 项通过，未见关闭弃用警告。可按本条提交恢复原限流器与测试，业务库结构不变。

### 数据与服务测试去替身

- `tests/data/conftest.py`、`tests/data/contract/` 和数据层仓储、调度、预计算、完整性测试使用 `tests/conftest.py::isolated_mongo_db`，校验实际文档读写、唯一索引、失败后的检查点和降级结果。分析、用户和标签服务同样走隔离库。每次仅清理该测试创建的内容。
- 共 21 个测试文件增加 663 行、移除 933 行。用 `python -m pytest` 加本次提交中 `git diff-tree --no-commit-id --name-only -r <提交> -- tests` 所列文件及 `-m "not ai" -q --show-capture=no`，两次各 247 项通过（130.63 秒、120.93 秒）。全仓 Ruff 和四项导入契约通过。测试入口改变不涉及已有业务数据。

### 工作台统计与历史筛选

- 原始回归中，上海 11 月 9 日四条本人的任务，统计返回 0，历史列表返回 2。前者对报告集合按字符串取时间，后者用 UTC 零点。隔离库 54 条任务的创建字段均为 BSON date。按历史分析日筛选会错计本次运行。
- `app/services/analysis/tasks.py::_user_task_filter` 统一身份（含旧 ObjectId）、状态、市场、代码及上海日期上下界。`list_user_tasks` 与 `query_user_tasks` 共用稳定排序、分页和投影，移除截断到最近 1000 条、丢失日期的降级分支以及 `memory_state_manager.py` 同名列表方法。计数来源为持久任务。数据库异常由路由报错，非法及倒置日期返回 400。
- `app/routers/analysis.py` 的 `/stats` 和 `/user/history` 始终以当前用户查询，管理员的个人工作台也同此。服务 `get_analysis_stats` 一次聚合计数、有效完成耗时均值（秒）、日期（最近 30 个有记录日）、市场与前五股票。任务没有可核算的同币种成本或调用量，旧成本与 Token 字段保留为 null，调用账目走使用统计。
- `frontend/src/api/analysis.ts`、`Dashboard/index.vue` 和 `utils/dashboardTasks.ts` 对齐实际响应，上海跨日重查。今日总数包含进行中与取消，执行成功率只用完成数除以完成和失败数之和。最近 5 条允许跨日，完成后进报告，其他状态进具体任务。此指标不衡量预测命中。
- `python -m pytest tests/routers/test_analysis_task_stats.py tests/analysis tests/features/test_analysis_tasks.py tests/integration/test_task_overview_api.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_lifecycle.py tests/services/test_analysis_snapshot.py tests/routers/test_middleware.py -m "not ai" -q --show-capture=no` 97 项通过，批量持久化的两处 `dict` 改为 `model_dump` 后无警告。前端 150 项、类型、ESLint、构建和全仓 Ruff、4 条依赖契约通过。上海 12 月 20 日新账号实测初始 0/—，启动 000001 历史分析后 1/—，完成后 [手机 1/100%](../research/screenshots/process-dash-done-mobile.png)；桌面、手机均进入 `40f51aed-d23e-4ef1-882e-765b4a600679` 的报告。17 项计算成功，11 条事件，无交易决策，无结算。回退只需恢复对应代码，无数据迁移。

### 进度归属

- 旧 `app/services/progress/log_handler.py` 把来自第二个任务的“生成报告”日志记到第一个活跃任务。删除整个 184 行处理器、导出、注册与清理分支和 `AnalysisService._progress_trackers`。实际路径为 `app/services/analysis/executor.py` 创建带任务号的 `create_event_sink`，经 `graph_progress_callback` 更新，持久化继续检查执行轮次。可回放事件与瞬时进度分别验证。六个文件净减 144 行。
- 主控 `python -m pytest tests/engine/test_event_progress_bridge.py tests/services/test_redis_progress_tracker.py tests/services/test_analysis_execution_ownership.py -q --show-capture=no`，使用独立 Redis 10 及单次进程 `REDIS_ENABLED=false` 的文件回退，分别 20 项通过（51.46 秒、40.55 秒）。任务一、二的进度各为 25%、75%，另一执行轮次写入被拒。任务一失败后迟到更新无效，任务二到 92%。未变更历史进度文档。

### 节点身份表

- 移除 `DynamicAnalystFactory.build_node_mapping` 和 `_get_non_analyst_mappings`。旧映射 27 个键核对通过，运行时由 `app/engine/orchestrator/workflow/executor.py` 使用 `registry.py::progress_text`。固定身份与动态种子分开验收，分配到本例的同步库与异步库同名。去掉 `toolkit_helpers.py::_get_us_daily_quotes_sync`，现有读取入口仍在 `toolkit_market.py`。五文件净减 84 行。
- `python -m pytest tests/engine/test_engine_dynamic_analyst.py tests/engine/test_registry.py tests/engine/test_engine_toolkit.py tests/engine/workflow/test_golden_equivalence.py tests/engine/workflow/test_stage_selection.py -m "not ai" -q --show-capture=no`，主控最终重跑 82 项通过，旧函数引用为零。黄金事件序列采用既有固定输入回放，只证明编排结构。实际模型相关验收见工作台与报告完成契约。

### 旧 MongoDB 替身彻底退役

- 删除 `tests/test_infra.py` 及 `tests/conftest.py` 对测试目录的特殊导入。原有三处环境变量调用改从 `tests/utils/environment.py` 导入，仅恢复作用域内指定的键。应用、脚本、测试和 CI 中的旧类型及夹具引用已清零。CI 仍以 `integration` 标记区分容器依赖。
- `tests/conftest.py` 的 `temporary_mongo_db` 每例分配独立 UUID 库，`isolated_mongo_db` 同时绑定数据层及应用。真实用户查询后恢复连接。路由测试复用实际应用、请求和权限；港美同步用例持有原生进程内锁，验证不采集、无检查点，未访问外部市场。筛选回读实际快照，不清空其他集合。
- `tests/security/test_review_fixes.py` 用独立临时库的唯一索引触发两次实际重复键错误，利用[仅绑定该客户端的写命令事件](https://pymongo.readthedocs.io/en/stable/api/pymongo/monitoring.html)安排第二条真实连接在重读前写入。不覆写数据库返回值。测试配置写入临时文件，退出时还原。模型删除的三个用例从新库真实写入、读取版本及剩余配置。
- 主控用 `python -m pytest` 加 `tests/security/test_router_auth.py tests/security/test_pr3_auth_details.py tests/security/test_review_fixes_v3.py tests/routers/test_sync_market_routes.py tests/routers/test_screening_strategies_api.py tests/core/test_core_config.py tests/core/test_core_config_bridge.py tests/engine/test_engine_default_config.py tests/security/test_pr2_core_security.py tests/security/test_review_fixes.py tests/services/chat/test_chat_service.py tests/data/test_metadata_source_rename.py` 和 `-m "not ai" -q --show-capture=no`，两次各 228 项通过，后一次在删除替身后执行（86.50 秒）。路由和数据源扩展组另跑 108 项通过。此前组合中 3 项因工作区另一组路由改动漏导入脱敏函数而失败，恢复后已复验。Ruff、导入契约、CI 配置解析通过。20 文件合计净减 959 行，无运行库或生产配置变更。

### Tushare 调用模板

- `tests/data/test_tushare_common_client.py` 对应 `app/data/sources/tushare_common/{client,caller}.py` 及 `base/mappers.py`。移除自建客户端与专用异常类。当前环境 SDK 1.4.29，本地公式检查参数与返回，pandas 走真实空结果，未监听的本机预留端口产生连接拒绝，空配置由独立数据库读取。官方 SDK 的方法绑定与调用区分验证。
- 主控 `python -m pytest tests/data/test_tushare_common_client.py -q --show-capture=no`，24 项通过，净减 16 行。5003/10001 的兼容输入使用公开数值 code 的原生异常对象直接测分类与映射；此 SDK 的本地方法不能触发上游业务码。没有访问港股接口，不以此证明外部授权有效。

### 双协议用量归一

- `app/llm/core/types.py::Usage` 的输入包含缓存。两个协议各保留一份转换，`app/llm/protocols/anthropic_client.py::_message_usage` 处理完整响应和[流事件](https://platform.claude.com/docs/en/build-with-claude/streaming)的逐字段累计值，缺失继承，显式零更新。1000 + 200 + 3000 得 4200，800 + 100 + 2000 得 2900。`app/llm/protocols/openai_client.py::_completion_usage` 接受含缓存的 5000，结果仍为 5000。旧记录不变。
- `_stream_to_canonical` 退出时释放底层响应。对比 OpenAI Python [1.0.0](https://github.com/openai/openai-python/blob/v1.0.0/src/openai/_streaming.py#L62) 与 [1.109.1](https://github.com/openai/openai-python/blob/v1.109.1/src/openai/_streaming.py#L186) 的响应资源接口，未要求早期迭代器支持异步上下文。实测安装版本 openai 1.109.1、anthropic 0.102.0。移除手写流替身，`tests/llm/test_usage_parsing.py` 用 SDK 对象与真实 AnyIO 通道覆盖取消、断流与正常结束，不把它当作上游账单核验。
- 主控执行 `python -m pytest tests/llm/test_usage_parsing.py tests/llm/test_provider_protocol.py tests/llm/test_retry_policies.py tests/llm/test_runner_max_turns.py tests/llm/test_runner_terminal_tool.py tests/services/test_token_usage_recorder.py tests/services/test_usage_statistics.py tests/llm/test_usage_recording_hooks.py -q`，当前工作树联合 67 通过。同步与流式用量规则可独立随本提交撤回，回退可能重新低估输入。

### 两个用量入口共用报表

| 契约 | 文件与位置 | 回归 |
|---|---|---|
| 同一窗口、用户归属与币种 | `app/routers/usage_statistics.py`、`app/services/usage_statistics_service.py::_record_stages`、`_group`、`get_usage_statistics`、`app/models/config.py` | 普通用户仅本人，管理员全量。逐条标记缓存异常，按上海日归组，明细与统计对齐至请求截止时刻 |
| 清理旧记录 | 同服务 `delete_old_records`，按 [MongoDB 7.0 $convert](https://www.mongodb.com/docs/v7.0/reference/operator/aggregation/convert/) 和 [$expr](https://www.mongodb.com/docs/v7.0/reference/operator/query/expr/) 转换可识别的 ISO 或 BSON 日期 | 真实临时库同时验证历史日期、错误日期保留及失败上报，严禁使用词序删除未知时间记录 |
| 路由复用 | `frontend/src/router/index.ts` 两条路径 → `views/Reports/TokenStatistics.vue`，`api/usage.ts`、`utils/usageStatistics.ts`、菜单及 `frontend/tests/usageStatistics.test.ts` | 删除重复设置页，精确任务查询、导出、取消及空状态保留。旧路径与数据不迁移，回退本提交会恢复旧口径 |

- `python -m pytest tests/services/test_usage_statistics.py tests/services/test_token_usage_recorder.py tests/models/test_models_config.py -q` 主控 59 项通过。前端 `node --test tests/*.test.ts` 153 通过，类型、ESLint、生产构建通过。对 498 次隔离环境调用，输入 8384512、输出 3661492、缓存 10076032，其中 284 次缓存超过输入，页面不显示失真比例，不回填旧账。零费用不能推断实际免费。
- 1440 与 375 像素实测两个入口。初载 2 请求，任务号精确查询 1 请求得到 2 条，页内搜索无额外请求，换到无记录的供应商再次请求 2 次。桌面 JSON 导出 498 条且未携带用户和任务号，管理入口取消清理没有 DELETE。四次无横向溢出与浏览器错误。[移动端异常计量提示](../research/screenshots/process-usage-mobile.png)。

### 按归属读任务结果

- `app/routers/analysis.py::get_task_result` 只处理请求与返回，删除第二套正文搜索、固定日期与猜测本地目录的实现。`app/services/analysis/tasks.py::get_task_result_data` 先按任务与用户读归档，再读同归属的持久任务。`app/services/analysis/reports.py::_archive_reports`、`_result_reports`、`_find_report_by_task_id` 与 `app/services/reports_service.py` 共用提取链。兼容旧键与历史消息正文，档案回连必须同归属且对应原分析。无可核对关系的导出目录仍在磁盘，不能据同股票同日替代该任务。撤回本提交可恢复旧读法，不改数据库。
- `python -m pytest tests/services/test_analysis_result_fields.py tests/routers/test_analysis_task_result.py tests/routers/test_reports_access_control.py tests/integration/test_task_overview_api.py tests/services/test_analysis_snapshot.py tests/services/test_reports_service.py tests/services/test_report_ownership.py tests/services/test_report_exporter.py tests/routers/test_websocket_token_extract.py tests/engine/test_analysis_output.py tests/services/test_report_disclaimer.py tests/services/test_report_injection_snapshots.py tests/services/test_report_analyst_participation.py tests/services/test_analysis_execution_ownership.py tests/services/test_report_rendering.py tests/engine/test_report_event_integrity.py tests/services/test_report_evidence_export.py -m "not ai" -q`，203 通过。含早期红测中的错误归属、旧正文、缺失记录等，另确认清理未移除仍由 WebSocket 使用的日志标识。
- 实际浏览器 1440、375 宽度先看当前账号空历史，再跑 000001（分析日 2026-11-09）仅市场技术分析师。任务 `54f0bb4f-c6e2-4861-b165-5ba6c53f749c` 产生 11 个事件，批算 19 项全部成功，归档 `000001_20261219_175111` 仅含 market_report，任务与归档计划相同，未结算。依次看已决策旧档（55%、7/10）、另一轮无决策旧档，回到股票页两个尺寸均只请求本人新任务并显示“信心度：暂无”。浏览器错误为零，文档宽度等于视口。

### 单次响应单次入账

- `app/llm/runner.py::_record_usage` 统一普通轮与最后收尾轮的累计和记录，`tests/llm/test_usage_recording_hooks.py` 删除脚本化客户端和捕获器。以 SDK 对象和真实数据库验证每次记一笔、无记录器仍保留总量、真实唯一索引冲突不吞当次用量、客户端关闭后两个入口失败均不计费。主控复跑见上文双协议 67 项。
- 本次代码下另用隔离开发服务真实模型和历史数据完成 `5493a621-d5fe-4b32-be89-3606f4bfb1bd`，归档 `000001_20261219_175828`。11 个事件中有 2 个请求和 2 个响应，token_usage 正好 2 条，task_id、session_id 和 user_id 均与原任务对应，输入 110358、输出 5970。批算 18 项成功，无交易决策和结算。375、1440 像素从股票页打开均回到本任务，浏览器错误为零。该验证针对应用记账，隔离客户端计数不代表厂商账单。回退无需改库。

### 跨线程测试库契约

真实 HTTP 创建验证任务时，测试中的 Motor 请求和 PyMongo 工作线程必须读写同一用例临时库。旧夹具只绑定异步连接，导致同步进度首次确认所属 run_id 即失败。使用专用夹具复用同库、主循环和缓存复位逻辑，取代各文件的重复切换，不更改生产执行权。离线固定样本覆盖排队、认领、发布、真实评分及复核；单列 ai 标记经项目 SDK 真正请求模型，外部失败保持可见。

| 规则 | 文件与位置 | 结果 |
|---|---|---|
| 多线程连接同一实例的同一用例库，恢复上次循环和缓存 | `tests/conftest.py::threaded_mongo_db` 替代 `tests/engine/test_engine_dynamic_analyst.py` 和 `tests/data/test_tushare_common_client.py` 的手写绑定 | 首跑 HTTP 返回 200 但任务 failed。追到首次写入配置进度时没有匹配到持有执行权的任务，修正夹具后可完成。未放宽所属 run_id 的校验 |
| 取消依赖覆盖、替身身份和模拟执行器 | `tests/routers/test_screening_api.py`、`tests/routers/test_verification_api.py` 的真实登录、排队、认领、样本预测、审核、导出及 ai 用例 | 主控 `python -m pytest tests/engine/test_engine_dynamic_analyst.py tests/data/test_tushare_common_client.py tests/routers/test_verification_api.py tests/routers/test_screening_api.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_prefetch_status.py tests/services/test_redis_progress_tracker.py -m "not ai" -q`，83 通过，单列真实模型用例 |

主控另跑 `python -m pytest tests/routers/test_verification_api.py::test_http_create_analysis_and_report -m ai -vv`，1 通过，132.63 秒。独立开发环境载入已有 Qwen3.5-9B Q4_K_M，经校验发布摘要的 [llama.cpp b13523](https://github.com/ggml-org/llama.cpp/releases/tag/b13523) 本机服务（[消息协议说明](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)），单并发、49152 上下文、启用工具模板、关闭推理段与网页。仅进程环境指向本地端点，未改用户模型配置。使用 999720 的可核算行情样本，验证实际分析及报告读取，不评价真实证券预测能力，不代表远端凭据或模型可用。按提交撤回测试即可，无运行配置迁移。

### 空库不预置示例模型

主控在隔离测试库先调用本机模型，随后只读取快速研判设置，发现新写入一份包含 3 个试例模型的活跃配置。启用项及其地址替代进程环境，首次研判返回真实 HTTP 401，后续工作流辩论计数为零。两种现象是否同因须分别复验。依据 `app/models/config.py::SystemConfig`，默认模型允许为空，列表默认空；已有 `app/utils/api_key_utils.py` 可以辨识旧示例中的占位符。

| 规则 | 文件与位置 | 验收 |
|---|---|---|
| 新库创建设置不添加示例模型、示例凭据；其余有效设置保留 | `app/services/config/system_service.py::_create_default_config` | `tests/services/test_system_config_save.py` 从空库读取并回读 |
| 忽略已知占位配置；显式用户配置按原优先级，主备与指定模型按同一解析规则 | `app/llm/providers.py::resolve_provider` 的 `fallback_for` 与 `resolve_task_override_bundle` | `tests/llm/test_provider_protocol.py`、真实研判与工作流，保留有效配置实际 401 |

先核对旧值识别，再移除占位初始化和重复的备选解析，运行 `python -m pytest tests/services/test_system_config_save.py tests/llm/test_provider_protocol.py tests/llm/test_retry_policies.py`，以及独立 `-m ai` 实机验收。旧库不迁移，不修改已选模型和环境。撤回本提交可恢复旧读法，空库会再次写入示例。

旧测试库原有三个示例模型，直接读路由后两个角色均回到配置好的本地模型。空白备用配置曾截断后续可用项，单测得到 `'unset' != 'backup'`，现主备共用一套解析，主模型仍兼容原有环境回退，备选必须独立可用。厂家已有效配置时不因模型旧掩码拒绝继承。删除冗余的备选解析函数和基于同名配置的二次查找。主控测试库 89 项通过，真实研判与完整事件顺序 `2 passed in 749.61s`。本次用本地 Qwen3.5-9B 的两个协议入口验证，未更改已配置的外部服务，外部鉴权失败仍按原规则报错。
