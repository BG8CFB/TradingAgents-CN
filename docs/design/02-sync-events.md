# 同步事件分页和可读性 v1.0

## 复现

2026-12-19 在独立开发库，经 A 股事件接口以每页 2 条请求。库内 14 条，首屏 total=2，第二页空，限定 SYNC_FAILED 时库内应为 3 条，接口仍返回 SYNC_SUCCESS 和 SYNC_START。三市路由都先取一页、再按页切片，忽略 event_type。事件按 created_at 写入，旧页面只读 updated_at，且只请求第一页。原始错误文本不适合作为列表文案。

## 契约

- 保持三市接口 `GET /api/{cn,hk,us}/data/sync/events` 的响应外壳与既有页码、每页 1 到 100 条约束。增加仓储 `MetadataRepo.get_events_page` 与统一层 `DataInterface.get_sync_events_page(market, domain=None, event_type=None, *, page=1, page_size=20)`。仓储与统一层参数相同，返回 `{items, total, page, page_size}`。内部原有 get_sync_events 保持兼容。路由仅调用统一层。
- 按市场、可选域与事件类型精确过滤后在 MongoDB 内计数、排序、分页，时间倒序，同一时间以 _id 降序，超页返回空列表与真实总数。时间优先 created_at，缺失则回退 updated_at，兼容 ISO 带时区文本和 BSON 日期，公开时间统一为 UTC ISO，未知时间置后。事件流新增记录可能移动翻页边界，用户可刷新。
- 响应只取业务白名单。event_id 由 _id 转字符串。保留 market/domain/event_type，data_source 与 source、created_at 与 updated_at、duration_ms 与 latency_ms 互补。保留 record_count、trade_count、failed_count、attempt、next_attempt、backoff_seconds、task_id、source_from、source_to、fallback_from，数值 0 有效。原因与错误仅输出固定中文类别，覆盖超时、限流、权限、连接、格式、锁占用及非交易日。其他失败只提示“同步失败，请查看服务端日志”。不透传 error、原始文本、连接地址、异常或堆栈。其他展示字符串限于业务标识，不返回完整 URL。无需改库或更新历史记录。
- 页面提供事件类型筛选、翻页、切换市场复位、加载和失败重试，保留同步状态区的独立分页，阻止过期请求回写。展示中文事件类型与原因、发生时间、数据源变更、笔数与写入数、重试信息。桌面与 375 像素手机可读、无页面横向溢出。
- 验收采用 MongoDB 独立库，覆盖同时间、跨市场、条件组合、空页、旧字段、0 值、失败类别与不回显原错误。检查三市路由和双端真实操作。回退仅需回退对应提交，保留原始同步事件。

## 实现与验收（2026-12-19）

| 规则 | 实现与证据 |
|---|---|
| 三市查询 | `app/data/storage/mongo/repositories/metadata_repo.py` 的 get_events_page 先按条件计数，再匹配、转换时间、排序、跳过与限量。经 `app/data/core/interface.py` 暴露给 `app/routers/{cn,hk,us}/sync.py`，保留内部原始接口。真实页面库 A 股每页 2 条的两次响应总数均为 14，第二页长度 2。指定失败类型总数 3，指定 block_trade 总数 2。港美股此库均为空，另有三市混合真库测试。 |
| 展示与兼容 | 仓储 _project_sync_event 输出 reason 和 error_message，禁止原始 error。旧字段含地址或嵌套异常的反例先失败，按标识与数值类型收窄后通过。前端 `frontend/src/api/marketData.ts`、`frontend/src/components/Data/SyncManager.vue` 独立记录页和每页 10 条的事件列表，显示总数、定时同步、耗时及重试。市场切换重置筛选并丢弃旧响应。 |
| 页面验收 | 1440 和 375 宽度分别实测首屏 10、次页 4、失败 3、熔断恢复空、港股 0、美股 0、切回 A 股 10。布局无横向溢出。手机断网刷新保留记录、提示失败，恢复网络重试回到 10 条。断网步骤产生预期网络错误日志，正常访问未发现浏览器错误。大宗单股 44 笔 22 组、定时同步 2,570 笔 2,161 组仍可读。 |
| 验证 | `python -m pytest tests/data/test_sync_event_pagination.py tests/routers/test_sync_market_routes.py tests/data/test_metadata_source_rename.py tests/data/test_metadata_source_indexes.py tests/data/test_sync_job_integrity.py tests/data/test_data_interface.py tests/lint/test_router_conventions.py -q` 63 passed，1 warning。新用例 `tests/data/test_sync_event_pagination.py` 使用独立真实库。前端 `node --test tests/*.test.ts` 74 通过，类型检查、ESLint 与生产构建通过。 |

[桌面](../research/screenshots/data-events-desktop-first.png) · [失败筛选](../research/screenshots/data-events-desktop-failed.png) · [手机](../research/screenshots/data-events-mobile-offline-first.png) · [第二页](../research/screenshots/data-events-mobile-offline-next.png) · [断网重试](../research/screenshots/data-events-mobile-offline-retry.png)

局限与回退：历史多格式日期排序需要按过滤结果计算时间。计数和取页为两次操作，持续写入时跨页可能变化。回退本提交不更改事件库。
