# 同次分析的日线与基准取证 v1.0

## 复核与目标

报告 `300750_20261219_100304` 的市场分析师收到 Dd6e8cac6 基准指数序列。短线资金分析师只收到 D0a23066b 的三个收盘点位，因而无法独立比较区间涨跌。合并后两份正文对数据能否取得给出了不同印象。[交叉评审](../research/2026-12-19-analysis-quality.md)已记录该问题。基准日线通过注册的 market_quotes 读取，china_market 仍只表示市场概览。

## 冻结接口

1. 只在内置 short-term-capital-analyst 的 data_tools 追加 market_quotes，保留原工具。补充角色指令，要求相对强弱使用同一期数、同一起讫日及前收日的个股与基准日线，列证据编号，以百分点表述，只有点位时标明本节点资料不足。日线不能断言某时段有承接。不得改动自定义智能体、运行库、其他角色、市场映射或现有指标算法。
2. `app/engine/orchestrator/agents.py` 暴露同步上下文管理器 `analyst_preload_scope()`，由 `pipeline.py` 仅在一次 `await run_compiled(...)` 外使用。使用 Python 3.12 ContextVar set/reset，按任务隔离；内层退出恢复外层，异步子任务共享本次容器。作用域结束必须释放。缓存、锁不进入 state 或历史输出。
3. 只缓存内置数据源 daily_quotes 与 market_quotes 在 build_tool_data 自动预加载环节的成功内容字符串。以工具 ID、实际参数、股票、截止日为键，不含分析师名。同键并发使用 asyncio.Lock，获取后再检查是否已有成功结果。沿用同步工具的工作线程调用和 30 秒超时。等待和调用合计也应有界。异常、取消、no_data、error 不占缓存，不能阻止后续尝试。作用域外行为不变。不同调用者各自产生本节点证据字典、引用和提示，不共享可变对象。不影响用户临时调用、聊天工具、技能、其他数据域和单次任务外的刷新机制。
4. 真库验证 300750 与 399006.SZ。首份读取后更改测试记录，同一次作用域的另一个分析师仍有相同证据与指纹，新一次作用域可读到新值。空库再补数据不能沿用空值。对照不同截止日，测试嵌套或并行任务、同次异步子任务、异常清理和种子配置。用真实网页提交一轮任务并对照两节点证据。该机制不提供跨域事务快照，不承诺已取不到的数据在以后仍缺失。

## 集成与验证

| 约束 | 代码 | 证据 |
|---|---|---|
| 给两名分析师提供同一基准 | `config/seeds/agents.json` | 只修改内置短线资金条目的工具和说明。开发验收库两条 builtin 记录的 seed_hash 均与文件吻合 |
| 生命周期 | `app/engine/orchestrator/pipeline.py::run_pipeline`、`agents.py::analyst_preload_scope` | 只包围当次编译计划执行，嵌套异常恢复外层。真实锁上取消等待任务后同次仍能命中，下次能看到改写值 |
| 取数和隔离 | `agents.py::_load_preload_payload`、`build_tool_data` | 成功内容只读，证据对象独立。空库再补、不同日期和异步子任务由 `tests/engine/test_index_tool_routing.py` 验证 |
| 双端与导出 | [桌面](../research/screenshots/report-window-300750-20261219-104955-desktop.png)、[手机](../research/screenshots/report-window-300750-20261219-104955-mobile.png)、[复评](../research/2026-12-19-analysis-quality.md) | 手机与桌面展开 4 个指数窗口，布局无横溢或浏览器错误。移动端下载 Markdown 45,673、Word 37,208、PDF 273,645 字节 |

执行 `python -m pytest tests/engine/test_index_tool_routing.py tests/engine/test_preload_inject_and_payload.py tests/engine/test_comparable_evidence_windows.py tests/engine/test_tool_asof_isolation.py tests/engine/test_engine_builtin_loader.py tests/engine/workflow/test_quick_workflow_seed.py tests/engine/workflow/test_golden_equivalence.py -q -rs`，70 passed, 25 warnings in 94.87s。改动文件 ruff 通过。30 秒上限统一包住单次自动预加载，含异步工具和同键锁的等待。协程超时只能结束本次等待，已在工作线程内进行的同步请求仍须依靠数据源自身期限退出。未修改手动调用工具行为。

网页任务 `31cbc0d0-c738-4583-83c5-92bb2ec9a5ab` 的两份日线证据 D62390bf9 均含 3/5/10/20/60 期，指纹前十位 ceb9033ba3。两份指数 Dd6e8cac6 均含 3/5/10/20 期，指纹前十位 468fad2cf6。服务层逐字段校对 stats、ref 和完整 sha256，分别相等。下载的 Markdown 与服务重新生成内容一致，解析 Word XML 和 PDF 全部 14 页，三者均含五个不同编号与五条完整指纹、20 期基期、末值、个股和指数涨跌、三笔大宗分项及合计。原报告仍有均线百分比措辞错误，分开处理。

回滚时一起还原种子、编排范围、预加载逻辑和相应测试，重启后由原有种子同步机制更新 builtin，用户自定义条目和历史报告不变。
