# 同步结果与检查点 v1.0

## 取证与边界

静态对照 `app/data/scheduler/jobs/cn/schedule.yaml` 和 `freshness_patrol.py`，指数和板块有定时任务，巡检名单却没有这两项。同步基类只按执行日推进检查点。上游尚未发布、批次原样重放和当天没有新闻都可能显示写入零行。仓储 `batched_bulk_write` 返回新增与变更数之和，不能用写入零行推断没取到数据。显示“当前日期”可能掩盖旧交易日。锁冲突和非交易日已有返回值，却缺少与计算作业一致的跳过事件。

## 冻结契约

- 通过 `app/data/config/update_strategy.yaml` 为 CN 的 `daily_quotes`、`index_quotes`、`sector_quotes`、`daily_indicators`、`adj_factors`、`money_flow` 单独配置 `checkpoint_field: trade_date`。其余域无该配置时维持原规则，允许新闻、公告等事件域合法空批。不改用户已有的调度时间与新鲜度配置。
- 仅配置域按本次成功入库批次中有效记录的最大交易日推进。必须有完整业务主键、日期合法且不晚于市场本地当天。写入为零可能是幂等命中，可通过真实库中同键记录确认。纯空批、空股票池、全部日期不合法、没有成功入库或所有有效记录都缺失时，返回失败并写 `SYNC_FAILED`，不推进，走原有有限重试。旧交易日不能推成执行日或把已有检查点往回退。批次含失败项时保留 `SYNC_PARTIAL` 的标识，不把失败标的算作覆盖。检查点只表示最大可证明的行情日，不承诺全市场完整率。
- 对同域锁已持有或当日不交易的跳过路径，写 `SYNC_SKIPPED` 及 `market`、`domain`、`reason`、UTC 时间，保持原返回契约。记录异常仅告警，不重试已跳过的业务操作。共享锁的释放方式不变。
- CN 巡检补齐 `index_quotes` 和 `sector_quotes`，不早于已有 16:25、16:35 的计划时间检查今日产出。优先从各市场状态读取，保留节假日与历史交易日逻辑，人工域、计算域、即时行情及高频新闻不因此自动触发。用测试核对定时域覆盖。保留港美股接口，不启动采集。
- 已有检查点不做生产迁移或重写。新增行为从部署后新一轮执行生效。旧日期虚高的检查点必须能通过实库匹配识别，不能无期限压住后续补采。撤回代码和配置后沿用既有检查点结构。验收使用开发容器内隔离 MongoDB 和 Redis，不调用真实生产服务，不伪造网络返回。

### 旧记录兼容与查询开销 v1.1

单股刷新按实际供应商写独立检查点，定时任务读取 `scheduled`，两者不共享同一个写入键。巡检与增量任务复用同一条最新交易日查询，按业务主键排除缺失和空值，排除未来与非法日期。集合同步起点取实际最新交易日和原定时检查点较早者，没有实库记录时走原首次同步路径，保留原有全量参数与上游窗口。旧检查点不覆盖回退；若与实库不符，巡检明确返回实际滞后原因。为复权因子和资金流补齐单列日期索引声明，沿用现有初始化流程，不对生产库运行迁移。配置解析出错不能静默改用执行日。只保留成功写入中的最新候选，回读一次。测试使用独立的临时 MongoDB 库逐条写入日历、行情和检查点，锁用真实 Redis。

复权因子仓储按标的拒绝混源，一个批次可能只有部分记录通过来源检查。新增返回已接纳记录的批量写入入口并让原 `upsert_many` 继续只返回变更行数；调度以接纳记录为准，不能挑到已被仓储丢弃的新日期，也不能因同批存在拒收记录误判整批失败。

## 实施与验收

| 契约 | 实现 | 主控验收 |
| --- | --- | --- |
| 六域按交易日推进 | `app/data/config/update_strategy.yaml`、`scheduler/checkpoint.py`、`scheduler/jobs/base/sync_job.py` | `test_sync_job_integrity.py` 实库回读、同键重放零变更、空批与未来日期、回读缺失、旧日期、休市和 Redis 持锁 |
| 复权来源一致 | `storage/mongo/repositories/adj_factors_repo.py` | 混合接收和拒收时只推进到被接收的日期，全部拒收不推进 |
| 实际日期与调度范围 | `scheduler/freshness_patrol.py`、`storage/mongo/index_definitions.py` | `test_freshness_patrol.py`、`test_patrol_coverage.py`、`tests/data/conftest.py`，每例使用真实临时库，核查非法日期、缺键和虚高记录 |
| 兼容与回退 | 沿用原 `sync_checkpoints`、`sync_events`，无字段迁移 | 还原配置和代码即可恢复原逻辑。新建的非唯一日期索引只影响空间与写开销，不要求删除。 |

实现相对路径基于 `app/data/`，测试基于 `tests/data/`。2026-12-19 在 Miniconda tradingagents、开发容器 MongoDB 和 Redis 隔离库执行下列命令，输出 `111 passed, 5 warnings in 34.02s`。另跑 `ruff check app tests scripts` 和 `lint-imports`，四项契约均通过。

```powershell
python -m pytest tests/data/test_scheduler_failure_semantics.py tests/data/test_update_strategy_retry.py tests/data/test_scheduler_distributed_lock.py tests/data/test_scheduler_engine_failure.py tests/data/test_scheduler_compute_job.py tests/data/test_scheduler_engine.py tests/data/test_update_strategy_revision_audit.py tests/data/test_scheduler_checkpoint.py tests/data/test_freshness_patrol.py tests/data/test_patrol_coverage.py tests/data/test_sync_job_integrity.py tests/data/test_scheduler_schedule_phases.py tests/data/test_index_definitions.py -q --disable-warnings --tb=short -m "not ai"
```

运行真实 `CNIndexQuotesJob`（独立空测试库，`force_sync=True`，`preferred_source="akshare"`）两次。第一次写入 11763 行，第二次变更 3 行，集合总数仍为 11763。两次 `latest_stored_day` 与 `scheduled` 检查点均是 2026-12-18，沪深 300、创业板、科创 50 有当天数据。两次都发出 `SYNC_PARTIAL` 并明确记录失败代码 `899050.BJ`。这验证了部分成功的可观测性，也暴露出北证 50 适配缺口。用户原有调度时间文件保持不动，指数来源修复另行验收。

### 刷新队列的跨实例与恢复

回放 `tests/data/test_basic_info_point_in_time.py` 后的关闭市场用例，1 失败、5 通过。读取较旧基础资料会合法排入 CN 刷新请求，后续用例假定默认队列为空。清空进程队列会丢失真实的待办。另一个独立反例证实，入队时 Redis 故障、消费时已恢复，Redis 空列表直接返回 None，导致进程内通知取不到。

| 契约 | 代码与结果 |
| --- | --- |
| 生产者与消费者 | `app/data/storage/redis/pubsub.py` 保留原键 `queue:refresh:<market>`，正常读 Redis 空列表时继续检查进程内积压。降级只保存在当前进程，不承诺跨进程或重启持久化。 |
| 单轮上限和暂停 | `app/data/scheduler/refresh_consumer.py` 按市场每轮至多 10 条，出队前检查开关。11 条 CN 分两轮消费，HK、US 原消息仍可读取。未访问港美外部源。 |
| 隔离验收 | `tests/data/test_disabled_market_jobs.py` 使用独立前缀，在真实 Redis 上用本例临时键验证正常列表、WRONGTYPE 降级和恢复。未操作默认队列。主控初次扩大回归 75 项通过，补恢复用例后先红再绿，`python -m pytest tests/data/test_basic_info_point_in_time.py tests/data/test_disabled_market_jobs.py tests/data/test_database_reads_only.py tests/data/test_redis_bridge_lifecycle.py tests/routers/test_sync_market_routes.py` 90 项通过，Ruff 和导入检查通过。 |

回退本批代码保持 Redis 键格式不变，但会重新出现恢复后取不到进程积压的问题。
