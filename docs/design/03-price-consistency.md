# 真实报告中的价格、证据期间与观察日 v1.1

## 取证和影响

[七维量表](03-analysis-quality-rubric.md)、[日线动量与观察日](03-indicator-windows.md)和[实测记录](../research/2026-12-19-analysis-quality.md)采用同一数据接口。第十份 300750 历史报告把 10 月 22 日最低 218.45 至 11 月 5 日最高 272.19 的涨幅 24.6006% 绑定到 10 月 23 日的 216.51，正确值为 25.7171%。基准引用同句写出两个互斥的收盘日。后续 8 月 3 日的验证报告按收盘价计算“收盘低于均线”，与同份报告的市场分析口径相反。日期推测没有带来未来行情，但文字一面称“未核实，仅标序号”一面使用具体日期，违反 [期限提示](../../app/engine/prompts/horizon.py) 的约定。数字能在工具结果中找到，仍可能绑定到错误的日期、字段或分母。

这次只在有可比证据时纠错。已有报告保持原文，风险通过复核记录披露。不查询未来开市信息，不推测个股走势。扩展现有提交校验，同时覆盖正文和结构化字段、分析师与下游、正式提交与最终兜底。有校验失败时给出可复算的中文反馈，允许原节点重提，超过轮数沿用已有失败/降级机制并保留依据。输入不唯一、时点不清或旧证据缺字段时跳过对应规则，不凭缺失推定为真。

## 冻结规则与分工

1. 均线。支持已有 daily_stats 中的 3、5、10、20、60 日窗口。收盘相较均线用均线作分母，均线相较收盘用收盘作分母。A 在 ma_review.py 和对应测试中扩展明确的价格插入、当前窗口日期括注和“差/共”语法。只在匹配当前同股同窗的明示值且错误分母按展示精度唯一命中时纠正。缺失证据、两个分母显示相同、其他个股/指数、回顾、假设、范围值保持不拦。保留双向比较与独立窗口。
2. 观察日。B 在 window_review.py 和对应测试中保留自然日下界检查。对本次展望明确绑定未来日期（含起算、“第 1–7 个交易日”）且同一短句或同一行明示“未核实开市日、按常规日历推算、仅标序号、未来开市日未核实”等情况，提示去掉具体日期，仅用相对序号。历史复盘、通知日期、财报预计日、其他基准、条件语句及旧有不含这些冲突标记的可达日期保持原行为。不得声称已查到未来日历。
3. 价格变动。主控给同股有效连续日线证据增加仅本次运行使用的 _daily_bars，至多 61 条，按日期升序，单条含 trade_date 和 close，存在且合理时附 open、high、low。数据仅来自原载荷，沿用日线尾部的时点、单标的、日期与缺失规则。不改指纹、引用编号，持久化摘要和导出不得包含内部行。C 在 price_review.py 和测试中核对明确的日、字段、价格、百分比组合，涨跌幅为（终值 ÷ 初值 − 1）×100，下降或回撤的无符号描述允许使用绝对幅度。先核对两个锚点再按展示精度比较，同一关系中误配的日期和报价不可借用相邻报价代替。允许反向叙述，有歧义时不阻断。不得误伤目标位、估算区间、均线、指数、跨标的和条件测算。
4. 指数截止日。仅对同一明确指数证据引用后的“截止/截至…收盘”核对 index_stats 共同末日，区分自然分析时点、样本起点、历史对照与交易日末值。主控接入提交和兜底，并对已有真实报告做不改库的复核。

验收依次执行 `python -m pytest tests/engine -k "ma_review or window_review or price_review or submission or data_evidence"`、真实报告全段回放、网页新建历史分析及独立审查。对样本中的错误原句要能说明冲突，按同源数据改正后放行。回退只需恢复对应代码，数据无迁移。

## 文档与代码对应

| 合同 | 入口 | 核验 |
| --- | --- | --- |
| 日线与价格变动 | `app/engine/orchestrator/data_evidence.py` 的 _daily_bars_from_tail 与 finalize_data_evidence，`price_review.py` 的 price_move_issue | `tests/engine/test_data_evidence.py`、`test_price_review.py`。允许反向“自…起”和明确的涨跌语法，不把换手率、阻力位或单根 K 线当作跨期变动 |
| 指数日期、均线与交易日 | 同目录 `price_review.py` 的 index_cutoff_issue、`ma_review.py` 与 `window_review.py` | `test_price_review.py`、`test_ma_review.py` 与 `test_window_review.py`。处理多引用、历史日期、范围两端和未核实日历，不对可达日期作日历保证 |
| 发布与降级 | `workflow/submission.py` 的 _state_evidence、_submission_conflict 及兜底 | `tests/engine/test_report_event_integrity.py` 的 test_price_and_index_rejection_precede_report_events_and_summary。真实 MongoDB 中错误提交零报告事件，改正后仅 1 条，嵌套错误摘要不发布，内部行未写入事件或摘要 |

首轮 4 个指数案例均失败，原因是证据元组的返回字段数与解包不一致，异常被当成无证据跳过。改为按字段读取并移除覆盖程序错误的宽泛捕获。后续从[真实原句回放](../research/2026-12-19-analysis-quality.md#第十一份复核与纠错回放)提取的反例先得到 `5 failed, 50 passed`，修复后 `55 passed`。本节前述专项为 `368 passed, 897 deselected in 15.82s`，`python -m pytest tests/engine -m "not ai" -q --disable-warnings -rs` 返回 `1260 passed, 5 deselected, 45 warnings in 155.83s`。Ruff 与 4 个导入契约均通过。下一轮新建网页历史分析与[统一 MACD](03-macd-evidence.md)合并实测。
