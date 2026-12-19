"""
同步状态修复单元测试 — 验证 5 层问题的修复方案。

覆盖：
1. SyncCheckpointSchema 新字段（scope/trigger/symbol/duration_ms）
2. MetadataRepo.update_checkpoint 写入带 market 字段 + 新参数
3. MetadataRepo.get_all_checkpoints 的 trigger 过滤 + market 隔离
4. DataInterface.get_sync_status 透传 trigger
5. get_latest_trade_day 交易日回退
6. DataRefreshService._get_incremental_date_range 三元组 + end_date 回退
7. DataRefreshService._refresh_domain 空结果区分 fresh/failed
8. refresh 成功后写 manual checkpoint
（历史第 8/9 节 worker 域同步 checkpoint 测试随遗留同步层删除，2026-11-02）

每例独立的 MongoDB 同时承载日历、行情和检查点。失败场景通过真实熔断器触发。
"""

import inspect
from datetime import date, timedelta

import pytest

from app.data.core.refresh_service import DataRefreshService
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.processor.circuit_breaker import FAILURE_THRESHOLD
from app.data.processor.fallback_router import FallbackRouter
from app.data.schema.domains.metadata import SyncCheckpointSchema
from app.data.storage.mongo.collections import get_collection_name


@pytest.fixture
def refresh_service():
    """隔离本例的真实路由熔断状态，避免影响其他刷新任务。"""
    FallbackRouter.reset_instance()
    try:
        yield DataRefreshService(CapabilityRegistry(), PriorityConfig())
    finally:
        FallbackRouter.reset_instance()


@pytest.fixture
def unavailable_quotes(refresh_service):
    """让所有可用日线源在当前实例中实际熔断，覆盖无源可读的失败分支。"""
    router = refresh_service._get_router()
    sources = router._registry.get_ordered_sources("CN", "daily_quotes")
    assert sources
    for source in sources:
        for _ in range(FAILURE_THRESHOLD):
            router._circuit.record_failure(source, domain="daily_quotes", market="CN")
        assert router._circuit.is_open(source, domain="daily_quotes", market="CN")
    return refresh_service


async def _seed_last_weekend(db):
    """将上一个完整周末和此前的两个开市日放进真实日历的 30 天回看窗口。"""
    today = date.today()
    sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    await db["trade_calendar"].insert_many([
        {"exchange": "SSE", "cal_date": (sunday - timedelta(days=i)).isoformat(), "is_open": i >= 2}
        for i in (3, 2, 1, 0)
    ])
    return (sunday - timedelta(days=2)).isoformat()


# ============================================================
# 测试 1: SyncCheckpointSchema 新字段
# ============================================================

class TestSyncCheckpointSchema:
    """验证 SyncCheckpointSchema 新增字段正确。"""

    def test_new_fields_all_optional_with_defaults(self):
        s = SyncCheckpointSchema(market="CN", domain="daily_quotes", data_source="tushare")
        doc = s.to_db_doc()
        assert doc["market"] == "CN"
        assert "scope" not in doc
        assert "trigger" not in doc
        assert "symbol" not in doc
        assert "duration_ms" not in doc

    def test_new_fields_when_set(self):
        s = SyncCheckpointSchema(
            market="CN", domain="daily_quotes", data_source="tushare",
            scope="single", trigger="manual", symbol="000001", duration_ms=200,
            last_sync_date="2026-06-19", status="success", record_count=5,
        )
        doc = s.to_db_doc()
        assert doc["scope"] == "single"
        assert doc["trigger"] == "manual"
        assert doc["symbol"] == "000001"
        assert doc["duration_ms"] == 200


# ============================================================
# 测试 2-3: MetadataRepo checkpoint 写入
# ============================================================

class TestMetadataRepoCheckpoint:

    @pytest.mark.asyncio
    async def test_update_checkpoint_includes_market_field(self, isolated_mongo_db):
        """核心 bug 修复：写入的文档必须包含 market 字段。"""
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        repo = MetadataRepo()
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="tushare",
            last_sync_date="2026-06-19", record_count=5, status="success",
        )

        coll = isolated_mongo_db["sync_checkpoints"]
        doc = await coll.find_one({"market": "CN", "domain": "daily_quotes"})
        assert doc is not None, "checkpoint 未写入或缺少 market 字段"
        assert doc["market"] == "CN"
        assert doc["record_count"] == 5

    @pytest.mark.asyncio
    async def test_update_checkpoint_with_new_optional_params(self, isolated_mongo_db):
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        repo = MetadataRepo()
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="akshare",
            last_sync_date="2026-06-19", record_count=10, status="success",
            duration_ms=500, scope="single", trigger="manual", symbol="000001",
        )

        coll = isolated_mongo_db["sync_checkpoints"]
        doc = await coll.find_one({"market": "CN", "symbol": "000001"})
        assert doc["scope"] == "single"
        assert doc["trigger"] == "manual"
        assert doc["symbol"] == "000001"
        assert doc["duration_ms"] == 500

    @pytest.mark.asyncio
    async def test_update_checkpoint_optional_params_not_overwrite_old_docs(self, isolated_mongo_db):
        """新参数为 None 时不写入 $set，避免覆盖旧文档字段。"""
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        repo = MetadataRepo()
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="tushare",
            last_sync_date="2026-06-19", record_count=1, status="success",
            scope="market", trigger="scheduled",
        )
        # 第二次不传可选参数（模拟旧调用方）
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="tushare",
            last_sync_date="2026-06-20", record_count=2, status="success",
        )

        coll = isolated_mongo_db["sync_checkpoints"]
        doc = await coll.find_one({"market": "CN", "domain": "daily_quotes"})
        assert doc["scope"] == "market"
        assert doc["trigger"] == "scheduled"
        assert doc["last_sync_date"] == "2026-06-20"

    @pytest.mark.asyncio
    async def test_get_all_checkpoints_trigger_filter(self, isolated_mongo_db):
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        repo = MetadataRepo()
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="tushare",
            last_sync_date="2026-06-19", record_count=5, status="success",
            trigger="manual", symbol="000001",
        )
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="akshare",
            last_sync_date="2026-06-19", record_count=100, status="success",
            trigger="scheduled",
        )

        scheduled = await repo.get_all_checkpoints("CN", "daily_quotes", trigger="scheduled")
        assert len(scheduled) >= 1
        for cp in scheduled:
            assert cp["trigger"] == "scheduled"

        manual = await repo.get_all_checkpoints("CN", "daily_quotes", trigger="manual")
        assert len(manual) >= 1
        for cp in manual:
            assert cp["trigger"] == "manual"
        assert any(cp.get("symbol") == "000001" for cp in manual)

    @pytest.mark.asyncio
    async def test_get_all_checkpoints_market_isolation(self, isolated_mongo_db):
        from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

        repo = MetadataRepo()
        await repo.update_checkpoint(
            market="CN", domain="daily_quotes", source="tushare",
            last_sync_date="2026-06-19", record_count=10, status="success",
        )
        await repo.update_checkpoint(
            market="HK", domain="daily_quotes", source="tushare_hk",
            last_sync_date="2026-06-19", record_count=20, status="success",
        )

        cn_cps = await repo.get_all_checkpoints("CN")
        hk_cps = await repo.get_all_checkpoints("HK")
        assert all(cp["market"] == "CN" for cp in cn_cps)
        assert all(cp["market"] == "HK" for cp in hk_cps)


# ============================================================
# 测试 4: DataInterface trigger 透传
# ============================================================

class TestDataInterfaceTriggerPassThrough:

    def test_signature_has_trigger_param(self):
        from app.data.core.interface import DataInterface
        sig = inspect.signature(DataInterface.get_sync_status)
        assert "trigger" in sig.parameters
        assert sig.parameters["trigger"].default is None

    @pytest.mark.asyncio
    async def test_trigger_passed_to_repo(self, metadata_repo, data_interface):
        for source, trigger in (("tushare", "scheduled"), ("akshare", "manual")):
            await metadata_repo.update_checkpoint(
                "CN", "daily_quotes", source, last_sync_date="2026-06-19",
                record_count=1, status="success", trigger=trigger,
            )
        assert len(await data_interface.get_sync_status("CN", "daily_quotes")) == 2
        rows = await data_interface.get_sync_status("CN", "daily_quotes", trigger="scheduled")
        assert len(rows) == 1
        assert rows[0]["trigger"] == "scheduled"
        assert rows[0]["data_source"] == "tushare"


# ============================================================
# 测试 5: get_latest_trade_day
# ============================================================

class TestGetLatestTradeDay:

    @pytest.mark.asyncio
    async def test_returns_latest_open_day_before_given_date(self, isolated_mongo_db):
        from app.data.core.market import get_latest_trade_day

        coll = isolated_mongo_db["trade_calendar"]
        await coll.insert_many([
            {"exchange": "SSE", "cal_date": "2026-06-18", "is_open": True},
            {"exchange": "SSE", "cal_date": "2026-06-19", "is_open": True},
            {"exchange": "SSE", "cal_date": "2026-06-20", "is_open": False},
            {"exchange": "SSE", "cal_date": "2026-06-21", "is_open": False},
        ])

        sunday = date(2026, 6, 21)
        result = await get_latest_trade_day("CN", sunday)
        assert result == date(2026, 6, 19), f"周日应回退到周五，实际: {result}"

    @pytest.mark.asyncio
    async def test_returns_none_when_no_calendar_data(self, isolated_mongo_db):
        from app.data.core.market import get_latest_trade_day
        result = await get_latest_trade_day("CN", date(2026, 6, 21))
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_for_all_closed_window(self, isolated_mongo_db):
        from app.data.core.market import get_latest_trade_day

        coll = isolated_mongo_db["trade_calendar"]
        await coll.insert_many([
            {"exchange": "SSE", "cal_date": "2026-06-18", "is_open": False},
            {"exchange": "SSE", "cal_date": "2026-06-19", "is_open": False},
        ])
        result = await get_latest_trade_day("CN", date(2026, 6, 21))
        assert result is None

    @pytest.mark.asyncio
    async def test_handles_holiday_long_weekend(self, isolated_mongo_db):
        from app.data.core.market import get_latest_trade_day

        coll = isolated_mongo_db["trade_calendar"]
        docs = [
            {"exchange": "SSE", "cal_date": "2026-09-28", "is_open": True},
            {"exchange": "SSE", "cal_date": "2026-09-29", "is_open": True},
            {"exchange": "SSE", "cal_date": "2026-09-30", "is_open": True},
        ]
        for day in range(1, 8):
            docs.append({"exchange": "SSE", "cal_date": f"2026-10-0{day}", "is_open": False})
        await coll.insert_many(docs)

        result = await get_latest_trade_day("CN", date(2026, 10, 5))
        assert result == date(2026, 9, 30)


# ============================================================
# 测试 6: _get_incremental_date_range
# ============================================================

class TestRefreshServiceDateRange:

    def test_returns_three_tuple(self):
        from app.data.core.refresh_service import DataRefreshService
        assert inspect.iscoroutinefunction(DataRefreshService._get_incremental_date_range)

    @pytest.mark.asyncio
    async def test_end_date_falls_back_to_trade_day(self, isolated_mongo_db, refresh_service):
        friday = await _seed_last_weekend(isolated_mongo_db)
        start, end, latest_db = await refresh_service._get_incremental_date_range(
            "CN", "TESTSYMBOL", "daily_quotes"
        )
        assert latest_db is None
        assert end == friday, f"end_date 应回退到最近交易日 {friday}，实际: {end}"

    @pytest.mark.asyncio
    async def test_latest_db_date_extracted_from_existing_data(self, isolated_mongo_db):
        from app.data.core.refresh_service import DataRefreshService
        from app.data.core.registry.capability import CapabilityRegistry
        from app.data.core.registry.priority import PriorityConfig
        from app.data.storage.mongo.collections import get_collection_name

        coll_name = get_collection_name("daily_quotes", "CN")
        coll = isolated_mongo_db[coll_name]
        await coll.insert_many([
            {"symbol": "000001", "trade_date": "2026-06-10", "close": 9.0},
            {"symbol": "000001", "trade_date": "2026-06-15", "close": 10.0},
        ])

        cal_coll = isolated_mongo_db["trade_calendar"]
        await cal_coll.insert_many([
            {"exchange": "SSE", "cal_date": "2026-06-19", "is_open": True},
        ])

        svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
        start, end, latest_db = await svc._get_incremental_date_range(
            "CN", "000001", "daily_quotes"
        )
        # find_one(sort=[("trade_date", -1)]) 应取最新 06-15
        assert latest_db == "2026-06-15", f"应取最新 trade_date 06-15，实际: {latest_db}"
        assert start == "2026-06-08"


# ============================================================
# 测试 7: _refresh_domain 空结果区分 fresh/failed
# ============================================================

class TestRefreshServiceFreshVsFailed:
    """强制刷新且没有 as_of，确认是路由取数失败后的判定。"""

    @pytest.mark.asyncio
    async def test_up_to_date_returns_fresh_not_failed(self, isolated_mongo_db, unavailable_quotes):
        """库已最新（latest_db_date >= end_date）且源不可用时应标 fresh。"""
        friday = await _seed_last_weekend(isolated_mongo_db)
        coll = isolated_mongo_db[get_collection_name("daily_quotes", "CN")]
        await coll.insert_one({"symbol": "TESTFRESH", "trade_date": friday, "close": 10.0})
        dr = await unavailable_quotes._refresh_domain("CN", "TESTFRESH", "daily_quotes", force=True, timeout=30)
        assert dr.status == "fresh", f"数据已最新时应标 fresh，实际: {dr.status}"
        assert await isolated_mongo_db["sync_checkpoints"].count_documents({}) == 0

    @pytest.mark.asyncio
    async def test_real_source_failure_returns_failed(self, isolated_mongo_db, unavailable_quotes):
        """库未最新（latest_db_date < end_date）且源不可用时应标 failed。"""
        friday = await _seed_last_weekend(isolated_mongo_db)
        previous = date.fromisoformat(friday) - timedelta(days=1)
        coll = isolated_mongo_db[get_collection_name("daily_quotes", "CN")]
        await coll.insert_one({"symbol": "TESTFAIL", "trade_date": previous.isoformat(), "close": 10.0})
        dr = await unavailable_quotes._refresh_domain("CN", "TESTFAIL", "daily_quotes", force=True, timeout=30)
        assert dr.status == "failed", f"源真正失败时应标 failed，实际: {dr.status}"
        assert dr.error
        assert await isolated_mongo_db["sync_checkpoints"].count_documents({}) == 0


class TestRefreshWritesCheckpoint:
    @pytest.mark.asyncio
    async def test_successful_refresh_writes_manual_checkpoint(self, isolated_mongo_db, refresh_service):
        """实际单股行情刷新成功后，核对批量写入的日线与同一标的手动检查点。"""
        symbol = "000001"
        dr = await refresh_service._refresh_domain(
            "CN", symbol, "daily_quotes", force=True, timeout=60, as_of="2026-06-18", history_days=10,
        )
        assert dr.status == "refreshed", f"成功应标 refreshed，实际: {dr.status}, {dr.error}"
        coll = isolated_mongo_db["sync_checkpoints"]
        doc = await coll.find_one({
            "market": "CN", "domain": "daily_quotes", "scope": "single", "symbol": symbol,
        })
        assert doc is not None, "手动刷新应写 scope=single checkpoint"
        assert doc["trigger"] == "manual"
        assert doc["symbol"] == symbol
        assert doc["status"] == "success"
        quotes = isolated_mongo_db[get_collection_name("daily_quotes", "CN")]
        assert doc["record_count"] == dr.record_count == await quotes.count_documents({"symbol": symbol}) > 0
