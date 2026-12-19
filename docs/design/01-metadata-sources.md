# 调度元数据多源共存 v1.0

## 复现与裁定

2026-12-19 在有按需记录的独立验收库执行 CNIndexQuotesJob。六只指数共 30,369 行已经写入，任务却返回 failed，scheduled 检查点未落。三轮日志均指向 sync_checkpoints 的 market_1_domain_1_source_1 唯一键冲突，碰撞键为 CN、index_quotes、null。原记录是仅有 data_source 的 akshare，同域写入第二个来源 scheduled 时旧字段也为空。source_health 的唯一索引也使用 source。

## 冻结契约

- 对外只用 data_source。唯一键仍含 source 的两个元数据集合在兼容期由 MetadataRepo 同步写同值别名。既有索引与历史记录保留，按需与定时分开更新，事件等无此唯一键的集合保持原契约。无需停机、删索引或批量迁移。将来统一迁移到 data_source 唯一索引后再移除别名。
- 查找及更新优先标准键，旧字段兜底仅用于标准键缺失或为空的记录。兼容单旧键、单新键和相同双键。遇到矛盾双键不得误更新另一个来源。来源、市场、域由方法参数决定，不能被健康数据载荷覆盖。并发首次写同源应幂等，重复键异常只允许按相同身份条件重试一次且确认命中，其他冲突抛出。
- 实库测试显式启用项目定义的唯一索引，使用独立库检查多源、并发、旧记录原位升级、混合场景和冲突失败。主控在首次发生失败的库重跑原任务两次，核对实存行数、检查点和事件。

## 实施与主控验收

| 约定 | 代码 | 核验 |
|---|---|---|
| 单新键、单旧键、同值双键可原位更新 | `app/data/storage/mongo/repositories/metadata_repo.py` 中的查询和更新条件 | `tests/data/test_metadata_source_indexes.py` 独立数据库按项目定义建立真实唯一索引 |
| 拒绝携带矛盾来源的写入 | `_update_or_upsert_compat` 检查标准键冲突，同身份并发只重试一次 | 同时从新旧别名两侧写入矛盾记录均被拒绝，原记录原值保留且数量不变 |
| 按需与定时检查点、健康信息并存 | `update_checkpoint` 和 `upsert_health` 在存储边界写兼容别名 | 同源并发幂等、不同来源独立，健康载荷不能覆盖身份 |

主控重新执行 `python -m pytest tests/data/test_metadata_source_indexes.py tests/data/test_metadata_source_rename.py tests/data/test_index_definitions.py tests/data/test_scheduler_checkpoint.py tests/data/test_scheduler_failure_semantics.py tests/data/test_index_sync_coverage.py tests/data/test_update_strategy_retry.py tests/data/test_scheduler_distributed_lock.py -q`，49 passed，4 warnings。Ruff 通过，4 项导入契约通过。保持原库的唯一索引与旧记录不变，实际重跑 AKShare 六指数任务。首次从缺失的 scheduled 起点回补，成功写 30,369 行，第二次从 2026-12-18 开始仅更新 6 行。两次总数均为 30,369，连续两条完成事件都是 SYNC_SUCCESS。原 akshare 单新键检查点仍为 2026-12-17，新增 scheduled 双键检查点为 2026-12-18。没有删除数据或重建索引。旧代码能读取本次新增的双键，回退代码后新来源仍可能触发旧问题。
