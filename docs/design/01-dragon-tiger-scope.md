# 单股龙虎榜与全市场检查点 v1.0

2026-12-19 冻结。适用 CN、单股按日闭区间查询和手动补数。继续使用数据层、标准 DragonTigerSchema、既有源优先级与后台调度。暂不更换数据供应商。

## 依据与裁定

- [AKShare 上游实现](https://github.com/akfamily/akshare/blob/main/akshare/stock/flow/stock_lhb_em.py) 的 stock_lhb_detail_em 取日期区间的全市场明细，stock_lhb_stock_detail_date_em 给单票上榜日期，一页最多 1000 项。实装 1.18.60 位于 stock_feature。后者不提供完整金额字段，只用来缩短查找区间。不能把席位买卖明细代替标的上榜金额。
- 主控在同一开发环境实测，2026-11-09 全榜 67 条、60 只，4.64 秒。300750 与 000001 从 9 月 11 日起至当日均无匹配，000520 在 11 月 9 日有 1 行，各查日期 1.41、1.52、1.45 秒。旧版对 300750 查约 60 天拉整个市场花 23.141 秒。适配后按股票计算为零不代表上游只返回零行。
- [Tushare top_list](https://tushare.pro/document/2?doc_id=106) 必须传 trade_date，可选 ts_code。旧版带股票时忽略传入日期，只回溯当前日期之前的 30 天，并以股票单独缓存，无法回答历史区间。同日有多原因，保留实际返回的匹配明细。
- 冻结按日期和股票的最小读取范围。分层可独立回退代码，无存量改写。历史未完整覆盖的请求按需重刷，不把旧污染反推成已覆盖。

## 行为契约

1. 单股龙虎榜必须只返回所请求股票、区间内的数据。保留全市场定时路径、批量哨兵和无指定区间的兼容入口。标准证券代码和日期比较前校验。全表损坏、无可用身份字段、请求失败、鉴权失败不得视为权威空结果。
2. AKShare 首先按股票取上榜日。股票身份、日期齐全且覆盖查询（非满页或最早日不晚于请求起点）才可据此缩短区间或返回业务空结果。空表、越界格式、截页无法覆盖、不支持该接口等情况回到原日期明细。网络、限流、认证故障明确上报；明细中逐条按标的和日期筛选，全表有效但无匹配可给 no_data，日期索引与明细矛盾不得作空。按原接口限流和线程池运行。禁止以额外网络通道替代服务。
3. Tushare 单股指定日期或区间优先走逐日 top_list(trade_date, ts_code)，按请求交易日复验标的和日期。不读写旧的仅按代码缓存。覆盖默认约 60 日窗口，不得把部分日期当成完整成功，逐日节流包括空日，跳过未来日期，不在请求天数超限时静默截断。无明示时间参数走原近期逻辑。批量按日签名和 31 天批次逻辑兼容。
4. 写入前复核单股龙虎榜标的和日期，异常来源不能用无关记录制造成功或推进水位。所有源均正常无匹配才可复用短时 no_data 结果，键区分标的、窗口、截止日，强刷绕开。空与失败不写行情和成功检查点。保留调度按 scheduled 取水位，域健康与全市场同步展示排除明确单股记录，单股可在明细追溯。
5. 分工以提供方分别持有源目录内的龙虎榜实现与各自独立的测试。主控验收后整合刷新与看板，覆盖网络不可达、代码与日期边界、空缓存、现场正反例和全市场对照。新字段与历史检查点兼容，无需强制迁移或删除历史数据。

### v1.1 健康展示范围

- sync_checkpoints 的唯一键 market、domain、source 不变。scheduled 调度进度与单股 provider 记录分开存储。原健康汇总按 domain 直接取最新，会误取单股刷新。健康汇总忽略明确 scope=single 的行。若只有单股检查点，不用单条入库时间替代全域时间，不能给出 healthy，保留无数据、失联、过期或源故障等已有负面判定。无任何检查点的旧数据仍按原统计兜底。
- API 保留同步明细原有筛选和顺序，前端标明单股及其代码。看板有健康记录时服从其时间值，缺少整域时间就留空。当前服务由同一时间推导 domain_stats，兼容路径的原始统计不再反向补全未知时间。
- 旧记录未声明 scope 时保留原行为，不从来源名称猜粒度。不改变生产库。回退仅还原聚合和展示代码。

### v1.2 单股写入与空结果

- 单股龙虎榜按标准库入库前全量核对已规范化的 symbol、market（存在时）、trade_date。混有其他股票、非法日期或窗口外记录时整批 failed，不写错误数据，也不制造单股成功。全市场原始表仍由 adapter 清洗。上游不可用的 None 必须报故障。
- 仅 CN/dragon_tiger 请求复用已参与源全部返回业务空、无源失败的短时结果。命中返回 no_data，不返回 fresh。不缓存超时、失败、跳过或无来源。采用有界内存、120 秒、标的和历史参数及真实起止日隔离，在单股刷新锁内检查，强刷显式失效。无持久化空数据声明。强刷后不复用先前窗口的成功或空结果。
- Tushare 带结束日未给起点时采用此前 60 日加当日，起止日都包含。3650 是跨度上限，最多 3651 个日期；批量调度仍按原 31 天上限。历史上限常量归入 core/as_of.py，由 refresh_service 及 DataInterface 继续重导出，避免源反向依赖刷新服务。

### v1.3 连接生命周期

- 原组合 (单股空窗口 → refresh_service → index_refresh) 按相同顺序两次 49 项通过、1 项失败，错误为 bound to a different event loop，单跑同一周日边界用例通过。单股测试完成时归还真实 Redis 连接，数据层重复缓存的客户端仍指向上个事件循环。
- 数据层按调用读取应用当前可用的 Redis 连接，复用 core.redis_client.get_optional_redis，连接不可用仍允许既有降级。连接关闭与重连由应用连接管理器统一负责，不再提供空重置钩子。增加两条真实连接先后激活与关闭验证，无需改动业务键、凭据、服务配置。

### v1.4 单股明细回读

在独立库刷新 000520 后，读取截至 11-08、未传 as_of 的区间却返回了 11-09 的上榜记录。Reader 仅在 as_of 存在时过滤上界，单股龙虎榜完全忽略起点，大宗交易无 as_of 时也忽略两个端点。

单股 dragon_tiger 与 block_trade 按 trade_date 闭区间在库内先筛选，再降序取 limit，取 end_date、as_of 日期两者中的更早日期。单边起止、紧凑日与 ISO 日期均支持。无时间边界时仍取最近明细。空区间不返回记录。全市场原契约不变。通过真实 DataInterface 和 MongoDB 验收，已存记录不改写。

## 落地与验收（2026-12-19）

| 约束 | 代码与实测 |
| --- | --- |
| 来源与日期 | `sources/cn/{akshare,tushare}/api/dragon_tiger.py` 和各自的 `provider.py` 区分批量与指定股票。两源范围、单位和路由回归 240 项通过，包含 AKShare 真实查询。Tushare 仅验证参数、过滤及不可用分支，未验证付费账户访问。 |
| 只写请求标的 | `core/refresh_service.py` 再验证返回行，区分故障和确切空窗口。旧验收库中 300750 的 11-09 检查点曾记 2,629 行，明细全库 4,811 行涉及 1,461 股，其中 300750 为 0 行。旧记录保留作对照。 |
| 区间、日期和连接 | `core/as_of.py`、`core/reader.py` 统一边界，含大宗交易单股。明细组合 48 项通过。`storage/redis/client.py` 使用当前客户端，连接、索引刷新、限时、预取与任务归属组合 75 项通过。 |
| 整域健康与追溯 | `core/{health,interface}.py`、`frontend/src/api/marketData.ts`、`components/Data/{DataOverview,SyncManager}.vue` 隔离两类检查点。域健康、检查点及巡检 73 项通过。旧库 17 条记录可追溯，只有单股时整域时间留空，状态未知。 |
| 浏览器 | 前端 74 项、类型、ESLint、构建通过。375 与 1440 像素下日期、条数、耗时和状态无溢出、无单位拆行、无浏览器错误。[手机](../research/screenshots/data-scope-final-mobile.png) 和 [桌面](../research/screenshots/data-scope-final-desk.png) 展示旧库记录，历史 2,629 条不能用作新版本正确性的证据。 |

### 空库重放

开发容器 MongoDB 独立空库、Redis 独立逻辑库，进程内仅选择真实 AKShare 龙虎榜源，未改配置。以 `DataInterface.get_instance().refresh("CN", symbol, domains=["dragon_tiger"], as_of="2026-11-09", force=...)` 检查 09-10 至 11-09 的闭区间，再查询标准明细、单股检查点与 `di.read`。

- 300750 首次 1.914 秒、重复 7 毫秒、强刷 1.570 秒，均为 no_data，明细和成功检查点各 0 条。此结论仅适用于本次窗口和可用源。
- 000520 强刷 7.774 秒，仅落 11-09 的 1 行，检查点 single、000520、akshare、manual、1 行。截至 11-09 回读 1 行，改为 11-08 后 0 行。300750 仍为 0 行。
- 复测命令使用 Miniconda 环境和独立测试库。运行 `python -m pytest tests/data/sources/test_akshare_dragon_tiger_scope.py tests/data/sources/test_tushare_dragon_tiger_scope.py tests/data/test_single_event_read_ranges.py -q` 可核对范围契约。连接组合为 `python -m pytest tests/data/test_redis_bridge_lifecycle.py tests/data/test_dragon_tiger_scope_refresh.py tests/data/test_refresh_service.py tests/data/test_index_refresh.py tests/data/test_refresh_deadline.py tests/data/test_market_overview_readonly.py tests/core/test_core_redis_client.py tests/services/test_analysis_prefetch_status.py tests/services/test_analysis_execution_ownership.py -q`。

### Redis 客户端生命周期复查

`app/data/storage/redis/client.py` 只保留向应用层索取当前连接的 `get_redis` 入口。核对应用退出及重连路径后删除空的 `reset_client`，六个测试文件移除共十二次无效调用及其独立包装夹具，仍使用真实连接。MongoDB 与知识库的重置操作管理实际对象，未作修改。独立开发库运行 `python -m pytest tests/data/test_market_overview_readonly.py tests/data/test_redis_bridge_lifecycle.py tests/data/test_refresh_deadline.py tests/services/test_analysis_execution_ownership.py tests/services/test_analysis_prefetch_status.py tests/data/test_sync_job_integrity.py -q -m "not ai"`，35 项通过，包括前后两次不同连接池、预取截止日期与分布式锁跳过事件。
