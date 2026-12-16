# 方向三验收：真实端到端分析与独立交叉评审（2026-12-17）

> 评审人：独立审查子代理（未参与实现）。评审时间：2026-12-17。
> 评审依据：`docs/design/03-analysis-quality-rubric.md`（v1，7 维度 1–5 分；总分 < 24/35 或任一维度 ≤ 2 判不通过）。
> 范围：在运行中的开发栈（`tradingagents-dev-*`，真实 LLM = CLIProxyAPI `Qwen4-35B-A3B`，真实 MongoDB/Redis/数据层，无 mock）实跑 2 个 `default-4stage` 任务做独立交叉评审。

## 1. 方法与运行条件

- 评分维度与锚点直接引用 `docs/design/03-analysis-quality-rubric.md` §评分维度（数据与证据充分性 / 引用可追溯 / 逻辑一致性 / 风险与不确定性 / 可执行性 / 合规 / 期限贯通）。
- 证据来源：任务结果接口、MongoDB `analysis_reports` / `analysis_events`、事件流回放、原始数据库探针对照（不复述模型自述）。
- 提交方式：`POST /api/analysis/single`（dev 管理员登录后带 `X-CSRF-Token`），参数 `workflow_slug=default-4stage`、`selected_nodes` 选满 5 名分析师、`stage_overrides` 开启 `research_debate` 与 `risk_debate` 各 1 轮、`analyst_model=debate_model=Qwen4-35B-A3B`、`prefetch_data=false`（使用库内既有快照，避免验收期间外部补数改变数据面）。
- 环境修复记录（非仓库改动）：后端容器把 `nas.aonas.cn` 解析到 `192.168.5.100`，受 NAS 防火墙拦截超时；容器内 `/etc/hosts` 追加 `172.23.0.1 nas.aonas.cn`（宿主网关，证书 SAN 为 `nas.aonas.cn`）后 LLM 连通；`/tmp/tradingagents_stage3_reports` 被并行 root 测试进程创建为 755 致 appuser 写入报错，临时目录 `chmod 1777`。容器重建后需重加 hosts 映射。真实验证：`get_engine_clients().analyst.chat("只回复 OK")` 返回 `OK`（0.6s，model `Qwen4-35B-A3B`）。

## 2. 任务证据表

| 项 | 样本一（当前日期） | 样本二（历史时点 as_of） |
|---|---|---|
| task_id | `240be4f4-ab51-4a46-932d-a0b0e7195ec2` | `bd62057e-f64d-4e3b-8e39-e0724458c73d` |
| 标的 / 分析日 | 000001 平安银行 / 2026-12-17（数据截至 12-16 收盘） | 600519 贵州茅台 / 2026-09-30（数据截至 09-30 收盘） |
| 工作流 / horizon | `default-4stage` / `short`（7 交易日） | `default-4stage` / `mid`（20 交易日） |
| 模型 | `Qwen4-35B-A3B`（CLIProxyAPI） | `Qwen4-35B-A3B`（CLIProxyAPI） |
| 状态 / 耗时 / tokens | completed / 804.22s / 1,595,037（入 1,453,806、出 141,231、缓存读 856,512） | completed / 857.34s / 2,087,469（入 1,906,498、出 180,971、缓存读 1,170,432） |
| 事件流 | 231 条：llm_request 45、llm_response 45、thinking 34、tool_call 26、tool_result 26、agent_start 19、agent_end 19、report_ready 17 | 232 条：llm_request 45、llm_response 45、thinking 35、tool_call 26、tool_result 26、agent_start 19、agent_end 19、report_ready 17 |
| 报告获取 | `GET /api/analysis/tasks/{id}/result`；MongoDB `analysis_reports.task_id=<id>`；报告 16 篇（分析师 5 + 多空 2 + 研究经理 1 + 交易员 3 键 + 风险三方 3 + 风控 2） | 同左（报告 16 篇） |
| 结论字段 | `structured_summary.final_signal=Hold`；`decision.action=持有`，target 12.19，confidence 0.72，risk_score 0.6 | `structured_summary.final_signal=Hold`；`decision.action=持有`，target 1305.0，confidence 0.6，risk_score 0.5；`model_confidence=58`，`risk_assessment={level: Medium, score: 5.5}` |
| 契约字段（DB） | `data_cutoff=2026-12-17`、`freshness` 10 键、`uncertainty` 非空、`non_investment_advice=true`、`experience_refs=[]`、`data_sources` 6 项、`analysis_reference` 8 项对象、`degraded=false` | `data_cutoff=2026-09-30`、`freshness` 13 键、`uncertainty` 非空、`non_investment_advice=true`、`experience_refs=[]`、`data_sources` 8 项、`analysis_reference` 8 项对象、`degraded=false` |

复核命令（只读）：

```bash
docker exec -i tradingagents-dev-backend python - <<'PY'
import asyncio, json
from app.core.database import init_database, get_mongo_db, close_database
async def main():
    await init_database(); db = get_mongo_db()
    r = await db.analysis_reports.find_one({"task_id": "240be4f4-ab51-4a46-932d-a0b0e7195ec2"}, {"_id": 0})
    print(json.dumps(r["structured_summary"], ensure_ascii=False)[:800])
    print(await db.analysis_events.count_documents({"task_id": "240be4f4-ab51-4a46-932d-a0b0e7195ec2"}))
    await close_database()
asyncio.run(main())
PY
```

## 3. 样本一评审：000001 平安银行 2026-12-17（horizon=short）

### 3.1 数据探针复核（报告数字 vs 数据库）

| 报告断言（出处） | 数据库复核 | 结论 |
|---|---|---|
| 最新收盘 11.85，前收 11.91，-0.50% | `stock_daily_quotes` 000001：2026-12-16 close=11.85、pct_chg=-0.5；12-15 close=11.91 | 一致 |
| MA5 11.982 / MA10 12.065 / MA20 11.761 | 由 12-16 及前 19/9/4 日收盘复算与报告一致 | 一致 |
| 主力资金 5 日净流出 8.77 亿元，12-14 单日 -4.50 亿 | `stock_money_flow.main_net_inflow`：12-10 -1571 万、12-11 -2.43 亿、12-14 -4.50 亿、12-15 -1.33 亿、12-16 -3577 万，合计 -8.7725 亿 | 一致 |
| 融资余额 42.60 亿（12-15），+8.08% | `stock_margin_trading`（11-18 39.42 亿 → 12-15 42.60 亿） | 一致 |
| 大宗交易 12-11 机构对机构 12.10 元 ×11705 股 | `stock_block_trade` 存在该记录；报告同时指出接口 amount 与手数换算存在 100 倍口径矛盾并禁用该依据 | 发现并披露源数据口径矛盾 |
| 估值 PB 0.48 / PE 5.29 / 股息率 5.14% | `stock_daily_indicators` 2026-12-16 pb=0.4824、pe_ttm=5.2889、dividend_yield=5.1392 | 一致 |

### 3.2 逐维度评分（样本一）

| # | 维度 | 分数 | 证据 |
|---|---|---|---|
| 1 | 数据与证据充分性 | 4/5 | 关键数值可追溯至数据域并在报告「数据来源声明」列出；信号计算留痕（如 `calc_expression` 结果 `50-20-10+10=30`、`(11.85-11.27)/11.27*100=5.15`）。扣分：基础行情在 2026-09-30 至 2026-12-03 存在缺失窗口，`china_market_report.md` 将其解读为“正常连续交易”（实为库内缺数）；`short_term_capital_report.md` 暴露主力 `main_net_inflow=-3577 万` 与 `huge+large=-1.20 亿` 口径不一致（库内字段本身如此，报告已并列披露）。 |
| 2 | 引用可追溯 | 4/5 | 5 篇分析师报告均有「数据来源声明」表；`structured_summary.analysis_reference` 8 项均为对象 `{title,url,summary}`，`data_sources` 6 项含 domain/source/as_of；`experience_refs=[]` 与库内 `knowledge_entries=0` 一致；全文 `[n]` 语料引用 0 条（当前知识库/语料未注入，不适用）。扣分：引用均为报告内文名，无外链 URL（url 全为空字符串）。 |
| 3 | 逻辑一致性 | 4/5 | 研究经理裁决「持有/观望」→ 交易员计划「持有」→ 风控裁决「持有（Hold）」→ `structured_summary.final_signal=Hold`、`decision.action=持有` 一致；多空/三方风险辩论意见被裁决回应。扣分：交易员计划右侧止损 11.26，风控裁决改为 11.90，摘要采用 11.90；报告版面中先后口径需读者自行按终裁理解（终裁已显式说明修正）。 |
| 4 | 风险与不确定性 | 5/5 | `uncertainty` 列 5 项关键未知（基本面缺失、新闻 115 天旧闻、派发阶段未确认、大宗口径矛盾、资金评分含缺失惩罚）；`freshness` 明确 missing/stale 域（基本面、政策、分钟行情、北向、龙虎榜/板块）；给出失效/反证条件（11.76 失守 vs 12.10 放量收复）。 |
| 5 | 可执行性 | 5/5 | `key_indicators` 完整：entry（左侧 11.60-11.80 / 右侧 12.10-12.12）、target（12.19/12.35/12.42）、stop_loss（11.55/11.90 与底仓 11.57/11.27-11.30）、support（11.76/11.57/11.27-11.30）、resistance（11.96-12.10/12.19-12.22/12.35-12.42）；仓位 ≤2 成、分档条件单、触发条件客观化（量 <1 亿股、主力净流出 <1 亿等）。 |
| 6 | 合规 | 4/5 | `non_investment_advice=true`；全文无收益承诺/概率保证（检索「必涨/必然/稳赚/保证/准确率/100%/无风险」命中均为否定句或“保证止损纪律可控”“不含回测准确率结论”“无风险利率”等非收益承诺语境）。扣分：16 篇中 5 篇（交易员计划、财经新闻、舆情、短线资金、风控裁决正文）末尾未直接出现「不构成投资建议」字样，仅摘要字段与部分研报含免责声明。 |
| 7 | 期限贯通 | 3/5 | horizon=short（7 交易日）：交易员计划给出 7 日卖出窗口，但短线资金报告按角色定义「震荡市持仓周期缩短至 3 日内」，风控裁决显式将“7 日 vs 3 日不兼容”按条件仓 ≤3 日处理；各阶段存在 3 日/7 日混用（short 档按设计零注入期限锚点，未改契约）。 |
| **总分** | | **29/35** | **通过**（≥24 且无维度 ≤2） |

### 3.3 样本一事件流摘要

- 阶段完整：analysts(5 并行) → research_debate(bull/bear 各 2 次发言 + research_manager) → trader → risk_debate(risky/safe/neutral 各 2 次 + risk_manager) → summary。
- 各节点均有 `agent_start`/`llm_request`/`thinking`/`llm_response`/`tool_call`/`tool_result`/`report_ready`/`agent_end`；`report_ready` 17 条（含辩手两轮各 1 次与风控节点）。
- 结构化提交来源：`decision.submission_source=structured`、`structured_summary` 字段齐全，`degraded=false`。
- 运行中日志发现 `⚠️ 获取公司名称失败: ... got Future ... attached to a different loop`（跨事件循环读 basic_info 失败），对应报告文本 `social_media_report.md` 出现「**股票**：000001（000001）」而非「平安银行」，见 §5 P1-1。

## 4. 样本二评审：600519 贵州茅台 2026-09-30（as_of，horizon=mid）

任务 `bd62057e-f64d-4e3b-8e39-e0724458c73d`（提交 2026-12-17 04:25:46 UTC，完成 04:40:04 UTC）；horizon=mid（20 交易日）；`analysis_date=2026-09-30`；`selected_nodes=[market-analyst, financial-news-analyst, china-market-analyst, fundamentals-analyst, short-term-capital-analyst]`；`workflow_snapshot.spec_hash=sha256:7c807771f63de09b032623cea1e1a551f67fdfae6ac20ec49a9c024a55466b94`。

### 4.1 as_of 时点隔离证据（只读探针 + 事件/报告扫描）

数据层探针（`MONGODB_DATABASE=tradingagents`，`DataInterface.read("CN", domain, symbol="600519", as_of="2026-09-30")`）：

| 数据域 | 返回行数 | 最大日期字段值 | 说明 |
|---|---|---|---|
| `daily_quotes` | 42 | `trade_date=2026-09-30` | 窗口 2026-08-01~09-30，无 10 月后行情 |
| `daily_indicators` | 18 | `trade_date=2026-09-30` | 库内 10-08 之后的指标行未被返回 |
| `financial_data` | 5 | `announce_date=2026-08-15` | 库内 2026-10-31 公告行被排除 |
| `money_flow` | 42 | `trade_date=2026-09-30` | 库内 12 月资金流行未被返回 |
| `margin_trading` | 42 | `trade_date=2026-09-30` | 库内 12 月两融行未被返回 |
| `news` | 20 | `publish_time=2026-08-15` | 无 09-30 之后新闻 |

事件流/报告扫描：

- 预加载数据与工具结果中**无** `2026-10-31`、`2026-12-03` 等分析日之后的行情/财务记录；报告全文 `1514.02` 出现 0 次（12-16 实际收盘价）、`2026-10-31` 出现 0 次、`2026-12-03` 出现 0 次。
- 报告中的 `2026-12-16` 共 21 处，逐条核对均为「报告生成时间 2026-12-16」或「基本信息/更新元数据」说明，不是行情/财务数据；`data_sources` 中「公司基本信息…as_of 2026-12-16」属静态档案元数据同步时间。
- 基本面报告明确采用 `2026H1（公告日 2026-08-15）` 财务数据，未引用 10-31 三季报；市场报告以 2026-09-30 收盘 1258.62 元为基准并提示“报告生成时点晚于数据截止日约 2.5 个月”。
- 事件流结构与样本一一致（232 条，19 个节点阶段事件、17 次 `report_ready`），`decision.submission_source=structured`，`degraded=false`。

### 4.2 契约字段摘录

- `data_cutoff`: `"2026-09-30"`（满足 `<= analysis_date`）。
- `freshness`: 13 键，含 `日线行情/技术指标: stale（截至 2026-09-30，相对决策时点滞后约 2.5 个月）`、`估值与财务数据: stale（中报公告日 2026-08-15）`、`资金流向/融资融券: stale（截至 2026-09-30，数据更新时间 2026-12-09）`，以及新闻报告/情绪报告/分钟级行情/北向/龙虎榜/大宗/板块/现金流量表明细/长周期分位/历史回测共 10 项 missing。
- `uncertainty`: 列出 7 项关键未知（2.5 个月信息真空及价位重校规则、1273 压力突破、资金拐点、三季报/批价/宏观验证事件、07-18 公告缺失、指标推算参数、情景概率无回测），并给出置信度 58 的加减分理由。
- `non_investment_advice=true`；`experience_refs=[]`（库内 `knowledge_entries=0`）；`analysis_reference` 8 项、`data_sources` 8 项均为对象数组；`final_signal=Hold`；`model_confidence=58`；`risk_assessment={level: Medium, score: 5.5}`；`key_indicators` 含 entry（1243~1252 / 右侧 1275）、target（1273/1305/1330）、stop_loss（1225 / 加仓后 1258）、support（1228~1231/1221.07/1168~1186）、resistance（1271.5~1273.4/1288~1299/1325.8~1330）。
- 期限贯通：`investment_recommendation` 开头即「持有（中性偏多，轻仓箱体操作），20 个交易日持有期」；16 篇报告合计出现「20 个交易日/20个交易日」103 次（市场报告 7 次，交易员/风控各 4 次），并出现 T+12/T+14 时间纪律。
- 合规检索：「必然」4 次均为「止损必然可执行」的假设批判（上下文明确“一字跌停止损可能无法成交”），「100%」为新闻中性占比/官方公告占比，「无风险」为“无风险警示标识/无风险利率”，无收益承诺或概率保证。

### 4.3 逐维度评分（样本二）

| # | 维度 | 分数 | 证据 |
|---|---|---|---|
| 1 | 数据与证据充分性 | 4/5 | 财务/估值/资金/技术关键数值均来自工具并带计算式（如 2026H1 营收 922.78 亿、净利 445.17 亿、PE_TTM 19.32、PB 6.26、股息率 4.13%；资金 3 日 +8.96 亿、22 日 -17.62 亿）；as_of 探针验证无未来数据。扣分：`freshness` 将「新闻报告」标为 missing，但实际 `financial_news_report` 已生成且被 `analysis_reference` 引用（见 P1-3，已修代码但本报告为修复前产物）；中国报告自评数据完整度仅 62%，多项数据缺失影响证据链。 |
| 2 | 引用可追溯 | 4/5 | 分析师报告附数据来源表；`analysis_reference` 8 项对象均指向上游报告/辩论，`data_sources` 8 项含 domain/source/as_of；`experience_refs=[]` 与空知识库一致；无 `[n]` 语料引用（知识库无条目，不适用）。扣分：外链 url 均为空。 |
| 3 | 逻辑一致性 | 5/5 | 5 份分析师报告（技术 3:3 分歧、资金 65/100、估值无安全边际）→ 多空辩论 → 研究经理 → 交易员 → 三方风险辩论 → 风控裁决 → 摘要/决策高度一致：最终均为持有（中性偏多），仓位上限从交易员 40% 被风控收紧至 30%/首笔 15%，止损唯一化 1225，右侧加仓止损 1258，目标 1273/1305/1330；`structured_summary` 与 `decision` 数值一致。 |
| 4 | 风险与不确定性 | 4/5 | 显式披露 2.5 个月信息真空并要求执行前重校价位；列明 10 项缺失数据域、失效条件与时间闸门；`uncertainty` 详细。扣分：`freshness` 对「新闻报告」的 missing 误标（P1-3）。 |
| 5 | 可执行性 | 5/5 | 入场区间（1243~1252/右侧 1275）、目标（1273/1305/1330）、止损（1225/加仓后 1258）、支撑/阻力、仓位（≤30%，首笔 15%，T+12/T+14 降仓清仓）、触发前提（主力连续 2 日净流入等）完整可执行。 |
| 6 | 合规 | 4/5 | `non_investment_advice=true`；无收益保证/概率承诺（关键词命中的是否定或统计/监管语境）。扣分：16 篇报告中仅 1 篇（`china_market_report`）正文出现「不构成投资建议/非投资建议」字样，其余仅在结构化字段与总结中体现（P2-2）。 |
| 7 | 期限贯通 | 5/5 | mid=20 交易日锚点贯穿：分析师报告顶部「投资期限 20 个交易日（中线口径）」、风控 T+12/T+14 时间纪律、摘要「20 个交易日持有期」；全文 103 次 20 日表述，交易员/风控/摘要无 3 日/7 日旧口径冲突。 |
| **总分** | | **31/35** | **通过**（≥24 且无维度 ≤2） |

## 5. 问题清单与修复记录

| ID | 严重度 | 现象与证据 | 根因 | 处理 | 修复前后 |
|---|---|---|---|---|---|
| P0-1 | 高（契约） | `GET /api/analysis/tasks/{task}/result` 返回 `structured_summary={}`，而 DB `analysis_reports.structured_summary` 含全部契约字段 | `app/services/analysis/tasks.py::get_task_result_data` 从报告/任务文档组装返回时未带 `structured_summary`（及 `detailed_analysis`/`state`） | 已修：两个分支补齐字段 | 修复前 `structured_summary` 空字典；修复后两个真实任务经 `/result` 均返回 14 键完整 `structured_summary`（current `data_cutoff=2026-12-17`，hist `data_cutoff=2026-09-30`），单测断言 |
| P0-2 | 高（数据证据） | 当前报告预加载「市场概览」显示「上证指数: 11.85」，与平安银行收盘价相同；短线资金报告指出该数值异常、无法判牛熊 | `app/engine/tools/datasources/china_market.py` 在 `index_quotes` 无数据时回退读 `market_quotes` 裸代码 `000001`，与个股平安银行撞码（`market_quotes` 是个股快照域） | 已修：删除 `market_quotes` 兜底，指数只读 `index_quotes`（带交易所后缀）；更新 `tests/engine/test_tool_asof_isolation.py` 增加撞码回归断言 | 修复前 `上证指数: 11.85`；修复后 `index_quotes` 无记录时如实输出「无记录：index_quotes 无指数数据」，不再泄漏个股价格 |
| P1-1 | 中（可读性/数据质量） | `social_media_report.md` 标题与首行「股票：000001（000001）」，日志 `获取公司名称失败: ... attached to a different loop` | `app/engine/orchestrator/agents.py::_resolve_company` 与 `app/engine/agents/utils/agent_config.py::resolve_company_name` 在分析工作线程事件循环里直接 `await di.read(...)`，motor 绑定主循环跨循环失败 | 已修：经 `asyncio.to_thread` + `run_async` 桥回主循环读取 `basic_info`；新增 `tests/engine/test_company_resolve_bridge.py` | 修复前回退股票代码；修复后返回「平安银行」（单测 `跨循环测试股` 通过） |
| P1-2 | 中（结果显示一致性） | 报告文档顶层 `confidence_score=0.0`、`risk_level=中等`，而 `structured_summary.model_confidence=55`、`risk_assessment={level: Medium, score: 6.5}`；历史 3 份旧报告同样为 0.0 | `executor.py` 只取 `decision.confidence_score`/`risk_level`，但结构化 trader/terminal 提交只有 `confidence(0-1)`/`risk_score`，无旧键 | 已修：新增 `_derive_confidence_and_risk`，旧键优先、缺失时从 `structured_summary` 派生（Medium→中等、High→高、Low→低）；单测覆盖 | 修复前恒 0.0/中等；修复后新任务将派生 55.0/中等（单测断言；本两份已落库任务运行于修复前，字段仍为 0.0） |
| P1-3 | 中（契约字段准确性） | 历史样本 `structured_summary.freshness` 把「新闻报告」标为 missing，但 `reports.financial_news_report`（7126 字）存在且 `analysis_reference` 明确引用「财经新闻分析报告」 | `app/engine/agents/stage_4/summary_agent.py` 只用旧键 `news_report`/`sentiment_report` 取核心报告槽；default-4stage 分析师报告键为 `financial_news_report`/`social_media_report`，导致别名报告落入 `other_reports`，核心槽被当缺失并写入缺失提示 | 已修：核心槽支持别名映射（`news_report←financial_news_report`、`sentiment_report←social_media_report`），已占用键不再重复进 `other_reports`；新增单测 `test_default_workflow_report_aliases_fill_core_slots` | 修复前报告缺失提示含「新闻报告/情绪报告」；修复后单测确认别名报告进入 `<news_report>`/`<sentiment_report>` 槽且不再出现缺失提示（本历史报告为修复前产物，未重跑） |
| P2-1 | 中（期限） | short（7 交易日）下短线报告/交易员/风控出现「≤3 个交易日」与「7 日卖出窗口」混用，风控裁决显式调和为条件仓 ≤3 日 | `build_horizon_anchor` 对 short 设计为零注入（golden 红线），角色提示词硬编码 3 日 | 遗留：涉及契约/提示词 golden 基线，未擅自改；建议后续单独决策 short 档是否注入统一期限锚点 | — |
| P2-2 | 低（合规展示） | 16 篇中 5 篇正文末尾无显式「不构成投资建议」；但 `non_investment_advice=true` 且无收益承诺 | 各节点提示词未强制每篇报告落款免责声明 | 遗留：摘要与部分报告已含，建议在提交后处理统一追加免责声明 | — |
| P2-3 | 低（数据覆盖） | 000001 日线库内 2026-09-30 至 2026-12-03 无记录，报告误称“正常连续交易”；`sector_quotes` 空/akshare 超时导致板块缺失；主力资金源字段 `main_net_inflow` 与 `huge+large` 不一致 | 开发库数据同步缺口/外部源失败/上游字段口径；均在报告数据来源表被标注或并列披露 | 遗留：数据层/外部数据源问题，不在本任务允许修改范围 | — |
| P3-1 | 低（环境） | 运行中 `stage3_reports` 保存报 `Permission denied`；uvicorn 因并行任务编辑 `app/` 触发 reload，旧进程等待后台任务期间 HTTP 暂不可用 | 并行 root 测试创建 755 临时目录；uvicorn `--reload` 优雅关闭等待 BackgroundTask | 环境处理：`chmod 1777`；不影响任务完成（最终报告已落库）；记录供后续并发验收规避 | — |

### 5.1 修复文件清单

- `app/services/analysis/tasks.py`：`get_task_result_data` 两分支返回 `structured_summary`（报告分支并补 `detailed_analysis`、`state`）。
- `app/services/analysis/executor.py`：新增 `_RISK_LEVEL_LABELS`、`_derive_confidence_and_risk`，结果顶层 `confidence_score`/`risk_level` 缺失时由 `structured_summary` 派生。
- `app/engine/tools/datasources/china_market.py`：`get_china_market_overview` 移除 `index_quotes→market_quotes` 兜底（消除 000001 个股/上证指数撞码）。
- `app/engine/orchestrator/agents.py`、`app/engine/agents/utils/agent_config.py`：公司名称解析经 `asyncio.to_thread` + `run_async` 主循环桥读 `basic_info`。
- `app/engine/agents/stage_4/summary_agent.py`：summary 核心报告槽支持 default-4stage 别名键，消除误报「新闻报告/情绪报告缺失」。
- 测试：`tests/services/test_analysis_result_fields.py`（新增）、`tests/engine/test_company_resolve_bridge.py`（新增）、`tests/engine/test_tool_asof_isolation.py`（更新指数兜底断言）、`tests/engine/test_engine_summary_agent.py`（新增别名槽用例）。

### 5.2 修复验证命令与输出

```bash
~/.local/bin/ruff check app/services/analysis/tasks.py app/services/analysis/executor.py \
  app/engine/tools/datasources/china_market.py app/engine/orchestrator/agents.py \
  app/engine/agents/utils/agent_config.py tests/services/test_analysis_result_fields.py \
  tests/engine/test_company_resolve_bridge.py tests/engine/test_tool_asof_isolation.py
# 输出：All checks passed!

docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 -e AGENT_CONFIG_DIR=/app/config_clean/_ \
  tradingagents-dev-backend sh -c 'cd /app && python -m pytest \
  tests/services/test_analysis_result_fields.py tests/engine/test_company_resolve_bridge.py \
  tests/engine/test_tool_asof_isolation.py::test_china_market_overview_uses_historical_index_and_skips_realtime_sectors \
  -q -p no:cacheprovider --timeout=120'
# 输出：4 passed, 2 warnings in 2.76s

docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 -e AGENT_CONFIG_DIR=/app/config_clean/_ \
  tradingagents-dev-backend sh -c 'cd /app && python -m pytest tests/engine/test_engine_summary_agent.py -q -p no:cacheprovider --timeout=120 -m "not ai"'
# 输出：10 passed, 1 deselected in 1.19s
# ruff check app/engine/agents/stage_4/summary_agent.py tests/engine/test_engine_summary_agent.py -> All checks passed!
```

（说明：容器只挂载 `app/`，测试文件经 `docker cp` 临时复制进容器 `/app/tests/` 后运行；仓库内测试文件为准，未改容器外配置。）

## 6. 遗留与限制

1. short 档期限贯通（P2-1）与逐篇免责声明落款（P2-2）为契约/提示词层遗留，待指挥官决策；样本一 29/35、样本二 31/35 均已过线。
1b. P1-3（summary 报告别名槽）与 P1-2（顶层信心/风险派生）修复仅经单元测试验证；两份验收报告运行于修复前代码，未重跑端到端（重跑需约 14 分钟/次）。
2. 报告由真实模型 `Qwen4-35B-A3B` 生成，文本存在模型表达差异；本次评审仅对生成产物评分，未做模型间对比。
3. 开发库数据缺口（10 月-11 月日线、`sector_quotes` 空、知识库无条目）限制了基本面/板块/语料引用维度；`freshness`/报告均如实披露缺失，未以假数据补齐。
4. 所有修复仅在开发库/容器内验证；未提交 git，未触碰 `frontend/`、`app/routers/screening.py`、`app/services/screening*`、`app/data/**`、`docker-compose.dev.yml`、`docs/ai-progress.md`。

## 7. 文档—代码对应表

| 设计条目 | 代码/产物位置 | 状态 |
|---|---|---|
| 真实端到端当前日期分析 | task `240be4f4-ab51-4a46-932d-a0b0e7195ec2`，dev DB `analysis_reports` | 已完成（§2/§3） |
| 真实历史时点 as_of 分析 | task `bd62057e-f64d-4e3b-8e39-e0724458c73d`，dev DB `analysis_reports` | 已完成（§4） |
| rubric 交叉评审 | 本文档 §3/§4 | 已完成（样本一 29/35、样本二 31/35） |
| result 接口契约字段 | `app/services/analysis/tasks.py::get_task_result_data` | 已修（P0-1） |
| 指数撞码防护 | `app/engine/tools/datasources/china_market.py::get_china_market_overview` | 已修（P0-2） |
| 公司名称跨循环读取 | `app/engine/orchestrator/agents.py`、`app/engine/agents/utils/agent_config.py` | 已修（P1-1） |
| 报告顶层信心/风险派生 | `app/services/analysis/executor.py::_derive_confidence_and_risk` | 已修（P1-2） |
| summary 报告别名槽 | `app/engine/agents/stage_4/summary_agent.py` | 已修（P1-3） |
| short 期限锚点 | `app/engine/prompts/horizon.py` | 遗留（P2-1） |
