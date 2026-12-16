# 只读审计报告：方向一（数据层与更新机制）、方向四（预测验证/复盘）、方向五（学习进化与知识库）

- 审计日期：2026-12-17
- 审计范围：`app/data/`、`app/services/{settlement,knowledge,data_dashboard,data_quality,scheduler}_service.py`、`app/routers/{settlement,knowledge,scheduler,database}.py` 及 `cn/hk/us` 数据路由、`app/worker/`、`app/engine/` 相关调用点、`frontend/src/views/{Settlement,Knowledge,Learning,Data}`、`tests/data|services|integration|engine|lint`
- 审计方式：只读静态审计（文件阅读、`grep -rn`、Python AST 导入图分析、`ruff check`）。未执行任何写操作，未连接 MongoDB/Redis（未做实时库探针）；本报告为唯一新建文件。
- 环境限制：宿主机未安装 `import-linter`（`python3 -m pip show import-linter` → `Package(s) not found`），`lint-imports` 未能实跑；改用 `pyproject.toml` 契约文本 + `tests/lint/test_data_access_conventions.py` + AST 导入图人工核对。
- 基线静态检查：`ruff check app/data app/services/settlement_service.py app/services/knowledge_service.py app/engine/tools/datasources/knowledge.py` → `All checks passed!`（exit 0）。

## 0. 总体结论（先看这里）

1. **方向一骨架已成形，但“唯一数据流”和“分析时一致性/时效性”仍未达标**：分层目录、能力矩阵、回退/熔断/限流、检查点、新鲜度规则、巡检补数、手动触发/看板都已落地；但存在 2 处消费层直连上游豁免（板块行情 akshare/eastmoney、US 公司名 yfinance）、多个服务越层直读 `app.data.storage`、`app/data/` 内部存在共享层反向依赖与惰性循环，且缺少数据快照/数据截止点、多实例分布式锁、分析结果新鲜度展示。
2. **方向四目前只有“在线决策自动结算记分卡”**：真实分析结果 → 决策结算（T+1 开盘入场、N 日收盘出场、涨跌停不可成交、基准 alpha、Wilson 置信区间、置信度校准、错题本、结算后 LLM 反思）这一条链已实现且有测试；但用户要求的“选历史时点 → 隔离上下文重跑分析 → 对照真实走势 → 人工审核 → 统计/导出”整条验证流程基本缺失，`channel=backtest` 只有读侧过滤占位，无写入路径，无人工审核字段与页面，无时点隔离端到端证明，历史时点数据存在若干泄漏缺口。
3. **方向五目前是“新闻语料向量库 + 运行时记忆”两套半成品**：新闻语义检索注入与引用校验、分析内节点反思写入 Chroma 记忆、结算后结果反思写入 `trader_memory`（带 `resolution_date` 防前视）已有实现与测试；但方向五要求的“知识条目模型（归因/场景/置信度/版本/审核/有效期）、知识治理、复盘记录结构化生成、改进动作落地前后效果对比”均未实现；`Learning/` 页面是静态教程，与知识库无关。

---

## 1. 数据层分层与依赖方向

### 现状（已有什么，带证据）

**目录职责**（`app/data/` 下 14 个子包）：

| 子目录 | 职责 | 主要证据 |
|---|---|---|
| `sources/` | 上游 Provider + Adapter，按 `cn/hk/us` 分市场，`base/` 定义 `BaseProvider`/`BaseAdapter` | `app/data/sources/base/provider.py:14`、`app/data/sources/base/adapter.py:32`、`app/data/sources/__init__.py:10-29` |
| `processor/` | `FallbackRouter`（多源回退）、`CircuitBreaker`、`RateLimiter`、`Validator`、`Normalizer`、`RetryPolicy`、`aggregation` | `app/data/processor/fallback_router.py:96`、`circuit_breaker.py:97`、`rate_limiter.py:62`、`validator.py:34` |
| `storage/` | MongoDB 仓储、索引定义、Redis 锁/队列/计数、进程内 `TTLCache` | `app/data/storage/mongo/collections.py:1-9`、`index_definitions.py:1-20`、`app/data/storage/redis/locks.py:58`、`cache/memory_cache.py` |
| `schema/` | 标准 Schema（`base/` 公共字段与类型、`domains/` 17 个域、`markets/` 市场元数据） | `app/data/schema/domains/__init__.py:3-20`、`schema/base/common_fields.py:34-59` |
| `core/` | 统一门面 `DataInterface`、读取 `Reader`、按需刷新 `DataRefreshService`、能力注册、复权读取、健康计算 | `core/interface.py:54`、`core/reader.py:86`、`core/refresh_service.py:73`、`core/registry/capability.py:10` |
| `scheduler/` | APScheduler 引擎、调度 YAML、检查点、依赖图、监控、新鲜度巡检、刷新队列消费 | `scheduler/engine.py:17`、`scheduler/freshness_patrol.py:78`、`scheduler/refresh_consumer.py:24`、`scheduler/jobs/*` |
| `sync/` | 多源基础信息同步、实时行情入库、A 股完整性检查、HK/US 辅助同步 | `sync/multi_source_basics_sync_service.py:59`、`sync/quotes_ingestion_service.py`、`sync/cn_data_integrity_service.py:64` |
| `monitoring/` | 源健康、完整性、告警 | `monitoring/source_health.py`、`monitoring/completeness.py`、`monitoring/alerts.py` |
| `config/` | 能力矩阵/优先级/新鲜度规则/限流/健康参数 5 份 YAML | `app/data/config/*.yaml` |
| `query/` | 筛选查询 | `app/data/query/screening_query.py` |
| `factors/` | L0 因子计算引擎与打分（含 as_of）。 | `app/data/factors/engine.py:93` |
| `knowledge/` | 新闻语料向量知识库（索引、检索、引用统计） | `app/data/knowledge/__init__.py:1-42` |
| `scripts/` | 集合初始化、单版本去重脚本 | `app/data/scripts/init_collections.py`、`dedupe_for_single_version.py:11-12` |

**依赖方向（AST 顶层导入图 + 惰性导入人工核对）**：

- 正常方向：`schema` ← `sources.base` ← `sources.*` ← `processor.fallback_router` ← `scheduler.jobs` / `core.refresh_service`；`core` → `storage.*`；`scheduler` → `storage.*`；`services/routers/engine` → `core.interface`。
- **同层反向依赖**：`app/data/core/health.py` 被 `core` 内部导入、同时依赖 `config`（AST：`core.health.py -> config`）；`core.registry -> config, schema.base, storage.cache, storage.mongo`（AST 输出）。
- **惰性循环依赖（功能上形成环，靠函数内 import 规避）**：
  - `core/interface.py` 在方法内导入 `refresh_service` 之外的 `processor.fallback_router`、`scheduler.engine`、`knowledge.retrieval`、`query.screening_query`、`storage.mongo`（`core/interface.py:167-172, 286-308, 411-470` 等；AST 顶层仅 `core.errors/core.reader/core.refresh_service/.../storage.cache.memory_cache`）。
  - `core/refresh_service.py` 在 `_get_repo` 内反向导入 `core.interface.DataInterface`（`core/refresh_service.py:397-408`），而 `interface` 顶层持有 `refresh_service`。
  - `sources/cn/stock_name_utils.py` 在函数内导入 `app.data.core.interface.DataInterface`（`app/data/sources/cn/stock_name_utils.py:24,117`）→ `sources` 反向依赖 `core`。
  - `core/adjusted.py` 使用 `core.interface`；`core/interface.py` 对外暴露复权读取入口（`core/adjusted.py:97-128`）。
  - `scheduler/engine.py` 在 `_register_all_jobs` 内惰性导入 `scheduler.jobs.*`（`scheduler/engine.py:61-72`），`scheduler/jobs/base/sync_job.py` 再惰性导入 `core.reader.Reader._get_repo`（`scheduler/jobs/base/sync_job.py:204-210`）。
  - `knowledge/indexer.py`、`retrieval.py` 从 `app.data.knowledge` 包导入自身导出的符号（AST 报告 `knowledge.indexer -> knowledge`、`knowledge.retrieval -> knowledge` 的自引用环，属包 `__init__` 再导出引起）。
- **跨层调用私有接口**：`refresh_service._get_repo` 调用 `DataInterface.get_instance().reader._get_repo(domain)`（`app/data/core/refresh_service.py:397-408`）；`BaseSyncJob._write_records` 同样调 `Reader()._get_repo`（`sync_job.py:199-210`）；`routers/cn/data_viewer.py:51` 直接调 `Reader`（豁免标记在文件首行）。

**契约与静态检查现状**：

- `pyproject.toml:107-130` 只定义 2 条 import-linter 契约：`app.routers` 禁止 `app.data.storage/sources`、`app.engine` 禁止 `app.data.storage`（`allow_indirect_imports=true`），**没有覆盖 `app/services`、没有覆盖数据层内部子包边界**。
- `tests/lint/test_data_access_conventions.py:23,26-40,98-136` 为 pytest 强制的消费层守卫（`ENFORCE=True`）：禁止消费方 import `tushare/akshare/baostock/yfinance/finnhub/alpha_vantage`，禁止 import `app.data.sources/processor/storage/core.reader` 内部实现；采用 `# data-access-exempt:` 文件头豁免机制，并做豁免清单快照（`test_data_access_conventions.py:138-198`）。当前豁免清单里有 42 个文件（`test_data_access_conventions.py:150-190`），其中包括 `engine/orchestrator/agents.py`、`engine/tools/datasources/china_market.py`、`services/config/data_source_service.py`、`services/knowledge_service.py`、`services/settlement_service.py` 等。
- **越层直读 `app.data.storage` 的消费方（均带豁免或未受 lint-imports 覆盖）**：`services/auth_service.py:103,131`（Redis）、`services/cache_service.py:13-14`、`services/chat/chat_service.py:17`、`services/chat/conversation_runner.py:18`、`services/chat/tools.py:18`、`services/enhanced_screening_service.py:248-249`（Mongo 句柄）、`services/knowledge_service.py:23`（`NewsRepo`）、`services/screening/strategy_service.py:14-15`、`services/screening/insight_service.py:18-22`；`routers/screening.py:14` 直接引用 `app.data.schema.domains.factor_scores.FACTOR_FIELDS`；`routers/stocks.py:237,315` 引用 `app.data.processor.aggregation.aggregate_period`、`:625` 引用 `app.data.sync.quotes_ingestion_service.QuotesIngestionService`。
- 设计文档自身也承认“文档=当前实现+演进方向”，并列出未闭环项（`docs/全市场股票数据架构设计文档.md:891-912`）。

### 与目标的差距

1. 模块边界缺契约保底：`services` 层大量直读 `storage/repo`，只有 pytest 文件头豁免而无 import-linter 覆盖面；数据层内部无单向依赖约束。
2. `DataInterface` 仍是“按域拼装的薄门面”，对 MCP、Skill、工具层、预测验证、知识库没有统一的领域服务契约；多个消费入口各自封装 `read_with_refresh` 或直调数据层。
3. `import-linter` 可在宿主机运行的环境未就绪，文档—代码对应表缺一份可机器校验的清单。
4. 实时行情虽经 `market_quotes/intraday_quotes` 入标准库，但板块行情仍绕过标准库（见第 3 节）。

### 差距清单
1. 【契约】把 `pyproject.toml` 的 import-linter 扩展为：`app.services` 禁 `app.data.storage/sources`（白名单显式声明）、`app.data` 子包之间声明单向分层（`core` 不得被 `sources` 反向导入），并在部署/CI 容器内实跑 `lint-imports`。
2. 【分层】拆掉 `core.interface ↔ core.refresh_service`、`sources → core.interface`、`scheduler.jobs → Reader._get_repo` 的惰性反向依赖，改为 `core` 内部显式注入/公开写接口。
3. 【越层】把 42 个豁免文件按“应用层集合直连 / 运维连接 / 业务数据越层”三类拆清，业务数据越层的改为 `DataInterface` 公开方法（或领域 service）。
4. 【契约测试】为 MCP、Skill、LLM 工具三入口补一组契约测试，断言三者只经 `DataInterface`（及 `app.data.knowledge` 公开包）取数。

---

## 2. 数据源接入现状

### 现状（已有什么，带证据）

**已接入的 Provider/Adapter**（能力矩阵 `app/data/config/capability_matrix.yaml`，目录 `app/data/sources/`）：

- **CN（3 个）**：`tushare`（`sources/cn/tushare/`，能力最全，含 `trade_calendar`/`index_quotes`/三表财务/龙虎榜/大宗/两融/资金流/新闻）、`akshare`（`sources/cn/akshare/`，12 个 `adapt_*` 方法：`adapter.py:63-409`）、`baostock`（`sources/cn/baostock/`，仅 basic_info/daily_quotes/financial_data/adj_factors，`adapter.py:41-131`）。
- **HK（4 个）**：`tushare_hk`、`akshare_hk`、`yfinance_hk`、`tencent_hk`。
- **US（4 个）**：`finnhub`、`yfinance`、`tushare_us`、`alpha_vantage`。
- 默认优先级见 `app/data/config/default_priorities.yaml:4-45`：CN 默认 `tushare → akshare → baostock`；HK 默认 `tushare_hk → akshare_hk → yfinance_hk → tencent_hk`；US 默认 `yfinance`（行情）/`finnhub`（基础信息与新闻）/`tushare_us`（复权、财务）。
- 限流与熔断参数按源配置：`app/data/config/source_limits.yaml`（tushare 200 次/分、akshare 120 次/分、baostock 50 次/分、yfinance 60 次/分等；Tushare 三市场独立 Token 环境变量）。

**未接入 / 仅以旁路存在的源**：

- **EFinance：未接入**（`grep -rn "efinance"` 在 `app/`、`config/`、`docs/` 无命中）。
- **东方财富：没有独立 Provider/Adapter，不在能力矩阵**；仅有两个旁路用途：作为 `akshare` API 层内部 fallback（`sources/cn/eastmoney/direct.py`，被 `sources/cn/akshare/api/quotes_batch.py:53,70`、`api/anti_scraping.py:24,38` 导入），以及被 `app/engine/tools/datasources/china_market.py:106` 的板块行情兜底直接调用。
- **新浪 / 腾讯**：新浪日线作为 `akshare.api.daily_quotes.py:46-75` 在东方财富 `stock_zh_a_hist` 网络异常时的内部回退（仍是 `data_source=akshare`）；腾讯仅 `tencent_hk`（HK 行情），A 股腾讯实时源未接入为 provider。
- **通达信类渠道**：未接入。

**AKShare 口径问题（带证据）**：

1. **0 值被 `or` 吞掉**：adapter 全篇用 `get("x") or get("y")` 做中英文字段兜底，而 `0`/`0.0` 在 Python 中是假值，合法零值会被跳过并回落到下一个候选或 `None`。例：`adapt_daily_quotes` 的 `close/pre_close/pct_chg/change/open/high/low/volume/amount/turnover_rate`（`app/data/sources/cn/akshare/adapter.py:103-127`）、`adapt_market_quotes`（`:291-311`）、`adapt_money_flow`（`:340-361`）、`adapt_margin_trading`（`:363-383`）、`adapt_dragon_tiger`（`:385-407`）、`adapt_block_trade`（`:409-432`）。典型后果：涨跌幅为 0 的交易日 `pct_chg` 会变成 `None`；成交量为 0/缺失搞混。
2. **成交量/成交额单位未统一**：设计文档要求“金额统一为元、成交量统一为股”（`docs/全市场股票数据架构设计文档.md:409-413`）；Tushare adapter 明确做 `vol: 手 → 股（×100）`、`amount: 千元 → 元（×1000）`（`app/data/sources/cn/tushare/adapter.py:5-7,139-146`）；`akshare` 的日线/快照/分钟线 adapter **未做手→股换算**（`adapter.py:125-126,295,334`），且单测把“无换算”固化为期望（`tests/data/test_adapters_cn.py:98-108` `test_adapt_daily_quotes_no_conversion`）；只有大宗交易做了万股/万元 ×10000（`adapter.py:420-432`）。AKShare `stock_zh_a_hist` 的“成交量”按 AKShare 口径为手（标注：推断，需实测一条记录与 Tushare 同行比对确认），一旦源回退在 akshare/tushare 间切换，同一标准字段的量纲不一致。
3. **缺失处理不完整**：`adapt_daily_quotes` 会跳过缺 symbol/缺 trade_date 的行（`adapter.py:92-100`），但 `adapt_money_flow/margin_trading/dragon_tiger/block_trade/intraday_quotes` 未校验 `trade_date`/`symbol` 是否为空就构造 Schema（如 `:315-338, 340-361, 385-407`）；`Date` 解析返回 None 时可能把无效行交给下游 validator 而非在 adapter 层丢弃。
4. **财务公告日缺失**：AKShare 批量财务接口提取了 `ann_date` 字段目录（`app/data/sources/cn/akshare/api/financial.py:31,76-85,115-152`），但 `adapt_financial_data` 的 schema 映射没有填 `announce_date`（`adapter.py:209-238`；Schema 有此字段 `app/data/schema/domains/financial_data.py:16`）。这直接让 AKShare 来源的财务数据无法做按公告日的时点过滤（影响方向四）。
5. **同一 `data_source=akshare` 下混两种上游**：东方财富 `stock_zh_a_hist` 失败时回退新浪 `stock_zh_a_daily`（`app/data/sources/cn/akshare/api/daily_quotes.py:46-75`），两接口列结构与单位口径可能不同，入库后 `data_source` 都写 `akshare`，无法在数仓里审计来自哪个上游。
6. **设计文档与选型报告缺位**：仓库内没有方向一要求的 A 股免费主打源对比报告（`docs/research/` 目前只有 `2026-12-17-research-data-update-timing.md`）；默认优先级仍以 Tushare 为主源。

### 与目标的差距

1. 统一口径未落地到 adapter：0 值、单位（手/股）、缺失校验、字段方言（中英混用 `or` 兜底）仍是散落逻辑，无逐域字段口径测试矩阵。
2. 财务数据缺公告日 → 历史时点隔离的必需字段缺失。
3. 未做免费稳定主打源的对比选型与回退方案文档；EFinance/东财独立源未评估接入。
4. 无独立的源调用/响应版本审计，回退到哪个上游不可追溯（`data_source` 粒度只有 `akshare`）。

### 差距清单
1. 【口径】把 AKShare adapter 的 `get(a) or get(b)` 改为显式 `_first_not_none(a, b)`，并为全部 adapter 补 0 值单测（`close=0 / pct_chg=0 / volume=0`）。
2. 【单位】按域统一单位表（成交量=股、成交额=元、市值=元、比率=%），AKShare `stock_zh_a_hist` 若确为“手”则 ×100，并同步改 `tests/data/test_adapters_cn.py:98-108`；给 Tushare/AKShare 同标的同日行情写一条交叉一致性测试。
3. 【缺失】所有 adapter 统一校验唯一键（symbol + 日期）非空，失败行计数并丢弃，不传脏行进仓储。
4. 【财务公告日】AKShare 财务 adapter 映射 `announce_date`（取 `ann_date`/“最新公告日期”），并对存量数据补采；无公告日的记录不得参与历史时点分析（或标注为不可用于 PIT）。
5. 【源选型】补一份 A 股主打源对比报告（AKShare/BaoStock/EFinance/东财/新浪/腾讯…，含稳定性、限频、历史深度、字段完整性、维护状态），并把结论落到 `default_priorities.yaml`；东财板块行情收编为标准域。

---

## 3. 消费层是否存在「查库不到直连上游兜底」

### 现状（已有什么，带证据）

用 `grep -rn "app\.data\.sources|import akshare|import tushare|import baostock|import efinance|import yfinance|requests|httpx"` 扫 `app/engine`、`app/services`、`app/routers`、`app/worker`，命中如下：

**真正的取数兜底（违反“唯一数据流”）**：

- `app/engine/tools/datasources/china_market.py:7-8`（文件头声明 `data-access-exempt`）、`:88-115`：板块行情直接 `import akshare as ak; ak.stock_board_industry_name_em()`，失败再 `from app.data.sources.cn.eastmoney.direct import fetch_em_board_direct`。标准库里没有板块行情域，该工具绕开数据层。
- `app/engine/orchestrator/agents.py:10`（豁免标记）、`:438-489`：公司名解析 US 分支库里查不到时，在 `_get_us_company_name` 里 `import yfinance as yf` 直连外部，且不写回标准库（`:471-479` 注释明示）。

**运维/配置类直连（不是业务取数，但也是直连源 SDK）**：

- `app/services/config/data_source_service.py:251,265,357,415,418,459,462,530,540,572,735,759-770`：数据源配置页的连通性测试，直接调用 `tushare`/`akshare`/`baostock`/`requests`。文件头 `data-access-exempt` 标注为“数据源连通性测试功能（需直读源配置）”。
- `app/services/config/market_service.py:245,276`：市场分类目录管理的外部请求；`app/services/config/llm_service.py` 多处 `requests` 为 LLM 厂商连通测试（非股票数据）。
- `app/engine/tools/skill/marketplace.py:23,94,121`：Skill 市场 HTTP，与股票数据无关。

**取数已收敛到数据层的消费方（正面证据）**：

- LLM 工具层统一走 `app/engine/tools/common/data_access.py:48-`：`read_with_refresh` 调用 `DataInterface.read(auto_refresh=True, refresh_timeout=timeout, ...)`；调用点：`datasources/market.py:69,208,280,358`、`fundamentals.py:21,83,122,140,240,305`、`capital_flow.py:52,109`、`news.py:16,46`、`china_market.py:177,182,239,242`（龙虎榜/大宗已走标准库）、`tools/datasources/knowledge.py:101`（走 `di.kb_search`）。
- `app/engine/agents/utils/toolkit_news.py:18-40` 的 `get_finnhub_news` 虽叫 finnhub，实际调用 `toolkit_helpers.py:75-85` → `DataInterface.read("US", "news", ...)`，未直连。
- `app/routers/cn/data.py:12` 等三市场数据管理路由使用 `DataInterface`/`CapabilityRegistry`；`app/services/data_dashboard_service.py:1-9`、`data_quality_service.py:1-9` 都只调 `DataInterface`。
- `tests/lint/test_data_access_conventions.py:98-136` 在 `ENFORCE=True` 下强制扫全部 `app/`（白名单前缀与豁免标记除外）：禁 `FORBIDDEN_SDKS` 与 `app.data.{sources,processor,storage,core.reader}` 内部导入；`test_exempt_files_snapshot` 锁住豁免清单。

### 与目标的差距

1. 仍存在 2 处功能性的绕库直连（板块行情、US 公司名），且被正式纳入豁免快照，属于“把例外固化成常态”。
2. 上述直连与 `data-access-exempt` 的存在说明“标准库缺域（板块）/缺补数写回路（US basic_info）”时没有强约束阻断。
3. `app/services` 的越层直连 storage（见第 1 节）虽非上游 API，但同样破坏“消费层只经数据层公开接口”的原则。

### 差距清单
1. 【板块行情】在 `schema/domains/` 新增板块/行业行情域（或行业成分与快照域），补 Provider/Adapter/Repo/Reader/调度，`china_market.py:88-115` 改为 `read_with_refresh`，并移除该文件豁免。
2. 【US 公司名】去掉 `agents.py:471-489` 的 yfinance 直连；改为对 US `basic_info` 调 `di.read(auto_refresh=True)` 补数，或返回 `ticker` 占位并在结果标注数据缺失。
3. 【护栏】把豁免标记从“文件级放行”收紧为“函数级 + 过期日期 + 工单号”，并在 pytest/lint 中禁止新增业务取数类豁免；把 `services/config/data_source_service.py` 的连通测试限定在配置 API 命名空间下。

---

## 4. 数据域与集合

### 现状（已有什么，带证据）

**标准 Schema 域（`app/data/schema/domains/__init__.py:3-20`）**：`basic_info`、`trade_calendar`、`daily_quotes`、`index_quotes`、`daily_indicators`、`adj_factors`、`corporate_actions`、`financial_data`、`market_quotes`、`news`、元数据（`sync_checkpoints`/`sync_events`/`source_health`）、`money_flow`、`margin_trading`、`dragon_tiger`、`block_trade`、`intraday_quotes`、`factor_scores`。另有 `screening_recommendations`、`screening_insights` 集合由 `collections.py` 定义但没有独立 schema 文件（`app/data/storage/mongo/collections.py:29-31`）。

**MongoDB 集合名（`app/data/storage/mongo/collections.py:11-64`）**：

- 业务集合 21 个：`stock_basic_info`、`trade_calendar`、`stock_daily_quotes`、`index_daily_quotes`、`stock_daily_indicators`、`stock_adj_factors`、`stock_corporate_actions`、`stock_financial_data`、`market_quotes`、`stock_news`、`stock_connect_status`、`stock_southbound_holding`、`stock_pre_post_market`、`stock_intraday_quotes`、`stock_money_flow`、`stock_margin_trading`、`stock_dragon_tiger`、`stock_block_trade`、`stock_tushare_universe`、`stock_factor_scores`、`screening_recommendations`、`screening_insights`。
- 市场后缀：CN 无后缀，HK `_hk`，US `_us`（`collections.py:44-70` `get_collection_name`；未知 market 会抛 `ValueError`）。
- 元数据集合 7 个（`collections.py:33-43`）：`sync_checkpoints`、`sync_events`、`source_health`、`system_configs`、`system_secrets`、`kb_index_state`、`kb_citation_stats`。
- 唯一索引定义唯一事实源在 `app/data/storage/mongo/index_definitions.py:27-`，统一**不含 `data_source`**，即“回退覆盖同自然键，只保留当前版本”（`index_definitions.py:10-15`，测试 `tests/data/test_index_definitions.py:35,87`）。

**更新频率/调度配置位置**：

- 调度计划：`app/data/scheduler/jobs/cn/schedule.yaml`、`hk/schedule.yaml`、`us/schedule.yaml`（cron + timezone + mode + source + depends_on + description）；引擎加载入口 `scheduler/engine.py:75-119`。
- 能力矩阵：`app/data/config/capability_matrix.yaml`；默认优先级：`default_priorities.yaml`；新鲜度规则：`freshness_rules.yaml`；限流/熔断：`source_limits.yaml`；健康判定：`data_health.yaml`。
- 非域级任务在 `app/worker/scheduler_setup.py:33-155` 硬编码注册（基础信息同步、实时行情入库、A 股完整性检查、知识库增量索引、选股每日推荐、HK/US 辅助任务）；结算任务在 `app/main.py:360-377` 注册为每日 20:30。

**与设计文档的偏差**：

- 文档的“A 股业务集合”只列了 8 个核心集合（`docs/全市场股票数据架构设计文档.md:390-401`），代码实际是 21 个；文档未覆盖资金流/两融/龙虎榜/大宗/分钟线/因子/筛选集合。
- 文档写 `updated_at` 为 `datetime`（`docs/全市场股票数据架构设计文档.md:216-226`），代码 `CommonFields.to_db_doc` 写 ISO 8601 **字符串**（`app/data/schema/base/common_fields.py:40,56-57`），且存量库混有 datetime 对象（`core/reader.py:32-53` 专门做归一）。
- 未列入调度 yaml 的域：CN `intraday_quotes`（Job 类存在 `scheduler/jobs/cn/__init__.py:129` 但 `cn/schedule.yaml` 无条目，仅按需刷新）；HK `connect_status`/`southbound_holding` 已从 yaml 摘除（注释 `hk/schedule.yaml` 上部），US `adj_factors`/`pre_post_market` 已从 yaml 摘除（注释 `us/schedule.yaml` 中部），但 capability_matrix 仍声明这些域部分源为 `full`。
- 方向一要求的“每个域的主键/索引/更新频率/数据来源/质量校验/保留策略”尚未形成与文档一致的单表；保留策略、数据域版本、公告/研报评级/宏观等调研补充域尚未定义（当前无公告独立域，公告混在 `stock_news.type=announcement`）。

### 与目标的差距

1. 数据域覆盖不完整：没有独立的公告、股东股本、分红（仅有 `corporate_actions` 粗粒度）、估值、研报评级、宏观政策、概念题材、板块行情等域；财务仅合并 `statement_type=indicator/income/...` 单表。
2. 文档与实际集合/字段类型/调度不一致，缺“文档—代码对应表”。
3. 能力矩阵声明与调度 yaml 实际启用域不一致（存在“声明 full 但未调度”的域）。

### 差距清单
1. 【数据域】按方向一清单补齐域定义（公告、股东股本、分红、研报评级、宏观、概念题材、板块行情），每域给出主键/索引/更新频率/来源/校验/保留策略并入库。
2. 【文档同步】用脚本从 `collections.py`、`index_definitions.py`、三份 `schedule.yaml` 生成“域→集合/唯一键/调度/新鲜度/源”对应表，替换设计文档中的过时表格。
3. 【一致性】用测试断言 `capability_matrix.yaml` 中每个 `full/partial` 源都有对应 provider 且已注册，未调度的域显式标注“按需/停用原因”。
4. 【字段类型】在文档和读取层统一 `updated_at` 为 ISO 字符串或统一 datetime，并在迁移后删除混型兜底。

---

## 5. 调度与刷新机制

### 现状（已有什么，带证据）

**调度引擎（`app/data/scheduler/` + `app/worker/`）**：

- **APScheduler 按市场 YAML 注册**：`SchedulerEngine` 加载三市场 `schedule.yaml`，生成 `CronTrigger`，每个 job 设 `max_instances=1`、`misfire_grace_time=300`（5 分钟内补跑，超过丢弃）、`coalesce=True`（`scheduler/engine.py:17-47,75-127`）。
- **交易日历识别**：行情类域（`MARKET_DATA_DOMAINS`）在 `BaseSyncJob.execute` 先查 `is_trading_day(market)`，非交易日直接跳过，除非手动 `force_sync`（`scheduler/jobs/base/sync_job.py:76-79`；`scheduler/jobs/base/compute_job.py:72`）。
- **盘前/盘中/盘后**：靠 cron 时间表达（如 CN 日线 16:15、复权因子 17:00、财务 20:00、盘前两融 09:10、港元 18:30），无单独“盘前/盘中/盘后策略对象”或半日市判断逻辑（`jobs/{cn,hk,us}/schedule.yaml`）。实时行情入库是独立 interval 任务 `QuotesIngestionService`（`worker/scheduler_setup.py:109-120`）。
- **依赖编排**：`depends_on` 递归先跑依赖域（`engine.py:130-170`），依赖域正在运行时跳过（`:138-145`），依赖递归不继承手动触发的 `force/mode/source`（`:146-151`）。
- **检查点/幂等/增量**：`BaseSyncJob` 读 `sync_checkpoints` 的 `scheduled` 检查点决定 `incremental` 起点或 `full` 从 `1970-01-01` 开始（`sync_job.py:82-94`）；逐符号并发受 `Semaphore` 限制（`:110-140`）；写仓储 `upsert_many` 按域唯一键 `$set+upsert` 覆盖（`storage/mongo/repositories/base.py:46-60`）；成功后写检查点并落 `SYNC_SUCCESS` 事件，失败落 `SYNC_FAILED`（`sync_job.py:149-188`）。
- **停机补偿/追赶**：`freshness_patrol` 启动 120 秒后跑一次 + 每 30 分钟巡检（`scheduler/freshness_patrol.py:9-24,262-312`；`app/main.py:379-404`）；按检查点日期对比“应有最新交易日”（含各域收盘后就绪窗 `_DOMAIN_READY_AFTER_CLOSE`、`_CALENDAR_DAY_TOLERANCE`，`freshness_patrol.py:60-73`），落后即调 `engine.trigger_job` 补数（`:202-260`）；巡检自身 `asyncio.Lock` 防重入（`:202-206`）。
- **监控与观测**：`SchedulerMonitor` 记录运行中任务、超时检测（默认 1 小时）、卡住任务（检查点 3 天）、执行统计（`scheduler/monitors.py:44-60`；`main.py:343-348` 启动）；同步事件集合 `sync_events`（`metadata_repo.py:106-128`）；域健康三支柱 `DataInterface.get_domain_health`（`core/interface.py:548`），源健康 `get_source_health`（`:510`），看板服务 `services/data_dashboard_service.py:26-72`，质量检查 `services/data_quality_service.py:11-28`。
- **人工触发与单域重刷**：
  - `POST /api/{market}/data/refresh/{symbol}`（`routers/cn/sync.py:49`、`hk/sync.py:44`、`us/sync.py:43`）→ `DataInterface.refresh`（需管理员）；
  - `POST /api/{market}/data/sync/{domain}`（`cn/sync.py:107`、`hk/sync.py:101`、`us/sync.py:100`）+ `GET /sync/status`、`/sync/events`（`cn/sync.py:154,184` 等），对应 `DataInterface.trigger_sync/get_sync_status/get_sync_events`（`core/interface.py:411,492,502`）；
  - 通用调度器 `POST /api/scheduler/jobs/{job_id}/trigger`（`routers/scheduler.py:169-204`）、暂停/恢复/执行历史（`scheduler.py:38-393`；`services/scheduler_service.py:53-1036`）；
  - 数据看板/质量/源健康/配置 UI 接口：`routers/{cn,hk,us}/data.py:31-200`；前端 `frontend/src/views/Data/index.vue`（含“同步管理”页签）与 `frontend/src/api/marketData.ts:13-15,221-225`。
- **分布式锁**：按需刷新 `DataRefreshService._refresh_domain` 用 `DistributedLock(f"lock:{market}:{domain}:{symbol}", ttl=timeout)`，`acquire_with_wait(max_wait=5)`，拿不到返回 `skipped`（`core/refresh_service.py:267-281`；锁实现 `storage/redis/locks.py:58-175` 优先 Redis、降级进程内存锁）。
  - **缺口**：`BaseSyncJob` / `SchedulerEngine` 的定时与手动域级同步**没有使用 DistributedLock**，仅靠进程内 `max_instances=1` 与 `SchedulerMonitor` 运行列表；`engine.run_job_now` 源码注释自认“检查与注册之间存在非原子窗口，手动触发场景可接受，不引入分布式锁”（`scheduler/engine.py:274-300` 左右）。Web 进程与 Worker 若都启动 `_init_scheduler`，存在重复同步风险。
- **失败重试**：`BaseSyncJob` 单次失败直接记 `SYNC_FAILED` 返回，不在 job 内重试（`sync_job.py:179-188`）；重试只存在于 `FallbackRouter` 的源级重试策略（`processor/retry_policy.py`，参数 `source_limits.yaml` 的 `retry` 块）；跨轮次自愈靠次日 cron 窗口重叠 + freshness patrol。
- **数据新鲜度检查流程**：
  - `DataInterface.read`（`core/interface.py:113-217`）→ `Reader.get_data`（`core/reader.py:150-325`）→ `check_freshness`（`reader.py:524-624`）：按 `freshness_rules.yaml` 的 `time_window` 或 `trading_day_after_close`（用 `get_latest_trade_day` 对照记录 `trade_date`）判 `FRESH/STALE/UNKNOWN`。
  - `STALE` 且有 symbol 时 `notify_refresh_async` 写 Redis 刷新队列（`reader.py:322-324,628-636`）；后台 `refresh_queue_consumer_loop` 每 5 秒轮询消费，每次直接调 `di.refresh(..., timeout=30)`，失败只记日志（`scheduler/refresh_consumer.py:24-85`）。
  - `read(auto_refresh=True, refresh_timeout=30)` 只在“库空/首读异常”时同步触发 `di.refresh(force=True)` 后重读一次；**stale 不会同步等待刷新**，即返回值带 `freshness: STALE` 由调用方自理（`core/interface.py:160-217`）。
  - 工具层 `read_with_refresh` 把 `refresh` 摘要中的 `failed/timeout/skipped/refreshed` 转成异常或错误提示（`tools/common/data_access.py:17-45,48-100`），区分“正常无记录 no_data”与“取数失败”。
- **分析前自动刷新与超时**：
  - 分析执行器默认（`parameters.prefetch_data` 默认 True）调 `_prefetch_stock_data` → `di.refresh(market, symbol, domains=None, force=False, timeout=60)`（`services/analysis/executor.py:537-556`；`services/analysis/prefetch.py:28-71`）。超时是**按域 60 秒**（`refresh_service.py` 的 `asyncio.wait_for(router.fetch, timeout=timeout)`），并发全部域；失败只 `logger.warning`，**不阻断分析**（`executor.py:551-552` 注释“失败（不影响分析，使用现有数据）”）。另 `force=False` 时冷却 5 分钟内的域直接 `fresh`（`refresh_service.py:260-263`）。
  - 分析日期范围：`get_trading_date_range(analysis_date, lookback_days=10)` 在 `executor.py:584-585` 只赋值并打日志，后续未再使用（grep 仅此两行）。
- **数据截止时间/快照/版本**：**未实现**。分析结果与报告中没有“数据截止时间/新鲜度/快照号”字段（`grep` Analysis 前端与报告导出无 `freshness/数据截止` 命中；仅 `DataOverview.vue:174,299-300,460-471` 数据管理页有 freshness 展示）。`workflow_snapshot` 只是工作流规格快照（`tests/services/test_analysis_snapshot.py:15`），不是数据快照。按需刷新/整只替换对 `adj_factors` 直接 `replace_symbol`（`refresh_service.py:384-397`），无版本留存。

### 与目标的差距

1. **无多实例防重**：域级定时同步/手动同步仅靠单进程 `max_instances=1`，无分布式互斥/选主。
2. **无数据截止时间与快照一致性**：同一次分析多次取数没有统一截止点/快照标识；分析报告不展示数据截止时间与新鲜度；历史时点分析无隔离。
3. **分析前刷新超时/失败不透明**：prefetch 失败只告警并继续用旧数据，不向结果写入“数据过期/缺失”状态；`force=False` 冷却 + 仅库空补数，分析法没有统一的“按域策略检查过期并等待”状态机。
4. **新鲜度状态仅两态**（FRESH/STALE/UNKNOWN），无“数据版本/更新时间/数据截止时间/新鲜度状态”的结构化契约对象返回给分析。
5. **调度缺少盘前/盘中/盘后/半日市模型**；非交易日仅靠 `is_trading_day` 跳过，没有“非交易日维护任务”的显式计划；失败任务无自动重跑队列（只能等巡检/次日 cron）。
6. **配置散落**：非域级任务时间/开关散落在 `scheduler_setup.py` 与 `main.py`，与“更新策略写入配置，不硬编码”有距离。

### 差距清单
1. 【分布式锁】给 `SchedulerEngine._run_job_with_dependencies`（含依赖域）加 `DistributedLock("lock:sync:{market}:{domain}", ttl=...)`，拿不到锁直接跳过并记事件；补多进程/多实例并发单测。
2. 【数据截止/快照】在 `DataInterface.read` envelope 增加 `data_cutoff`（该批数据业务日/更新时间）与 `snapshot_token`（分析任务起始时间戳）；分析任务内固定“截止到 analysis_date”的读取策略并在报告/前端展示。
3. 【分析前刷新状态机】prefetch 返回每域状态（refreshed/fresh/stale/failed/timeout）并写入分析结果/事件流；失败或超时时在报告显式标注“以下数据域为旧数据/缺失”，不再静默降级；把 `force=False` 的 5 分钟冷却与新鲜度判定解耦。
4. 【触发策略配置化】新增 `update_strategy.yaml`（域→模式/时间窗/优先级/重试/退避/补采/删除前保留），非域级任务（完整性检查、KB 索引、结算、推荐）也迁入统一注册表。
5. 【失败重跑】为 `SYNC_FAILED` 域事件建失败任务表 + 带退避的自动重跑（限额），巡检之外支持单域失败重试；对非交易日维护任务（质量检查、去重、索引）给出明确 cron。
6. 【可观测】把 `sync_events`、`source_health` 接入看板到域/源/任务维度（当前 dashboard 只聚合域健康和源健康），并开放“单域全量重刷/按时间段回补”管理 API 的 mode/source 参数校验与审计。

---

## 6. 历史数据不可污染

### 现状（已有什么，带证据）

- **有 as-of 的零散能力**：
  - `DataInterface.read_latest(..., as_of_date=...)` / `Reader.read_latest`：只取排序键 `<= as_of_date` 的最近一条（`core/interface.py:219-234`，`core/reader.py:381-401`；单测 `tests/data/test_adjusted_quotes.py:194`）。
  - 复权读取 `read_daily_quotes_adjusted` 在复权因子缺失/窗口前用“之前最近一行因子”做前向与 as-of（`core/adjusted.py:97-128`）。
  - 知识库向量检索 `kb_search(as_of=...)` 用 `publish_ts <= cutoff` 过滤（`data/knowledge/retrieval.py:44-49`；单测 `tests/data/test_knowledge_kb.py:117,134`）；`app/engine/tools/common/param_validators.py:160-190` 的 `validate_date_window` 禁止参数 `end_date > as_of`；新闻工具 `_filter_news_asof` 过滤未来新闻（`tools/datasources/news.py:133-150`）；行情工具用 `current_date` 锚定窗口（`tools/datasources/market.py:35-38,105-106`）。
  - 因子引擎 `as_of` 过滤：行情窗口截止 `trade_date`、财务因子按“公告日期 ≤ as_of”过滤未来公告（`data/factors/engine.py:93-102,167-173,433-455`）；财务因子 schema 注释亦说明无公告日的旧行无条件参与（`schema/domains/factor_scores.py:11`）。
  - 记忆检索 `fetch_memory_brief(as_of=...)` 过滤 `resolution_date > as_of` 的教训（`engine/agents/utils/memory.py:459-486`；单测 `tests/engine/test_memory_asof.py:19-47`）。
  - 结算记录注明了 `exit_date <= as_of` 是防前视门槛（`services/settlement_service.py:10-14`）。
- **版本/更新时间字段**：业务集合公共字段只有 `symbol/market/data_source/updated_at`（`schema/base/common_fields.py:34-58`），`updated_at` 每次 upsert 都被覆盖为当前时间（`to_db_doc` 内 `datetime.now(timezone.utc).isoformat()`；`base.py:46-60`）。
- **更正审计**：未发现业务集合的历史版本表/更正审计表（`grep audit/version` 只命中 `chat_usage_audit` 与索引定义里的无关 `version` 字段，`storage/mongo/index_definitions.py:168`）。`sync_events` 只记 `SYNC_START/SUCCESS/FAILED`，不记字段级更正前后值（`scheduler/jobs/base/sync_job.py:62-69,161-181`；`metadata_repo.py:106-128`）。`scripts/repair_data_consistency.py` 修复脚本未见写入审计记录（只读检查无 audit/更正日志逻辑）。
- **唯一键覆盖写**：业务唯一键明确不含 `data_source`，同自然键被新源/重拉 `$set` 覆盖（`index_definitions.py:10-15`；`base.py:46-60`；测试 `tests/data/test_index_definitions.py:87`）。`adj_factors` 按需刷新整只替换（`refresh_service.py:384-397`）。
- **没有任何按“时刻”的数据截止**：`DataInterface.read` 只有 `start_date/end_date`，没有 `as_of`；`financial_data` 读取按 `report_period` 区间过滤（`core/reader.py:186-210`）和 `limit`，不按 `announce_date`；基本面工具调用 `read_with_refresh("CN","financial_data",symbol=symbol)` 没传 `as_of`/公告日约束（`tools/datasources/fundamentals.py:83`）。

### 与目标的差距

1. “历史数据不可污染”未落地：数据被覆盖式 upsert，无原始值保留，无更正审计表，无法回答“2025-03-01 当天的数据库长什么样”。
2. 历史时点能力碎片化（个别工具/知识检索/因子/记忆有 as_of），数据层没有统一 `as_of` 查询契约；财务公告日（announce_date）在 AKShare 缺失、读取层未使用该字段 → 历史分析可读到未来公告。
3. 知识库 as_of 按“自然日 23:59:59 UTC”截断，且无时区串按 UTC 解释（`data/knowledge/util.py:19-53`），对 A 股/港股本地时间发布的新闻可能把次日凌晨 0–8 点（CST）的语料放进当日分析，存在最多 +8 小时前视窗口（推断，需用实际语料验一条）。
4. 分析前的 prefetch 总是刷新到当前最新交易日并把数据写入标准库（`prefetch.py:44-56`），历史时点分析会顺带把“未来数据”落库；隔离只能靠读取端过滤，缺少物理隔离或 snapshot。
5. 无“未披露/未来公告不得进入分析”的测试证明。

### 差距清单
1. 【版本与审计】引入业务表双时态/版本字段或 `data_revisions` 审计集合（记录 natural_key、correction_time、旧值/新值、来源、操作者/任务）；保留策略与“当前生效”查询分离；回滚接口。
2. 【统一 as_of】给 `DataInterface.read/read_latest` 增加 `as_of`（按业务日期字段和可用的发布时间/公告时间字段过滤），并输出 `data_cutoff`；财务 `Reader` 支持按 `announce_date <= as_of` 过滤，缺失公告日的行在 as_of 模式下拒收并记录。
3. 【时间语义】统一 `publish_time`/`announce_date` 的时区（市场本地或带偏移 UTC），把知识库 as_of 截断改为“分析时点”的可配置语义并补跨时区单测。
4. 【prefetch 隔离】历史时点分析禁止把 `end_date > analysis_date` 的数据写入标准库（或写入独立快照/沙盒库），prefetch 传 `analysis_date` 且有上限。
5. 【测试】建立历史时点泄漏测试：构造“未来公告/未来新闻/未来行情/未来结算教训/未来知识条目”样本，断言历史时点分析工具输出中全部不出现。

---

## 7. 方向四：预测验证与复盘系统

### 现状（已有什么，带证据）

**已有的“累计决策结算记分卡”**（注意：它是“在线分析的后续自动结算”，不是“选历史时点重跑分析”）：

- 数据模型 Collection `decision_settlements`，Pydantic `SettlementOut / ScorecardOut / SettlementListOut`（`app/models/settlement.py:1-140`），字段含 `task_id/user_id/symbol/market/decision_date/signal/stated_confidence/key_prices/horizon_days/channel/status/board/signal_source/decision_summary/reflection_*/entry_date/entry_price/exit_date/exit_price/return_pct/actual_direction/direction_hit/benchmark_*/alpha_pct/direction_hit_vs_benchmark/error_type/failure_reason`。
- **登记**：分析完成后由 `SettlementService.register_from_result` 从 `structured_summary`（回退 trader `decision`）取信号与置信度，过滤兜底/无信号/无标的，`task_id+channel=online` 幂等 upsert（`services/settlement_service.py:179-278`；`channel` 固定写 `"online"` 在 `:233`）。
- **结算**：`settle_due` 批量结算 pending（`settlement_service.py:280-301`），每日 20:30 定时 `run_settlement_job`（`main.py:360-377`；`settlement_service.py:1041-1058`）。规则：决策日后第 1 个交易日开盘入场、持有 `horizon_days`（默认 7，支持 7/20/60 档）个交易日收盘出场、停牌顺延、超期 `max_wait_days` 判 `unfillable`；CN 一字涨停/跌停不可成交（主板 10%/ST 5%/创业板·科创板 20%/北交所 30%，HK/US 无涨跌停）；收益用复权价、展示价用不复权价；只用已收盘 session 的 bar，排除当日盘中不完整 bar（`settlement_service.py:10-24,444-559`，关键函数 `infer_board/board_limit_pct/is_limit_unfillable/fill_missing_pre_close` 在 `:82-146`）。
- **基准与超额**：按板块映射基准指数（`core/index_universe.resolve_benchmark`），计算 `benchmark_return_pct/alpha_pct/direction_hit_vs_benchmark`，缺失降级 null 并支持 `backfill_benchmarks` 幂等回填（`settlement_service.py:367-445,561-610`）。
- **统计**：`get_scorecard` 用 Mongo `$facet` 计算：注册/已结算/待定/不可成交/Hold 数、方向命中率 + Wilson 95% CI、平均/中位收益、平均/中位 alpha、跑赢基准比例、置信度分桶校准（`<60/60-70/70-80/80+`）、月度趋势、分信号统计、分期限统计（pending 只计数不阅卷）、`unfillable_ratio`（`settlement_service.py:724-929`）。`list_records` 分页筛选，`get_by_task` 含 `days_remaining`（`:931-1016`）。
- **接口与前端连通性**：
  - 后端仅 3 个 GET：`/api/settlement/scorecard`、`/api/settlement/records`、`/api/settlement/by-task/{task_id}`（`app/routers/settlement.py:22-73`）；前端 `frontend/src/api/settlement.ts:143-171` 对应 `getSettlementScorecard/getSettlementRecords/getSettlementByTask`，字段与后端模型一致；`frontend/src/views/Settlement/index.vue` 有 3 个页签：记分卡（`line 29`）、结算记录（`line 122`）、错题本（`line 273`），另有 channel 切换（online/backtest/all）与 60s 自动刷新。
  - `channel=backtest` 已出现在模型/路由/前端筛选（`models/settlement.py:14`、`routers/settlement.py:16,25,45`、`views/Settlement/index.vue` 顶部切换），但**全仓库没有任何写入 `channel="backtest"` 的记录创建路径**（grep `backtest` 仅命中模型/路由/前端与测试）。
- **错题与反思**：
  - 错题由规则派生（`error_type=direction_wrong`，`settlement_service.py:542`；`unfillable`）。
  - `reflect_on_settlements`（`settlement_service.py:612-722`）：对已结算且 `Buy/Sell` 未 `done` 的记录，用 LLM `Reflector.reflect_on_outcome` 生成 2–4 句教训（输入：决策摘要 + 收益/基准/alpha/持有期数字），写入 `FinancialSituationMemory("trader_memory")`，metadata 含 `decision_date/resolution_date=exit_date/symbol/signal/user_id`，读侧 `fetch_memory_brief(as_of=trade_date)` 以 `resolution_date` 防前视；失败最多重试 3 次；由结算 job 尾部触发（`settings.SETTLEMENT_REFLECTION_ENABLED`）。
  - 分析运行期反思：`runtime.py:380-422` 用 `Reflector.reflect_component` 把节点产出写入各 `*_memory` 槽（不依赖验证结果）。

**已有的时点隔离零散支撑**（详见第 6 节）：`read_latest(as_of_date)`、行情工具 `validate_date_window`、新闻 as_of 过滤、知识库 `kb_search(as_of)`、记忆 `as_of`、因子 as_of+公告日过滤。

### 与目标的差距

| 方向四要求 | 现状 | 差距 |
|---|---|---|
| 历史时点分析约束（只返回该日之前已公开数据；财报按披露时间、公告/新闻按发布时间；缓存/工具/提示词/检索/知识库不引入未来信息；有机制与测试证实无泄漏） | 仅零散工具级过滤；财务公告日 AKShare 缺失、Reader 未按公告日过滤；基本面对话工具不传 as_of；知识库 as_of 有 UTC/自然日截断漏洞；prefetch 刷新当前数据入标准库；无端到端泄漏测试 | 缺统一 as-of 数据层契约、缺公告/新闻/财务时点字段补齐、缺隔离测试套件 |
| 预测验证任务流程：创建验证任务（选股票+历史日期）→ 隔离上下文跑完整分析 → 当时视角报告 → 对照真实走势与事件 → 初步评分 → 人工审核 → 最终评测结论 | 只有在线分析后自动结算；没有“验证任务”模型/集合/接口/服务；没有历史时点重跑编排（`channel=backtest` 仅在读侧过滤占位） | 整条流程缺失 |
| 人工审核字段：人工判定准确/部分准确/不准确、理由、可控因素归类、复核状态 | 无任何字段；`decision_settlements` 只有自动规则字段与 LLM 反思状态；无审核 API/页面 | 缺失 |
| 指标统计：方向命中率、区间命中率、置信度校准、样本汇总 | 已有方向命中率、Wilson CI、收益、alpha、校准分桶、趋势、分信号/分期限；缺“区间命中率”（预测价格区间/区间是否命中）、缺按选样/基准分层与统计显著性结论 | 部分具备 |
| 对照真实走势与事件 | 只有数值结算（入场/出场价、收益、基准 alpha），没有K线/走势对照数据输出，没有事件对照（公告/新闻/除权节点） | 缺失 |
| 可导出报告 | 无方向四相关导出接口/按钮（通用分析报告导出 `routers/reports.py` 与本功能无关） | 缺失 |
| 接口/前端打通：发起验证、查看进度、阅读报告、人工审核、查看统计 | 前端只有记分卡/结算记录/错题本三页只读展示；无发起验证入口、无审核入口 | 缺失 |
| 验收：已知可核算样本验证时点隔离与计算正确性；未来泄漏测试；端到端界面全流程 | 结算计算规则有较完整单测（`tests/services/test_settlement_*.py`）；无时点隔离 e2e、无未来泄漏测试、无端到端界面流程 | 验收未达 |

**已有可复用的资产**：结算规则/指标计算/基准映射/复权收益计算/不可成交判定/LLM 反思均可作为“预测验证”的评分层复用；`decision_settlements` 的 `channel=backtest` 预留字段可顺势扩展为验证任务的结算结果。

### 差距清单
1. 【验证任务】新增 `verification_tasks`（或扩展 `decision_settlements` 引入 `verification_id`/`channel=backtest` 写入路径）：字段含股票、历史日期、期限、状态、分析任务 id、报告 id、对照结果、初步评分、审核状态；提供创建/列表/进度/报告/审核 API。
2. 【时点隔离】实现“分析上下文截止日”契约：数据层 `as_of` 过滤（行情/公告/新闻/财务/知识库/记忆），分析提示词明确只能使用≤截止日数据，prefetch 禁止写未来数据；补一条“已知可核算样本”时点隔离测试 + 一组未来泄漏回归测试。
3. 【对照与指标】在结算基础上增加区间命中率（置信区间/价格目标区间）、事件对照（公告/新闻/除权）、基准与基准调整后胜负、样本分组统计（按行业/市值/期限/置信度桶）；提供可复现的样本清单与口径文档。
4. 【人工审核】给验证记录增加审核模型与 API：`verdict`（准确/部分准确/不准确）、`reason`、`controllable_factors` 分类、`review_status`（待审核/已复核）、`reviewer`、`reviewed_at`；前端增加审核操作页签。
5. 【导出与界面】新增验证报告与统计导出的接口（Markdown/PDF/CSV），前端新增“预测验证”入口（发起任务、进度、报告、对照走势、审核、统计看板），打通创建到审核全流程。
6. 【数据补采】结合第 6 节补齐历史公告/财务披露时间字段与历史快照，保证历史时点分析有数据可用。

---

## 8. 方向五：学习进化机制与知识库

### 现状（已有什么，带证据）

**A. 新闻语料“知识库”（数据层 `app/data/knowledge/` + 服务/路由/前端）**：

- 模块组成：`config.py`（OpenAI 兼容 embedding 配置解析与编码，`config.py:1-127`）、`vector_store.py`（ChromaDB 持久化客户端，市场独立集合 `kb_news_{cn,hk,us}`，`vector_store.py:1-52`）、`indexer.py`（增量/全量索引，按 news `updated_at` checkpoint，`_dedup_key` 去重，向量模型/维度变化触发重建，`indexer.py:1-261`）、`retrieval.py`（向量相似 + `symbol`/`publish_ts <= as_of`/`types`/`start_date` where 过滤，`retrieval.py:18-87`）、`stats.py`（引用计数 `kb_citation_stats`，`stats.py:1-59`）、`util.py`（时间戳与 symbol 归一，`util.py:1-58`）。
- 索引调度：`scheduler_setup.py:131-139,266-274` 独立 cron（`KB_INDEX_ENABLED`/`KB_INDEX_INTERVAL_MINUTES`），与结算解耦。
- 服务/接口：`services/knowledge_service.py:19-90`（overview/search/rebuild/run_index_now/query_citations）与 `routers/knowledge.py:31-126`：`GET /api/knowledge/overview`、`POST /search`（含 `as_of/start_date/top_k/types`）、`POST /index`/`/rebuild`（管理员）、`GET /citations`。
- 前端：`frontend/src/api/knowledge.ts:63-101` 对应上述接口；`frontend/src/views/Knowledge/index.vue` 三个页签：语料概览（line 29）、索引状态（line 74）、检索测试（line 145，表单含“截止日期” line 167）。**只读 + 检索测试，无知识条目 CRUD/审核/失效管理**。
- 注入分析路径：`app/engine/tools/datasources/knowledge.py:73-146` 的 `get_knowledge_base_brief` 以 `(symbol, analysis_date)` 调 `di.kb_search(..., as_of=current_date, top_k=...)`，以 `<tool_data>` 注入（registry 中登记为 `knowledge_base` 工具，`tools/datasources/registry.py:195`）；注入台账进程内 `_injection_ledger`；分析师报告落板后 `orchestrator/agents.py:373,393-433` 做 `_validate_kb_citations`：`[n]` 必须 ∈ 当次注入集合，越界/编造引用从报告剔除并写 `kb_citation_stats`（含 `injected_count/cited_refs/cited_count/invalid_citations/invalid_count`）。

**B. 运行时经验记忆与反思（`app/engine/agents/utils/memory.py`、`postprocess/reflector.py`、结算服务）**：

- `FinancialSituationMemory`（`memory.py:112-`）：ChromaDB 集合，`runtime.py:94-98` 为 `bull_memory/bear_memory/trader_memory/invest_judge_memory/risk_manager_memory` 建实例。写入 `add_situations` 支持 metadata；检索 `get_memories(..., as_of=)` 过滤 `resolution_date > as_of`，读入口 `fetch_memory_brief(memory, situation, n=2, as_of=state["trade_date"])`（`memory.py:456-486`），消费点：`agents/debaters/generic.py:260-262`、`stage_2/research_manager.py:78-80`、`stage_2/researcher_factory.py:219-221`、`stage_2/trader.py:48-51`、`stage_3/risk_manager.py:74-76`。
- 分析内反思：`runtime.py:380-422` 按编译计划对节点产出调 `Reflector.reflect_component`，写入对应记忆槽（节点体验，不是复盘结论）。
- 结算后复盘：`SettlementService.reflect_on_settlements`（`settlement_service.py:612-722`）对已结算的 Buy/Sell 记录用 `Reflector.reflect_on_outcome`（`postprocess/reflector.py:96-155`，prompt 在 `app/engine/prompts/parts.py:42`）生成教训文本写入 `trader_memory` + metadata（`decision_date/resolution_date/symbol/signal/user_id`），幂等、失败重试上限 3、Hold 跳过；单测 `tests/services/test_settlement_reflection.py:163-230`。
- `Learning/` 前端：`frontend/src/views/Learning/index.vue`、`Article.vue`、`Category.vue` 是静态“学习中心”教程页（Hero：“从 AI 基础到智能投研实战，系统化构建你的知识体系”，含文章数/专题数/学习路径），与知识库/复盘数据无关。

### 与目标的差距

| 方向五要求 | 现状 | 差距 |
|---|---|---|
| 知识条目模型：来源（分析/股票/历史时点）、场景与上下文、错误/成功归因分类（数据缺失/信息滞后/推理偏差/规则缺陷/外部事件…）、结论与教训、适用范围与有效期、置信度、标签、版本、审核状态 | 只有两类松散对象：新闻语料（`stock_news` 向量，只有 symbol/title/type/publish_time/url/snippet）和自由文本记忆（Chroma `recommendation` + 5 个 metadata 字段）；无“知识条目”集合/模型，无归因分类、有效期、置信度、标签、版本、审核状态 | 缺失 |
| 存储与检索：按股票、行业、时间、错误类型、语义检索；控制注入长度与相关性 | 新闻语料按 market+symbol+语义+发布时间过滤；记忆只按语义相似 + metadata 过滤 `resolution_date`；无按行业/错误类型/标签检索，无注入长度控制（`fetch_memory_brief` 拼接 n=2 条完整教训，`knowledge.py` top_k 可配） | 部分具备 |
| 知识治理：去重合并、冲突标记与裁决、过期失效、人工审核与编辑、来源可追溯、防错误经验固化 | 新闻侧有 content_hash 与 `_dedup_key`（`indexer.py:79-83`）与引用统计；记忆侧无去重/冲突/过期/审核/编辑 API；无人工审核入口 | 大部分缺失 |
| 学习闭环：验证/真实分析完成人工审核后自动/半自动生成复盘记录（为什么不准、可控/不可控因素、对应数据层/提示词/角色/规则/流程改进项） | 只有结算数字后的 2–4 句教训文本（`reflect_on_outcome`），没有“人工审核”这一上游条件，没有结构化复盘记录，没有归因分类与改进项定位到数据层/提示词/角色/规则/流程 | 缺失 |
| 高价值沉淀写入知识库并形成改进动作（数据缺口/流程/提示词/规则/筛选）且每项有代码或配置变更与验证 | 无改进项实体、无工单/状态、无与配置/提示词/规则变更的关联；教训只进 Chroma `trader_memory` 被相似检索注入 | 缺失 |
| 后续分析/验证按场景检索并注入；记录是否命中知识库；前后命中率/准确性比较验证学习有效 | 有注入与引用计数（`kb_citation_stats`，可由 `/citations` 查）；记忆注入没有“是否命中/命中条目 id”落库到分析结果；没有“使用前 vs 使用后”对照评测 | 部分具备 |
| 前端：知识库浏览、检索、审核、失效处理界面；分析报告体现引用历史经验/规则 | 只有语料概览/索引状态/检索测试；分析报告只体现 `[序号]` 语料引用（剔除无效引用），不体现引用了哪条经验/规则 | 缺失 |
| 验收：知识条目全生命周期；至少一轮“发现错误→复盘→写入→后续命中并使用→效果对比”闭环演示；防前视同样适用 | 有“结算→教训写入→后续分析 as_of 过滤检索”的机制雏形与单测（`test_settlement_reflection.py`、`test_memory_asof.py`）；无端到端闭环演示、无效果对比、无知识条目生命周期 | 验收未达 |

**补充风险**：两套“知识”各存一处（`data/knowledge` 的 Chroma `kb_news_*` 与 `engine/agents/utils/memory.py` 的 Chroma 记忆集合，`vector_store.py:10-12` 注释明确二者分开），调用方/界面/治理割裂；`knowledge_service.py` 虽名为服务层但 file 头声明 `data-access-exempt` 直读 `NewsRepo`。

### 差距清单
1. 【知识条目模型】新建 `knowledge_entries` 集合与 Pydantic 模型：来源（analysis_task_id / verification_id / symbol / as_of）、场景/上下文、归因分类（枚举：数据缺失、信息滞后、推理偏差、规则缺陷、外部事件、其他）、结论与教训、适用范围（市场/行业/期限/策略）、有效期、置信度、标签、版本、审核状态、引用统计。
2. 【复盘生成】在方向四人工审核完成后增加“复盘记录”生成（自动草稿 + 人工编辑）：结构化输出为什么准/不准、可控/不可控因素、改进项列表（type=数据缺口/提示词/角色/规则/流程/筛选 + 目标对象 + 验收方式）。
3. 【治理与审核】为知识条目补齐 lifecycle API 与 UI：新建/编辑/审核通过/驳回/合并去重/冲突标记与裁决/过期失效/启用停用/版本对比/来源跳转；注入前只取 `已审核且未过期` 条目，防错误经验固化。
4. 【注入与可追溯】在分析/验证结果中记录命中的知识条目 id、相似度、注入字符数并设总长度上限；报告中单列“引用的历史经验/规则”章节（区别于语料 `[n]` 引用）。
5. 【效果评估】为知识条目加 A/B 或时间窗对照统计（使用前后的方向命中率/区间命中率/置信度校准/引用有效性），提供评测任务与看板；补一轮端到端闭环演示（发现错误→复盘→入库→后续命中→对比）与防前视测试。
6. 【界面定位】把 `Learning/` 静态教程与“投研知识库”明确区分（菜单/标题/路由），避免用户把教程页当成方向五的知识库；知识库页面补“知识条目”页签。

---

## 9. 已有相关测试文件与覆盖面（只读查看）

说明：`tests/data`、`tests/services`、`tests/integration` 下共 `100` 个 `test_*.py` 文件（`find tests/data tests/services tests/integration -name "test_*.py" | wc -l`），全仓 `244` 个测试文件。以下只列与本审计相关的文件与覆盖概要（均为文件内 `test_*` 名称/结构归纳）：

**数据层单元/集成测试（`tests/data/`）**

| 文件 | 覆盖内容（约） |
|---|---|
| `test_data_interface.py` | `DataInterface` 单例、`read` 返回结构/HK 市场、refresh、trigger_sync、状态/事件、源健康、配置读写、能力注册（约 20 例） |
| `test_refresh_service.py` | `RefreshResult` 状态聚合、冷却缓存、`history_days` 语义（足够历史纯增量/不足补齐/域上限）（约 20+ 例） |
| `test_data_freshness.py` | 新鲜度规则 FRESH/STALE/UNKNOWN、`updated_at` 混型、HK/US 阈值（约 10 例） |
| `test_freshness_patrol.py` | 应有交易日推算、检查点落后判定、巡检补偿、交易时段语义（周五数据周一应 fresh 等）（约 14 例） |
| `test_scheduler_engine.py` | 引擎启停、Job 注册、YAML 加载 cron/时区解析、定时/手动触发、错误处理（约 25 例） |
| `test_scheduler.py` / `test_scheduler_checkpoint.py` / `test_sync_checkpoint_fix.py` | JobRegistry/依赖图/时区工具、检查点写入与市场隔离、刷新服务日期范围/新鲜度 vs 失败/检查点写入（约 30 例） |
| `test_data_integrity_service.py` / `test_quality_check.py` / `test_monitoring.py` / `test_domain_health.py` | A 股完整性巡检、质量校验、源健康监控、域健康三支柱 |
| `test_adapters_cn.py` / `test_adapters_hk.py` / `test_adapters_us.py` / `test_tushare_adapter.py` / `test_tushare_common_client.py` | 三市场 adapter 字段/单位转换、空值、符号、Tushare 客户端；AKShare 当前用例固化“日线无单位换算”（见第 2 节风险） |
| `test_adjusted_quotes.py` | 复权因子阶跃语义、as-of 取最近因子、跨除权日收益、`read_latest_as_of`、聊天/筛选复权一致（约 18 例） |
| `test_fallback_router*.py` / `test_processor_*.py` / `test_circuit_breaker*.py` / `test_rate_limiter_token_key.py` / `test_retry_policy.py` / `test_aggregation.py` | 多源回退、空结果、交易日批量、熔断生命周期/市场隔离、限流 token 桶、重试策略、聚合 |
| `test_index_definitions.py` / `test_schema_domains.py` / `test_schema_markets.py` / `test_schema_validation.py` / `test_capability_registry.py` / `test_repo_base.py` | 集合索引定义覆盖 21 域、唯一键不含 data_source、Schema 序列化/校验、能力注册表、仓储基类 |
| `test_e2e_pipeline.py` | basic_info/daily_quotes 全链路与空 provider 数据（3 例） |
| `test_pr4_data_platform.py` / `test_pr5_hk_us_sources.py` / `test_p0_p1_fixes_review.py` / `test_review_fixes.py` / `test_review_fixes_v2.py` | 数据平台各阶段修复回归、HK/US 源回归、评审修复回归（大量回归用例） |
| `test_knowledge_kb.py` | symbol 归一、`publish_ts` 解析/日终截断、Chroma 向量 upsert/query/where 过滤/删除（约 16 例；无生产 embedding 的真实端到端检索测试） |
| `test_data_freshness.py`、`test_reader_extensions.py`、`test_news_range_read.py`、`test_financial_moneyflow_batch.py`、`test_index_quotes_repo.py`、`test_factor_score_job.py`、`test_screening_*.py` | 读取扩展（read_latest/batch/search）、新闻区间、财务资金流批量、指数仓储、因子任务、筛选查询/仓储 |
| `contract/test_auto_refresh.py`、`contract/test_error_contract.py`、`contract/test_read_shape_invariants.py`、`contract/test_symbol_normalization.py` | `DataInterface` 契约：auto_refresh envelope、错误语义、读返回形状不变式、符号归一 |
| `tests/data/factors/*`、`tests/data/sources/*`、`tests/data/processor/*` | 因子引擎/回填/复权/打分、新闻通道/Tushare 指数 adapter 契约、限流原子性 |

**引擎侧相关测试（`tests/engine/`，只读查看）**

- `test_knowledge_injection.py`：注入台账、引用校验（合法保留/越界剔除/年份与 Markdown 链接不误伤）、knowledge_base 工具注册、注入 key 构造（约 10 例）。
- `test_memory_asof.py`：`resolution_date` 可见性过滤、截断、边界、Chroma metadata roundtrip（约 7 例）。
- `test_memory_brief.py`：`fetch_memory_brief` 空/失败降级、真实检索拼接（5 例）。
- `test_engine_date_window.py`：日期窗口校验（含 `end > as_of` 拒绝）、新闻 `as_of` 过滤（约 10 例）。

**服务/接口侧相关测试（`tests/services/` 等）**

- `test_settlement_service.py`：登记幂等/占位包过滤/summary 回退、结算买入命中/卖出反向/Hold 不计入/一字板不可成交（含无 pre_close 推算、BSE 30%、停牌顺延、当日未收盘 bar 排除）、聚合记分卡/列表/by-task、分期限（7/20/60）与长线不被 90 天截断（约 20+ 例）。
- `test_settlement_rules.py`：板块推断、涨跌幅、`is_limit_unfillable`、`fill_missing_pre_close`、信号/置信度归一（约 25 例）。
- `test_settlement_benchmark.py`：基准 alpha 精确值、跑输、基准缺失降级、BSE 映射、基准回填幂等、记分卡 alpha 聚合（6 例）。
- `test_settlement_reflection.py`：结算反思成功写教训 metadata、幂等、LLM 失败标记不损坏结算、重试上限、Hold 跳过（5 例）。
- `test_analysis_snapshot.py`：`workflow_snapshot` 提取（工作流快照，非数据快照）。
- `tests/lint/test_data_access_conventions.py`：消费层禁 SDK 导入、禁内部数据模块导入、豁免清单快照、禁 Mongo 句柄（ENFORCE=True）。

**测试覆盖缺口**

1. 无 `lint-imports` 运行结果的自动化验证（本机未安装）；无数据层内部循环依赖/反向依赖测试。
2. 无方向四“时点隔离”端到端测试（历史日期跑完整分析并断言无未来数据）；无未来公告/未来新闻/未来结算教训的跨组件泄漏测试。
3. 无人工审核字段、验证任务创建/对照/导出流程测试。
4. 无知识条目模型/生命周期/治理/效果对比测试；知识库测试未覆盖真实 embedding 与索引调度。
5. 无多实例/多进程并发同步互斥测试；无“分析前刷新失败时结果标注数据过期”测试。
6. 无 `DataInterface.refresh` 超时/降级在分析结果中的可见性测试。

---

## 附：审计执行证据摘要

- 依赖方向：Python AST 顶层导入扫描脚本对 `app/data/` 全部 `.py` 输出跨子包依赖表，检出 `core.interface ↔ core.refresh_service`（函数级导入）、`sources/cn/stock_name_utils.py:24,117 → core.interface` 等反向依赖；`app/data/knowledge` 自引用环由包 `__init__` 再导出导致。
- 上游直连搜索：`grep -rn "app\.data\.sources|import akshare|import tushare|import baostock|import efinance|import yfinance|requests|httpx" app/engine app/services app/routers app/worker` 命中并逐条归类（见第 3 节）。
- 静态检查：`ruff check app/data app/services/settlement_service.py app/services/knowledge_service.py app/engine/tools/datasources/knowledge.py` → `All checks passed!`；`python3 -m pip show import-linter` → `Package(s) not found`（故 `lint-imports` 未执行）。
- 目录/文件计数：`find tests/data tests/services tests/integration -name "test_*.py" | wc -l` → `100`；`find tests -type f -name "*.py" | wc -l` → `244`。
- 未执行：MongoDB/Redis 实时只读探针、任何容器/服务重启、任何源码修改（均遵守只读审计边界）。
