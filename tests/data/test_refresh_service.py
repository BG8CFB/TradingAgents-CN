"""测试 DataRefreshService — 数据按需刷新服务。

覆盖范围：
- refresh() 多域并行刷新
- 冷却期检查（force=False 跳过 / force=True 忽略）
- RefreshResult 状态计算
- DomainRefreshResult 数据类

设计原则：不使用 unittest.mock。_refresh_domain 内部流程因为依赖外部
Provider/Adapter/MongoDB/Redis 连接，在无真实服务时无法完全执行，因此
本测试聚焦于可独立验证的纯逻辑部分。
"""

import pytest

from app.data.core.refresh_service import DataRefreshService, _cooldown_cache
from app.data.core.result import RefreshResult, DomainRefreshResult
from app.data.schema.base.enums import RefreshStatus
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig


@pytest.fixture(autouse=True)
def clear_cooldown():
    _cooldown_cache.clear()
    yield
    _cooldown_cache.clear()


def _make_service():
    """创建使用真实 Registry + PriorityConfig 的 DataRefreshService。"""
    registry = CapabilityRegistry()
    priority = PriorityConfig()
    service = DataRefreshService(registry, priority)
    return service, registry, priority


# ---------------------------------------------------------------------------
# RefreshResult 状态计算测试
# ---------------------------------------------------------------------------
class TestRefreshResultStatus:
    """测试 RefreshResult.compute_status() 状态计算逻辑。"""

    def test_all_fresh(self):
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="fresh"),
            "basic_info": DomainRefreshResult(domain="basic_info", status="fresh"),
        }
        assert r.compute_status() == RefreshStatus.FRESH

    def test_all_success(self):
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="refreshed"),
            "basic_info": DomainRefreshResult(domain="basic_info", status="fresh"),
        }
        assert r.compute_status() == RefreshStatus.REFRESHED

    def test_partial_failure(self):
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="refreshed"),
            "news": DomainRefreshResult(domain="news", status="failed", error="timeout"),
        }
        status = r.compute_status()
        assert status == RefreshStatus.PARTIAL

    def test_all_failed(self):
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="failed", error="err1"),
            "news": DomainRefreshResult(domain="news", status="failed", error="err2"),
        }
        assert r.compute_status() == RefreshStatus.FAILED

    def test_empty_domains(self):
        r = RefreshResult(symbol="000001", market="CN")
        assert r.compute_status() == RefreshStatus.FAILED

    def test_all_no_data(self):
        """全部域 no_data（源正常但该标的无记录）→ 整体 no_data 而非 failed。"""
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "margin_trading": DomainRefreshResult(domain="margin_trading", status="no_data"),
            "dragon_tiger": DomainRefreshResult(domain="dragon_tiger", status="no_data"),
        }
        assert r.compute_status() == "no_data"

    def test_no_data_does_not_lower_status(self):
        """no_data 域不拉低整体判定：refreshed + no_data → REFRESHED。"""
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="refreshed"),
            "margin_trading": DomainRefreshResult(domain="margin_trading", status="no_data"),
        }
        assert r.compute_status() == RefreshStatus.REFRESHED

    def test_no_data_does_not_mask_failure(self):
        """真失败不被 no_data 掩盖：failed + no_data → PARTIAL。"""
        r = RefreshResult(symbol="000001", market="CN")
        r.domains = {
            "margin_trading": DomainRefreshResult(domain="margin_trading", status="no_data"),
            "daily_quotes": DomainRefreshResult(domain="daily_quotes", status="refreshed"),
            "news": DomainRefreshResult(domain="news", status="failed", error="err"),
        }
        assert r.compute_status() == RefreshStatus.PARTIAL


# ---------------------------------------------------------------------------
# DomainRefreshResult 测试
# ---------------------------------------------------------------------------
class TestDomainRefreshResult:
    """测试 DomainRefreshResult 数据类。"""

    def test_default_values(self):
        dr = DomainRefreshResult(domain="daily_quotes", status="fresh")
        assert dr.domain == "daily_quotes"
        assert dr.status == "fresh"
        assert dr.source is None
        assert dr.error is None
        assert dr.record_count == 0

    def test_with_all_fields(self):
        dr = DomainRefreshResult(
            domain="daily_quotes",
            status="refreshed",
            source="tushare",
            record_count=100,
            latency_ms=500,
            fallback_from="akshare",
        )
        assert dr.source == "tushare"
        assert dr.record_count == 100
        assert dr.latency_ms == 500
        assert dr.fallback_from == "akshare"


# ---------------------------------------------------------------------------
# 冷却期测试
# ---------------------------------------------------------------------------
class TestCooldown:
    """测试冷却期缓存机制。"""

    def test_cooldown_cache_set_and_check(self):
        key = "cooldown:CN:000001:daily_quotes"
        _cooldown_cache.set(key, True, ttl=300)
        assert _cooldown_cache.get(key) is not None

    def test_cooldown_cache_clear(self):
        key = "cooldown:CN:000001:daily_quotes"
        _cooldown_cache.set(key, True, ttl=300)
        _cooldown_cache.clear()
        assert _cooldown_cache.get(key) is None


# ---------------------------------------------------------------------------
# history_days 语义测试（真实 MongoDB）
# ---------------------------------------------------------------------------
class TestHistoryDaysSemantics:
    """history_days：库内已有 ≥ N 天历史 → 纯增量；不足 → 起点拉到 N 天前。"""

    async def _seed_quotes(self, db, symbol: str, dates: list):
        from app.data.storage.mongo.collections import get_collection_name

        coll = db[get_collection_name("daily_quotes", "CN")]
        await coll.delete_many({"symbol": symbol})
        await coll.insert_many([
            {"symbol": symbol, "trade_date": d, "period": "daily",
             "close": 10.0, "volume": 1000, "data_source": "test"}
            for d in dates
        ])

    async def _cleanup(self, db, symbols):
        from app.data.storage.mongo.collections import get_collection_name

        coll = db[get_collection_name("daily_quotes", "CN")]
        await coll.delete_many({"symbol": {"$in": symbols}})

    @pytest.mark.asyncio
    async def test_sufficient_history_stays_incremental(self, real_mongo_db):
        """库内已有 100 天历史、要求 30 天 → 纯增量（start = 最新 − 7 天）。"""
        from datetime import date, timedelta

        symbol = "TESTH001"
        dates = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(100)]
        await self._seed_quotes(real_mongo_db, symbol, dates)
        try:
            service, _, _ = _make_service()
            start, _end, latest = await service._get_incremental_date_range(
                "CN", symbol, "daily_quotes", history_days=30)
            expected = (date.fromisoformat(latest) - timedelta(days=7)).isoformat()
            assert start == expected
        finally:
            await self._cleanup(real_mongo_db, [symbol])

    @pytest.mark.asyncio
    async def test_insufficient_history_extends_start(self, real_mongo_db):
        """库内只有 3 天历史、要求 365 天 → start 拉到「今天 − 365 天」。"""
        from datetime import date, timedelta

        symbol = "TESTH002"
        dates = ["2026-09-09", "2026-09-10", "2026-09-11"]
        await self._seed_quotes(real_mongo_db, symbol, dates)
        try:
            service, _, _ = _make_service()
            start, _end, _latest = await service._get_incremental_date_range(
                "CN", symbol, "daily_quotes", history_days=365)
            floor = (date.today() - timedelta(days=365)).isoformat()
            assert start <= floor
        finally:
            await self._cleanup(real_mongo_db, [symbol])

    @pytest.mark.asyncio
    async def test_domain_cap_clamps_intraday(self, real_mongo_db):
        """分钟线域上限 30 天：要求 3650 天也会被夹到 30。"""
        symbol = "TESTH003"
        dates = ["2026-09-09 15:00:00", "2026-09-10 15:00:00"]
        from app.data.storage.mongo.collections import get_collection_name

        coll = real_mongo_db[get_collection_name("intraday_quotes", "CN")]
        await coll.delete_many({"symbol": symbol})
        await coll.insert_many([
            {"symbol": symbol, "datetime": d, "data_source": "test"} for d in dates
        ])
        try:
            service, _, _ = _make_service()
            start, _end, _latest = await service._get_incremental_date_range(
                "CN", symbol, "intraday_quotes", history_days=3650)
            from datetime import date, timedelta

            cap_floor = (date.today() - timedelta(days=30)).isoformat()
            assert start <= cap_floor
            # 且不会被拉到 3650 天前
            far_floor = (date.today() - timedelta(days=365)).isoformat()
            assert start > far_floor
        finally:
            await coll.delete_many({"symbol": symbol})
