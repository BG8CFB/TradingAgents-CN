# 历史验证中可计分的价格 v1.0

## 取证

2026-12-19，隔离浏览器任务 75226bfa… 在 2026-11-10 回放平安银行，交易员给出观望，未提交目标或止损。原始报告 000001_20261219_064611 的 key_indicators 明确写了缺失，同时叙述条件成立后可再观察 12.08、11.5460–11.5690。服务的正则搜索取了第一段数字，导致详情和导出将两者显示为确定价格。该样本为 Hold，初评中三个命中项均为空。Buy 和 Sell 若沿用相同逻辑，可能分别将条件价和均线误计入目标或止损命中。

## 冻结契约与分工

1. 目标价与止损价只认正有限数值或完整金额串。保留纯数字、规范千分位、小数、可选人民币符号和末尾元，拒绝布尔值、混入说明、百分数、日期、区间、零、负数、溢出值和非有限值。找不到完整金额时返回空。保留原有 key_indicators、decision、summary 取值顺序、别名和失败占位隔离。叙述文本按原样保留供复核。
2. 不改变方向、收益或基准统计。目标模式 Buy 缺目标价或 Sell 缺止损价时区间命中不计入分母；Hold 仍不打方向和区间分。收益带模式继续按原定义。新发布任务和打分入口使用同一解析规则。
3. 旧版混入解释文字的价格只在允许重新评分时复核。必须能从同任务、同用户、同编号的原始报告核实前后归属，只更新受影响的金额，并入评分的同一条件写入。不借此变更历史方向、信心或原报告。无法核对时不能把歧义数值计入新分数。审核和已有人工判断（含待确认）按原有锁定规则不可改。没有主动重评的历史快照不批量迁移。
4. Claude Code 分别负责服务、独立测试。主控负责对照原始快照、边界和并发审查，运行 MongoDB 集成、双端页面展示与导出测试并登记。

## 文档—代码对应与回退

| 目标 | 实现 | 验证 |
|---|---|---|
| 正金额且完整匹配 | `app/services/verification_service.py` 的 _parse_price、extract_decision、_compute_range_hit | `tests/services/test_verification_prices.py` 的 TestPriceParsing，覆盖别名、占位、千分位、非有限和叙述文本 |
| 原始报告核实和并发保护 | 同服务的 _suspicious_price_fields、_resolve_legacy_prices、score_task | 同文件 test_only_unreviewed_prices_verified_by_original_report_can_change 验证归属、编号、原文、报告缺失和人工锁定 |
| 分母与旧口径 | get_statistics、_group_dim_stats、export_task | test_missing_price_does_not_enter_target_denominator 及实库重评、导出 |

第一次测试提案使用了替代执行器及过宽清理逻辑，未运行。改用 000001 实际行情窗口与数据库评分，行情仅在不存在时插入并按此次新增的 _id 清理。主控在 Miniconda tradingagents 和开发 Docker 中验证，以下两组有交集。

```powershell
$env:REDIS_DB = '11'
$env:MONGODB_DATABASE = 'tradingagents_test_1219_pricing01'
python -m pytest tests/services/test_verification_prices.py -q --disable-warnings --tb=short --maxfail=2
# 53 passed in 20.63s
$env:MONGODB_DATABASE = 'tradingagents_test_1219_pricing02'
python -m pytest tests/services/test_verification_prices.py tests/services/test_verification_lifecycle.py tests/services/test_verification_service.py tests/services/test_verification_isolation.py tests/services/test_verification_default_models.py tests/services/test_verification_auto_score.py tests/routers/test_verification_api.py tests/services/test_settlement_benchmark.py -q --disable-warnings --tb=short
# 116 passed in 75.93s
```

## 真实验证回放

- 2026-12-19 浏览器 [计划预览](../research/screenshots/verify-flow-submit-preview.png) 通过并 [提交](../research/screenshots/verify-flow-submit-success.png)，任务 `75226bfa-897d-4807-8ab1-816e312f9171`，分析任务 `6a851141-9809-495c-8e7a-188eba18cf01`，快速工作流，两名分析师与交易员、总结共 4 节点，46 条事件。交易日 2026-11-10，信号 Hold，置信度 45。
- 实际点对照评分后发现本页首段问题。主控用修复后的 VerificationService 对本人隔离任务调用一次 score_task。比较 Mongo 前后，只有 decision 中的两个价位、scored_at 和 updated_at 变化，报告、原始指标、七根日线、结算、初评逐项相等。[更正后详情](../research/screenshots/verify-pab-corrected.png) 两项为缺失。窗口从 11-11 开盘 11.83 至 11-19 收盘 12.04，标的区间 +1.78%，沪深 300 从 4049.429 至 3984.84 为 −1.60%，相差 +3.38 个百分点，最大回撤 −2.11%。这些是标的和基准的历史变化，观望没有建仓。
- [桌面保存部分准确](../research/screenshots/verify-pab-review-draft.png)，[375 像素手机确认](../research/screenshots/verify-pab-review-confirm-mobile.png)，[桌面重载](../research/screenshots/verify-pab-review-confirm-desk.png) 状态已审核。两次请求均为 200。审核文字注明隔离演示、非独立真人。两端表单锁定，确认后评分时间仍为 06:59:07.768 UTC。再次调用评分返回 already_reviewed，整条文档保持一致。Markdown 两项为横线，CSV 为空，JSON 为 null。该用户一条验证记录，结算数、观望数、审核数均为 1，方向与区间分母均为 0，不能推出命中率。
- 无批量迁移。回退代码无需改库；按新规则已纠正的价格保留，既有人工判断与未重评快照不动。
