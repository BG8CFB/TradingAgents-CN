# 学习闭环验收演示记录（方向四 × 方向五）

> 日期：2026-12-17
> 范围：发现错误 → 复盘记录 → 晋升知识条目并审核 → 后续验证检索命中与注入 → 注入日志与效果评估（含在线结算路径）→ as_of 防未来泄漏。
> 证据来源：`tests/services/test_learning_loop_e2e.py` 在 Docker 开发栈中真实执行（MongoDB `tradingagents_test` + 临时目录真实 Chroma），无 mock 库、不调外部 LLM、不联网。
> 性质：**测试环境真实 MongoDB 合成数据演示**；分析环节使用注入的确定性执行器替代 LLM，复盘草稿使用规则模板，未接真实 LLM 生成。

## 一、结论摘要

- 完整学习闭环已用单个端到端测试串通：`tests/services/test_learning_loop_e2e.py::TestLearningLoopE2E::test_full_loop_verification_review_knowledge_eval_as_of`。
- 真实 MongoDB 服务调用链跑通：验证任务创建/隔离分析 → 结算评分 → 人工审核/复核 → 复盘草稿/编辑/改进动作 → 复盘审核 → 知识条目晋升与审核 → 关键词与真实 Chroma 检索 → 分析工具注入记录 → 效果评估（验证任务 + 在线结算）→ as_of 防泄漏。
- 自动化结果：
  - 新增端到端测试：`1 passed in 3.41s`，exit code 0；
  - 相关回归（含知识条目、验证服务、验证隔离、复盘/知识/验证 API、既有学习闭环测试）：`62 passed in 27.18s`，exit code 0；
  - `ruff check tests/services/test_learning_loop_e2e.py`：`All checks passed!`。

## 二、闭环逐步说明与代码位置

测试使用假标的 `999731`（首次验证错误）、`999732`（后续验证命中）、`999733`（在线结算），行情与基准种在测试窗口的假数据上，测试前后按假标的与测试窗口日期清理。`trade_days` fixture（`tests/services/test_learning_loop_e2e.py:231`）在测试库日历为空时补种合成 SSE 工作日；测试环境 fixture 位于 `tests/services/test_learning_loop_e2e.py:260`。

### 步骤 1：创建历史时点验证任务并执行隔离分析

- 测试位置：`tests/services/test_learning_loop_e2e.py:300`
- 调用链路：
  - `CreateVerificationRequest`：`app/models/verification.py:98`
  - `VerificationService.create_task`：`app/services/verification_service.py:380`
  - `VerificationService.run_analysis_task`：`app/services/verification_service.py:483`
  - 确定性分析执行器注入：`tests/services/test_learning_loop_e2e.py:131`（`VerificationService(analysis_runner=...)` 构造参数，不调 LLM）
  - 分析结果落库：`AnalysisService._save_analysis_result_web_style`（`app/services/analysis/reports.py:258`）
  - 回测结算登记：`SettlementService.register_backtest`（`app/services/settlement_service.py:591`）
- 实际结果：
  - 创建后 `status=pending`、`channel=backtest`、`horizon_days=7`、`parameters.prefetch_data=False`；
  - `analysis_tasks.parameters.analysis_date == as_of` 且 `prefetch_data=False`；
  - 分析执行后 `verification_tasks.status=analyzed`，`analysis_reports.analysis_date == as_of`、`structured_summary.final_signal == "Buy"`；
  - 当时结论字段：`signal=Buy`、`confidence=80.0`、`target_price=10.7`、`stop_loss=9.8`、`data_cutoff=as_of`、`report_id` 非空；
  - 同步登记 `decision_settlements(channel=backtest, status=pending)`。

### 步骤 2：对照行情结算并自动初步评分（发现错误）

- 测试位置：`tests/services/test_learning_loop_e2e.py:361`
- 调用链路：
  - `VerificationService.score_task`：`app/services/verification_service.py:727`
  - `SettlementService.evaluate_outcome`：`app/services/settlement_service.py:565`
  - 结算规则核心 `SettlementService._compute_settlement`：`app/services/settlement_service.py:430`
- 行情样本（`_seed_wrong_window`，`tests/services/test_learning_loop_e2e.py:94`）：Buy 后 7 个交易日连续下跌，入场日开盘 10.00，出场日收盘 9.30；沪深300 基准 +1.0%。
- 实际结果（与手工核算一致）：
  - `entry_date=window[0]`、`entry_price=10.0`、`exit_date=window[6]`、`exit_price=9.3`；
  - `return_pct=-7.0`、`benchmark_symbol=000300.SH`、`benchmark_return_pct=1.0`、`alpha_pct=-8.0`、`max_drawdown_pct=-7.0`、`actual_direction=down`；
  - `prelim_score.direction_hit=False`、`direction_hit_vs_benchmark=False`、`range_hit=False`、`confidence_calibrated=False`、`confidence=80.0`；
  - `decision_settlements(channel=backtest)` 更新为 `settled`，`return_pct=-7.0`、`direction_hit=False`。

### 步骤 3：人工审核与复核确认

- 测试位置：`tests/services/test_learning_loop_e2e.py:391`
- 调用链路：
  - `VerificationService.review_task`：`app/services/verification_service.py:871`
  - `VerificationService.confirm_review`：`app/services/verification_service.py:917`
  - 审核请求模型 `ReviewRequest`：`app/models/verification.py:129`
- 实际结果：
  - 先以 `review_status=pending` 提交审核 → 任务状态 `scored`；
  - `confirm_review` 后任务状态 `reviewed`、`review.review_status=reviewed`、`verdict=inaccurate`、`reviewer=analyst-a`、`reviewed_at` 非空；
  - 可控因素 `["data_missing", "rule_defect"]`，不可控因素 `["大盘系统性下跌"]`。

### 步骤 4：由验证记录生成复盘草稿、编辑并完成改进动作

- 测试位置：`tests/services/test_learning_loop_e2e.py:415`
- 调用链路：
  - `ReviewService.create_from_verification`：`app/services/review_service.py:361`
  - 草稿规则模板 `_build_draft_fields`：`app/services/review_service.py:166`
  - 因素映射 `_map_controllable_factor`：`app/services/review_service.py:93`
  - 编辑 `ReviewService.update_review_record`：`app/services/review_service.py:500`
  - 改进动作创建/更新：`app/services/review_service.py:556` / `app/services/review_service.py:603`
- 实际结果：
  - 生成草稿 `status=draft`、`verdict=inaccurate`、`verification_id=vt1`、`task_id=analysis_task_id`、`symbol=999731`、`as_of_date=as_of`、`horizon=short`；
  - 验证因素映射为复盘因素：可控 `["data", "rule"]`、不可控 `["market_regime"]`；
  - `why_wrong` 含「方向判断偏离」「持有期收益 -7.0%」「人工审核意见」；`summary` 含「判定 inaccurate」；
  - 重复调用 `create_from_verification` 幂等，返回同一 `record_id`，`review_records` 仅 1 条；
  - 编辑写入补充原因与摘要；
  - 改进动作经 `open → in_progress → done`，落库 `linked_commit=d496f108`、`linked_file=app/services/verification_service.py`、`verified_at=2026-12-17T10:00:00+08:00`，复盘记录 `improvement_action_ids` 回填该动作 id（注：`linked_commit` 为测试数据占位值，用于验证字段契约，不代表真实提交关联）。

### 步骤 5：复盘审核通过 → 晋升知识条目 → 知识条目审核通过

- 测试位置：`tests/services/test_learning_loop_e2e.py:483`
- 调用链路：
  - 复盘提交/审核：`ReviewService.submit_review_record`（`app/services/review_service.py:528`）、`approve_review_record`（`app/services/review_service.py:541`）
  - `ReviewService.promote`：`app/services/review_service.py:630`
  - 归因分类推导 `_derive_category`：`app/services/review_service.py:273`
  - 知识条目创建 `KnowledgeEntryService.create_entry`：`app/services/knowledge_entry_service.py:153`
  - 知识条目审核 `KnowledgeEntryService.approve_entry`：`app/services/knowledge_entry_service.py:360`
  - 知识条目模型 `KnowledgeEntry`：`app/models/knowledge_entry.py:188`
- 实际结果：
  - draft 状态直接审核通过被 `ReviewStateError` 拒绝；提交后 `submitted`，审核后 `approved`；
  - promote 生成条目：`review_status=pending_review`、`origin=auto_draft`、`version=1`、`confidence=0.8`；
  - 来源链：`source.type=review`、`verification_id=vt1`、`task_id=at1`、`review_record_id=rid`、`symbol=999731`、`market=CN`、`as_of_date=as_of`；
  - 归因由可控因素 `data` 推导为 `attribution.category=data_missing`；`valid_from=as_of` 次日；`scene.horizon=short`；`applicability.markets=["CN"]`、`horizons=["short"]`；
  - 复盘记录 `knowledge_entry_ids` 回填条目 id；
  - 待审条目不参与检索（检索返回空）；
  - `approve_entry` 后 `review_status=approved`、`reviewed_by=admin`、`reviewed_at` 非空。

### 步骤 6：后续检索命中（关键词降级 + 真实 Chroma 语义路径）

- 测试位置：`tests/services/test_learning_loop_e2e.py:537`
- 调用链路：
  - `KnowledgeEntryService.search_entries`：`app/services/knowledge_entry_service.py:571`
  - 数据层 `app/data/knowledge/entries.py`：`search_entries`（`:439`）、`index_entries`（`:163`）
- 实际结果：
  - 测试环境未配置 embedding，审核通过时 `_sync_index`（`app/services/knowledge_entry_service.py:134`）跳过索引；检索走关键词降级：`semantic=False`，按 `market=CN / horizon=short / attribution_category=data_missing / tag=loop-e2e` 过滤后仅命中新条目，`injected_text` 含 `entry_id`，`injected_chars == len(injected_text)`；
  - 真实 Chroma 路径：把审核通过的条目以手工确定性向量 `[1.0, 0.0]` 写入临时目录 Chroma `kb_entries` 集合（非 mock），`search_entries(..., query_embedding=[1.0, 0.0])` 返回 `semantic=True`、命中该条目、`score≈1.0`。

### 步骤 7：后续验证任务使用经验并通过真实工具记录注入

- 测试位置：`tests/services/test_learning_loop_e2e.py:579`
- 调用链路：
  - 第二个验证任务复用 `create_task / run_analysis_task / score_task`；
  - 分析工具 `get_knowledge_base_brief`：`app/engine/tools/datasources/knowledge.py:132`
  - 经验检索与记录 `_search_experiences`：`app/engine/tools/datasources/knowledge.py:79`
  - 注入台账写入 `app/data/knowledge/entries.py:595`（`record_injection`）
  - 注入日志查询 `KnowledgeEntryService.list_injection_logs`：`app/services/knowledge_entry_service.py:639`
- 实际结果：
  - 后续验证（`999732`，Buy，confidence=72.0）采用已知可核算上涨窗口（`_seed_known_window`，`tests/services/test_learning_loop_e2e.py:112`）：`return_pct=8.0`、`alpha_pct=7.0`、`direction_hit=True`、`range_hit=True`、`confidence_calibrated=True`；
  - 以 `injection_key=f"{at2}::market-analyst"` 调用真实工具（`asyncio.to_thread`）返回 `status=success`：`experiences` 含该条目、`experience_section="历史经验参考（只读）"`、`experience_semantic=False`、`experience_injected_chars == len(experience_injected_text)`、`references=[]`；
  - 注入日志 1 条：`task_id=at2`（analysis_task_id）、`symbol=999732`、`as_of=TODAY`、`agent_key=market-analyst`、`entry_ids` 含条目 id、`injected_chars` 与工具返回一致；
  - 条目 `citation_count` 递增为 1。

### 步骤 8：在线结算路径与注入记录

- 测试位置：`tests/services/test_learning_loop_e2e.py:644`
- 调用链路：
  - `SettlementService.register_from_result`：`app/services/settlement_service.py:179`
  - `SettlementService.settle_due`：`app/services/settlement_service.py:280`（内部 `_settle_record` → `_compute_settlement`）
  - `KnowledgeEntryService.record_injection`：`app/services/knowledge_entry_service.py:613`
- 实际结果：
  - 登记在线结算记录 `channel=online`、`status=pending`；
  - `settle_due` 后该记录 `status=settled`、`entry_date=window[0]`、`exit_date=window[6]`、`return_pct=8.0`、`direction_hit=True`；
  - 以 `task_id=online_task_id` 记录一次注入，条目 `citation_count` 递增为 2。

### 步骤 9：效果评估（验证任务 + 在线结算）对比

- 测试位置：`tests/services/test_learning_loop_e2e.py:677`
- 调用链路：
  - `KnowledgeEntryService.get_eval`：`app/services/knowledge_entry_service.py:731`
  - 结果加载 `_load_outcomes`：`app/services/knowledge_entry_service.py:676`（验证任务 `scored/reviewed` + `decision_settlements` 已结算且 `channel != backtest`）
- 实际结果（小样本口径验证）：

| 时点 | log_count | 注入组 n / 命中 / 命中率 / 平均收益 | 未注入组 n / 命中 / 命中率 / 平均收益 | lift |
|---|---|---|---|---|
| 仅在 `at2` 注入后（在线结算尚未注入） | 1 | 1 / 1 / 1.0 / 8.0% | 2 / 1 / 0.5 / 0.5% | — |
| 再记录在线结算任务注入后 | 2 | 2 / 2 / 1.0 / 8.0% | 1 / 0 / 0.0 / -7.0% | `hit_rate_diff=1.0`，`avg_return_diff=15.0` |

- 条目统计：`injection_count=2`、`cited_count=2`、`task_n=2`、`hit_n=2`、`hit_rate=1.0`、`avg_return_pct=8.0`、`review_status=approved`、`lesson_preview` 以「复盘经验教训」开头。
- 在线结算路径接入得到直接验证：注入前在线结算记录位于未注入组（n=2, hit=1），对其记录注入后转入注入组（n=2, hit=2），未注入组只剩验证任务 vt1。

### 步骤 10：as_of 防未来泄漏（创建时间 + 生效日）

- 测试位置：`tests/services/test_learning_loop_e2e.py:546`
- 调用链路：`app/data/knowledge/entries.py` 中 `_as_of_bounds`（`:99`）、`_matches_as_of`（`:260`）、`_where_clause`（`:282`）
- 实际结果：
  - 条目 `valid_from = as_of + 1 天`（`promote` 由 `review_service._next_day` 计算），创建时间为测试当天；
  - 创建时间门槛：条目创建于今天时，以历史日期 `valid_from` 作为 `as_of` 检索返回空；
  - 生效日门槛：通过 `_set_created`（`tests/services/test_learning_loop_e2e.py:173`）回填创建时间为 `as_of` 当日，使 `created_at <= as_of` 成立；此时 `as_of=as_of`（早于 `valid_from`）仍返回空，`as_of=valid_from` 与 `as_of=TODAY` 均命中；
  - 真实 Chroma 语义路径的 where 过滤结果一致：`as_of=as_of` 返回空，`as_of=valid_from` 命中，`as_of=TODAY` 命中。

## 三、真实执行命令与输出

工作目录：`/vol1/1000/System/DockerYml/TradingAgents-CN`；容器 `tradingagents-dev-backend`；测试库 `tradingagents_test`。

### 1) 复制测试文件到容器并执行新增端到端测试

```bash
docker cp /vol1/1000/System/DockerYml/TradingAgents-CN/tests/services/test_learning_loop_e2e.py \
  tradingagents-dev-backend:/app/tests/services/test_learning_loop_e2e.py
docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 \
  -e AGENT_CONFIG_DIR=/app/config_clean/_ tradingagents-dev-backend \
  sh -c 'cd /app && python -m pytest tests/services/test_learning_loop_e2e.py -v -p no:cacheprovider --timeout=120'
```

关键输出：

```text
collecting ... collected 1 item

tests/services/test_learning_loop_e2e.py::TestLearningLoopE2E::test_full_loop_verification_review_knowledge_eval_as_of PASSED [100%]

============================== 1 passed in 3.41s ===============================
EXIT=0
```

### 2) 相关回归测试

```bash
docker exec -e MONGODB_DATABASE=tradingagents_test -e REDIS_DB=15 \
  -e AGENT_CONFIG_DIR=/app/config_clean/_ tradingagents-dev-backend \
  sh -c 'cd /app && python -m pytest \
    tests/services/test_learning_loop_e2e.py \
    tests/services/test_learning_loop.py \
    tests/services/test_knowledge_entries.py \
    tests/services/test_verification_service.py \
    tests/services/test_verification_isolation.py \
    tests/routers/test_review_api.py \
    tests/routers/test_knowledge_api.py \
    tests/routers/test_verification_api.py \
    -q -p no:cacheprovider --timeout=120'
```

关键输出：

```text
..............................................................           [100%]
62 passed in 27.18s
EXIT=0
```

### 3) 静态检查

```bash
~/.local/bin/ruff check tests/services/test_learning_loop_e2e.py
```

输出：

```text
All checks passed!
```

### 4) 清理核对

测试结束后查询测试库 `tradingagents_test`：`verification_tasks`、`decision_settlements`、`knowledge_entries`、`knowledge_injection_logs`、`analysis_tasks`、`analysis_reports`、`review_records`、`improvement_actions` 均为 0，假标的 `999731/999732/999733` 的 `stock_daily_quotes` 为 0（清理只按本测试假标的与测试窗口索引日期过滤）。

## 四、文档—代码对应表

| 闭环环节 | 代码位置 | 测试断言位置 |
|---|---|---|
| 验证任务创建（历史时点） | `app/services/verification_service.py:380`（`create_task`） | `tests/services/test_learning_loop_e2e.py:300` |
| 隔离分析执行 | `app/services/verification_service.py:483`（`run_analysis_task`） | `tests/services/test_learning_loop_e2e.py:300` |
| 结算对照与初步评分 | `app/services/verification_service.py:727`、`app/services/settlement_service.py:565`、`:430` | `tests/services/test_learning_loop_e2e.py:361` |
| 人工审核与复核 | `app/services/verification_service.py:871`、`:917` | `tests/services/test_learning_loop_e2e.py:391` |
| 复盘草稿/编辑/改进动作 | `app/services/review_service.py:361`、`:500`、`:556`、`:603` | `tests/services/test_learning_loop_e2e.py:415` |
| promote 知识条目与审核 | `app/services/review_service.py:630`、`app/services/knowledge_entry_service.py:360` | `tests/services/test_learning_loop_e2e.py:483` |
| 检索命中（关键词 + Chroma） | `app/services/knowledge_entry_service.py:571`、`app/data/knowledge/entries.py:439`、`:163` | `tests/services/test_learning_loop_e2e.py:537` |
| as_of 防未来泄漏 | `app/data/knowledge/entries.py:99`、`:260`、`:282` | `tests/services/test_learning_loop_e2e.py:546` |
| 分析工具注入与日志 | `app/engine/tools/datasources/knowledge.py:132`、`:79`、`app/data/knowledge/entries.py:595` | `tests/services/test_learning_loop_e2e.py:579` |
| 在线结算 | `app/services/settlement_service.py:179`、`:280` | `tests/services/test_learning_loop_e2e.py:644` |
| 效果评估 `get_eval` | `app/services/knowledge_entry_service.py:731`、`:676` | `tests/services/test_learning_loop_e2e.py:677` |

## 五、限制与未覆盖项

1. **未接真实 LLM**：首次/后续验证任务通过 `VerificationService(analysis_runner=...)` 注入确定性执行器替代 LLM 分析；落库仍走真实 `analysis_tasks` / `analysis_reports` 链路，但报告内容不是真实模型生成。复盘草稿使用 `review_service` 的规则模板，未调用 LLM 生成复盘文本。
2. **embedding 未配置**：测试环境审核通过时向量索引同步因 embedding 未配置被跳过，常规检索为关键词降级路径（`semantic=False`）；真实 Chroma 语义路径使用手工确定性向量写入并查询，验证了 Chroma 存储与 where/as_of 过滤，不代表真实 embedding 模型的召回质量。
3. **评估样本量极小**：注入组 2 条、未注入组 1 条来自合成行情，`lift`（命中率差 1.0、平均收益差 15.0%）只证明统计口径与在线结算路径接入，不构成统计显著的学习效果结论。
4. **未通过完整多智能体编排执行分析工具调用**：工具注入测试直接调用真实函数 `get_knowledge_base_brief`（在线程中执行，使用 `analysis_task_id::market-analyst` 作为注入键），未启动完整分析工作流/LLM 智能体。
5. **测试数据为合成 fixture**：三个假标的与行情、`linked_commit` 关联值（`d496f108`）均为测试数据，测试后已按假标的清理；演示结论仅针对测试环境 `tradingagents_test`。
