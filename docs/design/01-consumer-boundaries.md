# 数据消费层与领域查询边界

## 目标与依据

[数据层设计](01-data-layer-update.md)规定行情和派生数据必须经统一入口。对本仓库执行 `rg -n 'from app.data.(storage|sources)' app/services`，发现业务代码直接聚合基础资料、统计新闻和访问因子仓储，另有应用状态持久化与缓存工具。以现有 `app/data/core/interface.py`、`app/data/query/screening_query.py`、`app/data/knowledge/indexer.py` 为契约依据。业务层掌握的行情存储细节越多，新增来源、修正历史口径时需要同步修改的代码越多。

## v1.0 领域读取

- 行业列表由 `ScreeningQueryService.list_industries(market="CN")` 负责，按启用来源优先级选择首个具有效行业的来源。不混算重复标的。去除空值，修剪空白后合并同名，数量降序、同数名称升序。沿用 `{industries: [{value, label, count}], total, source}`，空集来源仍为 `none`。上游查询不会在请求中触发。
- 数据层知识索引模块提供各市场新闻存量及最新发布时间读取，应用仍负责组合索引状态。问答工具通过现有策略因子日接口取最新可用因子日。两者只读，禁止直接访问提供商。
- 原有 API、集合、索引与调度不变。迁移只替换调用点，先验证领域读取、再移除相应历史豁免并启用依赖检查。回滚对应代码提交即可，无需数据迁移。

### 文档—代码对应表

| 设计 | 代码与调用点 | 核对 |
|---|---|---|
| 行业先按来源选取、再按名称处理 | `app/data/query/screening_query.py::ScreeningQueryService.list_industries` 与 `app/services/enhanced_screening_service.py::get_industries` | 实库 `stock_basic_info` 有 symbol 唯一索引。使用 MongoDB 分组后合并首尾空白，验证排序、优先级、非字符串和空行业 |
| 新闻概览 | `app/data/knowledge/indexer.py::load_news_stats` 与 `app/services/knowledge_service.py::get_overview` | 比较真实新增行数和带时区的发布时间，保留索引状态 |
| 问答因子日 | `app/services/chat/tools.py::query_stock_factors` 与 `app/services/screening/strategy_service.py::resolve_factor_date` | 通过 DataInterface 的筛选接口检查交易日与返回分数 |
| 删除上述三项豁免 | `tests/lint/test_data_access_conventions.py`、`tests/data/test_consumer_read_boundaries.py` | 真实隔离库按照测试标识清理临时数据 |

主控执行 `python -m pytest tests/data/test_consumer_read_boundaries.py tests/lint/test_data_access_conventions.py tests/data/test_knowledge_kb.py tests/data/test_screening_query.py tests/services/test_screening_dsl.py tests/routers/test_screening_api.py tests/routers/test_knowledge_api.py tests/services/chat/test_chat_tools.py tests/routers/test_chat_api.py -m "not ai" -q`，85 项通过。初次运行发现测试样本违反 symbol 唯一索引、时间断言忽略了库端 UTC 时区。按实际标准表修正测试，未删除索引或降低数据质量要求。

## v1.1 应用记录和共享连接

聊天记录、筛选历史、洞察、推荐与策略模板属于应用记录，生命周期和市场行情不同。原设计由各个服务自行构造仓储。改为由 `DataInterface` 初始化五个无连接状态的领域对象，公开 `chat`、`screening_runs`、`screening_insights`、`screening_recommendations`、`screening_templates` 属性。保留聊天服务已有可注入构造参数。消费者只使用领域方法，不能获取底层集合或跨请求缓存用户状态。保留已有实体名和仓储模块以兼容数据层内部任务。连接由原有数据库管理器统一维护。

缓存管理和退出状态读写走应用已有 Redis 连接，客户端未初始化时维持原有降级语义。内存缓存注册只约束服务实际使用的操作，不再由服务直接导入具体实现。禁止 `app.services` 直接导入存储与来源包。通过静态依赖、真实数据读写与既有 API 测试检查。无需更换 DB 或迁移索引，应用回滚可继续读写相同记录。

### v1.1 应用记录对应表

| 契约 | 实现 | 验证 |
| --- | --- | --- |
| 应用记录复用无连接状态的仓储 | `app/data/core/interface.py` 初始化五个对象，连接在各仓储执行时从当前数据库管理器取得 | `tests/data/test_application_repositories.py` 重建门面后可读旧记录 |
| 问答历史和审计 | `app/services/chat/chat_service.py`、`conversation_runner.py` | 服务写入会话与审计，历史按时间顺序，其他用户查不到会话 |
| 筛选记录、洞察、策略模板与推荐 | `app/services/screening/{run_service,insight_service,strategy_service}.py` | 分用户查询记录，区分完成与失败，模板增改删和每日推荐实库回读 |

主控使用隔离测试库执行 `python -m pytest tests/data/test_application_repositories.py tests/lint/test_data_access_conventions.py tests/services/chat tests/routers/test_chat_api.py tests/data/test_screening_repos.py tests/services/test_strategy_service.py tests/routers/test_screening_strategies_api.py tests/routers/test_screening_api.py tests/services/test_screening_status.py tests/routers/test_screening_knowledge_api.py -m "not ai" -q`，73 项通过，1 个 AI 用例未选中。移除 `tests/lint/test_data_access_conventions.py` 五个文件的豁免，Ruff 和原有三项导入约束通过。
