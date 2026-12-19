# A 股大宗交易逐笔与范围契约 v1.0

## 2026-12-19 调研与对照

- [东方财富大宗交易每日明细](https://data.eastmoney.com/dzjy/dzjy_mrmx.html) 网页以万股、万元显示。已安装 AKShare 1.18.60 的 `akshare/stock/stock_dzjy_em.py` 第 72 行起，`stock_dzjy_mrmx` 请求 A 股整表，单次 pageSize=5000 且只请求第一页，返回量额实际为股、元。11-05 的 300750 一笔 191,600 股、264.06 元，对应披露额 50,593,900 元。保留披露值，不用股价乘数量改写已取整的金额。
- [Tushare block_trade 接口 161](https://tushare.pro/document/2?doc_id=161) 的输出参数 vol、amount 分别是万股、万元，单次最大 1,000 行。2018-12-27 官方样例 600436.SH 为 9.49 万股、825.16 万元，对应标准 94,900 股、8,251,600 元。原适配器按手转换量、金额未换算。两源遵循各自接口，不根据网页显示猜测 SDK 单位。
- 2026-11-05 单日实际 87 笔、52 股，原键碰撞 14 笔。300750 当日 3 笔（50,593,900、78,399,400、64,985,200 元），合计 193,978,500 元、734,600 股。旧库只留 2 笔、115,579,100 元。另查 09-10 至 11-09 共 3,093 笔、664 股，原键只剩 2,377 组，连同数量、价格、金额都相同的重复行有 300 笔。目标股 44 笔、22 组，共 1,993,090,100 元、7,260,200 股。两次查询同一日的返回顺序不同，不能用源端序号作为稳定 ID。
- 旧任务单股 300750 的记录数曾显示 516，来源将整表交给写入层，其他标的仍按各自股票代码落库。已确认的是单股作业范围与检查点计数错误，不能据此断言其他标的被改成了 300750。

## 范围、单位与完整性

1. A 股单股按标准代码与闭区间筛选，拒绝无效代码、日期、结构。AKShare 全市场请求保留；单股只返回本股。格式完整但未命中按 EmptyResultError 区别于源故障。对源返回满 5,000 条的区间按自然日对半递归，分隔点只取一次，单日仍满则报不完整，禁止静默截断。保留既有限速和超时，不从消费层直连上游。Tushare 单股与全表按接口上限 1,000 分页，原参数兼容。上游全空、请求失败、数据格式错误应保持可区分。
2. Tushare CN 的成交量与金额都乘 10,000 后进入标准股、元，保留空值与上游金额精度。AKShare 维持原单位。刷新写入前再次核验本股与窗口。单股窗口空、失败和强刷沿用龙虎榜口径，按域隔离。旧报告及其引用留原样，不能把既有错误当成新数据。
3. 保留原 MongoDB 唯一键 symbol、trade_date、buyer、seller。CN 按整批完整结果为每个键生成一份文档，`trades` 保留所有逐笔 price、volume、amount，完全相同的多笔也要保留。按数值稳定排序，每次替换这一组，禁止跨请求累加。顶层记录本组笔数 trade_count、完整时的合计量额、相同单价（不同则为空），缺少分项不可当零。保留原日期、来源与审计；同批同键混源拒写；不改索引、不做历史批量回填。
4. 对外仍按笔读取。仓储与 DataInterface 的单股、全市场、日期上界、最新、批量及投影限量按展开后语义执行。确定相同日期的顺序，不能因同值合并，不能向报告泄漏内部数组。旧单条视为一笔并提示历史未核对；仅对旧 Tushare 记录明确单位未核对，禁止将未核对的金额据为标准值。非 CN 延续原契约。展示笔数和写入分组数分开统计，回放时保留更正审计。
5. 验收使用真实 MongoDB、真实 AKShare、Tushare 公开样例与未连接故障路径。逐日和区间交叉比较，重复拉取不重复累计，两笔完全相同仍算两笔，日期截断和限量准确，报告只引用可验证逐笔数字。已冻结的旧报告须单独复核。

### v1.1 分组与顺序

- 新 CN 行以 `trades` 数组的四方业务键分组，数组元素仅有 price、volume、amount。按该三元组数值升序（空值置后），同值重复保留；整表按日期降序、代码及买卖方升序、组内序号升序。对外新增 `trade_count`（本组笔数）、`trade_seq`（组内从 1 开始）、`detail_status`（grouped、legacy 或 legacy_tushare_units）。旧 Tushare 未换算的量额对外置空，原库存值不动。不要用分组汇总值代替单笔。
- 数据源按交易日交付完整批次，同键变化由更正审计记录。单股再次拉取同一范围，缺少本次更正行时禁止将已有组丢失的明细误认为完整历史，需披露此限制。明确旧键没有收到新的记录时保留原组，不能根据“本次未见”自动撤销。
- Tushare 有日期的查询复用公共分页，100 页仍满则拒绝当作完整批次。无日期且没有证券代码的既有 limit 查询维持不变。未授权调用付费账户，不代替真实权限验收。

### v1.2 同步数量

record_count 保留实际新增或修改的存储文档数，CN 大宗交易即变化组数。trade_count 仅在取得并处理了大宗交易明细的批次提供，表示接收的逐笔条数。单股 API、检查点和调度事件沿用原字段，附加此可选值。前端有新数量时分开显示笔数、变更组数，没有则沿用旧版条数，不能反推旧记录的笔数。单股业务日期按本次明细的最大交易日记录，整域执行日继续遵循既有配置。

## 验收与文档对应

| 位置 | 契约 | 2026-12-19 结果 |
| --- | --- | --- |
| `app/data/sources/cn/akshare/{api/block_trade,provider}.py` | 按股票和时间过滤，整表触顶分段 | 07-01 至 11-09 实网拉回 8,484 笔，其中本股 81 笔。截回 09-10 起的 44 笔，量额与独立查询一致。 |
| `app/data/sources/cn/tushare/{api/block_trade,adapter}.py` | 万股、万元分别转股、元，保留披露精度 | 单位、日期和不可用路径与路由组合 241 项通过。未使用付费账户对照。 |
| `app/data/storage/mongo/repositories/block_trade_repo.py`、`app/data/core/reader.py`、`app/data/query/screening_query.py` | 原键成组、逐笔展开、历史与旧单位保护、筛选计数 | 首 7 项失败后修复；追加检查确认单阶段默认投影含内部 ID，统一查询后通过。明细、元数据、更正审计、刷新、调度组合 156 项通过。 |
| `app/data/core/{result,refresh_service,interface}.py`、`app/data/scheduler/{checkpoint,jobs/base/sync_job}.py`、`metadata_repo.py`、`app/routers/cn/sync.py` | 批次范围、单股与调度检查点、笔数和写入数 | 真实调度作业接收 2,570 笔，写入 2,161 组，单股仍为 44 笔、22 组。调度日期为执行日，单股日期为明细最近交易日。 |
| `frontend/src/api/marketData.ts`、`frontend/src/components/Data/SyncManager.vue` | 同步记录和事件数量采用同一口径 | 74 项前端测试、类型、ESLint、构建通过。[375 像素](../research/screenshots/data-block-mobile.png) 与 [1440 像素](../research/screenshots/data-block-desk.png) 检查无溢出，包含历史对照记录。事件时间和翻页另追踪。 |

真实单股验收在新开发空库，仅当前测试进程选择 AKShare。调用 `di.refresh("CN", "300750", domains=["block_trade"], history_days=60, as_of="2026-11-09", force=True, timeout=45)` 两次，耗时分别 6.850 秒、6.336 秒。各轮全库只写本股 22 组、回读均 44 笔，金额 1,993,090,100 元、成交量 7,260,200 股。11-05 当日 3 笔、193,978,500 元。11-04 截止 41 笔，越界 0。第二次 updated_at 更新，仍写 22 组；业务字段更正 0，故页面使用“写入”，不能理解为 22 次业务更正。完全相同时间戳的幂等重放另由真实库测试验证 0 组写入。

另在有旧记录的开发验收库执行上述单股刷新，全部文档数前后均为 4,482，更正审计行从 2,730 增至 2,794。随后以 11-05 至 11-09 的真实整表 188 笔建立调度起点，运行 CNBlockTradeJob 增量采集。旧报告的两笔窗口并不完整，数值差异应与模型抄写错误分别追踪。历史源未提供稳定交易标识，组内序号只表明本批排序；缺失整组不会自动冲销，不适用于逐笔撤销匹配。

```powershell
python -m pytest tests/data/sources/test_tushare_block_trade_scope.py tests/data/sources/test_akshare_block_trade_scope.py tests/data/sources/test_s_group_fixes.py tests/data/test_fallback_router_trade_dates.py tests/data/test_fallback_router_empty_results.py tests/data/test_akshare_adapter_units.py -q
python -m pytest tests/data/test_block_trade_groups.py tests/data/test_single_event_read_ranges.py tests/data/test_dragon_tiger_scope_refresh.py tests/data/test_reader_extensions.py tests/data/test_metadata_source_rename.py tests/data/test_metadata_source_indexes.py tests/data/test_data_revisions.py tests/data/test_sync_job_integrity.py tests/data/test_sync_checkpoint_fix.py tests/data/test_update_strategy_revision_audit.py tests/data/test_data_interface.py tests/data/test_indicator_trading_dates.py tests/data/test_indicator_refresh_calendar.py tests/data/test_screening_repos.py tests/data/test_refresh_service.py -q
```

### 截止日回归补验

2026-12-19 扩大回归时，原 `tests/data/test_as_of_read.py::TestOtherDomainsAsOf::test_money_flow_margin_block_dragon_tiger_filtered` 多返回一行 02-10。原 `tests/test_infra.py` 中的内存集合 aggregate 忽略管道，无法验证按交易日过滤、展开与限量。该四域测试改用独立 `patrol_db` 真实 MongoDB，日期、数据和两个断言保持不变。运行 `python -m pytest tests/data/test_as_of_read.py tests/data/test_block_trade_groups.py tests/data/test_single_event_read_ranges.py -q` 得 40 passed（26.71 秒）。本次只迁移该用例，未把其他仍使用内存集合的历史用例当作真库覆盖。
