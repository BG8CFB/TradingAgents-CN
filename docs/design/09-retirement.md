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

### 实测补充与契约冻结

- 默认 20 个 Redis 连接，100 并发、分钟上限 10，主控与复核人均复现 `Too many connections` 80 次、实际 20 次通过。旧计数器把每次失败直接写入另一套本地额度，外层故障计数看不到异常。保留未启动时进程内限流，以及真实连接连续故障前两次退避、第三次切内存、定期探测的现有约定。**池满只退避，不启用另一套额度**。只在数据层收口，其他 Redis 消费者不变。真实池满、释放后恢复、跨实例分桶和日级配额均须验收。
- 仪表板浏览器实测桌面选择框占满整排，股票输入可见宽度为零，`locator.fill` 超时。切回固定选择器宽度和可伸展输入框，手机上两项独占一行。验证切换市场、清空输入、A 股预填及筛选导出。

### 已验收的入口清理

- 前端 14 文件共增 16、删 464 行。删除未渲染的 `MultiMarketStockSearch`、全局组件注册表、`types/config.ts` 转导、筛选恒假块，以及 `api/{stocks,analysis,stockSync,agentConfigs,config,knowledge,news,skills}.ts` 十个无消费包装和六个专有类型。API 路由不变。工作台局部注册 `MarketSelector`，固定桌面宽度 120px，手机独占一行。[手机实测](../research/screenshots/process-retire-mobile.png)。
- `cd frontend` 下 `node --test tests/*.test.ts` 143 个通过，`npm run type-check`、ESLint 检查和 `npm run build` 通过。1440 和 375 宽均验证一个选择器三个选项、转市场清空、000001 跳转的 CN 参数。两端都用 2026-11-09 收盘价和 MA20 过滤，600519、300750、000001 返回 1444.99、248.64、11.89，验证入口按日期和 600519 预填，桌面 CSV 及结构化导出均为三条。未采集港美行情。统计卡片日期与总数问题另行核对。

### 后端清单

从 `30b48709` 的父链可取回完整原件。`git grep` 与模块引用图均确认 `app/core/rate_limiter.py` 只有其专属测试依赖，`app/services/analysis_service.py` 没有入口，`app/scripts/init_providers.py` 未注册且与现行配置不兼容。删除这三份实现和旧三源单例专属测试，去掉包入口的六个私有转导。登录限流与多源回退入口不变。测试索引改用真实收集命令，不再引用不存在的测试目录或固定通过率。

主控用 `python -m pytest tests/analysis tests/integration/test_llm_config_thinking.py tests/llm/test_provider_protocol.py tests/services/test_analysis_result_fields.py tests/services/test_analysis_execution_ownership.py tests/engine/test_event_progress_bridge.py tests/data/test_fallback_router*.py -m "not ai"`（在 Windows 将末项展开为三个文件）实跑 104 项通过。Ruff 应用检查及四条依赖契约通过。真实配额另表，未把旧单例的断言计入现行限流通过数。
