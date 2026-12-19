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
