"""指数日线按需刷新测试（真实 MongoDB I/O，无 mock、无外网请求）。

覆盖：
- 默认股票刷新域不含 index_quotes，仅显式单域允许指数刷新
- 混合请求保留股票域，指数项明确失败
- as_of + history_days 在真实库已覆盖时无需外呼直接 fresh
- history_days 历史窗口不足时把起点扩到 as_of − N 天，足够时保持增量
- 同号股票与不同交易所指数按集合 / 规范码隔离，重复写入幂等
"""

import pytest

from app.data.core.interface import DataInterface
from app.data.core.refresh_service import (
    DataRefreshService,
    _cooldown_cache,
    _history_backfill_required,
    _index_bars_in_range,
    _resolve_refresh_domains,
)
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.schema.base.enums import RefreshStatus
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

AS_OF = "2026-12-17"
INDEX_SZ = "999997.SZ"
INDEX_SH = "999997.SH"
STOCK_SAME_NUM = "999997"


def _bar(symbol: str, trade_date: str, close: float = 100.0) -> dict:
    return {
        "symbol": symbol,
        "trade_date": trade_date,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "pre_close": close,
        "data_source": "test",
    }


async def _cleanup_symbols(db) -> None:
    await db[get_collection_name("index_quotes", "CN")].delete_many(
        {"symbol": {"$in": [INDEX_SZ, INDEX_SH]}}
    )
    await db[get_collection_name("daily_quotes", "CN")].delete_many(
        {"symbol": STOCK_SAME_NUM}
    )


@pytest.fixture(autouse=True)
async def _clean_state(real_mongo_db):
    _cooldown_cache.clear()
    await _cleanup_symbols(real_mongo_db)
    DataInterface.reset_instance()
    yield
    await _cleanup_symbols(real_mongo_db)
    _cooldown_cache.clear()
    DataInterface.reset_instance()


@pytest.fixture
def di(real_mongo_db):
    return DataInterface()


def _service() -> DataRefreshService:
    return DataRefreshService(CapabilityRegistry(), PriorityConfig())


class TestIndexDomainScope:
    def test_exact_index_and_valid_date_required_for_writes(self):
        rows = [
            _bar(INDEX_SZ.lower(), "2026-12-15"),
            _bar(INDEX_SH, AS_OF),
            _bar(INDEX_SZ, AS_OF),
            _bar(INDEX_SZ, "2026-12-18"),
            _bar(INDEX_SZ, "2026-10-30"),
            _bar(INDEX_SZ, "2026-11-31"),
            _bar(INDEX_SZ, ""),
            None,
        ]
        assert _index_bars_in_range(rows, INDEX_SZ, "2026-11-01", AS_OF) == [
            _bar(INDEX_SZ, "2026-12-15"),
            _bar(INDEX_SZ, AS_OF),
        ]

    def test_default_domains_exclude_index_quotes(self):
        domains, allow_index = _resolve_refresh_domains(None)
        assert "index_quotes" not in domains
        assert allow_index is False

        domains, allow_index = _resolve_refresh_domains(["index_quotes"])
        assert domains == ["index_quotes"]
        assert allow_index is True

        _, allow_index = _resolve_refresh_domains(["daily_quotes", "index_quotes"])
        assert allow_index is False

    @pytest.mark.asyncio
    async def test_mixed_request_keeps_stock_domain_and_fails_index(
        self, di, real_mongo_db
    ):
        stock_coll = real_mongo_db[get_collection_name("daily_quotes", "CN")]
        await stock_coll.insert_one(
            {
                "symbol": STOCK_SAME_NUM,
                "trade_date": AS_OF,
                "period": "daily",
                "close": 10.0,
                "data_source": "test",
            }
        )

        result = await di.refresh(
            "CN",
            f"{STOCK_SAME_NUM}.SZ",
            domains=["daily_quotes", "index_quotes"],
            force=True,
            timeout=10,
            as_of=AS_OF,
        )

        assert result.status == RefreshStatus.PARTIAL
        assert result.domains["daily_quotes"].status == "fresh"
        index_result = result.domains["index_quotes"]
        assert index_result.status == "failed"
        assert "仅支持显式单域刷新" in (index_result.error or "")


class TestIndexRefreshCovered:
    @pytest.mark.asyncio
    async def test_covered_history_returns_fresh_without_external_fetch(
        self, di, real_mongo_db
    ):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        # 跨度 346 天 >= 235，最新可见日 = as_of；另有一行晚于 as_of 验证上界
        await coll.insert_many(
            [
                _bar(INDEX_SZ, "2026-01-05", 90.0),
                _bar(INDEX_SZ, AS_OF, 100.0),
                _bar(INDEX_SZ, "2026-12-18", 101.0),
            ]
        )

        result = await di.refresh(
            "CN",
            INDEX_SZ.lower(),
            domains=["index_quotes"],
            force=True,
            timeout=50,
            history_days=235,
            as_of=AS_OF,
        )

        assert result.symbol == INDEX_SZ
        dr = result.domains["index_quotes"]
        assert dr.status == "fresh"
        assert dr.source is None
        assert dr.record_count == 0
        assert await coll.count_documents({"symbol": INDEX_SZ}) == 3

    @pytest.mark.asyncio
    async def test_service_normalizes_index_symbol_and_respects_upper_bound(
        self, real_mongo_db
    ):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        await coll.insert_many(
            [
                _bar(INDEX_SZ, "2026-01-05", 90.0),
                _bar(INDEX_SZ, AS_OF, 100.0),
                _bar(INDEX_SZ, "2026-12-18", 101.0),
            ]
        )

        result = await _service().refresh(
            "CN",
            INDEX_SZ.lower(),
            domains=["index_quotes"],
            force=True,
            timeout=50,
            history_days=235,
            as_of=AS_OF,
        )

        assert result.symbol == INDEX_SZ
        assert result.domains["index_quotes"].status == "fresh"
        assert await coll.count_documents({"symbol": INDEX_SZ}) == 3


class TestIndexHistoryWindow:
    @pytest.mark.asyncio
    async def test_sunday_start_with_monday_bar_is_covered(self, di, real_mongo_db):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        await coll.insert_many([_bar(INDEX_SZ, "2026-04-27"), _bar(INDEX_SZ, AS_OF)])
        result = await di.refresh(
            "CN", INDEX_SZ, domains=["index_quotes"], force=True, history_days=235, as_of=AS_OF,
        )
        assert result.domains["index_quotes"].status == "fresh"
        assert result.domains["index_quotes"].record_count == 0

    @pytest.mark.asyncio
    async def test_insufficient_history_extends_start_to_window(self, real_mongo_db):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        await coll.insert_many(
            [_bar(INDEX_SZ, "2026-12-10"), _bar(INDEX_SZ, AS_OF)]
        )

        start, end, latest = await _service()._get_incremental_date_range(
            "CN", INDEX_SZ, "index_quotes", history_days=235, as_of=AS_OF,
        )

        assert latest == AS_OF
        assert end <= AS_OF
        assert start == "2026-04-26"  # AS_OF − 235 天
        assert _history_backfill_required(start, latest) is True

    @pytest.mark.asyncio
    async def test_sufficient_history_stays_incremental(self, real_mongo_db):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        await coll.insert_many(
            [_bar(INDEX_SZ, "2026-01-05"), _bar(INDEX_SZ, AS_OF)]
        )

        start, end, latest = await _service()._get_incremental_date_range(
            "CN", INDEX_SZ, "index_quotes", history_days=235, as_of=AS_OF,
        )

        assert latest == AS_OF
        assert end <= AS_OF
        assert start == "2026-12-10"  # 最新 − 7 天重叠窗口
        assert _history_backfill_required(start, latest) is False


class TestIndexIsolationAndIdempotency:
    @pytest.mark.asyncio
    async def test_same_number_stock_does_not_affect_index(self, real_mongo_db):
        stock_coll = real_mongo_db[get_collection_name("daily_quotes", "CN")]
        await stock_coll.insert_one(
            {"symbol": STOCK_SAME_NUM, "trade_date": "2020-01-02", "close": 9.0}
        )

        svc = _service()
        start, _end, latest = await svc._get_incremental_date_range(
            "CN", INDEX_SZ, "index_quotes", as_of=AS_OF,
        )
        assert latest is None
        assert start == "2026-10-18"  # AS_OF − 60 天，指数集合为空
        stock_start, _stock_end, stock_latest = await svc._get_incremental_date_range(
            "CN", STOCK_SAME_NUM, "daily_quotes", as_of=AS_OF,
        )
        assert stock_latest == "2020-01-02"
        assert stock_start == "2019-12-26"

    @pytest.mark.asyncio
    async def test_exchange_suffix_isolated(self, real_mongo_db):
        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        await coll.insert_many(
            [
                _bar(INDEX_SZ, "2026-12-15"),
                _bar(INDEX_SZ, AS_OF),
                _bar(INDEX_SH, "2026-06-01"),
            ]
        )

        start, _end, latest = await _service()._get_incremental_date_range(
            "CN", INDEX_SH, "index_quotes", as_of=AS_OF,
        )
        assert latest == "2026-06-01"
        assert start == "2026-05-25"

    @pytest.mark.asyncio
    async def test_repeated_write_is_idempotent(self, real_mongo_db):
        svc = _service()
        records = [
            _bar(INDEX_SZ, "2026-12-15", 99.0),
            _bar(INDEX_SZ, AS_OF, 100.0),
        ]
        first = await svc._write_to_mongo(records, "index_quotes", "CN")
        second = await svc._write_to_mongo(records, "index_quotes", "CN")

        coll = real_mongo_db[get_collection_name("index_quotes", "CN")]
        assert first == 2
        # 仓储返回新增数与实际修改数之和，命中但内容不变不重复计数。
        assert second == 0
        corrected = await svc._write_to_mongo(
            [records[0], _bar(INDEX_SZ, AS_OF, 101.0)], "index_quotes", "CN"
        )
        assert corrected == 1
        saved = await coll.find_one({"symbol": INDEX_SZ, "trade_date": AS_OF})
        assert saved["close"] == 101.0
        assert await coll.count_documents({"symbol": INDEX_SZ}) == 2
        assert await real_mongo_db[get_collection_name("daily_quotes", "CN")].count_documents(
            {"symbol": STOCK_SAME_NUM}
        ) == 0
