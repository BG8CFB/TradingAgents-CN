# 设计：选股与筛选体系（方向七）

> 版本：v0.1（2026-12-17，设计先行）。
> 依据：`docs/任务目标.md` 方向七；审计 `docs/research/2026-12-17-audit-engine-ui.md` §4；方法 `docs/research/2026-12-17-research-methodology.md` §5。

## 1. 目标

把专业投研选股方法产品化：条件表达式 + 多因子打分 + 预设策略 + 自定义筛选 + 排序解释 + 存储导出；明确每个条件依赖的数据域与更新时效；明确新股/停牌/ST/缺失处理；与数据层、工作流、预测验证、知识库、前端打通。

## 2. 条件筛选 DSL 契约（冻结 v1）

```json
{
  "logic": "AND",
  "children": [
    {"field": "pe_ttm", "operator": "between", "value": [5, 30]},
    {"logic": "OR", "children": [
      {"field": "roe", "operator": ">=", "value": 15},
      {"field": "industry", "operator": "in", "value": ["银行", "公用事业"]}
    ]},
    {"field": "close", "operator": ">", "target_field": "ma20"}
  ]
}
```

- 节点类型：条件叶子 `{field, operator, value}` 或字段比较 `{field, operator, target_field}`；组合节点 `{logic: AND|OR|NOT, children: [...]}`（可嵌套任意层，限制最大深度 5、最大叶子数 100，超限 400）。
- 操作符：`>` `>=` `<` `<=` `==` `!=` `in` `not_in` `contains` `between` `cross_up` `cross_down`（传统 K 线路径）。
- 路径语义：字段全部来自 `BASIC_FIELDS_INFO` 与因子字段；同时依赖 `daily_indicators`/`market_quotes`/`financial_data`/`factor_scores` 的字段走 DB 四阶段聚合路径（`app/data/query/screening_query.py`），技术形态类字段走传统 K 线路径（`screening_service.py`）；嵌套逻辑在 DB 路径下用 MongoDB `$and/$or/$nor` 等价表达，传统路径用已有 `eval_utils`；两路径结果一致（同一组条件写对拍测试）。
- 字段元数据 `GET /api/screening/fields` 增：`data_domain`（依赖数据域）、`freshness`（该域更新频率/时效说明）、`unit`（单位）、`label`（中文标签，修正「成交量」→「成交额」口径错误）。

## 3. 排序、分页、解释、导出

- `POST /api/screening/run` 请求增加：`sort: [{field, direction: asc|desc}]`、`offset`、`limit`（上限 500）、`conditions`（DSL 树）、`universe`（可选：全市场/指定行业/指定市场）、`exclude_st`（默认 true）、`exclude_suspended`（默认 true）、`exclude_new_days`（默认 60）。
- 策略路径补 `offset` 支持。
- 解释：每条结果返回 `hits: [{field, operator, value, actual}]`（自定义条件）与 `factors`/`score`/`signal_items`（策略）；前端可展开查看。
- 结果存储：`screening_runs` 集合记录 `{id, user_id, conditions, sort, universe, rule_flags, result_summary, result_symbols, created_at}`；`GET /api/screening/runs`、`GET /api/screening/runs/{id}`。
- 导出：`GET /api/screening/runs/{id}/export?format=csv|json`（自定义与策略、每日推荐通用导出）。

## 4. 多因子打分

- 复用 `app/data/factors/scoring.py`（行业内百分位 + 三风格权重，配置 `config/screening/strategies.yaml`）；自定义条件筛选传 `score_style`（short_term/balanced/value）时，`StrategyService.enrich_items_with_factor_scores` 从 `factor_scores` 读取同源预计算分并补齐 `score`/三风格分组分/`factors`（缺失因子行 `score=None` 且在 `missing_fields` 标注 `score_<style>`，不伪造），未显式排序时按分数降序全局分页，响应与 `screening_runs` 保留 `score_style`。前端策略页与自定义条件页均提供风格选择（自定义页选择后提交 `score_style` 并展示「多因子分」列；排序仍按用户选择的排序字段，`score_style` 不改变显式排序）。
- 自定义策略模板：`screening_strategy_templates` 集合（或 `strategies.yaml` 用户扩展），支持保存/克隆/编辑/删除自定义策略（字段：id,name,style,description,risks,applicable_scene,conditions,filters,score_style,top_n）；预设策略保持 YAML 内置只读。
- 策略文档：`docs/design/07-screening-strategies.md` 写每个预设策略的含义、适用场景、风险提示、依赖数据域与更新时效，前端页面展示。

## 5. 缺失/新股/停牌/ST/异常规则（统一）

| 情形 | 规则 | 返回说明 |
|---|---|---|
| ST/*ST | 默认剔除（可由 `exclude_st=false` 包含） | `exclusions.st = N` |
| 停牌 | 默认剔除（当日无成交/停牌标志） | `exclusions.suspended = N` |
| 新股（上市不足 60 交易日） | 策略/因子路径剔除；自定义筛选默认剔除（`exclude_new_days`） | `exclusions.new = N` |
| 字段缺失 | 该条件不满足（AND 语义下不命中）；OR 分支按布尔求值 | 结果项标注 `missing_fields` |
| 数据域过期/缺失 | 响应 `data_status: [{domain, freshness, latest_date}]` | 前端提示 |
| 后端异常 | 路由返回非 200 明确错误，禁止 `{total:0, source:"error"}` 伪成功 | 前端展示错误 + 重试 |

## 6. 打通

- 与数据层：全部字段经 `DataInterface`/`screening_query` 标准库读取；`date`（基准日）与 `adj`（复权）参数在 DB 路径生效。
- 与工作流/预测验证：筛选结果行提供「验证」入口跳转 `/verification?symbol=&market=` 并预填历史时点验证表单（`frontend/src/views/Screening/index.vue:goVerify`、`Verification/index.vue` onMounted 预填）；「分析」入口沿用既有跳转。
- 与知识库：`GET /api/screening/knowledge`（`app/routers/screening.py::get_screening_knowledge`）按策略名称/描述/关键词检索已审核经验条目（as_of 防前视；无命中时可回退同市场已审核条目并标记 `fallback`）；策略选股页结果下方展示「相关复盘经验与规则」面板并可跳转 `/knowledge`（`frontend/src/views/Screening/StrategyTab.vue:loadKnowledge`、`frontend/src/api/screening.ts:getKnowledge`）；测试 `tests/routers/test_screening_knowledge_api.py`。
- 筛选流程注册为工作流定义：种子工作流 `flow-screening`（节点 `screening-run`，service 类型）在 `config/seeds/workflows.json`，处理器 `app/services/workflow_service_nodes.py::screening_run_handler`，可经 `POST /api/workflows/flow-screening/run`（`service_params` 传 `strategy_id` 或 `conditions` DSL）执行；验收测试 `tests/engine/workflow/test_service_workflow_nodes.py`。

## 7. API 变更摘要（`app/routers/screening.py`）

- `POST /run`：支持 `conditions` DSL 树、`sort`、`offset`/`limit`、`universe`、`rule flags`、`score_style`；响应 `{total, items, exclusions, data_status, run_id}`。
- `GET /fields`：增 `data_domain`/`freshness`/`unit`。
- `GET /runs`、`GET /runs/{id}`、`GET /runs/{id}/export`。
- `GET/POST/PUT/DELETE /strategies/custom`（自定义策略模板）。
- `GET /strategies`：返回策略含 `risks`/`applicable_scene`。

## 8. 验收

- 规则边界测试完整：嵌套 AND/OR/NOT、字段-字段比较、各操作符、缺失/停牌/ST/新股、排序分页、导出、自定义策略 CRUD、异常响应（`tests/services/test_screening_dsl.py`、`tests/routers/test_screening_api.py` 扩展）。
- 两路径（DB/传统）同条件对拍一致。
- 筛选结果可复现（同参数同数据 → 同结果）可解释（hits/factors）。
- 前端可用（条件构造器、排序分页、导出、缺失说明、策略文档展示），`type-check`/`lint` 通过。
- 预设策略说明文档完整。

## 9. 文档—代码对应表（滚动回填）

| 设计条目 | 代码位置 | 状态 |
|---|---|---|
| DSL 解析/校验（嵌套/字段比较/深度限制） | `app/models/screening_dsl.py`、`app/models/screening.py`（FieldInfo/data_domain/freshness）、`app/services/screening/eval_utils.py` | 已落地（DSL 后端提交） |
| DB 路径嵌套 $and/$or/$nor 与 sort/offset | `app/data/query/screening_query.py`（`translate_tree_to_mongo` 等）、`app/services/database_screening_service.py`、`enhanced_screening_service.py` | 已落地（DSL 后端提交） |
| 统一排除规则与 data_status | `app/models/screening_dsl.py`（规则纯函数）、`app/services/screening/status_service.py`、`routers/screening.py` | 已落地（DSL 后端提交） |
| 结果存储/导出 | `app/services/screening/run_service.py`、`app/data/storage/mongo/repositories/screening_runs_repo.py`、`routers/screening.py`（/runs、/runs/{id}/export、/daily/export） | 已落地（DSL 后端提交） |
| 自定义策略模板 | `app/services/screening/strategy_service.py`、`app/data/storage/mongo/repositories/screening_strategy_templates_repo.py`、`config/screening/strategies.yaml` | 已落地（DSL 后端提交） |
| 前端条件构造器/排序/导出 | `frontend/src/components/Screening/*`（ConditionBuilder/ConditionLeafRow/ScreeningResultMeta/RunHistory）、`frontend/src/constants/screening.ts`、`frontend/src/api/screening.ts`、`views/Screening/{index,StrategyTab,DailyTab}.vue` | 已落地（type-check/lint/build 通过；浏览器走查 0 控制台错误） |
| 策略说明文档 | `docs/design/07-screening-strategies.md`（6 策略含义/适用场景/风险/依赖 + 权重 + 自定义策略说明） | 已落地 |
| 自定义条件多因子打分 | `app/services/screening/strategy_service.py::{validate_score_style,enrich_items_with_factor_scores,_attach_factor_scores}`、`app/routers/screening.py::run_screening`、`frontend/src/views/Screening/index.vue` 的 queryOptions.score_style、`tests/routers/test_screening_api.py` | 已落地，可选风格并按需展示多因子分 |
| 筛选→预测验证入口 | `frontend/src/views/Screening/index.vue:goVerify`、`views/Verification/index.vue`（读取 route.query 预填）、`docs/design/07-screening.md` §6 | 已落地（abfd5874，浏览器实测预填 600519 控制台 0 错误） |
| 筛选→知识库打通 | `app/routers/screening.py::get_screening_knowledge`（`GET /api/screening/knowledge`）、`frontend/src/views/Screening/StrategyTab.vue`（相关复盘经验与规则面板）、`frontend/src/api/screening.ts:getKnowledge`、`tests/routers/test_screening_knowledge_api.py` | 已落地（1 passed；前端 type-check/lint/build 通过） |

### 聊天筛选失败提示（2026-12-18）

| 场景 | 代码 | 验收 |
|---|---|---|
| 聊天调用不存在的模板 | `app/services/chat/tools.py::run_strategy_screening` 捕获 `app/services/screening/strategy_service.py` 定义的 StrategyNotFoundError | `python -m pytest tests/services/chat/test_chat_tools.py -q` |

策略查找异常继承 LookupError，原先仅处理 ValueError，导致未知模板中断对话。保留原文本返回契约，提示失败的模板标识和 strategy_id=list。合法策略的执行路径与数据结构不变，无需迁移。

### 策略停牌判定的时点约束（2026-12-18）

策略执行按最新可用因子日返回 as_of。若因子更新落后于行情快照，混用两个日期会把因子日之后的停复牌信息带入筛选。现在按因子日批量查询日线，仅在缺行时使用同一交易日的行情快照，沿用 `app/models/screening_dsl.py::is_suspended_quote` 的判断口径。前后日期和无日期的快照均不可作为证据。无有效记录时保留候选，与旧版未知处理一致。只有未提供 as_of 的内部调用仍用当前快照。此约束限于停牌过滤，不代表已重建历史股票名称或所有历史成分。

| 步骤 | 文档对应代码 | 可复现验收 |
|---|---|---|
| 确定因子日、排除停牌、汇总计数 | `app/services/screening/strategy_service.py::StrategyService.run_strategy`、`_apply_exclusion_rules`、`_load_suspension_quotes` | `python -m pytest tests/services/test_strategy_service.py -q`，验证同日冲突、跨日、回退和无日期快照 |

### 高级筛选条件的真实交互验收（2026-12-19）

隔离开发库内有 AKShare A 股名单中的 000001、300750、600519 和截至 2026-12-17 每只 155 条日线。打开「股票筛选 → 自定义条件 → 高级条件构造器」，取消剔除 ST、停牌，上市天数设为 0。此处仅核查输入和输出是否一致，样本不代表全市场。

| 验收点 | 实现 | 真实页面结果 |
| --- | --- | --- |
| 普通条件与嵌套组向父级传值 | `frontend/src/components/Screening/ConditionBuilder.vue` 将事件值交给 `replaceChild` | 原先选择 20 日均线后仍为收盘价。[修复前](../research/screenshots/screen-condition-before.png) / [修复后](../research/screenshots/screen-condition-after.png)。提交 `ma20 > 0` 后展示 3 条，390 像素手机显示 3 张卡片，横向溢出 0 像素 |
| 条件树与命中解释 | 同一组件递归，提交由 `frontend/src/views/Screening/index.vue` 负责 | 再加[嵌套组](../research/screenshots/screen-nested-form.png) `AND (close > 100)`，请求中的内层组和两个阈值均保留。仅 300750、600519 命中，前者显示均线 211.023 和收盘 206.73 |
| 导出与下游入口 | 筛选页的 `exportResults`、`goVerify` 及验证页预填 | 单条件 CSV 3 行、JSON 3 项，都包含首行 000001。点击验证，股票与 A 股市场均预填，未自动提交 |

运行 `cd frontend` 后执行 `npm run type-check`、`npx --no-install eslint . --ext .vue,.js,.jsx,.cjs,.mjs,.ts,.tsx,.cts,.mts`、`npm run build` 均通过。浏览器各动作无控制台错误或失败请求。筛选结果的时效标识另行核查。

### 筛选结果数据状态（2026-12-19）

原页面取配置中首个数据域的第一优先级当作实际来源。真实样本全由 AKShare 写入，页面却展示 Tushare，且把有记录但缺更新时间的基础资料标成无数据。新实现仅说明各域在筛选时的库内最新记录，不能据此推断任一只股票的数据来源或新鲜程度。

| 范围 | 实现与兼容 | 验收 |
| --- | --- | --- |
| 标准库查询 | `app/data/core/interface.py::screen` 与 `app/data/query/screening_query.py::screen` 默认返回总数，状态查询指定 `include_total=False` 后不做全量计数，`total=None` | `tests/data/test_screening_query.py` 检查兼容、排序和关闭计数 |
| 结果快照 | `app/services/screening/status_service.py` 保留 domain、freshness、latest_date，增加同一行的 data_source 和 status。日线按交易日取，状态区分 available、undated、empty、error | `tests/services/test_screening_status.py` 以实际 MongoDB 读写检查四种状态、日期顺序和单域故障 |
| 结果与历史 | `frontend/src/api/screening.ts`、`components/Screening/ScreeningResultMeta.vue`、`views/Screening/index.vue` | 无日期的旧记录显示状态未知。价格列用「行情价」，不把历史日线误认为盘中价格。[手机](../research/screenshots/screen-mobile-status.png) / [桌面及命中证据](../research/screenshots/screen-nested-results.png) |

隔离库执行 `python -m pytest tests/data/test_screening_query.py tests/services/test_screening_status.py tests/services/test_screening_dsl.py tests/routers/test_screening_api.py tests/routers/test_screening_strategies_api.py tests/services/test_strategy_service.py -q` 共 52 项通过。前端 29 项测试、类型检查、ESLint、构建通过。实际最新日线为 2026-12-17，基础资料有记录但无日期，其余四域无记录。

### 历史筛选契约 v1.1（2026-12-19）

- `date` 省略时使用当前数据。传入合法且不晚于今天的 YYYY-MM-DD 后，所有路径都以该日为上限，单日价格采用未复权日线，技术指标窗口按末日因子对齐，缺复权因子可能导致偏差。逐股取当日或此前最近一条行情、日指标及因子，财务数据须满足公告日已知且不晚于截止日，停牌和新股判定也服从同一截止日。缺失保持缺失，禁止用实时快照、最新资料或未来日线填空。
- 基础资料复用历史投影，未来上市剔除，无法证明当日已知的易变字段不展示，也不用于筛选。资产池只代表当前标准库可追溯的股票。无法重建全部退市样本、历史板块和 ST 沿革，结果需显式披露此限制。
- 简单条件、表达式、批量补值、因子排名和验证跳转共用此截止日。单一因子排行榜与自定义加分使用不晚于截止日的最近同日截面，快速研判严格复用该截面，关联知识以上述截面日为上限，缺截面时退回请求日。显式日期路径只有在等价时才允许数据库下推。历史筛选状态不能拿全库最新日期冒充实际数据日期。

#### 文档—代码对应及隔离测试

| 设计 | 位置 | 可复现验收 |
| --- | --- | --- |
| 日期格式与未来日期在入口和服务层拒绝 | `app/models/screening_dsl.py::validate_screening_date`、`app/routers/screening.py::ScreeningRequest` | 非法日、紧凑格式、空文本和未来日期均报错。空选传 null，保持当前筛选 |
| 查询优先使用已有标准库数据，兼容调用方显式指定数据源 | `app/data/query/screening_query.py::query_stocks, fetch_field_values_for_symbols` 与 `app/services/database_screening_service.py` | 旧逻辑按优先级第一来源过滤所有域，免费源独有样本会消失。现在未限定来源时，基础资料、指标和行情可来自不同上游，由标准字段合并。日期路径禁止无时点条件下推 |
| 批量值、技术指标、排序与展示 | `app/services/{enhanced_screening_service,screening_service}.py` 和 `app/services/screening/status_service.py` | 不用即时快照回填，不用无公告日期的日指标或因子副本补财报。仅用当日成交量判定停牌。基础资料不可证时用代码显示，不把代码中的 ST 当作证券简称 |
| 因子榜、快速研判及服务节点 | `app/services/screening/{strategy_service,insight_service}.py`、`app/services/workflow_service_nodes.py`、`app/routers/screening.py` | 新增可选 `date` 和研判 `factor_date`，按实际因子日重取，无当天分数时不换用最新分数。结果、运行记录和 JSON 导出可比对请求日与因子日 |
| 真实 MongoDB 回归 | `tests/data/test_screening_as_of.py`、`tests/services/{test_screening_dsl,test_screening_status}.py` | 同一股票跨日交换排名，检查晚公告、未来上市、当日停牌、嵌套条件、跨来源、跨日补值、两种查询路径和旧日研判输入。时间变更不涉及存量数据迁移 |

#### 页面、下载与验证入口

| 使用环节 | 文档—代码对应 | 浏览器证据 |
|---|---|---|
| 自定义条件、换页和重试 | `frontend/src/views/Screening/index.vue` 的 `performScreening`、`runQuery`。查询使用一次提交的快照，翻页只改分页参数，切换日期清空旧结果 | [桌面 1440](../research/screenshots/screen-history-status.png)、[手机 375](../research/screenshots/screen-history-mobile-status.png)。选择 2026-11-09，MA20 大于 0，关闭三项排除，得到 000001、300750、600519，当日收盘 11.89、248.64、1444.99 |
| 策略模板、检索和风险说明 | `frontend/src/views/Screening/StrategyTab.vue` 的 `runStrategySnapshot`、`loadKnowledge`，`components/Screening/ScreeningResultMeta.vue` | [放量突破模板](../research/screenshots/screen-strategy-result.png)。隔离库无该日因子，返回 0 票。知识检索按请求日 2026-11-09 返回 200，无 12 月入库经验。两个视口均无页面横向滚动 |
| 传递股票和日期 | `frontend/src/views/Verification/index.vue` 挂载时校验路由日期，无效输入清空并提示，须手动发起验证 | [验证表单](../research/screenshots/screen-history-mobile-prefill.png)同时显示 000001 与 2026-11-09，未额外发起分析 |
| 导出历史上下文 | `app/services/screening/run_service.py::_export_payload`、`render_csv`，`frontend/src/constants/screening.ts` 和 `api/screening.ts` | 复现过记录有日期、JSON 缺日期。修复后读取真实下载流，CSV 和 JSON 各 3 条。CSV 保持前五列，追加 date、as_of。JSON 同时给出市场、请求复权参数及打分风格 |

`date` 是请求的上界，`as_of` 是策略的实际因子日，两者可能不同，个股仍以 `trade_date`、`factor_date` 为准。无记录用空值，不能推测成今天。旧记录的 `adj` 仅反映请求参数，页面历史行情使用原价，当前两种历史入口显式发送 `none`。本次回放用实际行情验证价格与时间边界，股票池只含三只，不代表全市场历史成分。已退市样本、历史 ST 和行业变更无法从现有库完整复原。无协议破坏或旧数据回填。

服务端在独立测试库执行 `python -m pytest tests/data/test_screening_as_of.py tests/data/test_screening_query.py tests/services/test_screening_dsl.py tests/services/test_strategy_service.py tests/routers/test_screening_api.py tests/routers/test_screening_strategies_api.py tests/services/test_screening_status.py tests/engine/workflow/test_service_workflow_nodes.py tests/routers/test_screening_knowledge_api.py tests/data/test_screening_repos.py tests/models/test_models_screening.py tests/services/test_insight_service.py -m "not ai" -q`，116 项通过。前端目录执行 `node --test tests/*.test.ts`，32 项通过，另通过类型检查、只读 ESLint 和生产构建。浏览器两种视口各运行自定义和模板两条路径，均无脚本或 API 报错。

#### 工作流复用同一筛选请求 v1.2

第一次管理页执行与筛选页得到同样的股票，但返回的截止日为空。原处理器还单独转换布尔值、自定义排序，未保存排除开关，自定义打分也没有接入全榜排序。共用 `ScreeningRequest` 校验和 `execute_screening`，统一规范化条件、历史日期、股票池、排序、排除、股价和数据状态，在用户上下文中持久化同一格式记录。保持 HTTP 的 `success/data` 封装和服务节点的 `report/data` 封装，服务节点的条件结果沿用 `kind=conditions`，存储沿用筛选页的 `kind=screen`。无登录上下文的引擎直调只计算，管理页须由登录用户发起。历史筛选显示实际口径，不接受前端将未支持的市场和复权选项包装为可用功能。

#### 结果标注补充

真实业务工作流执行技术条件时，结果能显示行情日期和价格，缺少日线自带的来源。计算指标时从使用的最后一根标准日线取 `data_source`，缺失时保持未知。行情数据提供方与查询路径分开展示。条件筛选无因子日时不展示空因子日。当前预设策略和 A 股样本计算只支持 CN，禁止将其他市场请求解释为 CN。

#### v1.2 文档—代码对应表

| 约定 | 实现 | 验证 |
|---|---|---|
| 同一请求校验、打分排序、归属和保存格式 | `app/services/screening/execution.py::ScreeningRequest` 与 `execute_screening`，`app/routers/screening.py` 与 `app/services/workflow_service_nodes.py::screening_run_handler` 共用 | `tests/routers/test_screening_api.py`、`tests/engine/workflow/test_service_workflow_nodes.py` |
| 条件筛选保留末根日线来源、范围限定 CN | `app/services/screening_service.py::ScreeningService.run` 与 `execution.py` | `tests/data/test_screening_as_of.py` |
| 实际行情日、条件来源、可选因子日期 | `frontend/src/components/Workflow/ServiceRunResults.vue` | [三只股票的浏览器结果与回归命令](../research/2026-12-19-workflow-run.md) |

沿用原筛选记录结构，不回写过去未保存的来源。旧结果未记录来源时仍显示未知。
