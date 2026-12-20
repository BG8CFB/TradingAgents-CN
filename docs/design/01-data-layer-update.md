# 设计：数据层、数据库中心化与数据更新机制（方向一）

> 版本：v0.1（2026-12-17，设计先行，边实现边回填「文档—代码对应表」）。
> 依据：`docs/任务目标.md` 方向一；现状证据 `docs/research/2026-12-17-audit-data-kb.md`；领域依据 `docs/research/2026-12-17-research-data-update-timing.md`。

## 1. 目标与不变量

1. **唯一数据流**：上游 Provider → Adapter 标准化 → 校验 → 标准库（MongoDB/Redis/缓存）→ `DataInterface` → 消费者（API/引擎/工具/MCP/Skill/验证/知识库/筛选）。
2. **消费层不得直连上游**：任何消费代码只经数据层公开接口取数；库中无数据走数据层刷新（`read(auto_refresh=True)` / `refresh`），不得在消费层调 akshare/tushare 等 SDK。门禁：`tests/lint/test_data_access_conventions.py` + import-linter 契约。
3. **单向依赖**：`schema ← sources.base ← sources.* ← processor ← scheduler/sync ← core ← services/engine/routers`；`storage` 只被 `app/data/` 内部、配置/运维白名单使用。禁止循环依赖与惰性反向导入（审计 §1 的 `sources→core.interface`、`core.interface↔refresh_service` 列为待拆项）。
4. **口径统一**：标准字段中立（`symbol`/`trade_date`/`data_source` 等），0 值不得被吞，单位统一（金额=元，成交量=股，百分比保留原值），缺失行不得入库。
5. **历史不可污染**：历史时点分析只能读取该时刻已公开的数据；更正必须可审计，不得无痕覆盖历史版本。
6. **更新策略配置化**：更新模式、时间窗、并发、限流、重试、回溯补采写在配置（`app/data/config/*.yaml`、`app/data/scheduler/jobs/*/schedule.yaml` 或统一更新策略 YAML），不散落代码。

## 2. 分层与模块职责（目标结构）

| 层 | 目录 | 职责 | 允许依赖 |
|---|---|---|---|
| 接入 | `app/data/sources/` | `BaseProvider`/`BaseAdapter`；按市场 `cn/hk/us`；只做协议适配与字段映射 | `schema`、`processor.retry/rate_limiter` |
| 处理 | `app/data/processor/` | `FallbackRouter` 多源回退、熔断、限流、重试、校验、归一 | `schema`、`storage`（锁/计数） |
| 存储 | `app/data/storage/` | MongoDB 仓储/索引、Redis 锁/队列、进程内 TTL | 无（最底层） |
| 标准模型 | `app/data/schema/` | `base/` 公共字段与市场枚举、`domains/` 各数据域模型、`markets/` 市场元数据 | 无 |
| 统一服务 | `app/data/core/` | `DataInterface` 门面、`Reader`、`DataRefreshService`、复权、健康、能力注册 | `schema`、`storage`、`processor`、`scheduler`（只调用调度入口） |
| 同步与调度 | `app/data/scheduler/`、`app/data/sync/` | 交易日历识别、cron 计划、检查点、依赖图、巡检、分布式锁、失败重试 | `core`、`storage`、`processor` |
| 质量监控 | `app/data/monitoring/` | 源健康、完整度、告警 | `core`、`storage` |
| 领域扩展 | `app/data/factors/`、`app/data/knowledge/`、`app/data/query/` | 因子、新闻向量索引、筛选查询（只读标准库） | `core` |
| 消费入口 | `app/services/`、`app/engine/`、`app/routers/`、`app/llm/mcp/`、`app/engine/tools/skill/` | 只经 `DataInterface` 与 `app.data.knowledge` 公开接口 | `app/data/core/interface`、`app/data/query` 公开函数 |

**三大消费入口边界**：
- `DataInterface`：后端 API、分析引擎、内部工具的统一门面。
- MCP：只包装 `DataInterface` 查询为工具，不重复实现取数。实现 `app/llm/mcp/data_server.py`（`MCPServer` 注册 `list_data_domains`/`query_data` 两个工具，只调 `DataInterface`；支持 stdio 与 streamable-http，运行 `python -m app.llm.mcp.data_server --transport stdio`）；契约测试 `tests/data/test_mcp_data_server.py`（真实 MongoDB 测试库 + AST 禁直连源断言）。
- Skill：能力包调 `DataInterface`/工具层，禁止直接访问上游。边界见 `docs/skill-architecture.md`「与数据层、工具层的边界」，lint 强制 `tests/lint/test_skill_data_access_conventions.py`。

## 3. 标准数据域与集合（现状 + 需补全）

现状 25 个 schema 模块（`app/data/schema/domains/*.py`）+ 4 个骨架域 + 31 个业务集合（`app/data/storage/mongo/collections.py::_BUSINESS_COLLECTIONS`，另有元数据集合）。
已落地：`sector_quotes` 板块行情、`dividend` 分红送配、`shareholder` 股东股本、`research_reports` 研报评级、`announcements` 公告元数据、`macro` 宏观指标、`concepts` 概念题材、`trading_suspensions` 停复牌、`earnings_forecast` 业绩预告的标准 schema/仓储/adapter/DataInterface 读取与按需刷新（`01-data-domains.md` §2/§4）。
每个域的集合名、唯一键与索引、字段定义（中立命名）、更新频率、数据来源、质量校验规则在 `docs/design/01-data-domains.md` §4 台账登记，并由 `tests/data/test_index_definitions.py` 与 `tests/data/test_new_domains*_adapters.py` 钉住。

### 3.1 数据源选型（汇总当前结论，v0.1）

| 源 | 类型 | 优点 | 风险 | 定位 |
|---|---|---|---|---|
| Tushare Pro | 付费 token | 覆盖最全、口径稳定、限频明确（按积分） | 积分/成本、依赖 token | 主源之一（需 token） |
| AKShare | 免费爬虫封装 | 免费、覆盖广、社区活跃 | 上游页面变动、字段不统一、限频无保证 | 免费主打候选（须 adapter 守口径） |
| BaoStock | 免费 | 日线/财务历史质量较好、免 token | 更新节奏与限流较严、登录态 | 兜底/交叉校验 |
| EFinance | 免费爬虫 | 东方财富数据 | 稳定性依赖上游 | 未接入，候选评估 |
| 东方财富/新浪/腾讯/通达信 | 直连 | 实时性 | 反爬、字段方言 | 仅作 adapter 内部回退，不得作为独立口径混入 |

> 完整对比与最终「免费主打源」结论见 `docs/design/01-data-source-selection.md`（v1.0，含实测证据、选型结论与跨源对拍记录）。

## 4. 更新策略矩阵（设计）

更新模式：`scheduled`（定时）、`on_demand`（分析前按需）、`event`（事件驱动/人工触发）、`maintenance`（非交易日维护）。
配置载体：各市场 `app/data/scheduler/jobs/<market>/schedule.yaml`（现状）+ 新增 `app/data/config/update_strategy.yaml`（域 → 模式/时间窗/优先级/并发/重试/补采/保留）。
调度要点（现状缺口 → 目标）：
1. 交易日历识别与相位：`is_trading_day` 已有；CN `schedule.yaml` 每个条目已加 `phase`（`pre_market`/`intraday`/`post_market`/`maintenance`）与 `trading_day_only` 元数据（测试 `tests/data/test_scheduler_schedule_phases.py` 校验覆盖与一致性）。是否按交易日跳过由 Job 读取 `update_strategy.yaml` 的 `trading_day_only` 决定（`is_trading_day_only`；自然日域 `trade_calendar`/`basic_info`/`financial_data`/`news` 为 false，非交易日照常维护）。A 股无半日市；半日市仅港美股场景，当前未纳入交易日历模型（记录为限制）。
2. 多实例防重：`BaseSyncJob.execute` 与 `ComputeJob.execute` 均持有 `DistributedLock("lock:sync:{market}:{domain}")`（Redis 优先、进程内存降级）；拿不到锁返回 `skipped/locked` 并记 `SYNC_SKIPPED` 事件。
3. 失败重试与失败语义：`BaseSyncJob`/`ComputeJob` 按 `update_strategy.yaml` 退避重试并写 `SYNC_RETRY`；全部标的失败（有失败且成功数为 0）不推进 checkpoint、写 `SYNC_FAILED` 返回 `failed`；部分失败保留成功数据并写 `SYNC_PARTIAL` 返回 `partial=True`；无 error 的 0 条视为合法空数据。调度引擎按返回值 `status == failed` 调 `monitor.on_task_complete(success=False)`。巡检（`freshness_patrol`）继续负责跨日补偿。
4. 幂等：唯一键 `$set+upsert`（已有），增量检查点（已有）。回溯补采：管理 API `POST /api/{market}/data/sync/{domain}` 支持 `mode=full`（从 1970 全量重拉，日线/指标等批量分支仍按近期窗口滚动）与单股 `POST /api/{market}/data/refresh/{symbol}?history_days=N`（期望历史深度补足）。A 股单股日线另有按区间[检查缺口与补采](01-daily-gaps.md)的管理员接口，单次最多 366 个自然日，只插入缺失记录。其他数据域仍按各自同步窗口处理。手动单域同步白名单与 `JobRegistry` 同源（`app/data/scheduler/jobs::registered_domains`），CN 新增 dividend/announcements/macro/concepts/trading_suspensions/earnings_forecast 6 个手动/按需投研域 Job；shareholder/research_reports 需指定 symbol，仅走单股 `refresh/{symbol}` 按需刷新（前端同步管理仅展示 `syncable_domains`）。
5. 分析前刷新状态机：`summarize_prefetch_result` 输出 `{enabled, status, error, checked_at, domains: {domain: {status, record_count, error}}, degraded_domains}`（status 取刷新服务原始状态值），写入分析结果与事件流；失败/超时不静默（报告标注受影响域）；`force=False` 冷却与新鲜度判定解耦。
6. 可观测：看板聚合 `sync_events`/`source_health`/域健康，提供域→任务级记录、耗时、数据量、失败原因；管理界面可查看并手动触发/重刷。
（更新频率矩阵具体 cron 见 §附录 A 与 `docs/research/2026-12-17-research-data-update-timing.md` §6。）

## 5. 历史时点（as-of）契约（冻结 v1）

### 5.1 数据层接口

```python
di.read(market, domain, symbol=None, start_date=None, end_date=None, *, as_of=None, ...) -> ResultEnvelope
di.read_latest(market, domain, symbol=None, *, as_of_date=None, ...) -> ...
di.refresh(market, symbol=None, domains=None, force=False, timeout=.., *, as_of=None)
```

`as_of` 取值：`YYYY-MM-DD` 或 ISO 8601 时间字符串（缺省 `None` = 当前行为，不做时点过滤）。

语义：
1. 有业务日期的域（`daily_quotes`、`daily_indicators`、`adj_factors`、`index_quotes`、`money_flow`、`margin_trading`、`dragon_tiger`、`block_trade`、`intraday_quotes`、`market_quotes`、`factor_scores` 等）：`trade_date/date <= as_of`；若 `end_date > as_of`，以 `as_of` 截断。
2. `financial_data`：`announce_date <= as_of`；`as_of` 模式下 `announce_date` 缺失的行不返回（无法证明当时已披露）。
3. `news`：`publish_time <= as_of`。
4. `trade_calendar`、`basic_info` 等静态/低频域：`as_of` 不做时点过滤（返回当前口径），但结果须带 `data_cutoff` 供展示；字段级变更留痕已由 `data_revisions` 承接（`basic_info` 已开启审计）。
5. 返回 envelope 增加 `as_of`（回显）与 `data_cutoff`（该次返回可见数据的最新业务日期/发布时间，字符串），不破坏现有字段与形状不变式。
6. `refresh(as_of=past)`：只允许写入业务日期/发布时间 `<= as_of` 的记录（在归一后按域日期过滤再写），并禁止 `as_of < today` 时写当前最新快照类数据（`market_quotes` 实时）；分析任务 `executor` 在历史基准日下传 `as_of=analysis_date`。
7. 分析工具层：所有数据工具从执行上下文 `current_date`（`state["trade_date"]`）取基准日并传给 `read/read_with_refresh` 的 `as_of`；不得默认取「今天」。`analysis_date` 后端校验不得晚于当前日（Asia/Shanghai）。

### 5.2 历史数据不可污染与版本

- 业务集合新增/启用 `data_revisions` 审计集合：每次写入前比较旧值，若字段值变化记录 `{collection, natural_key, field, old_value, new_value, changed_at, source, actor, task_id}`；回滚脚本按审计恢复。保留策略随域配置。
- `updated_at` 统一 ISO 8601 带偏移字符串（消除 datetime/字符串混型）。
- 更正操作必须写审计；历史时点读取只受 `as_of` 约束，不直接读 `data_revisions`。

## 6. 验收标准与验证命令

| 验收项 | 验证 |
|---|---|
| as_of 过滤与财务公告日、新闻时间 | `tests/data/test_as_of_read.py` + 工具层防前视测试 |
| 缺失公告日不得在 as_of 模式返回 | 同上 |
| 分析日期不得晚于今天 | 模型校验测试 |
| 调度防重（分布式锁） | `tests/data/test_scheduler_distributed_lock.py` |
| 新鲜度/刷新失败可见 | `app/services/analysis/prefetch.py::summarize_prefetch_result`、`executor.py` 落 result.prefetch_status、`reports.py` 存报告文档、`tests/services/test_analysis_prefetch_status.py` | 已落地（2 passed） |
| 消费层无直连上游 | `tests/lint/test_data_access_conventions.py` + `lint-imports` |
| 数据库只读探针 | `.ai_temp/` 脚本（用后删）记录于 ai-progress |
| 本地回滚/回归 | 容器内 pytest 相关文件通过；ruff |

## 7. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| as_of 读取契约 | `app/data/core/as_of.py`（`normalize_as_of`、`is_record_visible`、`compute_data_cutoff`）、`interface.py::read`、`reader.py`、`refresh_service.py::refresh` | 已落地（061b8d1f） |
| financial_data 公告日字段映射 | `app/data/sources/cn/akshare/adapter.py`、`api/financial.py`（`announce_date`）、`tushare/adapter.py` | 已落地（ab2c2984、bc6a7f52） |
| 0 值/单位/缺键口径 | `app/data/sources/cn/akshare/adapter.py`（`_first_not_none`、单位换算、缺键丢行）；`api/compat.py` 接口兼容层 | 已落地（ab2c2984、bc6a7f52） |
| analysis_date 校验 | `app/models/analysis.py:86` `_validate_analysis_date_not_future` | 已落地（061b8d1f） |
| 模板输入契约保留 | `app/engine/orchestrator/workflow/store.py` `_preserve_template_inputs`、`seeder.py`、`loader.py` `check_required_inputs` | 已落地（e5fc5ac6） |
| 概念题材源内兜底 | `app/data/sources/cn/akshare/api/concepts.py`（`_direct_concept_list/_direct_concept_constituents` push2delay 直连、`_ths_concept_list/_ths_concept_constituents` 同花顺概念列表与成分页解析；列表/成分按 akshare→push2delay→同花顺 逐级回退，THS 代码直接走同花顺路径）；开发库已用同花顺抓取入库 10669 条（244/375 概念，145 个遇 HTTP 403 部分抓取） | 已落地（东财 IPv4 不可达环境可用同花顺兜底；完整全量待同花顺冷却后手动同步补齐） |
| 按需域新鲜度口径 | `app/data/config/freshness_rules.yaml`（CN `intraday_quotes` 与三市场 `market_quotes` 改为 `trading_day_after_close`（健康预算 72h / HK/US 96h），与每日收盘快照/按需刷新口径一致；`research_reports`/`announcements`/`trading_suspensions`/`earnings_forecast` 等 manual/on_demand 域统一周级 168h 预算，与 `update_strategy.yaml` modes 对齐）、`tests/data/test_domain_health.py::test_intraday_quotes_on_demand_uses_trading_day_budget` | 已落地 |
| 源健康快照时效对齐 | `app/data/core/health.py::HEALTH_SNAPSHOT_MAX_AGE_HOURS`（1.0h，与 `source_health._WINDOW_SECONDS` 1 小时滑动窗口一致；超龄 Mongo 快照不再以过期的 success_rate_1h/avg_latency_1h 判 degraded） | 已落地（实测超龄快照过滤后域状态按数据新鲜度判定） |
| 调度分布式锁 / 失败重试 / 更新策略配置 | 分布式锁：`app/data/scheduler/jobs/base/sync_job.py`（`lock:sync:{market}:{domain}`）；重试：`sync_job.py:_execute_unlocked/_execute_once`（SYNC_RETRY 事件）；策略配置：`app/data/config/update_strategy.yaml`、`update_strategy.py:get_update_strategy/get_retry_policy`；测试 `tests/data/test_update_strategy_retry.py` | 已落地（a8e38e31 + 本次提交） |
| 数据域展示元数据与中文名 | `app/data/core/domain_meta.py`（`DOMAIN_META` / `attach_domain_meta` / `get_domain_meta_map`，覆盖全部 CN/HK/US 能力矩阵域）、`app/services/data_dashboard_service.py`（health 条目附加 label/description）、`app/routers/{cn,hk,us}/data.py`（source-config 下发 `domain_meta`）、`tests/data/test_domain_meta.py`；前端 `DataOverview.vue`/`SourceConfig.vue` 优先渲染后端元数据，`marketData.ts` 补全 DOMAIN_LABELS | 已落地（数据域卡片显示中文名与业务描述，无「暂无业务描述」） |
| 数据版本与更正审计 | `app/data/storage/mongo/revisions.py`（`diff_records`/`record_changes`/`list_revisions`）、`repositories/base.py:_audit_revisions`（upsert_many 写入前比对）、`app/data/config/update_strategy.yaml` 各域 `revision_audit` 开关、`tests/data/test_data_revisions.py`、`tests/data/test_update_strategy_revision_audit.py`；`basic_info` 仓储改走基类 | 已落地（历史/基本面/事件域全部开启，含 HK/US 历史域；实时快照 `market_quotes`、流式 `news`、可重算 `factor_scores` 等明确排除，理由见 yaml 注释） |
| 板块行情域 / 唯一数据流改造 | `app/data/schema/domains/sector_quotes.py`、`app/data/storage/mongo/repositories/sector_quotes_repo.py`、`app/data/sources/cn/akshare/api/sector_quotes.py`、`app/data/sources/cn/eastmoney/direct.py`、`app/engine/tools/datasources/china_market.py`；契约 `pyproject.toml`（engine 禁 import `app.data.sources`）；测试 `tests/data/test_sector_quotes_adapter.py`、`tests/engine/test_tool_asof_isolation.py` | 已落地（`sector_quotes` 标准域 + 历史 as_of 隔离 + 唯一数据流） |
| 数据源选型文档 | `docs/design/01-data-source-selection.md` | 已落地（07de611f，v1.0 含跨源对拍记录） |
| 新增八方数据域（分红/股东/研报/公告/宏观/概念/停复牌/业绩预告） | `app/data/schema/domains/{dividend,shareholder,research_reports,announcements,macro,concepts,trading_suspensions,earnings_forecast}.py`、`app/data/storage/mongo/repositories/*_repo.py`、`app/data/sources/cn/akshare/api/*.py`、`adapter.py`、`tests/data/test_new_domains*_adapters.py` | 已落地（55119dee、cc1833be；按需刷新） |
| 新浪日线回退口径统一与跨源对拍 | `app/data/sources/cn/akshare/api/daily_quotes.py:_prepare_sina_daily_frame`、`adapter.py:_daily_turnover_rate`、`scripts/compare_cross_source_quotes.py`、`tests/data/test_akshare_adapter_units.py` | 已落地（793d97a7；实盘 5/5 日一致） |
| 调度失败语义 / ComputeJob 锁与重试 / 配置化 trading_day_only / 相位元数据 | `app/data/scheduler/jobs/base/sync_job.py`、`compute_job.py`、`app/data/scheduler/engine.py`、`app/data/config/update_strategy.{yaml,py}`、`app/data/scheduler/jobs/cn/schedule.yaml`；测试 `tests/data/test_scheduler_{failure_semantics,engine_failure,compute_job,schedule_phases}.py`、`tests/data/test_update_strategy_retry.py` | 已落地 |
| 手动单域同步暴露（含 6 个手动投研域） | `app/data/scheduler/jobs/__init__.py::registered_domains`、`jobs/cn/__init__.py`（CNDividendJob/CNAnnouncementsJob/CNMacroJob/CNConceptsJob/CNTradingSuspensionsJob/CNEarningsForecastJob）、`routers/{cn,hk,us}/sync.py`、`routers/{cn,hk,us}/data.py`（source-config `syncable_domains`）、`frontend/src/components/Data/SyncManager.vue`、`tests/data/test_manual_sync_domains.py` | 已落地 |
| 分析前预拉取 as_of 透传 | `app/services/analysis/prefetch.py::_prefetch_stock_data`、`app/services/analysis/executor.py::_resolve_prefetch_as_of`、`tests/services/test_analysis_prefetch_status.py` | 已落地 |
| MCP 数据查询入口 | `app/llm/mcp/data_server.py::{create_server,list_data_domains,query_data}`、`tests/data/test_mcp_data_server.py` | 已落地 |
| Skill 数据访问边界 | `docs/skill-architecture.md`、`tests/lint/test_skill_data_access_conventions.py` | 已落地 |
| 盘后全量快照时点 | `app/data/scheduler/jobs/cn/schedule.yaml::market_quotes`、`tests/data/test_scheduler_schedule_phases.py::test_market_quotes_snapshot_waits_for_after_hours_session` | 已落地（2026 交易新规后改为 15:35，等待 15:30 盘后固定价格交易结束；16:15 日线任务不变） |
| 全量同步界面语义 | `frontend/src/components/Data/SyncManager.vue`、`app/data/scheduler/jobs/base/sync_job.py::_execute_once` | 已落地（界面改为「全量重拉」，说明按唯一键幂等覆盖、不删除已有数据；后端未增加清库行为） |

## 附录 A：现有 CN 调度（`app/data/scheduler/jobs/cn/schedule.yaml` 摘要）

`trade_calendar 00:00` / `basic_info 09:00` / `daily_quotes 16:15` / `index_quotes 16:25` / `money_flow 16:30` / `daily_indicators 16:45` / `adj_factors 17:00` / `financial_data 20:00` / `factor_scores 20:15` / `market_quotes 15:35`（盘后固定价格交易结束后）。已含龙虎榜 20:50、大宗交易 21:10、两融次日 09:10、融资融券与板块行情 16:35（`schedule.yaml` 为准）。
