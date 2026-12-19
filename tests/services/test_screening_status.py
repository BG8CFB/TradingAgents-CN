"""筛选结果 data_status 状态契约测试（真实 MongoDB 隔离库，禁止替身）。"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db

_COLLECTIONS = (
    "stock_basic_info",
    "stock_daily_quotes",
    "stock_daily_indicators",
    "market_quotes",
    "stock_financial_data",
    "stock_factor_scores",
)


@pytest.fixture
async def status_db():
    """为单个用例创建真实独立隔离库，仅承载本用例样本。"""
    import app.core.database as db_module
    from app.data.core.interface import DataInterface
    from app.data.storage.mongo.client import get_motor_db, reset_client

    batch = uuid.uuid4().hex[:10]
    db_name = f"tradingagents_test_screening_status_{batch}"

    reset_client()
    DataInterface.reset_instance()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    isolated = db_module.mongo_client[db_name]
    try:
        assert not await isolated.list_collection_names()
        db_module.mongo_db = isolated
        assert get_motor_db().name == db_name
        yield isolated, batch
    finally:
        try:
            # 只清理由此用例独占、初始为空且没有其他写入者的临时集合。
            for name in set(await isolated.list_collection_names()).intersection(_COLLECTIONS):
                coll = isolated[name]
                await coll.delete_many({"_test_batch": batch})
                if isolated.name == db_name and not await coll.find_one({}, {"_id": 1}):
                    await coll.drop()
        finally:
            reset_client()
            await db_module.db_manager.close_connections()
            db_module.mongo_client = None
            db_module.mongo_db = None
            DataInterface.reset_instance()


def _tagged(batch: str, docs: list) -> list:
    return [{**doc, "_test_batch": batch} for doc in docs]


async def test_data_status_distinguishes_domains_and_takes_latest_record(status_db):
    from app.models.screening import DATA_DOMAIN_FRESHNESS
    from app.services.screening.status_service import get_data_status

    db, batch = status_db
    # basic_info：有记录但没有日期字段
    await db["stock_basic_info"].insert_many(_tagged(batch, [{
        "symbol": "TSTATUS01", "name": "无日期基础", "data_source": "legacy_basic",
    }]))
    # daily_quotes：按交易日取最新一条，data_source 必须来自同一条记录
    await db["stock_daily_quotes"].insert_many(_tagged(batch, [
        {"symbol": "TSTATUS01", "trade_date": "2026-12-18", "period": "daily",
         "data_source": "baostock", "updated_at": "2020-01-01"},
        {"symbol": "TSTATUS01", "trade_date": "2026-12-15", "period": "daily",
         "data_source": "tushare", "updated_at": "2099-01-01"},
    ]))
    await db["stock_daily_indicators"].insert_many(_tagged(batch, [{
        "symbol": "TSTATUS01", "trade_date": "2026-12-18", "data_source": "computed",
    }]))
    # market_quotes：旧记录无 trade_date，兼容回退 updated_at
    await db["market_quotes"].insert_many(_tagged(batch, [{
        "symbol": "TSTATUS01", "updated_at": "2026-12-16T10:30:00",
        "data_source": "akshare",
    }]))
    await db["stock_financial_data"].insert_many(_tagged(batch, [{
        "symbol": "TSTATUS01", "report_period": "2025-12-31", "data_source": "tushare_fin",
    }]))
    # factor_scores 留空 → empty

    statuses = await get_data_status("CN")
    assert [e["domain"] for e in statuses] == [
        "basic_info", "daily_quotes", "daily_indicators",
        "market_quotes", "financial_data", "factor_scores",
    ]
    by_domain = {e["domain"]: e for e in statuses}
    for entry in statuses:
        assert set(entry) == {"domain", "freshness", "latest_date", "status", "data_source"}
        assert entry["freshness"] == DATA_DOMAIN_FRESHNESS.get(entry["domain"], "")

    assert by_domain["basic_info"] == {
        "domain": "basic_info",
        "freshness": DATA_DOMAIN_FRESHNESS["basic_info"],
        "latest_date": None,
        "status": "undated",
        "data_source": "legacy_basic",
    }
    assert by_domain["daily_quotes"] == {
        "domain": "daily_quotes",
        "freshness": DATA_DOMAIN_FRESHNESS["daily_quotes"],
        "latest_date": "2026-12-18",
        "status": "available",
        "data_source": "baostock",
    }
    assert by_domain["daily_indicators"]["status"] == "available"
    assert by_domain["daily_indicators"]["latest_date"] == "2026-12-18"
    assert by_domain["daily_indicators"]["data_source"] == "computed"
    assert by_domain["market_quotes"]["status"] == "available"
    assert by_domain["market_quotes"]["latest_date"] == "2026-12-16"
    assert by_domain["market_quotes"]["data_source"] == "akshare"
    assert by_domain["financial_data"]["status"] == "available"
    assert by_domain["financial_data"]["latest_date"] == "2025-12-31"
    assert by_domain["financial_data"]["data_source"] == "tushare_fin"
    assert by_domain["factor_scores"] == {
        "domain": "factor_scores",
        "freshness": DATA_DOMAIN_FRESHNESS["factor_scores"],
        "latest_date": None,
        "status": "empty",
        "data_source": None,
    }


async def test_data_status_marks_error_when_domain_read_fails(status_db):
    from app.services.screening.status_service import get_data_status

    statuses = await get_data_status("INVALID_MARKET")
    assert len(statuses) == 6
    for entry in statuses:
        assert entry["status"] == "error"
        assert entry["latest_date"] is None
        assert entry["data_source"] is None
