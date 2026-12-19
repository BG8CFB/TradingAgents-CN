# 指数工具和个股基准 v1.0

## 动机与证据

2026-12-19 在网页重放 300750、2026-11-09。报告 `300750_20261219_061658` 中，市场分析师将指数行情列为无记录，短线分析师却引用了三条指数收盘证据 D0a23066b。查 `config/seeds/agents.json`、`app/engine/tools/datasources/registry.py` 及同目录 `market.py`，前者的工具名和个股实时域同为 market_quotes，而且参数取个股代码。旧 Toolkit 还把 000001 当作上证指数代码读个股快照。调阅本项目 [域字典](01-data-domains.md)、指数发布日与基准表 `app/data/core/index_universe.py`，指数数据必须读 index_quotes。证据用相同样本复验，禁止利用未来行情。

## 冻结契约

1. 保持预加载工具 ID `market_quotes`、`get_index_data(symbol, start_date=None, end_date=None, current_date=None)` 签名和 ToolResult 字符串。注册的域改为 `index_quotes`。行情快照域仍用其原有名称和逻辑。无种子或用户工作流迁移。
2. `app/data/core/index_universe.py` 提供 `infer_board(symbol: str) -> str` 和 `resolve_index_target(symbol: str) -> tuple[str, str] | None`。既有结算与自选的同类前缀规则合并，原入口兼容。已登记的带后缀指数直接读取。六位股票码和合法的 A 股股票写法按板块调用 resolve_benchmark，例 000001 对应 000300.SH，300750 对应 399006.SZ，688981 对应 000688.SH，北交所对应 899050.BJ。000001.SH 始终为上证指数。空串与非法输入拒绝。港美沿用已有接口，限已登记 HSI、SPX 或明确的对应股票市场，不发起境外采集。
3. `market.py` 同步工具通过已有主循环桥从 DataInterface 读指定指数日线，历史日期上下界使用规范日，交易日截止取 end_date、current_date 的较早值，默认从截止前 90 个自然日开始，过滤实际发布日期之前的回填值。禁止降级到个股快照。缺少区间记录明确为该指数无记录，访问异常为取数失败。返回的成功载荷 data 是按 trade_date 升序的中立字段记录数组，使用规范指数码和收盘点位，保留有效 OHLC、成交量额及 data_source，不得输出 _id 等内部字段。顶层 index_symbol 明示标的，工具证据绑定指数代码、查询日期和实际有效行。缺失、未登记、混合标的或未来值不应获得有效引用。
4. `app/engine/agents/utils/toolkit_market.py` 的旧概览只适配参数和提取文本，复用 `app/engine/tools/datasources/china_market.py` 的三指数展示与日期约束。持久状态和已生成报告不改写。回退恢复该批次代码即可。
5. 主控用独立真实 Mongo 和 000001 撞码、普通主板、创业板、北交所和发布前历史案例验收，检查同日行情和工具证据，再复跑网页分析。

## 文档—代码对应与复验

| 约束 | 入口 | 覆盖 |
|---|---|---|
| 股票与指数分开识别 | `app/data/core/index_universe.py` 的 resolve_index_target、infer_board，`app/services/{favorites_service,settlement_service}.py` | 规范指数优先，六位股票码支持 SH、SZ、BJ 前缀，板块推断共享 |
| 日期、发布日和读取 | `app/engine/tools/datasources/{registry,market}.py`、`app/engine/tools/common/index_snapshot.py` | 原 market_quotes 标识及参数保留，完整日期参数、截断和隔离检查 |
| 概览与证据 | `app/engine/agents/utils/toolkit_market.py`、`app/engine/orchestrator/data_evidence.py` | 三指数概览复用，混入同号个股或未来数据拒绝生成证据 |

2026-12-19 主控在 Miniconda tradingagents、开发 Mongo 和 Redis 10 运行，先 127 项通过，加三种前缀及不完整日期回归后执行以下命令。

```powershell
$env:MONGODB_DATABASE = 'tradingagents_test_1219_ix02'
$env:REDIS_DB = '10'
python -m pytest tests/engine/test_index_tool_routing.py tests/data/test_index_quotes_repo.py tests/engine/test_tool_asof_isolation.py tests/engine/test_engine_builtin_loader.py tests/engine/test_preload_inject_and_payload.py tests/services/test_settlement_benchmark.py tests/services/test_favorites_service.py tests/engine/test_data_evidence.py tests/engine/test_daily_evidence_stats.py -q --disable-warnings --tb=short
# 130 passed, 19 warnings in 99.91s
```

实库只读回放 `get_index_data(code, "2026-10-30", "2026-11-15", "2026-11-09")`。5 个窗口各 7 条，末条均为 11 月 9 日。另一路概览同日上证、深证、创业板依次为 3660.792、11145.49、2458.562，重合项完全一致。

| 输入 | 实际指数和证据标的 | 末条收盘 | 快照编号 |
|---|---|---:|---|
| 000001 | 000300.SH | 4056.108 | D900d8c19 |
| 000001.SH | 000001.SH | 3660.792 | D56f337e2 |
| 300750 | 399006.SZ | 2458.562 | Dfb3e4c7d |
| 688981 | 000688.SH | 1256.957 | Dc13d8a59 |
| 920001 | 899050.BJ | 895.756 | De69a1013 |

工具能够给出当地数据库的对应证据，是否由模型实际选择、正确引用需按每份报告核实。
