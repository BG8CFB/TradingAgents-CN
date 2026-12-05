# 数据源组（S 组）修复文档 — 2026-12-04 外部 PR 深度审核

范围：S1–S8 共 8 个问题，文件范围 `app/data/sources/**`、`app/data/schema/domains/adj_factors.py`、`app/data/scheduler/jobs/cn/`、`frontend/src/utils/stockValidator.ts` 及配套测试。跨组契约（复权因子基准 / 空结果 vs 故障 / 新闻字段）已冻结，本文档按契约落地数据源侧。

阅读提示（术语，第一次出现时解释）：

- **复权**：股票发生分红、送股、拆分后，历史价格若不调整，前后两天的价格会出现"假跳水"。**前复权（qfq）**是把历史价调整为以"今天"为基准的可比价——最新一天价格不变、历史价改写；每次新除权后全部历史值都要重算。**后复权（hfq）**相反，以"上市首日"为基准——历史值固定不变，新价格往上加。**复权因子**是换算系数：后复权价 = 不复权价 × 累计复权因子。
- **除权除息日**：分红/送股生效、价格正式跳水的交易日。
- **归母净利润**：净利润中扣除少数股东份额、归属母公司股东的部分；A 股净利润同比的惯例口径。
- **熔断器**：数据源连续失败后自动停用一段时间的技术保护，防止持续打死上游。
- **龙虎榜**：交易所每日公布的异动股票席位买卖明细；**大宗交易**：单笔规模达到门槛的协议成交明细。
- **积分**：Tushare 的账号权限档位（如 5000 积分解锁按报告期拉全市场的 VIP 接口）。
- **哨兵值**：调用链里用特殊字符串（如 `"__all__"`）表示"全市场"而非某只股票。
- **$set 覆盖（upsert）**：MongoDB 写入时按唯一键存在则整行覆盖更新。

---

## S1（高危）逐股路径取前复权价、批量路径取不复权价，同键互相覆盖

### 现象与证据

- `app/data/sources/cn/tushare/api/daily_quotes.py`：逐股路径 `fetch_daily_quotes` 调 `ts.pro_bar(..., adj="qfq")`（前复权）；同文件 `fetch_daily_quotes_batch` 用 `daily` 接口取**未复权**价。
- `app/data/sources/cn/akshare/api/daily_quotes.py`：`fetch_daily_quotes` 签名默认 `adjust="qfq"`；provider（`akshare/provider.py:93-98`）不传该参数，走默认。
- 两条路径共用唯一键 (symbol, trade_date, period)，仓储 upsert `$set` 覆盖——同一行今天由批量写入不复权价、明天由逐股补数写成前复权价，完全取决于哪条路径后到。
- 开发库实况（审核时核实）：有长历史的 51 只股票全部来自逐股路径；宁德时代在 2026-04-22 除权日的 `pre_close`（昨收）等于前一日 `close`（收盘价）——这是前复权数据的特征（不复权数据在除权日昨收应保持除权前原值，与收盘价出现跳空缺口）。
- 因子引擎（`app/data/factors/engine.py:197`，归别人）把库里的收盘价当不复权价再乘复权因子——前复权价混入后收益率被系统性放大/缩小。

### 根因

逐股路径最初为"分析前补数"场景写成取前复权价（分析侧当时直接消费），后来批量调度路径按"库存原始价"的正确契约实现，但逐股路径没有跟着改。两个写入方共享唯一键且无版本标记，导致基准冲突不可检测。

### 修法

- Tushare 逐股：去掉 `adj="qfq"` 参数——`pro_bar` 不传 `adj` 时默认返回不复权价，与批量路径（`daily` 接口）口径一致。
- AKShare 逐股：`adjust` 默认值 `"qfq"` → `""`（`stock_zh_a_hist` / 新浪回退 `stock_zh_a_daily` 的 `adjust=""` 均为不复权）。
- 分钟线核实结论：Tushare `stk_mins` 无复权参数、AKShare 分钟线已显式 `adjust=""`，**无同样问题**，未改。
- 否掉的做法：给行加"复权基准"标记列再让消费方识别——成本高（schema + 全消费方改造），且行业通行做法就是库存不复权价 + 复权因子（这是行业惯例建议，未找到成文标准），没有必要为错误数据保留兼容层。

### 影响面

- 调用方：`DataInterface.read → fallback_router → provider.get_daily_quotes`（逐股刷新链）与调度批量链。AKShare provider 不显式传 `adjust`，默认值变更自动生效。
- 数据：今后入库的 `daily_quotes` 全部为不复权价；`pre_close`/`change`/`pct_chg` 由不复权价推导，除权日会出现真实的跳空缺口（这是正确语义，消费侧用复权因子平滑）。
- 兼容性：分析侧若有直接把 close 当"可比价"画图的代码，除权日附近会看到缺口——正确做法是结合 `adj_factors` 计算，属消费侧行为，不在本轮范围。

### 修复可能引入的新问题及对策

- **存量前复权数据与新不复权数据混存**（51 只长历史股票）：跨除权日的收益率计算仍会错。对策：存量重拉（见文末"存量数据修复脚手"）。
- 消费侧若有人隐式依赖了前复权平滑（如直接 `pct_chg` 均值），除权日单日会出现失真值——需要在消费侧按除权日处理，登记为遗留观察。
- AKShare 新浪回退分支的 `adjust` 透传简化为原值传递（等价改写），无行为变化。

### 测试

- `tests/data/sources/test_s_group_fixes.py::TestS1UnadjustedDailyQuotes`：3 个用例——AKShare 默认参数签名断言（修复前 `qfq` 失败）、Tushare `pro_bar` 调用体无 `adj="qfq"` 的源码契约锚点、批量字段集不含复权列。
- 运行：`PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_s REDIS_DB=3 conda run -n tradingagents --no-capture-output python -m pytest tests/data/sources/test_s_group_fixes.py -q -p no:cacheprovider --timeout=180` → 58 passed。
- 取数函数的线上行为（真实返回是否不复权）无法离线断言，用签名/源码锚点固化契约防止回归。

### 遗留

- 港股同样存在双源混存：`app/data/sources/hk/akshare_hk/api/daily_quotes.py:61` 用 `adjust="qfq"`，而 `tushare_hk` 不复权，同键覆盖。但港股没有 `adj_factors` 域支撑消费侧复权，直接改会失去复权能力——需维护者决定（统一不复权 + 补港股复权因子域，或统一前复权），本轮不改。
- 存量 51 只前复权股票的重拉脚本（见文末）。

---

## S2（高危）复权因子两种基准混存，跨日收益算出 -99% / +12130%

### 现象与证据

- `app/data/sources/cn/akshare/api/adj_factors.py` 同时取了新浪 `qfq-factor` 与 `hfq-factor`，但第 109 行 `merged["adj_factor"] = merged.get("qfq_factor")`——`adj_factor` 列写的是**前复权基准**（最新一天为 1，历史值随每次除权整体漂移）。
- Tushare 的 `adj_factor` 是**累计复权因子**（后复权基准：序列首日为 1，只在除权除息日变动，历史值永不改变，数值量级如 128–135）。
- 开发库实况：`stock_adj_factors` 里 tushare 53945 行 / 10 只（值约 128–135），akshare 66549 行 / 5917 只（值约 1.06–1.08），10 只股票两种基准混存。平安银行在 2025-06-12、2025-10-15 各夹了一行 akshare 值 → 消费侧跨这两天的复权收益算出 −99% / +12130%。
- 实测探针（2026-12-04，平安银行 sz000001，新浪公开接口）：`qfq-factor` 序列最新除权日 = 1.0、最老行 = 154.03（随除权整体重算）；`hfq-factor` 起点（新浪用 1900-01-01 哨兵行表示）= 1.0、最新 = 154.03——与 Tushare 同量级同基准。另发现新浪 factor 序列**只在除权日有行**（33 行 = 33 次除权事件），非逐交易日。

### 根因

新浪因子接口提供 qfq/hfq 两个序列，实现者把"更常见的 qfq"填进了与 Tushare 同名的 `adj_factor` 列，没有核对两个源对同名字段的基准语义。同一列名、两种基准、无标记，消费侧（因子引擎按累计因子用法）必然算错。

### 修法（契约 1）

- `adj_factors.py`：`adj_factor` 改取 `hfq_factor`；顺带过滤新浪 `1900-01-01` 起点哨兵行（A 股 1990 年底才开业，该行是序列起点标记不是真实交易日，入库是脏日期）；hfq 接口为空时与 qfq 一致按空结果处理（原先 hfq 空会静默写 `adj_factor=None` 的行）。
- `akshare/adapter.py` `adapt_adj_factors`：`adj_factor` 缺失时的回退从 `qfq_factor` 改为 `hfq_factor`——只有累计基准可以补位。
- `app/data/schema/domains/adj_factors.py`：字段说明改写为契约 1 的完整表述（累计复权因子、消费公式、跨源不可混用）。
- 新浪 `hfq-factor` 历史值稳定性：**实测 + 推断均支持**——后复权以最早日为锚，新增除权只追加新值不改历史行（数学性质）；本次探针实测首末值符合该特征。但未做隔日两次取数对比，如需完全确证可隔一除权日复测（这是推断性说明，已在 schema 注释与本文档标注）。
- 否掉的做法：入库时把 qfq 换算成 hfq（`hfq = qfq × 常数`）——换算常数依赖"取数当日"的累计因子，取数时刻库内无记录，历史行无法还原，只能重拉。

### 影响面

- 调用方：`DataInterface` 的 adj_factors 域全消费方（因子引擎、未来回测）。今后 akshare 入库的 `adj_factor` 与 tushare 同语义。
- 数据形状：**akshare 与 tushare 一致为逐交易日一行**（S2 返工后，见下方「S2 返工记录」）；从未除权的股票全为 1.0 基准行；序列首日 factor=1（哨兵基准）。
- 数值差异：同股票新浪 hfq（154.03）与 tushare adj_factor（约 130+）数值不完全相等（两家的现金红利再投公式细节不同），但基准一致、各自内部自洽。

### 修复可能引入的新问题及对策

- **跨源数值不可比**：同一 symbol 的 adj_factor 不能一行用 tushare 一行用 akshare 拼接计算收益——存量 10 只混存股票必须重拉（见文末）。schema 注释已写明"不可跨源混用"。
- 消费侧若有人已按"约 1.0 量级"硬编码了 akshare 因子的用法（如阈值判断），154 量级会触发——检索范围内未发现此类用法（因子引擎按比值用，与量级无关）。
- 1900-01-01 行过滤后，从未除权的股票因子序列为空 → 抛空结果。原行为是入库一行 1900 哨兵（hfq=1）。消费侧"无行视为因子 1"更干净，登记遗留。

### 测试

- `TestS2AdjustFactorBasis`：4 个用例——adapter 用真实 DataFrame 断言 `adj_factor` 取 hfq（修复前取 qfq，失败）；只有 qfq 时 `adj_factor` 为 None（修复前回退 qfq，失败）；fetch 层 `adj_factor` 列取 hfq 的源码锚点；1900 哨兵过滤存在。
- 全量见文首命令（58 passed）。

### 遗留

- baostock 的 `adapt_adj_factors`（`baostock/adapter.py:131-152`）读取 `foreAdjustFactor` / `backAdjustFactor` 字段，而 `query_adjust_factor` 实际返回的字段名是 `adjustFactor`——该链路当前写入全 None，属独立缺陷（字段名不匹配），本轮未修，建议后续修正或下线 baostock 的 adj_factors 能力。
- 存量混存行的重拉方案见文末。

---

## S3 龙虎榜 / 大宗交易全市场同步恒失败（`"__all__"` 哨兵拼成无效代码）

### S3 现象与证据

- `app/data/sources/cn/tushare/provider.py`（原 207/221 行）：`ts_code = self._to_ts_code(symbol) if symbol else None`；调度传 `symbol="__all__"`。
- `_to_ts_code("__all__")`：`str("__all__").zfill(6)` 长度 7 不变 → 不匹配任何数字前缀 → 默认分支返回 `"__all__.SZ"`。
- `dragon_tiger.py` 收到该 ts_code 走"按标的扫最近 30 个交易日"分支：30 次无效调用（每次 0.3s 限流间隔）后抛"无记录"，且中途真实错误被吞（与 S6 叠加）。
- 路由侧 `app/data/processor/fallback_router.py:444-445` 以位置参数传 `symbol`（news 域 439 行有正确的 `None if symbol == "__all__" else symbol` 处理，这两行没有）——归 K 组修，我方不动。

### S3 根因

`_to_ts_code` 假设输入总是 6 位数字代码，对哨兵/非数字输入落进"默认 .SZ"兜底分支，产生一个形式合法、语义无效的 ts_code，把"参数传递错误"伪装成"查询无结果"。

### 修法（provider 侧）

- `_to_ts_code` 增加输入校验：剥掉合法的 `.SH/.SZ/.BJ` 后缀后必须是 1–6 位纯数字，否则抛 `ValueError`，消息明确指向"全市场同步请改用按 trade_date 的批量方法（symbol 传 None）"。哨兵传入从"静默产出无效代码 + 30 次无效调用"变成"立即显式失败"。
- `get_dragon_tiger` / `get_block_trade` docstring 写清参数契约（见下），供 K 组路由侧对接。
- 官方文档核实（2026-12-04）：`top_list`（doc_id=106）输入参数 **trade_date 必选**、ts_code 可选——本来就以"按交易日拉当日全市场"为主用法，单次上限 10000 行；`block_trade`（doc_id=161）ts_code 与日期至少一个，**支持按 trade_date 拉全市场**，单次上限 1000 行。
- 据此给 `fetch_block_trade`（api 层）与 `provider.get_block_trade` 补了 `trade_date` 参数，按日全市场走 `call_tushare_paged` 分页（对齐 1000 行上限；**第四轮勘误**：当时未显式传 `page_size`，实际走默认 4000——首页最多回 1000 行即被当末页而丢行，第四轮补传 `page_size=1000`，见返工记录 F13）；dragon_tiger 的按日路径（`_fetch_by_date`）原本就支持，未动。

**我方定义的参数契约（写给 K 组 / 后续接入者）**：

- `get_dragon_tiger(symbol=None, trade_date=None, start_date=None, end_date=None)`：全市场按日同步 → 传 `trade_date`（或 start/end）且 `symbol=None`；单标的 → 传 6 位数字 `symbol`（api 层扫描最近 30 个交易日逐日匹配）。**不得传 `"__all__"`**——provider 会抛 `ValueError`。
- `get_block_trade(symbol=None, trade_date=None, start_date=None, end_date=None)`：同上；官方"代码与日期至少一个"。
- 路由侧建议照 news 域既有写法（fallback_router.py:439）把 `"__all__"` 转 None。

### S3 影响面

- 所有经 `_to_ts_code` 的 provider 方法：正常 6 位输入行为不变（含 5 开头 ETF 映沪市、920 北交所段）；带后缀输入从"拼出 `000001.SZ.SZ`"修正为剥后缀重拼；哨兵/非数字从静默错值改为抛错。
- `fallback_router` 在 K 修复前：dragon_tiger/block_trade 全市场同步会收到 `ValueError` → 走 `except Exception` → 记失败（比原先 30 次无效调用后假"无记录"更诚实，且不再吞 9 秒限流等待）。

### S3 修复可能引入的新问题及对策

- 若还有其它调用点传非数字 symbol（已 grep 确认 CN 侧仅路由三处，news 已正确处理、另两处归 K），会开始抛 `ValueError`——这是期望中的显式失败，靠 K 的路由修复收口。
- `block_trade` 新增 `trade_date` 后，`fetch_block_trade` 的"三无参数时补 limit"兜底条件同步收紧（含 trade_date 判断），无回归。

### S3 测试

- `TestS3ToTsCode`：9 组正常映射参数化（含 ETF 510300→.SH、920001→.BJ、短码补零、带后缀容忍）+ 哨兵 `"__all__"` 抛 `ValueError`（修复前返回 `"__all__.SZ"`，失败）+ 4 组非数字抛错 + provider/api 两层签名含 `trade_date` 断言。共 15 用例。

### S3 遗留

- 路由侧 `fallback_router.py:444-445` 的位置参数错位与哨兵转义归 K 组；本侧契约已在文档写明。

---

## S4 Tushare 新闻出数后的下游缺陷（#26 后果）

### S4 现象与证据

- `news.py` 原实现只有策略 0（个股公告）写 `symbol`；策略 1/2/3 的 item 无该键 → `provider.get_news`（provider.py:147-161）把混合 list 转 DataFrame，缺键行 `symbol` 为 NaN → `adapter.py` `str(get("symbol",""))` 得到字符串 `"nan"`。开发库 `stock_news` 已有 1084 条 `symbol="nan"`。
- `publish_time`：`_parse_time` 返回 naive datetime（无时区标记），adapter 直接入库 → Mongo 存为 Date 类型并按 UTC 解释，与库里其余 12 万条 `YYYY-MM-DD HH:MM:SS` 字符串差 8 小时，且两种类型混存使范围查询失效。
- `_as_datetime_range`（news.py:34-48）遇 `YYYYMMDD` 输入静默拼成 `"20260920 00:00:00"`——上游无法解析，返回空集，无任何报错。
- 子策略失败只记 DEBUG，与项目日志规范"降级用 WARNING"不符。

### S4 根因

策略链各策略的 item 构造是分头写的，字段契约（symbol 缺失为 `""`、publish_time 统一字符串）没有下渗到每个策略；`_parse_time` 返回 datetime 是内部排序便利，但该值直接流出了模块边界。

### 修法（契约 6）

- 源头补齐：策略 1 `_process_news` 写 `"symbol": clean`（无 symbol 查询时 `""`）；策略 2（major_news）/ 策略 3（cctv_news）写 `"symbol": ""`（全市场语料不挂个股）。
- `_parse_time` 改为返回 `YYYY-MM-DD HH:MM:SS` 字符串（北京时间语义；解析失败回退当前配置时区时间并记 WARNING），支持 `YYYY-MM-DD HH:MM:SS` / `YYYYMMDD` / `YYYY-MM-DD` 三种输入。
- `_as_datetime_range`：纯数字 8 位先展开为 `YYYY-MM-DD` 再拼时间。
- adapter 双保险：`adapt_news`（tushare 与 akshare 两侧）对 symbol 做 NaN/None/"nan" → `""` 清洗（挡住上游残留）、datetime 型 publish_time 规范化为字符串（挡住外部传入）。
- hours_back 默认窗口与 cctv 当日日期基准从 `now_utc()` 改 `now_config_tz()`（上游 datetime 字段是北京时间，UTC 基准会把窗口整体偏移 8 小时）。
- 日志级别：子策略失败与快讯源循环内的逐源失败为 DEBUG（循环内逐条目输出，全市场逐标的同步时 WARNING 是万条量级）；「全部子策略失败」的整体结论打一条 WARNING；`_parse_time` 解析失败 warning。（最终级别见第四轮返工记录，早先「debug → warning」的表述按循环日志规范校正。）
- 策略链尽头 `return []`（四级全空）改为抛 `DataSourceUnavailableError`——子策略失败在内部吞掉返回空，无法排除故障，静默 0 条会掩盖坏源（与 akshare news 侧处理对齐，详见 S6）。

### S4 影响面

- 今后入库新闻 `symbol` 只会是真实代码或 `""`；`publish_time` 统一字符串。`content_hash` 以 (symbol, title, publish_time) 参与——空 symbol 与字符串时间的哈希输入随之稳定。
- 排序/过滤逻辑（`_sort_key` / `_publish_time_in_range`）保留对 datetime 的兼容分支，外部传入旧形态不炸。

### S4 修复可能引入的新问题及对策

- 存量 1084 条 `"nan"` 行与 Date 型时间仍在库里，需修复脚本处理（见文末）。
- 策略链全空从"返回空"变"抛异常"：正常"当日确实无新闻"场景会记一次源失败。盘前等真空窗口四策略全空且无异常的概率极低（快讯 24h 窗口总有存量），可接受；若上线后观察到频繁熔断 news 域，可回退为 EmptyResultError（一行改动）。
- akshare `adapt_news` 的 symbol 清清洗同样挡住了 `发布时间` 中文列缺失时的连锁反应——无行为回退。

### S4 测试

- `TestS4NewsContract`：9 个用例——`_parse_time` 四种输入参数化（修复前返回 datetime，失败）；`_as_datetime_range` 展开纯数字日期（修复前拼出 `20260920 00:00:00`，失败）；带时间后缀透传；`_process_news` 有/无 symbol 两分支（修复前无该键，失败）；两侧 `adapt_news` 对 NaN symbol / datetime publish_time 的清洗（修复前得 `"nan"`，失败）。

### S4 遗留

- 无（存量清洗见文末脚手）。

---

## S5 按报告期拉财务数据的隐患（#30）

### S5 现象与证据

`app/data/sources/cn/tushare/api/financial.py:280-380`（批量模式）：

1. 积分不足时 `fina_indicator_vip` 报权限错 → `_call_period_all` 回退普通接口——官方文档（doc_id=33/79，2026-12-04 核实）明确普通接口 `ts_code` **必选**，按报告期全市场查询必再失败 → `tushare_common/caller.py` 把无错误码的权限异常归成可重试的 `DataSourceUnavailableError` → `retry_policy` 整批重试 2 次。账号不足 5000 积分时每晚纯开销。
2. 同股同期多行（修正前后、不同报表类型）时 `drop_duplicates(subset="ts_code", keep="first")` 取哪行取决于接口返回顺序。官方 income 文档（doc_id=33）样例本身就有重复行。
3. `_INCOME_PERIOD_FIELDS` 取 `n_income`（净利润，含少数股东损益），adapter 写进 `net_profit`；逐股路径的 `net_profit` 是 `n_income_attr_p`（归母净利润）——两条路径口径不一致。
4. `tushare_common/client.py:41-63` 关键字嗅探把「权限」归成 Token 失效。

### S5 根因

- 回退链设计时把"VIP 不可用"当成普通故障处理，没有识别"权限类错误不可重试、且普通接口同因必失败"的语义。
- 官方对重复行的消解语义（`report_type` / `update_flag`）没有体现在取数侧，`keep="first"` 是对 DataFrame 形状的便利处理。
- `n_income` 与 `n_income_attr_p` 的选取没有对照逐股路径的口径。

### S5 修法

1. **权限错误直通 + 进程内记忆**：`_call_period_all` 捕获 `InsufficientCreditsError` / `TokenInvalidError` 后记入模块级 `_vip_unavailable`（按接口名）并直接上抛（不可重试），交上层回退链切 AKShare 批量；同进程后续报告期/接口命中记忆后立即抛，不再发注定失败的调用。其它异常（网络等）维持原回退行为。`DataNotFoundError`（该期未披露）原样抛出由批量层 skip，不变。
2. **caller 嗅探接入**：`call_tushare` 的 `except Exception` 分支在官方错误码映射不中时，先走 `classify_tushare_error` 消息嗅探（如 VIP 权限消息常不带 code），识别出凭据/积分类再落兜底——修掉"权限错误被归为可重试"。
3. **client 关键字修正**：「权限」从 `_TOKEN_INVALID_KEYWORDS` 移到 `_CREDITS_KEYWORDS`——权限不足是账号档位问题（不可重试、需提升积分），不是 token 失效，误判会误导排障。
4. **显式去重**：新纯函数 `_pick_latest_statement(df, subset)`——`report_type` 列存在且含 `"1"`（合并报表）时只保留合并报表（`5`=调整前原数据、`6+`=母公司报表不参与）；再按 `update_flag` 数值降序（修正后优先）、`ann_date` 降序（最新公告优先）排序，按 subset 去重取首行。批量路径 subset=("ts_code",)；逐股路径 subset=("ts_code","end_date") 保留多报告期（fetch_financial_data 的五表循环统一应用）。
5. **归母口径**：`_INCOME_PERIOD_FIELDS` 的 `n_income` → `n_income_attr_p`，`fields` 追加 `ann_date,report_type,update_flag`；`_FINA_INDICATOR_PERIOD_FIELDS` 追加 `update_flag`（官方标注非默认输出，必须显式请求）。adapter 的 `net_profit` 映射链改为 `net_profit → n_income_attr_p → n_income`（逐股 dict 有 net_profit 键优先，批量列名次之，含少数股东口径仅兜底）。选择归母的理由：A 股净利润同比惯用归母口径（惯例建议；Tushare `netprofit_yoy` 官方描述亦为"归属母公司股东的净利润同比增长率"），且与逐股路径既有口径一致。
6. 逐股路径 `fina_indicator` 默认输出不含 `update_flag`（非默认字段）且不能加 `fields`（会裁剪 `_standardize` 需要的全部列）——该表按 `ann_date` 降序去重（等价"取最新公告"），income 表默认输出含两键、走完整规则。此差异已写入函数注释。

### S5 影响面

- 每晚批量同步：低积分账号从"10 次 VIP 失败 + 10 次普通失败 × 3 轮重试"降为"首期 1 次 VIP 失败后直切 AKShare"；5000+ 积分账号行为不变（VIP 成功路径无改动）。
- 数据正确性：同股同期取"合并报表 + 修正后 + 最新公告"行；`net_profit` 两条路径统一归母。**口径切换本身会改变批量入库的 net_profit 数值**（从含少数股东变为归母）——历史行与新行口径差异见遗留。
- `classify_tushare_error` 修正影响三市场共享 client：无 code 的"权限"消息从 TokenInvalidError 变为 InsufficientCreditsError（两者均不可重试，retry 行为等价，熔断错误码统计更准确）。

### S5 修复可能引入的新问题及对策

- `_vip_unavailable` 是进程级记忆：积分提升后需重启进程（或等 worker 自然重启）才重试 VIP——文档与注释均已写明；权衡是每晚数十次无效调用，值得。
- 去重规则若遇 `report_type` 全非 1 的公司（理论上不存在，1 是默认最新），mask 全 False 时保留原行不误删（代码有 `merged_mask.any()` 守卫）。
- 归母口径切换使批量历史行的 net_profit 与新行不可比——存量按报告期重拉即可对齐（fetch 本身就是重拉覆盖语义，最近 5 期每晚重写，自然收敛；更早历史见遗留）。

### S5 测试

- `TestS5FinancialPeriod`：10 个用例——`_pick_latest_statement` 修正后优先 / 合并报表优先 / 逐股多期保留（该函数为新增，修复前不存在，测试直接失败）；fields 常量含归母列与去重键（修复前含 `n_income`，失败）；indicator fields 含 update_flag；adapter net_profit 归母优先（修复前取 n_income，失败）；`classify_tushare_error` 权限→积分、token→token、积分→积分三分类（修复前权限归 token，失败）；`_vip_unavailable` 置位短路（离线可测的短路路径 + conn=None 的不可用分支）。
- 「真实权限异常 → 置位」依赖线上响应，无法离线复现，由 classify 用例覆盖其分类逻辑（此为说明，非跳过验证）。

### S5 遗留

- 5 期窗口之外的历史 financial_data 行仍是旧口径/旧去重结果，如需全量对齐要一次性重拉（维护者决定）。
- 逐股 fina_indicator 的 update_flag 缺失（接口非默认输出）导致该表只能按 ann_date 去重——如需完整规则可后续给逐股查询显式传全量 fields 列表（需要枚举 `_standardize` 全部输入列，改动面大，未做）。

---

## S6 空结果豁免的数据源侧（#54 根因一半）

### S6 现象与证据

现状（修复前）provider 抛的任何 `DataNotFoundError` 都带 `EMPTY_RESULT` 码，回退路由一律豁免熔断，包括：

- `dragon_tiger.py:128-148` 扫描时吞掉真实错误（网络/未知异常记入 `last_business_error` 后继续）最终抛的"无记录"——坏源被当"无数据"。
- `base/mappers.py` 把 HTTP 400/409/422 映射成 `DataNotFoundError`——请求侧问题（参数/契约错误）被当"无数据"。
- `tushare_common/caller.py:94-100` 接口不存在/未配置返回 None；116-118 空结果与上述混在同一 `DataNotFoundError` 里无法区分。
- 其余：akshare 多策略兜底（quotes_batch / daily_indicators / financial / news）把子源异常吞成 debug 后抛"均无数据"。

### S6 根因

异常体系里"业务性空结果"与"故障"共用一个类（`DataNotFoundError`），凡是被中途吞过的失败都会收敛到"空"出口；熔断器因此对所有 `EMPTY_RESULT` 一刀切豁免。

### 修法（契约 2）

`EmptyResultError(DataNotFoundError)` 只用于「请求成功、上游明确返回空」，其余按语义归类。全 `app/data/sources/**` 逐一过审：

| 类别 | 处理 | 涉及位置 |
| --- | --- | --- |
| 请求成功、明确空 | `raise EmptyResultError` | `tushare_common/caller.py`（模板出口，覆盖三市场全部走 call_tushare 的接口）；`mappers.map_tushare_code` 的 40001/40002、`map_tushare_response` 空数据；CN/US 全部 `is_empty_result → raise` 分支与"日期过滤后空"分支（akshare daily_quotes/intraday/margin/news 子真空/stock_basic/money_flow 55,98、tushare daily_quotes/index_quotes、hk 与 us 各源同型、baostock daily/financial）；akshare adj_factors 两处；dragon_tiger 缓存未命中与干净空扫描 |
| 吞掉故障的兜底 | `raise DataSourceUnavailableError`（带最后错误） | dragon_tiger 30 天扫描有 `last_business_error` 时；akshare quotes_batch 四策略全败；akshare daily_indicators 子源全败（新增 errors 收集参数）；akshare financial 子表全败（收集格式异常）；akshare news 两处策略链全空；tushare news 四级全空（S4） |
| HTTP 400/404/409/422 | `DataSourceUnavailableError` | `mappers.map_http_status_to_error`（404 一并归故障：客户端错误不是空结果；契约点名 400/409/422，404 同理并入并已注释说明） |
| `map_tushare_response(None)` | `DataSourceUnavailableError` | query 正常路径不返回 None，视为上游异常 |
| 本地能力判断（请求未发出） | `SymbolNotFoundError` / `DataSourceError(NOT_SUPPORTED)` | baostock 北交所股票 → `SymbolNotFoundError`（该源无此标的，K 豁免列表含 SYMBOL_NOT_FOUND）；akshare money_flow rank 历史日期、akshare_hk/yfinance_hk daily_indicators 未实现 → `DataSourceError(DataErrorCode.NOT_SUPPORTED)`（K 豁免列表含 NOT_SUPPORTED） |
| 接口不存在/未配置 | 维持返回 None（契约允许，路由按失败处理） | `caller._resolve_api`、method 缓失分支。**第四轮勘误**：「路由按失败处理」不成立——路由把 None 与空 DataFrame 一律当业务性空结果（逐标的 no_data、豁免熔断），未配置的源会被当成「无数据」而非故障。现已改为 api/provider 层直接抛 `DataSourceUnavailableError`，见第四轮返工记录 F10 |

注：`EmptyResultError` 是 `DataNotFoundError` 子类且 code 仍为 `EMPTY_RESULT`——所有现存 `except DataNotFoundError` 调用点（含 `call_tushare_paged` 的翻页结束判定、financial 批量 skip）行为不变。

### S6 影响面

- K 组路由/熔断侧落地豁免白名单后：真空不再熔断、真故障不再漏网。K 未合入前，`EmptyResultError` 沿用现状全豁免——无回归窗口。
- 影响文件 38 个（见 `git diff --stat`），全部为异常类替换与兜底分支收紧，无取数逻辑改动。

### S6 修复可能引入的新问题及对策

- 兜底分支从"空结果"改"故障"后，原先被豁免的真故障开始计入熔断（akshare 批量行情策略链、akshare/yfinance 新闻、tushare 新闻链、akshare daily_indicators 子源）——这正是修复目的；若某域熔断频繁，说明该源真实不健康，应修源而非回退。
- `map_http_status_to_error` 的 4xx 归类变化影响面广（所有走 HTTP 状态映射的源）：400/404/409/422 从"不熔断"变"熔断"。若存在"正常业务会返回 4xx"的接口（检索范围内未发现），需单独豁免——登记给 K 组验证。
- HK/US 大量文件仅是 `raise` 类名替换（docstring 同步），语义无变化。**第四轮勘误**：「真故障不再漏网」当时对港股、美股不成立——HK/US 的 provider 层（akshare_hk / yfinance_hk / tencent_hk / yfinance / finnhub / alpha_vantage / tushare 共享 base_provider）把一切异常吞成 `return None`，api 层的分类根本到不了路由。第四轮已修，见返工记录 F10。

### S6 测试

- `TestS6EmptyVsFailure`：7 个用例——400/409/422 → 不可用（修复前 DataNotFoundError，失败）；40001/40002 → EmptyResultError 且保持 DataNotFoundError 子类与 EMPTY_RESULT 码（契约不变量）；caller 模板与 dragon_tiger 扫描的源码锚点；baostock 北交所 → SymbolNotFoundError；quotes_batch 全败 → 故障。
- 「子源异常收集 → 故障」的运行时路径需要真实上游失败，离线不可复现；errors 收集参数的注入逻辑已由代码审查 + 全量现有测试回归覆盖（见下）。

### S6 遗留

- `tests/data/test_pr4_data_platform.py`（2 处断言）与 `tests/data/test_pr5_hk_us_sources.py`（exception_keywords 列表）**不在我的文件范围**，且它们断言的正是本轮修掉的旧行为（4xx→DataNotFoundError、None 响应→DataNotFoundError、模块必须引用 DataNotFoundError 子类名）——需要维护者授权更新（改动极小：前两处断言改指 DataSourceUnavailableError，关键字列表加 "DataSourceError"/"EmptyResultError"），或转 K 组随路由侧一并处理。当前这两文件 4 个用例红。

---

## S7 排程表的注释与依赖（#37）

### S7 现象与证据

- `schedule.yaml:85` 注释「补排（上游 schedule.yaml 原本漏了这 3 个域，导致它们永不自动同步）」与 main 历史不符：`git show 74392aa1:...schedule.yaml` 证实三域原本排在 **17:30 / 18:00 / 18:30** 且 `depends_on: daily_quotes`，本次只是改了时刻并把依赖换成 basic_info。
- 三个域描述写「官方 20:00 发布」「官方 21:00 发布」「官方 9:00 发布」：只有两融可查到依据（Tushare 融资融券交易明细文档 doc_id=59：交易所每天 8:30 左右更新上一日数据；深交所、北交所周五的数据在下周一上午更新）；龙虎榜、大宗的官方文档没写发布时间。
- 三域 `depends_on: basic_info` 但它们按日全市场拉取、不消费股票列表（`sync_job._needs_symbol_list` 亦未包含它们）；调度引擎每次触发都会先递归执行依赖域（engine.py:161-176，归别人）——每天多跑三次 basic_info。
- `factor_scores` 依赖 `financial_data / daily_indicators / money_flow`，缺 `daily_quotes` 与 `adj_factors`，而因子计算要读这两个域。
- `jobs/cn/__init__.py` 各 Job 硬编码 `get_cron()` 与 yaml 双源漂移：margin 17:00（yaml 9:10）、dragon 18:00（20:50）、block 18:30（21:10）；全仓无 `get_cron()` 调用（仅抽象方法实现）。

### S7 根因

PR #37 作者是按"补漏"的心智写注释与依赖，没有对照 git 历史与各域取数方式；Job 类的 cron 硬编码是 yaml 化之前的遗留，没人删。

### S7 修法

- 注释改为对分组的中性描述（盘后事件类数据，按日全市场、不消费股票列表）——按项目注释规范不写变更过程。
- 描述只保留可查证内容：两融注明来源（doc_id=59）；龙虎榜/大宗删去无据的发布时间。
- 三域删除 `depends_on: basic_info`（不消费股票列表；删除后触发即直接执行，不再拖 basic_info）。
- `factor_scores` 依赖补 `daily_quotes`、`adj_factors`。
- `__init__.py`：新增 `_schedule_conf(domain)`（读同目录 schedule.yaml，进程内缓存），全部 Job 的 `get_cron`/`get_timezone` 委托之；`intraday_quotes` 不在 yaml（按需触发，登记即会被排定时）——其 `get_cron` 显式抛 `NotImplementedError` 说明不排程，`_cron_from_schedule` 对 yaml 缺域抛带指引的 KeyError。

### S7 影响面

排程改动前后对照表（触发时刻 timezone=Asia/Shanghai）：

| 域 | 改前 cron | 改后 cron | 改前依赖 | 改后依赖 |
| --- | --- | --- | --- | --- |
| dragon_tiger | 50 20 * * 1-5 | 不变 | basic_info | （无） |
| block_trade | 10 21 * * 1-5 | 不变 | basic_info | （无） |
| margin_trading | 10 9 * * 1-5 | 不变 | basic_info | （无） |
| factor_scores | 15 20 * * 1-5 | 不变 | financial_data, daily_indicators, money_flow | + daily_quotes, adj_factors |
| 其余各域 | — | — | — | — |

Job 类 cron 从硬编码改为读 yaml：值与当前 yaml 一致（margin/dragon/block 的过期硬编码值被纠正为 yaml 值）。

### S7 修复可能引入的新问题及对策

- factor_scores 新增依赖：若 daily_quotes/adj_factors 当日同步失败，引擎会先执行依赖（失败不阻断主任务，engine 语义），因子批算读到旧数据——与缺依赖时"读到空数据"相比是改善；backfill_missing 会补算缺口（compute 内已有）。
- 三域去掉 basic_info 依赖后，若未来某域改成逐标的模式，须把依赖加回——已在 yaml 分组注释中说明这些域"不消费股票列表"作为提示。
- get_cron 读文件发生在首次调用（惰性缓存），yaml 损坏会 KeyError——比静默用错时刻更早暴露。

### S7 测试

- `TestS7Schedule`：5 个用例——三域无 basic_info 依赖（修复前有，失败）；factor_scores 依赖含 daily_quotes/adj_factors（修复前缺失，失败）；margin/dragon/block 三 Job 的 get_cron 与 yaml 一致（修复前硬编码旧值，失败）；intraday get_cron 抛 NotImplementedError。均读真实 schedule.yaml / 真实 Job 类。

### S7 遗留

- 无。

---

## S8 前端证券代码校验的死代码与 ETF

### S8 现象与证据

- `frontend/src/utils/stockValidator.ts:35-45`：判断条件 `!validPrefixes3.includes(prefix3) && !validPrefixes2.includes(prefix2)`，而 `validPrefixes2` 含 `'92'` 等 2 位前缀，3 位表里每个元素（'920'⊂'92'、'688'⊂'68'、'430'⊂'43'…）都被 2 位表覆盖——**3 位前缀表是死代码**，`'920'` 冗余。
- `510300` 这类沪市 ETF 被拒；后端 `_to_ts_code` 已支持 5 开头映沪市（本轮 S3 测试亦锚定）。
- 后端校验（`app/utils/stock_validator.py`，不在我的范围）对 A 股**只查 `^\d{6}$` 不查前缀**——接受 510300；前端拒——**口径不一致（仅报告）**。

### S8 根因

前缀表两套并存且从未清理；ETF 是否放开是产品决定，校验层没有显式表达这个决定。

### S8 修法

- 删除 3 位前缀表与组合判断，仅保留 2 位表（行为无损：能过 3 位表的必过 2 位表）。
- 产品口径：**保持拒绝 ETF**（分析链路对基金的数据完备性未验证），拒绝消息改准确：「支持：60/68/00/30/43/83/87/92开头；暂不支持ETF/基金等5开头代码」，函数 docstring 同步写明。

### S8 影响面

- 前端 A 股输入校验：全部合法输入行为不变；非法输入的错误提示更准确。ETF 仍被拒（与修复前一致，仅提示明确化）。
- 后端口径不一致未修（文件不在范围）——用户输入 510300 时前端拦截、绕过前端（API 直调）则后端放行，需维护者统一。

### S8 修复可能引入的新问题及对策

- 无行为风险（纯死代码删除 + 文案）；若未来放开 ETF，只需在 `validPrefixes2` 加 `'51','56','58'` 段并更新文案。

### S8 测试

- 前端无单测框架（package.json 无 test script / vitest / jest）——无法写运行时用例。以 `cd frontend && npm run type-check`（通过，无错误输出）与 `npx eslint src/utils/stockValidator.ts`（通过，无告警）静态验证；逻辑等价性由上述"3 位表 ⊆ 2 位表"的包含关系论证（修复前后接受集相同的证明）。

### S8 遗留

- 后端 `app/utils/stock_validator.py` 与前端口径不一致（后端不查前缀、接受 ETF）：**仅报告，不改**（文件不在范围）。建议要么后端补前缀校验对齐前端，要么产品决定放开 ETF 后同步两侧。
- 建议后续为 `stockValidator.ts` 引入 vitest（纯函数、零依赖，测试成本极低）。

---

## 验证汇总

- 新增测试：`tests/data/sources/test_s_group_fixes.py`，58 用例全绿。

  ```text
  PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_s REDIS_DB=3 \
    conda run -n tradingagents --no-capture-output python -m pytest \
    tests/data/sources/test_s_group_fixes.py -q -p no:cacheprovider --timeout=180
  → 58 passed in 1.04s
  ```

- 受影响存量测试回归：
  - `tests/data/test_adapters_cn.py tests/data/test_financial_moneyflow_batch.py tests/data/test_news_range_read.py tests/data/test_error_codes.py tests/data/sources/` → **100 passed**
  - `tests/data/test_tushare_adapter.py tests/data/test_tushare_common_client.py tests/data/processor/ tests/data/test_circuit_breaker_non_failure_codes.py tests/data/test_factor_score_job.py` → **43 passed**
  - `tests/data/contract/ tests/data/test_base_provider_adapter.py tests/data/test_p0_p1_fixes_review.py` → 通过；**已知红**：`test_pr4_data_platform.py`（2）、`test_pr5_hk_us_sources.py`（2）断言固化旧行为且文件不在本组范围（见 S6 遗留）。
- 静态检查：`ruff check`（全部改动 Python 文件）All checks passed；`lint-imports` Contracts: 2 kept, 0 broken；前端 `npm run type-check` 与 `npx eslint src/utils/stockValidator.ts` 通过。

## 存量数据修复脚手（交维护者执行）

**1. `stock_adj_factors` 的 akshare qfq 基准行 → 重拉（不可换算）**

- 识别：`db.stock_adj_factors.aggregate([{$group: {_id: "$data_source", n: {$sum: 1}, mn: {$min: "$adj_factor"}, mx: {$max: "$adj_factor"}}}])`——tushare 组 min≈100+（累计基准，保留）；akshare 组值域 ≈1.0–1.1（qfq 基准，作废）。
- 为什么不能换算：qfq→hfq 的换算常数 = 该股"取数当日"的累计因子 / "首日"累计因子，取决于拉取时刻，库内无此信息，逐行常数不同。
- 修复：`db.stock_adj_factors.deleteMany({data_source: "akshare"})` 后用新代码重新同步（akshare 免费接口，5917 只 × 每只一次调用；新浪 factor 序列每只仅几十行，量很小）；顺带删除的还有 1900-01-01 哨兵行（新代码已不再写入）。
- 重拉前**先合入本轮代码**，否则重拉的还是 qfq 基准。

**2. `stock_news` 的 `"nan"` symbol 行**

- 识别：`db.stock_news.countDocuments({symbol: "nan"})`（当前 1084）。
- 修复（二选一，推荐 b）：(a) `db.stock_news.updateMany({symbol: "nan"}, {$set: {symbol: ""}})`——保留内容，但 `content_hash` 是按 "nan" 参与计算的，改 symbol 后哈希与字段不再对应；(b) `db.stock_news.deleteMany({symbol: "nan"})` 后靠每 2 小时新闻同步自然补回（推荐，哈希干净）。

**3. `stock_news` 的 Date 型 publish_time**

- 识别：`db.stock_news.countDocuments({publish_time: {$type: "date"}})`。
- 修复（Python 脚本要点，mongosh 处理时区易错）：遍历该批文档，`dt = doc["publish_time"]`（pymongo 返回 naive UTC datetime）→ `beijing = dt + timedelta(hours=8)` → `strftime("%Y-%m-%d %H:%M:%S")` → `$set` 回写。或直接删除这批（均来自 tushare 策略 2/3，同步会补）。

**4. `daily_quotes` 的前复权存量（51 只长历史股票）**

- 识别（脚本级判别）：对每只股票找最近除权日 D（可用重拉后的 `adj_factors` 除权行），检查库里 D 日 `pre_close` 是否等于 D-1 日 `close`（前复权特征）或 D 日涨跌幅是否异常（不复权数据 D 日应有真实跳空）。更简单的可靠法：按 `data_source="tushare"` 且 `trade_date` 早于批量同步上线日的行直接视为可疑。
- 修复：用批量接口按 `trade_date` 逐日重拉覆盖（`daily` 接口 2 页/日）或逐股走修复后的 `fetch_daily_quotes` 全量重刷——upsert 语义自动覆盖。51 只 × 10 年 ≈ 每只 2440 行，配额内可一次跑完。

## 全组遗留清单（需维护者决策）

1. `tests/data/test_pr4_data_platform.py` 两处断言、`tests/data/test_pr5_hk_us_sources.py` exception_keywords——**已获授权并更新**（见「追加任务 A1」），234 passed, 1 skipped。
2. 港股复权口径——**新增数据已改为不复权**（akshare_hk 改 `adjust=""`，见「追加任务 A4」），但两件事没有做：(a) 存量港股前复权日线没有任何处理方案——文末修复脚手只覆盖 A 股，切换日前入库的港股行仍按前复权基准混在库里，跨除权日收益同样会错；(b) 港股无 adj_factors 域，复权收益算不了。存量重拉与是否补复权因子域均留待维护者决策。
3. baostock `adapt_adj_factors` 字段映射——**已修**（见「追加任务 A3」）。
4. 后端 A 股校验与前端口径不一致——**已修**（见「追加任务 A5」）。
5. 从未除权股票的因子序列在 1900 哨兵过滤后为空——消费侧宜按"无行视为因子 1"处理（因子引擎当前用法兼容，建议在消费侧文档化）。
6. `_vip_unavailable` 进程级记忆：积分提升后需重启进程才重试 VIP（见 S5）。
7. AKShare（新浪）hfq-factor 历史稳定性：基准特征已实测、稳定性由后复权定义推出，未做隔除权日双拉对比（见 S2）——如需完全确证，可在下一个除权日后对同一 symbol 双拉对比历史行。
8. 本机 MongoDB 为单机版（无副本集、事务不可用）：本组改动不涉及事务，无「事务 + 回退」双路径需要覆盖。

---

## 追加任务（2026-12-04 第二轮，5 项 + 接口对齐）

### A1 范围外测试文件更新（已授权）

- `tests/data/test_pr4_data_platform.py`：4xx 断言改为 `DataSourceUnavailableError`（400/404/409/422 全覆盖且断言非 DataNotFoundError）；None 响应断言同理改名改语义。
- `tests/data/test_pr5_hk_us_sources.py`：exception_keywords 增加 `DataSourceError`（NOT_SUPPORTED 占位模块只抛基类）与 `EmptyResultError`。
- 验证：`pytest tests/data/test_pr4_data_platform.py tests/data/test_pr5_hk_us_sources.py -q` → **234 passed, 1 skipped**。

### A2 调度侧消费因子补算结果（配合 K2-d）

- `app/data/scheduler/jobs/cn/__init__.py`：新增纯函数 `_backfill_alert(backfill)`——`status != "ok"` 或 `failed` 非空时返回告警明细；`CNFactorScoreJob.compute` 补算异常日志改 `exc_info=True`（K 点名），异常时 `backfill` 置 `{"status": "failed", "error": ...}` 后仍走告警链；有告警时 `logger.warning` 明细 + `MetadataRepo.insert_event({"event_type": "SYNC_PARTIAL", ...})` + 顶层 result 合入告警字段（监控与 SYNC_SUCCESS.result 均可见）。当日批算成功不抛异常，保留「补算失败不阻断当日批算」语义。
- 测试：`TestFactorBackfillAlert` 6 用例（纯函数 5 组 + 空库端到端干净路径，经 `real_mongo_db` fixture）。

### A3 BaoStock 复权因子字段映射（独立缺陷修复）

- 探针实测（2026-12-04 游客账号，sh.600000）：真实字段 `code, dividOperateDate, foreAdjustFactor, backAdjustFactor, adjustFactor`。**根因不是读错因子字段名，而是日期列读了不存在的 `date`（真名 `dividOperateDate`）**——所有行 trade_date=None 被跳过，输出恒空。
- 基准验证（契约 1）：2026-06-11 不复权收盘 9.55 / 后复权收盘 121.896… 比值 **12.763991 精确等于**生效日（2025-07-16）行的 `backAdjustFactor`——累计复权因子（后复权基准），自 dividOperateDate 起生效（step 函数，与因子引擎 ffill 消费语义吻合）。返回列 `adjustFactor` 在不同行交替等于 fore/back（2024 行=back、2025/2026 行=fore），不可信，不采用。
- 修法：`adapt_adj_factors` 日期列取 `dividOperateDate`，`adj_factor = back_adjust_factor = backAdjustFactor`，`fore_adj_factor = foreAdjustFactor`。
- 测试：`TestBaostockAdjFactors` 2 用例（真实字段形态 DataFrame；无日期行跳过）。

### A4 港股逐股行情统一不复权

- `app/data/sources/hk/akshare_hk/api/daily_quotes.py`：`adjust="qfq"` → `adjust=""`。
- **遗留（影响）**：港股无 `adj_factors` 域，复权收益算不了——跨除权日的港股收益率/动量计算会出现真实跳空缺口；消除需补港股复权因子域（如 tushare_hk 的 hk_adjust_factor 类接口，待接入方核实），维护者决策。
- 测试：`TestHKDailyQuotesUnadjusted` 源码契约锚点。

### A5 后端 A 股校验对齐前端（已授权单函数）

- `app/utils/stock_validator.py` `_validate_format` A 股分支：`^\d{6}$` 后加 2 位前缀白名单（60/68/00/30/43/83/87/92），5 开头拒绝，文案与前端一致。调用方核查：唯一调用方 `app/services/analysis/executor.py`（个股分析链路），指数不经此；港股/美股分支未动。**影响补充（第四轮）**：白名单不含 900（沪 B）/200（深 B）开头——B 股个股分析请求现在会被后端拒绝（此前 `^\d{6}$` 放行）；B 股数据链路本就未接入，属显式拒绝而非回归。
- 测试：新建 `tests/utils/test_stock_validator.py` 8 用例。

### A6 接口对齐确认（只读核对 + 本侧补齐）

- 路由现状（K 已改，`fallback_router.py:508-525`）：关键字传参、全市场 `symbol=None`、只带 start/end——与本组 S3 契约一致。
- 走通性：`block_trade` 支持区间（doc_id=161）原本可通，已把区间模式也改走 `call_tushare_paged`（多日累计可超单次 1000 行）；`top_list` 的 `trade_date` 必选（doc_id=106）、不支持区间——**原走不通**，已在 `_fetch_by_date` 补齐：区间按日展开逐日调用（上限 31 天、逐日 0.2s 限流、单日空=非交易日跳过、全空才抛 EmptyResultError、多帧 concat）。**第四轮勘误**：该实现把带时区的 `now_config_tz()` 当 `today` 传入，与 strptime 解析的 naive start/end 比较必抛 `TypeError`——函数从未真正执行过（当时 4 个用例全是纯函数/锚点，没跑到它）。已修并补真实执行用例，见返工记录 F5。
- 边界处理（`_expand_range_days` 纯函数）：调度传 start=checkpoint，end 由 `router.fetch` 默认 `2099-12-31`——end 先收敛到今天（未来日期必然无数据），上限截取以 **start 为锚**（数据缺口起点），checkpoint 陈旧时取「start 起最多 31 天」；end 早于 start 视为空区间直接抛 EmptyResultError。
- 测试：`TestDragonTigerRangeByDay` 6 用例（锚点 2 + 窗口纯函数 4：常规窗口 / 远未来 end 收敛 / 陈旧 checkpoint 截断 / 倒挂区间）。

### 追加任务验证汇总

- `pytest tests/data/sources/test_s_group_fixes.py tests/utils/test_stock_validator.py -q` → **83 passed**（S1-S8 58 + 追加 17 + validator 8）。
- `pytest tests/data/test_pr4_data_platform.py tests/data/test_pr5_hk_us_sources.py -q` → **234 passed, 1 skipped**。
- `pytest tests/data/contract/ tests/data/test_base_provider_adapter.py tests/data/test_p0_p1_fixes_review.py tests/data/factors/ tests/data/test_factor_score_job.py -q` → **44 passed**。
- ruff（全部追加改动文件）All checks passed；lint-imports 2 kept, 0 broken。

---

## S2 返工记录（2026-12-04 第三轮）：稀疏序列 → 逐交易日形状

**问题**：第一轮实现直接入库新浪稀疏因子（仅除权日有行）。因子引擎按 (symbol, trade_date) 等值合并 + ffill（`engine.py:214-227`）——120 日窗口内没有除权的股票一行都取不到，ffill 无首值可填，`close_adj` 及 ret_5d/ret_20d/ret_60d/bias_ma20/ma20_slope/macd 全列 NaN；按 `trade_date` 判新鲜度也会把这个域永远判陈旧。A 股除权集中在年中，任意窗口大多数股票无除权 → 选股大面积丢因子。

**形状约束（契约 1 补充）**：任一源入库必须是「逐交易日一行 + 累计复权因子（后复权基准）」，序列首日有值为 1 的基准行，从未除权的股票也要有行。（当时只有 AKShare 路径满足；BaoStock 仍是仅除权日有行的稀疏序列，第四轮补齐，见返工记录 F9。）

**路线探针（真实调用，2026-12-04）**：

- (a) 东财 `stock_zh_a_hist(adjust="hfq-factor")`：**本机 akshare 1.18.60 不支持**（`adjust_dict` 只有 `""/"qfq"/"hfq"`，传 hfq-factor 直接 KeyError）；改试 `hfq` 与 `""` 两次相除的等价方案时，东财 HTTP 被本机代理整体拒绝（ProxyError，与项目已知的「东财在部分网络环境被拒」一致）。结论：不能作主路。
- (b) 新浪路（选定）：`qfq-factor` + `hfq-factor`（稀疏，33 行）+ `adjust=""` 不复权日线（逐交易日日期序列）三次并发调用，`merge_asof(backward)` 展开为逐交易日。**展开用的交易日序列取自新浪不复权日线**而非 TradeCalendarRepo——同源零新依赖（sources 层不宜反向依赖 storage 的日历仓库；`core/market` 只有单点 is_trading_day 无批量函数），且停牌日与 daily_quotes 域天然对齐（停牌日无行情也无因子行，正好匹配引擎等值合并）。
- 探针数字（sz000001 全历史）：展开后 **8487 行逐交易日**，首日 1991-04-03 factor=**1.0**（哨兵基准），末日 2026-12-03 factor=154.03，**30 个除权阶跃**（=30 次除权），**0 个 NaN**。1900-01-01 哨兵行参与 asof 填充但不出现在输出（输出日期来自日线序列）。

**实现**（`app/data/sources/cn/akshare/api/adj_factors.py` 重写）：

- 新纯函数 `_expand_to_daily(daily_dates, sparse)`：merge_asof backward，哨兵 1.0 作为上市初期基准；dtype 统一 ns（新浪各接口 date 精度不一，秒/微秒混用会 MergeError）。
- `fetch_adj_factors`：三次新浪调用并发 → 展开 → **start/end 过滤在展开之后执行**（区间首日保留前值填充结果，不会因过滤丢基准行）→ 输出 [symbol, trade_date, adj_factor(=hfq), qfq_factor, hfq_factor]。
- qfq_factor 保留为附属参考列（asof 填充后逐日）：其历史值随最新除权整体漂移（前复权基准性质），消费方不得用它算跨日收益——schema 说明已写明。
- 适配层无需改动（adapter 对缺失 qfq 列的容忍已具备）。

**测试**（`TestS2AdjustFactorBasis` 改造）：展开纯函数 3 用例（逐日形状+首日基准+无除权段保持前值 / 从未除权股票全 1.0 / 区间过滤后首日仍有前值）+ 源码锚点更新。

## S6 补充（第三轮）：news 空/故障精确化 + HTTP 4xx 可重试性

**news 四级策略区分「成功但空」与「失败」**（`tushare/api/news.py` 重构）：

- 四个子策略改造为统一签名 `(conn, symbol, limit, fetch_start, fetch_end, src) -> list`，契约：成功返回 list（可为空）、失败抛异常。快讯策略内部区分源级成功空与源级失败（全部源失败才抛）；major/cctv 不再吞异常。默认链经 `_default_strategies()` 提供，`fetch_news` 新增 `strategies` 注入参数（测试用真实函数注入，不用 mock）。
- 收尾判定：全部子策略失败 → `DataSourceUnavailableError` + WARNING（源故障，熔断感知）；至少一个成功但整体无新闻（该股该时段确实没有新闻）→ `EmptyResultError` + DEBUG（业务常态，不刷 WARNING、不熔断——修复前连续 3 只无新闻股票就会熔断 Tushare 新闻源的问题）。外层 `except DataSourceError: raise` 透传已分类异常，防止空结果语义被兜底重新包装。
- 测试：注入式 3 用例（全失败→Unavailable / 成功空→Empty / 失败+成功混合→正常聚合），连接对象用测试内定义的 `_AlwaysAvailableConn` 真实类（仅实现 is_available 协议）。

**HTTP 400/409/422 不可重试 + 404 归类**（`base/mappers.py`）：

- 400/409/422：确定性请求错误（参数/契约不匹配），重试必然同样失败——从 `DataSourceUnavailableError`（SERVICE_UNAVAILABLE，**可重试**）改为 `DataFormatError`（DATA_INVALID，**不可重试**）。选 DataFormatError 的理由：语义即「请求载荷不符合上游契约」，与「AKShare 返回结构异常」同属 DATA_INVALID；不新建类（exceptions 既有类不动）。
- 404：按契约 2 属业务性结果——当前唯一调用 HTTP 状态映射的源是 finnhub（basic_info/market_quotes/news 三处），其 404 官方语义为「symbol 不存在」（资源不存在，非故障）→ 映射 `EmptyResultError`（豁免熔断、不重试）。局限：本函数无 symbol 参数，无法构造更精确的 `SymbolNotFoundError`，已在代码注释与本文档写明；若未来有源用 404 表示「接口路径错误」，应在该源的调用处自行分类。
- 同步更新 `tests/data/test_pr4_data_platform.py` 对应断言（400/409/422 → DataFormatError 且 is_retryable=False；404 → EmptyResultError）与本组 `TestS6EmptyVsFailure`。

**第三轮验证**：`pytest tests/data/sources/test_s_group_fixes.py tests/utils/test_stock_validator.py tests/data/test_pr4_data_platform.py tests/data/test_pr5_hk_us_sources.py tests/data/test_news_range_read.py -q` → **333 passed, 1 skipped**；`pytest tests/data/factors/ tests/data/contract/ tests/data/test_adapters_cn.py -q` → **48 passed**；ruff All checks passed；lint-imports 2 kept, 0 broken。

---

## 第四轮返工记录（2026-12-04）：独立评审发现的问题

评审对第三轮交付复核后查出若干「没修干净 / 新引入」的问题，本轮逐条核实后修复。术语：**通道/子策略**指一个域内的多个取数途径（如新闻域的公告、快讯、通讯、联播四条），一条失败不代表整个源失败。

### F2 Tushare 新闻：三接口全失败仍被当成业务空结果

- 现象：默认取数链第一级（东方财富公告直连通道）在无 `symbol` 时直接返回 `[]`、有 `symbol` 时通道函数吞掉一切异常返回 `[]`——它恒被记为「成功」。即使后面 Tushare 的 news / major_news / cctv_news 全部因限流或网络失败，整体也只抛 `EmptyResultError`（逐标的豁免熔断），「全部失败抛不可用」在默认链上不可达，坏源不会熔断。
- 根因：把「不适用」（无 symbol，该通道根本不该跑）与「通道成功但空」混为一谈；直连通道的 `except Exception: return []` 吞掉了故障。
- 修法：`cn/shared/news_channels.py` 三条直连通道改为「HTTP 成功且可解析 → 返回 list（可空）；网络/非 2xx/解析失败 → 抛 `DataSourceUnavailableError`」；`tushare/api/news.py` 新增私有哨兵异常 `_StrategyNotApplicable`——无 symbol 的定向策略抛它，编排层跳过且**不计入成功**。日志：快讯源循环内的逐源失败 DEBUG，全部子策略失败的整体结论一条 WARNING。
- 影响：Tushare 三接口全挂时新闻域正确计失败并熔断；东财通道自身的失败也会被记录（不再静默）。通道成功的空结果语义不变。
- 回归风险：新浪/东财偶发非 200 现在会抛故障（此前是静默空表）——这是期望行为，但若上游频繁 5xx 会提高该源熔断频率（熔断本身正确）。
- 测试：`TestF2TushareNewsEmptyVsFault` 4 用例（默认链全失败→Unavailable 真实执行 / 无 symbol 抛不适用 / 循环日志 DEBUG 锚点 / 通道 raise 锚点）。

### F3 AKShare 个股新闻：「该股没有新闻」被当成源故障

- 现象：每只无新闻的股票都抛 `DataSourceUnavailableError` 给 AKShare 记一次失败，连续数只即熔断 AKShare 新闻域——「股票没新闻」是业务常态，不是故障。
- 根因：策略链三通道内部吞异常返回空，编排层无法区分「全失败」与「成功但空」，只好一律按不可用上抛。
- 修法：`cn/akshare/api/news.py` 逐通道 try/except 记录成败（通道契约同 F2）；全部通道失败 → `DataSourceUnavailableError` + 一条 WARNING；至少一个通道成功但无新闻 → `EmptyResultError` + DEBUG。`fetch_market_news` 同口径：接口调用失败抛不可用、成功但空抛空结果。新增 `channel_fns` 注入参数（测试用真实函数注入，不用 mock）。
- 影响：无新闻股票不再计入熔断；真实通道故障开始被熔断器感知。
- 回归风险：依赖股票名称的通道（东财搜索/新浪）在名称解析失败时跳过——只剩公告通道，若它也失败则整体按不可用处理（合理：无法排除故障）。
- 测试：`TestF3AkshareNewsEmptyVsFault` 4 用例（全失败 / 成功空 / 混合聚合 / 市场级新闻锚点），股票名称经真实缓存预填避免触网。

### F5 龙虎榜区间分支的时区 TypeError

- 现象：`_fetch_by_date` 把带时区的 `now_config_tz()` 归零后当 `today` 传入 `_expand_range_days`，与 `strptime` 解析的 naive `start`/`end` 比较必抛 `TypeError`——该分支从未真正执行过（第三轮的 6 个用例全是纯函数与源码锚点）。
- 根因：项目时间工具统一返回 aware datetime，而该纯函数按 naive 设计，两边没对齐。
- 修法：`today` 构造时 `tzinfo=None`（naive 基准），注释写明原因。
- 影响：调度增量同步（只带 start/end 的全市场龙虎榜路径）从「必崩」变为可用。
- 回归风险：无——修复前该路径不可用。
- 测试：`TestF5DragonTigerByDateExecution` 2 用例，用真实连接对象**执行** `_fetch_by_date`（含空日期跳过与全空抛空结果）。

### F9 BaoStock 复权因子不满足「逐交易日一行」契约

- 现象：`fetch_adj_factors` 直接入库 `query_adjust_factor` 的稀疏行（仅除权除息操作日有行），从未除权的股票抛空结果后一行都没有。
- 根因：BaoStock 该接口只返回事件行；消费方（因子引擎靠窗口前向填充）能容忍稀疏，但修复脚本等按逐日形状消费会出错，且与「任一源逐交易日一行」的冻结契约不符。
- 修法：`fetch_adj_factors` 重写——因子固定拉全历史（实测 `query_adjust_factor` 按 `dividOperateDate` 裁剪入参区间，只传目标区间会丢区间前的事件，展开后区间首日因子会错回 1.0），再用该股同区间日线（`query_history_k_data_plus`，`adjustflag="3"`，停牌日无行、与 daily_quotes 域对齐）经新纯函数 `_expand_adj_factors_daily` 展开为逐交易日：首个除权事件之前 1.0、从未除权全 1.0。区间无交易日按业务空结果处理。adapter 无需改动（输出列名落在其回退链上）。
- 影响：BaoStock 路径与 AKShare/Tushare 同形状；每只股票多一次日线元数据查询（免费接口）。
- 回归风险：合并键 dtype 须两侧统一 `datetime64[ns]`（pandas 对 merge 键严格一致，空/非空序列会分别落在秒/微秒精度上报 MergeError）——已处理并有测试。
- 测试：`TestF9BaostockAdjDailyExpansion` 5 用例（区间前事件保留 / 事件前 1.0 / 从未除权全 1.0 / 展开结果喂 adapter / 全历史查询锚点）。联网探针（游客账号）：sh.600000 区间 368 行 0 NaN、阶跃保留；sz.301601（2025-01-15 上市）456 行、上市初至首事件 110 行全 1.0；`query_adjust_factor` 传 `start=2026-01-01` 时 27 行全历史被裁到 1 行——证实必须拉全历史。

### F10 港股、美股 provider 吞异常成 None + 「未配置」被当空结果

- 现象：HK/US 七个 provider（akshare_hk / yfinance_hk / tencent_hk / yfinance / finnhub / alpha_vantage / tushare 共享 base_provider 的 `_delegate`）把一切异常吞成 `return None`——第三轮在 api 层做的异常分类对路由行为没有任何效果（路由把 None 当业务空结果，逐标的豁免熔断）。另外各 api 入口的 `if not conn.is_available(): return None` 让「未配置的数据源」也被当成空结果。
- 根因：provider 层的「委托 + 吞错」模板早于异常分类契约存在，分类落地时只改了 api 层。
- 修法：provider 层统一为「`DataSourceError` 子类原样上抛；未预期异常包装成 `DataSourceUnavailableError`；上游明确返回空抛 `EmptyResultError` 或空帧；能力缺口抛 `DataSourceError(NOT_SUPPORTED)`（路由豁免熔断）」。未配置的统一口径：**api/provider 层抛故障类异常**（CN 五处 `is_available` 守卫、tushare 共享 `_call` 的 api 解析失败、finnhub/alpha_vantage 的 key 缺失）。判断依据与取舍：未在路由层加 `is_available()` 预检——`TushareBaseProvider.is_available()` 依赖 `connect()` 先行（路由每次 fetch 新建 provider 实例，`connected` 恒 False），预检会把已配置的 tushare_hk/us 全部误跳过；而「抛故障 → 熔断器计 3 次失败后打开 → 后续调用快速 skip」已提供同样的自限效果，路由零改动。
- 影响：HK/US 真故障开始计失败、可熔断；未配置的源从「伪装空结果」变为「显式故障 + 熔断跳过」；finnhub 的 HTTP 错误经状态码映射分类（4xx/5xx/404 语义随 S6 补充的映射）；alpha_vantage 的 JSON 限流/错误键（Note/Error Message/Information）按故障处理。
- 回归风险：逐标的循环里未配置源会先产生少量失败（3 次后熔断打开即静默跳过），健康监控会出现对应失败记录——这是「源不可用」的真实反映；`app/data/sync` 的港股/美股列表获取走自身 try/except 与多级兜底，行为兼容（验证过调用点）。
- 测试：`TestF10ProviderPropagation` 10 用例（`_delegate` 透传/包装真实执行、`_call` 未配置抛故障、CN 守卫抛故障、六个 provider 的 except 块不吞 None 锚点、能力缺口 NOT_SUPPORTED）。

### F13 大宗交易分页未传 page_size

- 现象：`fetch_block_trade` 走 `call_tushare_paged` 时未传 `page_size`，用默认 4000，而该接口单页上限 1000——首页最多回 1000 行即 `len(df) < page_size` 被当成末页，静默丢行。
- 根因：分页模板的默认值按通用接口（约 5000 行上限）设置，接入方未按接口实际上限覆盖。
- 修法：显式传 `page_size=1000`（接口上限，注释写明原因）。
- 影响：单日超 1000 笔大宗时可完整翻页（5 页上限 = 5000 行/次调用，覆盖历史峰值）。
- 回归风险：单次调用行数上限从「实际 1000」变为「5000」，配额消耗语义不变（按行数计的接口无差别）。
- 测试：`TestF13BlockTradePageSize` 真实执行分页：断言每页 `limit=1000`、满页继续翻页、合计 1010 行。

### F14 BaoStock 股票列表的空结果被包成不可用

- 现象：`fetch_stock_list` 的 `raise EmptyResultError` 位于 try 块内，而下方 except 元组不含 `DataNotFoundError`（`EmptyResultError` 的父类），空结果落进 `except Exception` 被重新包装成 `DataSourceUnavailableError`。
- 根因：异常分类改造时 except 透传清单漏了这个父类。
- 修法：except 元组补 `DataNotFoundError`。
- 影响：空列表按业务空结果豁免熔断。
- 回归风险：无。
- 测试：`TestF14BaostockStockBasicEmptyPassthrough` 源码锚点。

### 新浪因子缺哨兵行时的 NaN 静默入库

- 现象：新浪 hfq-factor 序列若没有 1900-01-01 基准行，首个除权日之前的交易日展开后 hfq 为 NaN 且不抛，会静默入库（第三轮只挡了「全 NaN」）。
- 根因：`_expand_to_daily` 对 asof 填不上的头部行没有兜底。
- 修法：稀疏表内先 ffill（顺带修掉 qfq/hfq 除权日集合不一致时中部 NaN 被带出的问题），展开后头部 NaN 填基准 1.0（「尚无除权事件」）；「全 NaN」判定移到稀疏序列层面（展开后已无 NaN 可判），语义不变仍抛 `EmptyResultError`。
- 影响：防御性修复——实测新浪对次新股票也返回 1900 哨兵（301601 探针），该分支正常不触发；触发时不再入库 NaN。qfq 头部同填 1.0（该列为附属参考，缺哨兵时真值不可还原，schema 已注明不得用于跨日收益）。
- 回归风险：极低；哨兵存在时输出与此前完全一致（探针复跑 sz000001：8487 行、0 NaN、31 阶跃，与第三轮数字一致）。
- 测试：`TestS2SentinelExpansionRework` 3 用例（缺哨兵头部 1.0 / 中部缺口不重置 / 全 NaN 仍抛锚点）。

### 循环内日志级别回改

- `quotes_batch.py` 策略循环、`daily_indicators.py` 百度估值/换手率逐 code 失败：WARNING → DEBUG（「全部失败」的整体结论保留一条 WARNING）。全市场逐标的同步时循环内 WARNING 是上万条量级。测试：`TestReworkLoopLogLevels` 3 用例。

### 未改动项（评审提及但核实后不动 / 无法核实）

- Tushare 错误码 40001 / 40002 → `EmptyResultError` 的映射是改动前就有的存量假设，官方码表本机查不到，本轮保持不动（**未核实**）。
- `call_tushare` 模板对「api 不可解析」仍返回 None（防御分支）：CN 侧有 api 入口守卫、HK/US 侧有 `_call` 预检，实际路径已覆盖；模板本身不改，避免波及 29 个调用方的 None 契约。
- `tushare_common/caller.py` 空结果分支的 WARNING（每次空结果一条）未在本轮发现清单内，登记遗留：逐标的稀疏域同步时会偏吵，可后续降 DEBUG。

### 第四轮验证

```text
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_s REDIS_DB=3 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/sources/ tests/data/test_financial_moneyflow_batch.py tests/data/test_tushare_common_client.py \
  -q -p no:cacheprovider --timeout=180
→ 159 passed
ruff check app/data/sources/ tests/data/sources/
→ All checks passed
```

相邻回归：`test_news_range_read / test_circuit_breaker_non_failure_codes / test_fallback_router_trade_dates / test_adapters_hk / test_adapters_us` → 36 passed；`test_refresh_service / test_pr5_hk_us_sources` → 187 passed, 1 skipped。

---

## 第五轮返工记录（2026-12-04）：独立复核后的三处小修

### 东财搜索：响应里找不到 jsonp 载荷不再当成「没有新闻」

- 现象：`fetch_em_search` 用正则从响应体里取 jsonp 载荷，取不到时返回空列表——按「通道成功但为空」计入策略链，网关错误页、限流页会被伪装成「该股没有新闻」。
- 修法：抽出 `_em_search_payload`，取不到载荷抛 `DataSourceUnavailableError`（通道契约：响应解析失败即通道失败）。接口没有匹配时也回 `回调名({...})` 的形式，所以取不到载荷只可能是它返回了别的东西。
- 回归风险：东财搜索偶发返回非 jsonp 的风控页时，这条通道从「静默空」变成「通道失败」；同一策略链里其它通道也都失败的话，整体记一次源故障。这是期望行为。
- 测试：`tests/data/sources/test_news_channels_contract.py::TestEmSearchPayload`（4 个）。

### 新浪搜索：发布时间按北京时间换算

- 现象（存量）：`fetch_sina_news` 用 `datetime.fromtimestamp(int(ctime))` 把 Unix 时间戳转成字符串，依赖宿主机的系统时区。容器和 CI 的系统时区通常是 UTC，换算出的 `publish_time` 会比北京时间早 8 小时，与 news 域「`publish_time` 是北京时间的钟面字符串」的契约不符。
- 修法：抽出的 `_sina_publish_time` 显式按 `Asia/Shanghai` 换算；无效值返回空串。
- 回归风险：无。本机时区就是北京时区时，结果与此前一致。
- 测试：`TestSinaPublishTime`（固定时间戳 + 4 个无效值）。

### Tushare 翻页走满上限时不再静默截断

`call_tushare_paged` 走满 `max_pages` 且末页仍是满页时，此前直接返回已累计的数据；现在追加一条 WARNING 说明尾部未取回。当前两个调用面都远低于上限（逐股复权因子最长约 8,500 行，上限是 20,000 行；按日全市场 2 页；大宗交易每日 5,000 行覆盖历史峰值）。

### 逐股复权因子翻页取全

`tushare/api/adj_factors.py::fetch_adj_factors` 改用 `call_tushare_paged`：按需刷新用它取全历史做整只替换，长历史股票不翻页会被单次响应的行数上限截断。背景与验证见 `data-core.md` 的 R12。

### 第五轮验证

```bash
PYTHONIOENCODING=utf-8 CONDA_NO_PLUGINS=true MONGODB_DATABASE=tradingagents_test_s REDIS_DB=3 \
  conda run -n tradingagents --no-capture-output python -m pytest \
  tests/data/sources/ tests/services/test_report_ownership.py \
  tests/scripts/test_repair_data_consistency.py tests/data/test_adj_factor_single_source.py \
  tests/models/ tests/services/test_reports_service.py -q -p no:cacheprovider --timeout=180
# → 428 passed（收尾后复跑；修复脚本的测试由 16 个增至 29 个）
ruff check app/ scripts/ tests/
# → All checks passed
```
