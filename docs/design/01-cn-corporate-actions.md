# A 股已实施公司行动 v1

## 目标与依据

[数据域清单](01-data-domains.md)列出了 CN 的公司行动。此前只有港美股可取数。A 股现有 dividend 按报告期收集分配方案，含预案。预案公告日不能作为现金已经生效的依据。保留方案域的原有用途，扩展现有 corporate_actions 域表达生效事件。只处理现金、送红股和资本公积转增，不把配股、回购或没有可核对单位的其它行为塞进这三类。不得用本域反向重写日线或预测收益。

- [Tushare dividend](https://tushare.pro/document/2?doc_id=103) 可按代码或除权日查询，单次上限 2,000 条，20 至 21 点更新。取 div_proc 实施、imp_ann_date、ex_date 和每股口径。现金只取税前 cash_div_tax，禁止用税后 cash_div 或预案 ann_date 代替。送红、转增分别取 stk_bo_rate、stk_co_rate，stk_div 是合计，不能累加三列。
- [AKShare 分红送配](https://akshare.akfamily.xyz/data/stock/stock_issue.html)，[巨潮资讯](https://www.cninfo.com.cn/)。本机 AKShare 1.18.60 上实测 stock_dividend_cninfo 的实施方案公告日期与除权日分列，派息比例、送股比例、转增比例按每 10 股。以实施方案分红说明和发行人公告校验。300750 的 2023 年度与特别分红同日，20.11 + 30.17 = 50.28 元/10 股，见[2024 年实施公告](https://static.cninfo.com.cn/finalpage/2024-04-23/1219767154.PDF)。2025 年同样有年度与特别项，21.78 + 47.79 = 69.57 元/10 股，见[2026 年实施公告](https://disc.static.szse.cn/disc/disk03/finalpage/2026-04-15/a033b72d-34e0-4757-9056-3e415ac30fb9.PDF)。
- 同股巨潮与新浪各 13 条、11 个不同除权日。新浪早期金额显示精度较低，东方财富 stock_fhps_detail_em 仅 10 个除权日，漏 2025-01-24 且 2024-04-30 只含年度项。故只用全市场 stock_fhps_em 发现候选，禁止据其一条摘要覆盖同日全部金额。全市场候选有覆盖限制，按股回补独立读取巨潮实施明细。2026-12-19 拉取 2025 年报、2026 一季报、半年报、三季报，分别有 3650、14、1060、313 条，含已公布而除权日在未来的记录。

## 冻结契约

1. 沿用 stock_corporate_actions 的 symbol + ex_date + action_type 唯一键。symbol 为 6 位字符串，market 为 CN。announce_date 为实施公告日，record_date 为登记日，pay_date 为现金派发日或送转股份到账日，日期均为 YYYY-MM-DD。仅采集已实施且 ex_date 在请求闭区间内、ex_date 与 announce_date 都不晚于上海当日的记录。按历史日期读取必须满足两日均不晚于 as_of，缺少其中任一日期时不得推断。登记日晚于除权日、到账日早于除权日不得静默采纳。保留 HK/US 历史兼容。
2. cash_dividend 的 amount 是每股税前人民币元，currency=CNY。bonus_issue 表示送股，capital_transfer 表示转增，各用 ratio_from=1、ratio_to=1+每股新增数，两个类型分别相对原股本。按类别各生成独立记录，零值不造事件。扩展可选 components 数组，每项保留 report_period（来源所指报告期）、distribution（分配类型）、announce_date、per_share（该类型每股分量），必要时带 record_date、pay_date。相同分项去重，年度与特别项相加，源间不得相加。多项以最晚实施公告日作为可见起点。相同分项身份却不同金额、日期冲突或只有不明类别的送转合计时，输出明确的数据格式错误，不猜金额。精确求和后转数值，分项排序确定，禁止重复刷新导致翻倍。
3. 两源分别在各自 provider.get_corporate_actions(symbol, start_date, end_date) 和 adapter.adapt_corporate_actions(raw) 落地。底层 API 返回 DataFrame，标准化与分组逻辑归 app/data/sources/cn/corporate_actions.py，复用 CorporateActionsSchema。单股按代码拉历史再按请求日期截取，不能为了一个代码遍历整个市场。批量 symbol 为 None 或 __all__，Tushare 按 ex_date 逐日请求，触及上限不能谎称完整。AKShare 按请求日期涉及的季末报告期与之前四个已结束季度获取候选代码，只保留本次除权窗口候选，再按去重代码查巨潮实施数据。单股与批量均把实际请求的代码附在无代码的单股返回上。源接口缺失、网络错和字段异常必须区别于无事件。不得自行改网络设置。
4. 同步组沿用 CN 作业注册、锁、调度事件、市场内优先级和数据修订审计。每日上海时间 20:00，含非交易日。首轮及全市场重刷按配置覆盖最近 14 个自然日，增量至少回看 7 日，以补齐 20 点后才发布的数据。停机空档延伸至上次成功水位。水位为已检查至当日，批量作为一个请求，失败不推进。手动与按需刷新复用原接口，更早的个股回填可指定 history_days 与 as_of。上游有候选覆盖与限频限制，AKShare 批量能力标为 partial。按需单股优先 Tushare 后 AKShare，体检不以全市场股票数作稀疏事件的分母。
5. 主控集成配置、时点、真实开发库和双端验收。任务在开发卷和隔离测试库运行，禁止连接生产。回归应覆盖两源单位、同日多项、重复输入、公告缺失、晚公告、未来、无事件、无效格式、单股与批量一致、失败不推进、按日回读和港美股兼容。代码验收使用 pytest、ruff check app tests scripts、lint-imports、前端构建及真实行情探针。扩展现有可选字段，无索引迁移。回退时先停用新增调度，再按提交回退，保留已有数据与修订记录。

## 分工接口

app/data/sources/cn/corporate_actions.py 暴露 frozen dataclass ActionComponent(symbol:str, ex_date:str, action_type:str, announce_date:str, per_share:Decimal, report_period:str|None, distribution:str, record_date:str|None=None, pay_date:str|None=None)。日期为 ISO YYYY-MM-DD，report_period 为源报告期文本，非定期例外见下文，distribution 为非空类型文本，amount/ratio_to 及 components 内 per_share 落库为 float。函数 combine_cn_actions(components: Iterable[ActionComponent], *, data_source:str) -> list[CorporateActionsSchema]。来源 API 在单股/批量统一返回该来源原始 DataFrame，筛掉除权日区间外的行。巨潮附 symbol；Tushare 保留 ts_code。各 adapter 负责从本源字段映射 ActionComponent 调用 combine_cn_actions。

实测巨潮 stock_dividend_cninfo，600519 的特别分红（2022-12-21 公告，12-26 登记，12-27 除权，10派219.1；2023-12-14 公告，12-19 登记，12-20 除权，10派191.06）和股改分红（2006-05-17 公告，05-18 登记，05-19 除权，10转增10）均无报告期。仅当 distribution 严格为特别分红或股改分红且 report_period 缺失时允许 None，保留空值与分配类型，不得虚构报告期。继续按同主键、报告期和分配类型去重，同身份异金额报错。普通年度缺报告期仍报错。 [贵州茅台 2023 年回报股东特别分红实施公告](https://static.cninfo.com.cn/finalpage/2023-12-14/1218606528.PDF)列明税前每股 19.106 元。

## 调度边界

批量成功查询但窗口无事件时，数据源报告 no_data，不作为熔断失败。调度层可推进已检查日期，记录数为 0。若源调用或格式失败，不能被另一个源的空窗口掩盖，不能推进检查点。逐股强制刷新不使用空窗口冷却，按 ex_date 检查区间并按历史双截止过滤。事件域新鲜度按最近成功检查或同步时间衡量，不按距上次派息的年数衡量。批量数据源中，东方财富仅承担候选发现，按 4 个季末加请求区间内季末查询。数据源缺失候选或有特别分配不在列表时，需按股核对。

### v1 读取与失效补充

已知 CN 的读取必须检查实施公告日、除权日两个日历有效日期。缺市场标签不免除双截止。旧港美股记录仍允许省略公告日。最新一条与字段投影必须来自同一次读取，避免第二次查库越过截止。稀疏空窗口只有明确返回成功无事件时才能记为已检查。所有源都不支持、返回 None、全市场遇到标的不存在、格式或网络出错不能当作已查无事件。未配置的源不算已检查，跳过后可用的源仍可提供记录或合法空窗口。

### v1 实测缺口与修订

12 月 18 日的全市场探针发现 600519 的巨潮结构化历史止于 6 月 26 日，但[发行人实施公告](https://static.cninfo.com.cn/finalpage/2026-12-12/1225720858.PDF)载明 12 月 12 日公告、17 日登记、18 日除权派息，每股 25.60 元。AKShare 1.18.60 的 stock_fhps_detail_em 与 stock_history_dividend_detail（分红）分别读出报告期 2026-09-30、进度实施分配和进度实施，公告日、登记日、除权日、每十股 256 元一致。引入严格的逐日交叉核对，不用全市场摘要补金额。

- 已有巨潮明细的除权日，保留其完整分项。逐股用东方财富个股实施明细发现未覆盖的日子，批量按候选股和除权日逐对匹配，不能仅凭覆盖同股其他日就判为成功。仅缺失日才请求新浪个股分红实施明细。两份明细需单日各唯一、已实施、公告日和登记日均相等、除权日相等，且每十股税前现金、送股、转增按十进制相等，送转合计若给出必须匹配。缺失项仅在对方为显式零时允许视作零。日期缺失、未知或冲突、金额有歧义则失败，不上传猜测，保留原水位。不得把东方财富最新公告日单独当实施公告。派息日与股份到账日无充分依据留空。标注来源分配类型为“实施分配（东财与新浪核对）”，保留东方财富报告期。上游后续补出巨潮明细时按现有主键与修订路径处理。
- 两来源的请求日期、上海当日上界、全量首轮天数解析收敛到 CN 领域模块，原始字段只由本源解析。每股一百万是拒绝异常数量级的工程保护，不代表市场限额。

### v1 管理与复核入口

延用数据管理 → 数据概览 → 底层数据抽样校验。CN 域下拉选择公司行为，支持按股票查询、翻页、开始日、结束日及可选历史截止日。查询与刷新分开，查询只读标准库。管理员可单独补采，默认回看 365 天，范围 1 至 3650 天。历史截止日为上海自然日，仅展示该日及以前已公告且已除权的事件。起止日筛选所属的除权区间，补采使用截止日和回看天数，清晰区分两者。按股、日期、页码绑定结果，条件变化后旧请求不可覆盖新结果。

- GET /api/cn/data/stock/{symbol} 仍接收 domain、start_date、end_date、page、page_size，新增可选 as_of=YYYY-MM-DD。响应 data[domain] 保留 total、items、error（出错时），成功时增加 as_of、data_cutoff（最近可见数据日）、freshness（fresh/stale/unknown）。非法日期或反向区间拒绝。单条字典在后续页不应重复。
- POST /api/cn/data/refresh/{symbol} 保持 require_admin。可选 as_of 同上。单股请求 domains=["corporate_actions"]、force=true、history_days=N，按 data.domains.corporate_actions 的 status、data_source、records、error 展示结果。仅该域采用 90 秒超时以覆盖受控重试。GET /api/cn/data/refresh/{symbol}/status 包含此域。校验 API 只读和管理员权限不变。
- 日期字段均为 ISO。显示现金每股税前元、送股与转增每股新增股数、报告期和分配类型等分项、实施公告日、除权日和已知登记日或到账日、来源、更新时间。明确稀疏空窗不代表未分红，不能把无数据、失败、过期等同成功。验证复盘对公司行为以观察期末日为截止，禁止加入其后才公告的分配。

### v1 批量重试与运行时限

实网按 2026-12-18 单日调度发现 12 股，直接拉取用时 66.14 秒。14 日整批首次试跑的双实例中一个被 Redis 锁拦截，另一个经过 396.31 秒因 000589 的巨潮明细返回无法解析的响应而失败，水位仍空，库内 19 条未变。随后的单股复查 3.75 秒成功。重试整批会重复拉取已成功的季表与逐股明细。

- 仅 CN/corporate_actions 全市场批量采用逐请求重试。回退路由沿用 source_limits.yaml 的重试次数与退避，传入可调用对象 request_runner（签名 await request_runner(异步函数, *args, **kwargs)），由 AKShare API 对每张季表、每份个股明细分别使用，Tushare 针对每次按日请求使用。路由不在外层再重试整批。单股不变。上游成功无事件按原契约处理，网络失败、解析异常与格式冲突不伪装为空。季度表及候选明细按顺序执行，不提高并发。
- 作业层保持 2 次尝试，第二次间隔 60 秒。全作业预算含重试与退避，配置 batch_timeout_seconds 为 2700，且必须早于锁失效。超时取消等待，记录 SYNC_FAILED 和超时原因，不得把未完成窗口记为已检查。没有把握确认的分项继续拒收，数据修正后可重跑。单股人工补采明确给定 history_days 并 force 时覆盖整个指定区间，中间遗漏不能用首尾两条推断完整。
- 观察到手机 375px 抽样框内部 input 宽度为 0，改为窄容器内独占首行。卡片单页 5 条，区域标题为数据总览。最近同步与最近写入分开说明，完整度显示已有字段完整度的平均值。管理员只可对已登记的任务使用快速同步。

### v1.1 同键更正的时点恢复

首次补采允许按公开资料的实施公告日、除权日回填。已有键的后续更正缺少独立更正公告时间，保守地以 MongoDB 实际观察到覆盖的时刻为界，禁止拿上游 updated_at 回填覆盖时刻。CN 同一个 symbol、ex_date、action_type 下，每次实质变化和其上一完整业务版本用同文档原子更新保存，独立字段审计 data_revisions 保留作排查使用。比较标准业务字段和来源，忽略写入时间、字段排列及缺失和空值的等价差异。强刷只改写入时间不新增版，含可选字段删除的更正用完整新快照替换，禁止旧派息日混入新版本。

查询先限标的和除权区间，再从按写序排列的内部 _ca_versions 中取首个替换时刻晚于截止秒的旧快照，没有就用当前版。纯日期含上海时间当日全天，指定时分秒按项目 as_of_timestamp 秒精度。选版之后才过滤所选版本的公告日与除权日，随后排序、限量和投影。普通、历史、最新、批量和带显式投影的读均不返回内部版本数组。原无版本的记录按首次可见版读。兼容 HK 和 US 的单日期规则。

实施分工为 A 负责仓储更新和读取流水线，B 负责真实库用例，主控对接 Reader、复核隔离并验收。用例覆盖同键多次改值、改晚公告、可选字段移除、等值重写、不含内部字段以及临界秒。限于部署后经仓储捕获的同键更正，不能据此还原首采前已被上游覆盖的事实、既往审计缺口、跨键撤销或更换除权日期。

## 文档—代码对应表

| 验收项 | 实现入口 | 回归 |
|---|---|---|
| 实施日期、自然日、精确拆分与同日合并 | `app/data/sources/cn/corporate_actions.py` 的 resolve_window、combine_cn_actions，`app/data/schema/domains/corporate_actions.py` 的 CorporateActionsSchema | `tests/data/test_cn_action_components.py` |
| 单股、分日与季度候选、双源复核 | `app/data/sources/cn/{akshare,tushare}/api/corporate_actions.py` 的 fetch_corporate_actions，两侧 provider、adapter，`akshare/api/action_confirm.py` 的 confirmed_action_rows | `tests/data/test_cn_akshare_actions.py`、`test_cn_tushare_actions.py`、`test_cn_action_confirm.py` |
| 空窗、源失败、重试、水位、锁租期 | `app/data/processor/fallback_router.py` 的 fetch_source、`app/data/core/refresh_service.py`、`app/data/scheduler/jobs/base/sync_job.py` 的 BaseSyncJob、`jobs/cn/__init__.py` 的 CNCorporateActionsJob 及 schedule.yaml | `tests/data/test_cn_actions_sync.py` 与回退、调度锁测试 |
| 启用域与稀疏事件的覆盖说明 | `app/data/config/` 的 capability_matrix、default_priorities、freshness_rules、update_strategy、data_health 五份 YAML，`app/data/scheduler/freshness_patrol.py` | 锁租期和默认值、空窗、不伪造最新事件，`tests/data/test_freshness_patrol.py` |
| 同键更正、不读未来、投影隔离 | `app/data/storage/mongo/repositories/corporate_actions_repo.py` 的 upsert_many、visibility_pipeline，`app/data/core/{reader,as_of}.py` 的 read_latest、批量读和双日期过滤 | `tests/data/test_cn_action_visibility.py`，真实审计与分项键序回归 |
| 只读查询和管理员按股补采 | `app/routers/cn/{data,data_viewer,sync}.py` 的 get_stock_data、paginate_domain_items、refresh_cn_stock，`frontend/src/api/marketData.ts` 的 getCorporateActionsSample | `tests/routers/test_cn_corporate_actions.py` 与历史回看入参 |
| 抽样、折算、翻页、窄屏输入 | `frontend/src/components/Data/{DataOverview,CorporateActionsDetail}.vue`、`views/Data/index.vue`、`utils/corporateActions.ts` 的 perShareNewShares | `frontend/tests/corporateActions.test.ts`、[375 宽](../research/screenshots/data-ca-catl-page-mobile-on-day.png)、[1440 宽](../research/screenshots/data-ca-page-desktop-on-day.png) |

## 实测与运维

在 Miniconda tradingagents 环境用独立测试库、开发 MongoDB 7.0 和 Redis。普通查询通过数据中心抽样选择 300750、2024-04-29 起、历史截止 04-29 与 04-30 各查一次。前者为空，后者为 1 条、2 个分项。600519 同样切换 2026-12-17 与 12-18。两端实测每页 5 条切换第二页、日界和空态，未发生页面横向滚动。已登录的验收管理员单股回看 3650 天分别取到 12 与 15 条。按股刷新 300750 截至 2026-11-09 回看 1200 天，两次为 6 条。后续一次上游失败未覆盖旧数据，恢复后仍为 6 条。Tushare 本机连接未成功，仅验证解析和契约，外网实例用 AKShare。

2026-12-19 在隔离库并发执行两个 `CNCorporateActionsJob().execute()`。修订后首次 14 天批次 183.45 秒、81 条、期间重试一次，另一个实例因锁跳过，水位到 12-19。7 天增量中 000791 遇到解析异常，重试后整批 205.92 秒、35 条，另一个实例仍被锁拦截。原有 19 条与新事件重叠 1 条，增量前后均为 99 条，去掉采集时间的逐条比较完全相同。再用上述 99 条、83 股在 v1.1 重写并逆序每个分项的对象键，0 条变动、0 旧版本、0 审计，普通与按股最新批量读取均未暴露内部字段。300750 八月事件在 08-03、08-04、08-09、08-10 四次读取的条数依次为 0、0、0、1。

分项顺序属于业务内容，对象字段顺序不属于业务内容。MongoDB 7.0 使用 $sortArray 仅对分项的键规范化，源字段前导 $ 按文字处理。回退可停用新增调度并恢复本次程序，保留标准库、历史数组和审计。不清库、不回填伪造旧版本。旧程序不识别版本，应避免在同一库混跑旧写入器。

复测命令与结果（含后续验证事件联合验收）

```powershell
python -m pytest tests/data/test_cn_action_visibility.py tests/data/test_cn_akshare_actions.py tests/data/test_cn_tushare_actions.py tests/data/test_cn_action_components.py tests/data/test_as_of_read.py tests/data/test_cn_action_confirm.py tests/data/test_cn_actions_sync.py tests/data/test_scheduler_schedule_phases.py tests/data/test_manual_sync_domains.py tests/routers/test_cn_corporate_actions.py tests/routers/test_cn_sync_history_days.py tests/services/test_verification_service.py tests/services/test_verification_isolation.py tests/routers/test_verification_api.py tests/services/test_verification_auto_score.py tests/data/test_fallback_router.py tests/data/test_fallback_router_empty_results.py tests/data/test_fallback_router_trade_dates.py tests/data/test_processor_fallback.py tests/data/test_sync_job_integrity.py tests/data/test_update_strategy_retry.py tests/data/test_data_revisions.py tests/data/test_scheduler_distributed_lock.py tests/data/test_freshness_patrol.py -q --disable-warnings --tb=short --durations=8
ruff check app tests scripts
lint-imports
Set-Location frontend
node --test tests/*.test.ts
npm run type-check
npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts
npm run build
```

后端 389 passed，2 warnings，193.93 秒。首次联合回归揭示普通日线也被传入了批量专用参数，已改为只在公司行动批量路径传入。单独重跑回退路由 32 项通过。Ruff 通过，4 条架构契约通过。前端 104 项通过，类型、ESLint、构建成功。全仓结果另见[进度记录](../ai-progress.md)。
