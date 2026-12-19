# A 股单股日线缺口检查与补采

2026-12-18，接口 v1。面向数据管理员，补齐 [数据更新设计](01-data-layer-update.md) 中首尾跨度覆盖但中间缺日的场景。

原有 `DataRefreshService._get_incremental_date_range` 按最新记录回看，`history_days` 衡量首尾跨度。历史日线中段即使没有数据也可能命中已覆盖判断。本入口单独检查指定区间，沿用已配置的数据源优先级、标准化、限流和锁机制，不改增量任务。

## 请求与结果

POST /api/cn/data/daily-gaps/{symbol} 管理员，JSON {start_date,end_date,repair:false}，六位数字，上海今天以前的YYYY-MM-DD闭区间1~366自然日，错误422。ok(data)中{symbol,start_date,end_date,status,open_days:number,missing_dates:string[],unknown_dates:string[],inserted:number,data_source:string|null}，status为complete|gaps|calendar_incomplete|partial|no_data|failed|timeout|busy。missing_dates是库内SSE已知开市日无日线的候选（含未上市/停牌可能），unknown_dates是日历未覆盖的自然日。先检查再补采，日历不全禁止补采。补后重读，仍缺则partial，严禁覆盖已有记录。

窗口上限是本项目为约束单次同步开销所作的选择。日历参考 `app/data/core/reader.py` 的 CN 默认 SSE 口径，不把周末推断为休市。缺失候选不等于上游故障。已停牌、未上市和无成交时不生成替代 K 线。

## 文档与代码对应

| 步骤 | 代码 | 验收 |
|---|---|---|
| 日历和日线差集 | `app/data/core/interface.py::DataInterface.daily_gaps` | 闭区间、休市、未知日历、重复检查 |
| 拉取与入库 | `app/data/core/refresh_service.py::DataRefreshService.fill_daily_gaps`、`app/data/storage/mongo/repositories/daily_quotes_repo.py::DailyQuotesRepo.insert_missing` | 只拉缺口跨度，按候选日和标的过滤，已有键保留 |
| 管理入口 | `app/routers/cn/sync.py`、`frontend/src/components/Data/DailyGaps.vue` | 非法请求拒绝，检查后可补采，展示剩余缺口 |
| 可见性与接口权限 | `frontend/src/views/Data/index.vue` 的 authStore.isAdmin、`app/routers/cn/sync.py::daily_gaps` | 只在 A 股同步管理向管理员展示，未登录返回 401，普通用户返回 403 |

检查命令为 `python -m pytest tests/data/test_daily_gaps.py tests/routers/test_cn_daily_gaps.py -q` 和前端目录的 `npm run build`。该操作只新增标准库缺失记录，不修改增量检查点，不需要表结构迁移。回退代码不会撤销已经补入的日线。

## 实测与边界

* 日历字段接受布尔值以及旧库的整数 0、1。字符串、浮点数和其他整数视为未知，避免将缺少日历误判为休市。锁最多等 5 秒，获得后的有效期 45 秒，抓取预算 30 秒。写入以标准唯一键和 $setOnInsert 保护已有记录。
* 隔离库用 2026-12-01 至 12-11 的 11 个测试日历记录检验 600519，9 个开市日均缺失。默认优先级首次超时，未写入。仅在隔离库将 AKShare 调到首位，实网补入 9 条。再次检查、再次补采和最终复读均返回 complete，新增 0 条。日历是测试输入，此实验没有验证外部日历服务。
* 浏览器直接加载实际 Vue 组件，空表单提交应提示三个字段，未发出补采请求。修复前错误行与下一标签重叠 2 像素，改为随内容撑开后，手机端间距 12 像素。见[375 像素](../research/screenshots/47-daily-gaps-375.png)和[1366 像素](../research/screenshots/48-daily-gaps-1366.png)。本轮浏览器未登录，接口权限和结果由真实数据库的 ASGI 请求独立验证。

### 整页登录与公开源联调

隔离库优先使用 AKShare，沿正式数据路由取回 SSE 日历和 600519 日线。先写入 2026-05-01 至 12-17 覆盖的 231 个自然日和 146 条行情，刻意留空 12-01 至 12-11 的行情。使用隔离管理员正常登录数据中心的「同步管理」，检查发现 9 个开市日缺失，点击补采后显示新增 9 条、缺口 0 天。核对存储后总数为 155，区间外原有 146 条文档（包含标识和更新时间）的序列化校验值在操作前后相同。

| 操作 | 代码位置 | 实测证据 |
|---|---|---|
| 登录后检查与补采 | `frontend/src/components/Data/DailyGaps.vue`、`app/routers/cn/sync.py` | 1440 像素下的[补采前](../research/screenshots/49-daily-before-1440.png)和[补采后](../research/screenshots/50-daily-after-1440.png) |
| 重新登录，检查相同区间 | `DataInterface` 的日线缺口检查、`DailyQuotesRepo.insert_missing` | [375 像素手机核验](../research/screenshots/51-daily-after-375.png)，9 个交易日均已覆盖，两种视口均无横向溢出或页面错误 |

### 指数日线按需刷新（2026-12-19）

复现创业板样本时，调度可写指数，但对单一指数调用 `DataInterface.refresh("CN", "399006.SZ", domains=["index_quotes"], history_days=235, as_of="2026-12-17")` 返回“按需刷新暂不支持该域”。指数代码和股票代码可能重号。仅显式单域刷新接受指数，缺省股票刷新不加入该域，混合请求中其他域保持原行为、指数项返回明确错误。沿用按交易日增量、同一数据源路由、读写标准库与历史上界，对同一区间重复调用不得新增重复记录。

#### 文档—代码对应表与实测

| 需求 | 实现 | 复现证据 |
|---|---|---|
| 默认刷新排除指数，单域按标准码和交易所隔离 | `app/data/core/refresh_service.py::_resolve_refresh_domains`、`DataRefreshService.refresh`、`_index_bars_in_range` | `tests/data/test_index_refresh.py` 验证混合请求、同号股票、日期缺失、区间以外及非法日历值 |
| 历史深度不足时补采，已有时免写 | 同文件 `_get_incremental_date_range`、`_history_backfill_required`、`_refresh_domain` | 首拉 159 行，再查为 fresh，写入 0 行。内容完全相同的 upsert 计 0 条修改，单日更正计 1 条 |
| 复评用真实同期指数 | [宁德时代验证记录](../research/2026-12-19-verification-learning.md) | 开始和结束时点一致，页面回读超额 +3.43 个百分点 |

首次重复实测仍向 AKShare 拉取 159 条，原因是起点 2026-04-26 为周日，首根指数日线为 04-27。现仅对 A 股指数字段在周末起点且首个工作日已被覆盖时跳过无意义的补采。此优化不假定长假日历，亦不承诺首尾之间无缺口。现有股票默认刷新不扩域，无数据迁移。回退本次代码即可停用手动指数刷新，已入库的标准指数仍可供调度和验证读取。

在独立测试库执行 `python -m pytest tests/data/test_index_refresh.py tests/data/test_refresh_service.py tests/data/test_index_quotes_repo.py tests/engine/test_tool_layer_states.py -m "not ai" -q`，64 项通过。另执行 `ruff check app tests scripts` 与 `lint-imports` 均通过。
