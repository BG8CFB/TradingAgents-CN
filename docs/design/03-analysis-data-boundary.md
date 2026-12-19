# 分析前校验与按日期获取数据 v1.0

## 复现与裁定

在开发容器隔离库通过单股向导提交 300750，基准日 2026-11-09，任务 1eacf293-776f-479b-8d45-029b49c01a9c，任务参数与请求的日期一致。04:29 UTC 开始校验后，6 条日线的更新时间同为 04:29:43.545，交易日在 12 月 10 日至 17 日之间。59 条日指标中也有晚于基准日的记录。这是标准库更新范围越界的证据，尚不能据此认定模型看见了这些记录。原显式预取已经传入历史日，股票校验的第二条同步路径却按今天的工作日推算新鲜度，并发起无截止日的强制刷新。还存在未消费结果的页面即时行情请求。数据层的 `database_reads_only` 按既有约定只限制读取触发的自动补采，不能阻止业务层主动刷新。

## 冻结契约

1. A 股的股票代码校验仍走原有格式规则。同步、异步准备共用按分析日期的标准库读取，取消校验层自定交易日、独立全域强刷、读取上游优先级、解析展示字符串的重复逻辑。异步默认保留以有效日线为准的规则。同步调用原本还要求股票名称，保留对非历史调用的约束。历史快照不以今天的基本资料判定当年是否存在，缺名称可用股票代码。未改变港美股接入方式。
2. 校验读取 `daily_quotes`，起点按原配置回看并保留日期上下界，`as_of` 同步传给数据层。开启预取时仅空库走一次统一的按需补数，缺数或失败时返回可区分的提示。实际多域更新仍由 `PrefetchMixin` 进行，遵循相同的日期上界。禁止用今天替换非法历史日期。区分格式错误、区间内无可用记录、数据源失败。处理失败不向页面透传内部异常。
3. `prefetch_data=False` 必须在校验、工作线程和工具调用都只用现有标准库，保留显式管理同步能力。历史验证默认关闭。前端去掉失焦时不参与展示与校验的即时行情请求，确认步骤明确区间截止和关闭后只使用已有数据的含义。按当前资料显示的任务标题不构成历史证据。
4. 已有库内未来行情供其他任务合法使用，禁止清空。回退时还原代码即可，不迁移任何集合。验收在隔离 MongoDB 写入跨截止日的实际口径样本，验证早于最早日、已有历史日、缺少基本资料、关闭补数、晚于基准日的记录不变化。复测真实浏览器请求、任务事件和落库报告。

### 预取时限及失败可见性 v1.1

同一笔分析的 `prefetch_status` 持久化为 `enabled=true`、`status=completed`、`domains={}` 和空错误，时间正好在预取开始约 60 秒后。检查 `app/core/async_utils.py::run_async` 和 `app/services/analysis/prefetch.py`，线程等待和单次源请求预算都是 60 秒，外层可能先结束。空异常字符串又被当作成功。取数预算以本机线程桥已有 60 秒为上限，给取消、解锁和状态整理保留 5 秒余量，此为工程选择。

- 默认多域预取在 55 秒收集结果。每个到时未完成的域记 timeout 并取消其待处理协程，保留已完成域，外层取消要传递。后台线程等待超时也请求取消，不能承诺强行中止已进入系统调用的同步源。其他手动请求不新增整体时限。依据为 [Python 3.12 协程与任务，等待原语](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.wait) 与[跨线程调度](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.run_coroutine_threadsafe)。
- 失败和跳过按原因显示。启用预取但没有任何结果、超时且没有错误文本、全部失败均不能标为完成。实时报告不向页面暴露内部异常。缓存冷却按市场、标的、域、历史截止和历史回看请求区分，历史任务与当前刷新不能互相假报最新。
- 用真实 Redis 持锁与标准库验证并发收集、超时状态与解锁。对照隔离验收库的浏览器标注。旧记录保持原样，读取时对已启用却域结果为空的旧快照给出警告。

### 日期与展示 v1.2

原请求校验用上海日期判断未来，但时间戳保留了输入偏移。校验、预取、模型和历史任务回看分别截日期，跨日偏移会落在不同日。分析参数 `analysis_date` 按自然日解释，带偏移的输入在模型校验时归为上海当日零时，保留原有无偏移日期。此约定只用于按日分析，不改变数据接口对日内时刻的支持。预取结果由报告详情正常及历史回退两条路径统一提取。页面仅呈现状态、记录数和固定提示，缺失证据不能输出已刷新；没有预取字段的历史报告不补造状态。手机确认页改为一列，确保日期、工作流和阶段可读。

### 刷新详情 v1.3

实测 23 个域展开放在同一个警告框内，375 宽度下警告图标位于列表中段，失败说明反复出现且挤压日期。将概况与明细分开显示，失败、超时、无记录、跳过的含义分别用状态表达。警示区域统一提示核对报告实际引用；仅历史跳过和正在刷新等需要解释的行单独补充原因。明细按窄屏单列、宽屏自适应分栏，数量和状态均使用文字，不能仅凭颜色判断。

## 文档与代码对应

| 能力 | 实现 | 验证 |
| --- | --- | --- |
| 日期归一与校验 | `app/models/analysis.py`、`app/utils/stock_validator.py` | `tests/models/test_analysis_date_validation.py`、`tests/utils/test_stock_preparation_as_of.py` |
| 工作线程读库限制与预算 | `app/core/async_utils.py`、`app/services/analysis/{executor,prefetch}.py`、`app/data/core/{refresh_service,interface}.py` | `tests/services/test_analysis_prefetch_status.py`、`tests/data/test_refresh_deadline.py`，实库、缓存锁、已完成结果保留与取消收尾 |
| 报告正常和历史回退接口 | `app/services/reports_service.py` | `tests/services/test_report_prefetch_visibility.py`，限定域名、计数、状态及原因 |
| 向导和报告 | `frontend/src/views/Analysis/SingleAnalysis.vue`、`frontend/src/views/Reports/ReportDetail.vue` | [手机确认](../research/screenshots/journey-repeat-confirm-mobile-confirm.png)、[旧任务未能确认](../research/screenshots/report-refresh-300750-20261219-043610-expanded-list-mobile.png)、[本次桌面](../research/screenshots/report-refresh-300750-20261219-050501-expanded-list.png)、[本次手机](../research/screenshots/report-refresh-300750-20261219-050501-expanded-list-mobile.png) |

## 2026-12-19 实测

手机浏览器在开发容器的隔离测试库提交任务 `bc511d7b-9036-4720-9373-d10b438d69e8`，300750、2026-11-09、短线 7 日、两名分析师、启用预取。临时验收服务通过本机 Claude Code 的 `deepseek-flash` 执行推理，沿用应用的实际编排、预取、工具、持久化及报告 API。真实 POST 200，任务最终完成，事件 40 条，报告 `300750_20261219_050501`。市场技术节点输出伪工具标记被拦截，事件序号 29 为 `report_failed`，报告标明市场报告缺失。此轮用于验证数据边界和失败可见性，研究质量验收未通过。

- 执行前、执行中、完成后按 `symbol=300750`、域的日期字段严格晚于 11 月 9 日（时间字段晚于 23:59:59）查询，全字段含更新时间按 `_id` 排序、JSON 键排序，取 SHA-256 前 15 位。三轮 128 条摘要一致。日线 28 条 `d1ad8de321c415e`、日指标 38 条 `c3be6f629ebf0df`、复权 29 条 `1798c3388bdb3e4`、公告 19 条 `9613e02d494604f`、研报 3 条 `04921db7de38571`、新闻 11 条 `1f7825546c61435`。财务、资金、分钟按相应过滤条件为 0，不能据此断言这三类已有未来记录也已覆盖。
- 两端均展开 23 项。9 项刷新，3 项已有最新，4 项没有数据，4 项失败（公司行为、资金流、宏观、概念），2 项超时（财务、板块），1 项基础资料按历史策略跳过。页面明确显示 11 项未取得新数据。宽度 375 / 1440，实际文档滚动宽度相同，控制台错误 0。原任务 `300750_20261219_043610` 的空记录不显示为刷新成功。
- 主控执行下列联合回归（含同时验证的批次清单），`263 passed, 19 warnings in 203.05s`。另运行 `ruff check app tests scripts` 和 `lint-imports`，4 条契约通过。前端 `node --test tests/*.test.ts` 69 项、`npm run type-check`、只读 ESLint、`npm run build` 通过。无生产变更。回退仅还原代码，新旧报告均兼容额外状态字段。

```powershell
python -m pytest tests/utils/test_stock_preparation_as_of.py tests/utils/test_stock_validator.py tests/routers/utils/test_utils.py tests/data/test_refresh_deadline.py tests/services/test_analysis_prefetch_status.py tests/models/test_analysis_date_validation.py tests/services/test_analysis_batch_manifest.py tests/services/test_report_prefetch_visibility.py tests/models/test_models_analysis.py tests/services/test_analysis_retry.py tests/services/test_analysis_snapshot.py tests/services/test_analysis_result_fields.py tests/services/test_reports_service.py tests/services/test_report_injection_snapshots.py tests/services/test_report_analyst_participation.py tests/routers/test_reports_access_control.py tests/services/test_report_ownership.py tests/services/test_verification_service.py tests/integration/test_analysis_events.py tests/integration/test_analysis_events_paging.py tests/data/test_screening_as_of.py -q --disable-warnings --tb=short -m "not ai"
```
