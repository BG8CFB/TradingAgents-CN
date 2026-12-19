# 大宗逐笔金额与分析报告核验 v1.0

## 问题与裁定

分析验收样本 300750，基准日 2026-11-09，任务 5c028e43-8109-497d-ba24-aba35bd7b398。原报告大宗段落把 11-05 的 64,985,200 元写成了 65,985,200 元，另一个分项 50,593,900 元，声称合计 115,579,100 元。表中合计与原始两笔一致，正文两项实加为 116,579,100 元。后续按[逐笔契约](01-block-trade-detail.md)重新获取该日期还有第三笔 78,399,400 元，三笔合计 193,978,500 元。已发布报告和当时留存的引证保留原样，不能把后来新取得的记录倒填为原始证据。

## 规则

1. `get_block_trade` 保留现有 ToolResult JSON，data 仍是 JSON 数组字符串。单股和市场路径都请求至多 51 条，只展示最前 50 条，若有第 51 条必须标记截断。成功时补充 `block_trade_scope` 对象，含 `shown`、`truncated`、`legacy`（有非 grouped 的旧明细）、`incomplete_amounts`（任一逐笔金额缺失、非有限或为负）。用 suggestion 提醒单位和不完整的情形，明确文内合计仅限所列样本，不能当全市场或全天成交额。旧 Tushare 未知单位沿用空值，禁止补零。读取错误或补数失败走 error，正常空记录才是 no_data，禁止将异常原文带入返回。保持原先时点边界。
2. 证据按同一次工具结果解析，不再联网二次取数。只对同一股票、有效交易日且不晚于截止日、标记 grouped 的可信金额生成按日核对数字。Decimal 计算，两位以内小数，单位元。限于最多 50 笔，不根据截断摘录重建事实。遇到未知来源、空值或截断时不声称完整。分析师提示含同一 [D编号]、日、笔数、逐笔金额与所列合计，保留原始交易额证据。报告、历史任务与其他类别的引证契约不变。
3. 提交校验只拒绝确定冲突。限同句、明确两笔人民币精确数与合计的算式，及有同一证据编号、日期且明确覆盖全部所列样本的金额与可信事实冲突。范围、约数、其他币种、万元/亿元、交易价格、股数、混合用途与无法判断的叙述不据此拒绝。算术矛盾无需来源即可判定。没有可信事实不得凭空生成“正确”金额。禁止笼统匹配全文数字或覆盖原文。
4. submit_report 在写 SubmissionBox、写黑板、发成功事件之前返回可纠正错误，允许在原轮次预算内更正。fallback_text 和直接正文也要经过相同校验，仍有确定冲突时替换为明确失败占位并清空相关结构化字段，阻止有误数字继续进入后续节点和摘要。沿用 report_failed 机制。保留失败原因、重试和证据，但不得把被拒内容伪装成成功的分析结论。
5. 验收覆盖原报告反例、同一时点的更正样本、真实 MongoDB 工具读取、截断、旧版/缺失金额、错误与正常空值、精确与模糊金额、成功和失败事件。用真实网页模型新建分析、单独评审，核对页面与导出。通过只能说明这些规则和样本通过，不能推断所有自然语言数字或未来预测均正确。回退仅回退对应代码提交，保留原始报告。

### v1.1 金额校验接口

- 由 `app/engine/orchestrator/block_trade_review.py` 暴露纯函数 `build_block_facts(envelope, *, symbol, as_of)`。data 为原工具 JSON 数组字符串，须有合法 block_trade_scope，shown 与实际数量一致且没有截断、历史旧记录、金额不完整。交易代码与当前分析标的一致，日期按 YYYY-MM-DD 校验。任一无效或有歧义的输入返回空字典。返回类型 `dict[str, list[str]]`，日期降序，每日按原顺序保留非负金额十进制字符串，元为单位，不能去重等额交易。只写入有对应 [D编号] 的证据项 block_trade_facts，核验时直接使用已解析的同一份证据。
- `format_block_review(evidence)` 输入证据列表，生成可直接使用的简短中文多行提示，包含来源标记、日期、笔数与逐笔、样本合计（元）。缺数据返回空串。
- `block_amount_issue(content, evidence=())` 返回空串或简短固定的中文纠错提示。对明确“大宗”或“机构专用卖单”上下文、同一短句“两笔…（65,985,200 与 50,593,900 元，合计 115,579,100 元）”以及逗号、加号、中文和阿拉伯笔数变体，进行严格 Decimal 验算。仅校验显式精确人民币分项与总数。若同一大宗句明确给出日期和 [D编号]、所列两笔/共两笔且对应证据当日恰好两笔，可额外比较两笔无序金额，保留重复。断言不得跨段、跨不同 [D编号] 或从例外语气中猜金额。禁止套到其他交易和一般数字。对结构化表格的任意单元格、外币和粗略估值不承诺核验。
- `get_block_trade` 的全市场分支保留只读标准库行为，个股分支按需刷新。错误只返回安全类别。该版本不改变持久历史报告或重新请求数据。

### v1.2 提交与降级接线

`SubmissionBox` 增加可选 `evidence` 字段，默认空元组。分析师在创建时传入预加载证据，其他节点由 `make_submit_report_tool` 从当前 state["_data_evidence"] 按报告分组的条目中收集已有证据。相同编号及内容只需一份，有歧义不做数值匹配。独立算术检查在 `validate_submission` 执行，先于任何按节点类型提前返回，结构化正文和总结的主要文本字段均要覆盖。不改变既有工具参数 schema。正式提交出现确定错误抛 SubmissionError，保留修正机会。未成功提交的文本若仍有冲突，`finalize_submission` 返回以“❌ 分析失败”开头的固定原因，字段清空，不包含错误数字。正常的已提交报告优先于对话收尾。调用链不得把原始冲突正文继续当作结构化结论。

金额事实中的标准十进制字符串固定两位小数，不对分以下精度做舍入。显式等号同“合计”。源金额不全、旧数据或截断，不生成可比事实。相关范围提示保留在工具输入中。

### v1.3 复核边界

只拦截同一句中金额、范围与两笔之和均明确的算术矛盾。出现“或不止两笔”、佣金等其他费用、成交价分别为、不同日期混用等歧义时，不把它们判为同一日同一对金额证据错误。紧随完整金额表达式之后的市场走势预测不消除已经明确的算术冲突。不要从符号错位、币种、价格或其他数据猜测人民币金额。

总结、交易员等节点对结构化结果中所有实际返回的文本值逐项核验，包括列表内文本和风险描述。直接返回的合法 JSON 与提交工具遵守相同约束，允许正文中其他字段很长。拒绝后成功重提仅发布一次正确结果。未成功提交时按现有失败事件与占位文案处理，不能向报告、结构化结果传播错误数字。复用现有取证和提交路径，无关分析师的证据不能填充本节点缺失的证据。

#### 总结节点的事件边界

总结结果一贯保存在 `structured_summary`，没有普通报告键。若降级文本为确定的金额冲突占位，保留明确的金额核验失败说明，令 degraded 为真，发出一条键为 `structured_summary` 的 report_failed，事件只有固定原因。不得在 reports 字典额外创建一份总结、将校验失败误报为 JSON 语法错误，或将兜底信号用来评估方向。直接返回的对象与 JSON 代码块使用同一个解析入口。

## 文档与代码对应表

| 范围 | 落点 | 回归 |
|---|---|---|
| v1.0 样本范围和缺失 | `app/engine/tools/datasources/china_market.py::get_block_trade`、`app/engine/tools/common/tool_result.py` | `tests/data/test_block_trade_tool_coverage.py` 在真实库检查多一条、旧记录、未齐金额、空结果与边界 |
| v1.1 同源金额与复核表 | `app/engine/orchestrator/{agents,data_evidence,block_trade_review}.py` | `tests/engine/test_block_trade_review.py` 校验逐笔、十进制、金额与单价、假设、费用、范围和冲突编号 |
| v1.2 至 v1.3 提交与总结 | `app/engine/orchestrator/workflow/submission.py`、`app/engine/agents/stage_4/summary_agent.py` | `tests/engine/test_block_trade_submission.py`、`tests/engine/test_report_event_integrity.py` 经提交工具与真实事件库验证拒绝、重提、降级及 JSON 内嵌文本 |

## 验收（2026-12-19）

- Miniconda tradingagents、开发容器及隔离库。运行 `python -m pytest tests/data/test_block_trade_tool_coverage.py tests/engine/test_tool_asof_isolation.py tests/engine/test_tool_layer_states.py tests/data/test_block_trade_groups.py tests/engine/test_block_trade_review.py tests/engine/test_block_trade_submission.py tests/engine/test_report_event_integrity.py tests/engine/test_data_evidence.py tests/engine/test_engine_summary_agent.py tests/engine/workflow/test_submission_e2e.py tests/engine/workflow/test_submission.py tests/engine/workflow/test_summary_input_scope.py tests/engine/test_engine_dynamic_analyst.py tests/engine/test_comparable_evidence_windows.py tests/engine/test_daily_evidence_stats.py tests/engine/workflow/test_golden_equivalence.py -q -rs` 得 `319 passed, 1 skipped, 26 warnings in 102.14s`。测试套件的原生模型调用缺少 DEEPSEEK_API_KEY 或 ARK_API_KEY，未执行。Ruff 检查成功，lint-imports 四项通过。
- 从五次过去运行读取 15 份报告，离线复核仅命中上文任务的 8123 字符短线资金报告。原文拒绝、降级判为 invalid。只在内存改正分项后，算术检查接受该句。这一步不验证数据完整性。另用只读工具取 300750 从 11-02 至 11-09 的 8 笔，未截断、无旧记录或缺额。预加载核验报告按日列出 3、1、4 笔。
- 从网页提交任务 `ff40652f-ecd6-4204-9691-9e59781c85a8`，报告 `300750_20261219_100304`。测试环境使用 Claude Code 的 deepseek-flash 真实推理，截止 2026-11-09，两个分析师、交易员、总结均有内容。63 条事件，市场报告在序号 26 就绪，序号 32 的错误是第二次提交被拒，原始内容保留。资金流、龙虎榜上游请求失败，未当成零额。
- 短线资金证据 `D718bc48c` 含三日 8 笔，经 DataInterface 重新读取，逐日金额全部一致。11-05 三笔股数 246100、191600、296900，合计 734600 股，交易价格均为 264.06 元。按源金额 193978500 元和日成交额 18402331337 元重算，四舍五入占 1.0541%。三日样本 234965000 元，日线同期 48055523180 元，占 0.4889%。按席位名称统计的机构专用卖出 232895600 元、买入 38867300 元，差额 194028300 元。正文引用和比例与复算一致。席位名称不证明最终交易者身份，样本不代表全市场。
- [桌面](../research/screenshots/report-window-300750-20261219-100304-desktop.png)与[手机](../research/screenshots/report-window-300750-20261219-100304-mobile.png)均核对了基准窗口。手机实际下载 Markdown 43018 字节、Word 32712 字节、PDF 251444 字节（13 页）。Markdown 与服务生成结果相同，解析三种文件均保留 5 个唯一引用、5 个完整指纹、3 笔明细和两项总额。两份日线引用指向相同内容。详见[交叉评审](../research/2026-12-19-analysis-quality.md)。
- **适用范围**　自动拦截限于本契约能判定的两笔表达。三笔及以上、本次席位数量和百分比由独立数据核对确认。任意表格、长句、近似值或未取得的记录仍需人工复核。无需迁移，回退该提交不改变历史报告。
