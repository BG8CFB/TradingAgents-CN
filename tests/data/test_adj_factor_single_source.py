"""复权因子的「同一标的只来自一个来源」约定（真实 MongoDB / Redis I/O，无 mock）。

背景：各数据源的累计复权因子算法不同——同一只股票同一天，Tushare 与东方财富 /
新浪的数值相差约一成，比值还随历史变化，换算不了。同一标的混入两个来源的行，
接缝处就是一次假的阶跃。约定分三层：

- 仓储 upsert_many（夜间批量同步走它）：库里已有别的来源的行的标的，本批里它的行
  跳过不写；来源或标的不明的行不写；
- 仓储 replace_symbol（按需刷新走它）：整只替换——新序列的日期范围必须覆盖库内旧序列
  的首末日，否则一行不写；通过后先写新来源的行，再删别的来源的旧行，不留空窗；
- 按需刷新（DataRefreshService）：复权因子取全历史并走整只替换，其它域仍按库内最新
  日期增量拉；Tushare 逐股取数翻页，长历史不被单次响应的行数上限截断。
"""
import pytest

from app.data.core.refresh_service import DataRefreshService
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.processor.fallback_router import FetchResult
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.adj_factors_repo import AdjFactorsRepo
from app.data.storage.mongo.repositories.base import MongoBaseRepo

pytestmark = pytest.mark.requires_db

SYMS = ["609301", "609302", "609303", "609304", "609305", "609306", "609307", "609308"]


class _PresetRouter:
    """确定性取数（依赖注入）：记录收到的取数参数，返回预设的结果。"""

    def __init__(self, records, source):
        self.records, self.source, self.calls = records, source, []

    async def fetch(self, market, domain, symbol, **kwargs):
        self.calls.append((market, domain, symbol, dict(kwargs)))
        result = FetchResult()
        result.success, result.records, result.source = True, self.records, self.source
        return result


def _factor_rows(symbol, source, values):
    return [
        {"symbol": symbol, "trade_date": d, "adj_factor": f, "data_source": source}
        for d, f in values
    ]


def _service(router) -> DataRefreshService:
    svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
    svc._router = router
    return svc


@pytest.fixture
async def factor_env(real_mongo_db):
    coll = real_mongo_db[get_collection_name("adj_factors", "CN")]
    quotes = real_mongo_db[get_collection_name("daily_quotes", "CN")]
    yield {"db": real_mongo_db, "adj": coll, "quotes": quotes}
    await coll.delete_many({"symbol": {"$in": SYMS}})
    await quotes.delete_many({"symbol": {"$in": SYMS}})


async def _sources(coll, symbol):
    return sorted(await coll.distinct("data_source", {"symbol": symbol}))


# ── 夜间批量同步：upsert_many ──


async def test_upsert_skips_symbols_owned_by_another_source(factor_env):
    """库里已是 Tushare 因子的标的，AKShare 的行一行都不写；没有旧行的标的照常写。"""
    coll = factor_env["adj"]
    owned, fresh = SYMS[0], SYMS[1]
    await coll.insert_many(_factor_rows(owned, "tushare", [("2026-01-05", 10.0), ("2026-01-06", 10.0)]))

    repo = AdjFactorsRepo()
    written = await repo.upsert_many(
        _factor_rows(owned, "akshare", [("2026-01-07", 11.1)])
        + _factor_rows(fresh, "akshare", [("2026-01-07", 11.1)]),
        "CN",
    )

    assert written == 1
    assert await _sources(coll, owned) == ["tushare"]
    assert await coll.count_documents({"symbol": owned}) == 2
    assert await _sources(coll, fresh) == ["akshare"]


async def test_upsert_extends_series_from_the_same_source(factor_env):
    """同一来源的增量写入照常追加、同键覆盖。"""
    coll = factor_env["adj"]
    sym = SYMS[2]
    await coll.insert_many(_factor_rows(sym, "akshare", [("2026-01-05", 10.0)]))

    assert await AdjFactorsRepo().upsert_many(_factor_rows(sym, "akshare", [("2026-01-06", 10.5)]), "CN") == 1

    assert await coll.count_documents({"symbol": sym}) == 2


async def test_upsert_drops_records_without_symbol_or_source(factor_env):
    """来源判定靠 data_source：缺来源或缺标的的行没有判定依据，不写。"""
    coll = factor_env["adj"]
    sym = SYMS[5]
    batch = [
        {"symbol": sym, "trade_date": "2026-01-05", "adj_factor": 1.0},
        {"trade_date": "2026-01-05", "adj_factor": 1.0, "data_source": "akshare"},
    ] + _factor_rows(sym, "akshare", [("2026-01-06", 1.0)])

    assert await AdjFactorsRepo().upsert_many(batch, "CN") == 1

    assert await coll.count_documents({"symbol": sym}) == 1
    assert await coll.count_documents({"symbol": {"$exists": False}}) == 0


# ── 按需刷新的写入口：replace_symbol ──


async def test_replace_symbol_switches_source_and_removes_old_rows(factor_env):
    """整只替换后库内只剩新来源的行。"""
    coll = factor_env["adj"]
    sym = SYMS[3]
    await coll.insert_many(_factor_rows(sym, "tushare", [("2026-01-05", 10.0), ("2026-01-06", 10.0)]))

    replaced = await AdjFactorsRepo().replace_symbol(
        sym, _factor_rows(sym, "akshare", [("2026-01-05", 11.0), ("2026-01-06", 11.1)]), "CN"
    )

    assert replaced == 2
    assert await _sources(coll, sym) == ["akshare"]
    assert await coll.count_documents({"symbol": sym}) == 2, "旧来源的行被清掉，不留第二份"


STORED = [("2025-01-02", 9.0), ("2025-06-02", 9.5), ("2026-01-05", 10.0), ("2026-01-06", 10.0)]


async def test_replace_symbol_refuses_series_starting_later_than_stored(factor_env):
    """新序列的起点晚于库内最早日期（被截断）：拒绝替换，一行不写。

    数据源单次响应有行数上限，长历史股票的全序列可能只回最近的一段；放行的话
    「先写截断序列、再删完整旧序列」会把早年的一段删掉。
    """
    coll = factor_env["adj"]
    sym = SYMS[4]
    await coll.insert_many(_factor_rows(sym, "tushare", STORED))
    truncated = _factor_rows(sym, "akshare", STORED[1:])

    with pytest.raises(ValueError, match="没有覆盖"):
        await AdjFactorsRepo().replace_symbol(sym, truncated, "CN")

    assert await _sources(coll, sym) == ["tushare"]
    assert await coll.count_documents({"symbol": sym}) == len(STORED)


async def test_replace_symbol_refuses_series_ending_before_stored(factor_env):
    """新序列的终点早于库内最新日期（源滞后）：拒绝替换，库里的旧序列更新，不换。"""
    coll = factor_env["adj"]
    sym = SYMS[4]
    await coll.insert_many(_factor_rows(sym, "tushare", STORED))
    lagging = _factor_rows(sym, "akshare", STORED[:-1])

    with pytest.raises(ValueError, match="没有覆盖"):
        await AdjFactorsRepo().replace_symbol(sym, lagging, "CN")

    assert await _sources(coll, sym) == ["tushare"]
    assert await coll.count_documents({"symbol": sym}) == len(STORED)


async def test_replace_symbol_writes_everything_when_nothing_is_stored(factor_env):
    """库里没有这只股票的因子时没有可比的旧序列，整段写入。"""
    coll = factor_env["adj"]
    sym = SYMS[5]
    rows = _factor_rows(sym, "akshare", [("2026-01-05", 1.0), ("2026-01-06", 1.0)])

    assert await AdjFactorsRepo().replace_symbol(sym, rows, "CN") == 2

    assert await coll.count_documents({"symbol": sym}) == 2


async def test_replace_symbol_converges_after_interrupted_run(factor_env):
    """上次整只替换中断（新来源只写了一部分日期）后，再刷新一次即收敛为单一来源。

    唯一键不含 data_source，同一日期只有一行：中断后库内是「一部分日期已是新来源、
    其余日期仍是旧来源」的形态——这正是会让消费方算出假阶跃的形态。新旧序列日期
    范围相同，覆盖校验通过。
    """
    coll = factor_env["adj"]
    sym = SYMS[1]
    dates = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
    await coll.insert_many(_factor_rows(sym, "tushare", [(d, 10.0) for d in dates]))
    # 中断形态：新来源只覆盖了前两天
    await MongoBaseRepo.upsert_many(
        AdjFactorsRepo(), _factor_rows(sym, "akshare", [(d, 11.0) for d in dates[:2]]), "CN"
    )
    assert await coll.count_documents({"symbol": sym, "data_source": "tushare"}) == 2

    await AdjFactorsRepo().replace_symbol(
        sym, _factor_rows(sym, "akshare", [(d, 11.0 + i * 0.1) for i, d in enumerate(dates)]), "CN"
    )

    assert await _sources(coll, sym) == ["akshare"]
    assert await coll.count_documents({"symbol": sym}) == len(dates)


# ── 按需刷新：DataRefreshService ──


async def test_on_demand_refresh_replaces_whole_symbol_with_available_source(factor_env):
    """按需刷新复权因子：不带日期区间取全历史，整只换成这次可用的来源。"""
    coll = factor_env["adj"]
    sym = SYMS[6]
    await coll.insert_many(_factor_rows(sym, "tushare", [("2026-01-05", 10.0), ("2026-01-06", 10.0)]))
    router = _PresetRouter(
        _factor_rows(sym, "akshare", [("2026-01-05", 11.0), ("2026-01-06", 11.0), ("2026-01-07", 11.2)]),
        "akshare",
    )

    result = await _service(router).refresh("CN", sym, domains=["adj_factors"], force=True)

    assert result.domains["adj_factors"].status == "refreshed"
    assert router.calls == [("CN", "adj_factors", sym, {})], "取全历史，不带增量区间"
    assert await _sources(coll, sym) == ["akshare"]
    assert await coll.count_documents({"symbol": sym}) == 3


async def test_on_demand_refresh_keeps_stored_series_when_new_one_is_truncated(factor_env):
    """取回的序列被截断时按需刷新记 failed，库里的旧序列原样保留。"""
    coll = factor_env["adj"]
    sym = SYMS[7]
    await coll.insert_many(_factor_rows(sym, "tushare", STORED))
    router = _PresetRouter(_factor_rows(sym, "akshare", STORED[1:]), "akshare")

    result = await _service(router).refresh("CN", sym, domains=["adj_factors"], force=True)

    domain_result = result.domains["adj_factors"]
    assert domain_result.status == "failed"
    assert "没有覆盖" in domain_result.error
    assert await _sources(coll, sym) == ["tushare"]
    assert await coll.count_documents({"symbol": sym}) == len(STORED)


async def test_on_demand_refresh_keeps_incremental_range_for_other_domains(factor_env):
    """其它域的按需刷新不受影响：仍按库内最新日期增量拉、按键覆盖写入。"""
    sym = SYMS[0]
    await factor_env["quotes"].insert_one(
        {"symbol": sym, "trade_date": "2026-01-05", "period": "daily", "close": 10.0,
         "data_source": "tushare"}
    )
    router = _PresetRouter(
        [{"symbol": sym, "trade_date": "2026-01-06", "period": "daily", "close": 10.1,
          "data_source": "akshare"}],
        "akshare",
    )

    result = await _service(router).refresh("CN", sym, domains=["daily_quotes"], force=True)

    assert result.domains["daily_quotes"].status == "refreshed"
    assert len(router.calls) == 1
    assert set(router.calls[0][3]) == {"start_date", "end_date"}, "仍带增量区间"
    assert await factor_env["quotes"].count_documents({"symbol": sym}) == 2, "旧行保留，按主键并存"


@pytest.mark.asyncio
async def test_tushare_per_symbol_fetch_pages_through_long_history():
    """Tushare 逐股复权因子翻页取全：长历史不被单次响应的行数上限截断。"""
    import pandas as pd

    from app.data.sources.cn.tushare.api.adj_factors import fetch_adj_factors

    total_rows = 4000 + 4000 + 850
    pages = []

    class _API:
        def adj_factor(self, ts_code=None, start_date=None, end_date=None, offset=0, limit=0):
            pages.append({"offset": offset, "limit": limit, "ts_code": ts_code})
            n = max(0, min(limit, total_rows - offset))
            return pd.DataFrame(
                {"ts_code": ts_code, "trade_date": [20260101 + i for i in range(n)], "adj_factor": [1.0] * n}
            )

    class _Conn:
        def __init__(self):
            self.api = _API()

        def is_available(self):
            return True

    df = await fetch_adj_factors(_Conn(), "000001.SZ")

    assert [p["offset"] for p in pages] == [0, 4000, 8000], pages
    assert all(p["ts_code"] == "000001.SZ" for p in pages)
    assert len(df) == total_rows
