"""basic_info 历史时点读取（防未来快照）实库回归。"""

import uuid
from datetime import datetime

from app.data.core.interface import DataInterface
from app.data.core.refresh_service import filter_records_for_as_of
from app.data.storage.mongo.collections import get_collection_name

COLL_NAME = get_collection_name("basic_info", "CN")


def _unique_symbols(count: int) -> list:
    """生成不与真实标的冲突的测试 symbol，只用于本文件插入的行。"""
    suffix = uuid.uuid4().hex[:10].upper()
    return [f"PIT{suffix}{i}" for i in range(count)]


def _base_doc(symbol: str) -> dict:
    return {
        "symbol": symbol,
        "market": "CN",
        "exchange": "SZ",
        "list_date": "2020-01-01",
        "name": f"名称-{symbol}",
        "industry": "测试行业",
        "pe_ttm": 12.5,
        "total_mv": 100000000.0,
        "list_status": "L",
        "data_source": "test",
    }


async def test_as_of_freezes_future_or_unknown_updated_at(real_mongo_db):
    db = real_mongo_db
    coll = db[COLL_NAME]
    future_age, future_dt, missing, allowed = _unique_symbols(4)
    symbols = [future_age, future_dt, missing, allowed]

    docs = [
        {
            **_base_doc(future_age),
            # naive ISO 时间按 UTC 理解：01:00 UTC = 09:00 上海，晚于 08:00 截止
            "updated_at": "2026-01-15T01:00:00",
            "delist_date": "2026-06-01",
        },
        {
            **_base_doc(future_dt),
            # Mongo 读回的 naive datetime 按 UTC 理解：09:00 上海晚于截止
            "updated_at": datetime(2026, 1, 15, 1, 0, 0),
        },
        {
            **_base_doc(missing),
            # updated_at 缺失，无法证明快照不晚于截止
            "delist_date": "2026-06-01",
        },
        {
            **_base_doc(allowed),
            # 16:00 UTC = 次日 00:00 上海，不晚于 08:00 截止
            "updated_at": datetime(2026, 1, 14, 16, 0, 0),
        },
    ]
    await coll.insert_many(docs)
    try:
        di = DataInterface.get_instance()
        as_of = "2026-01-15T08:00:00"

        for sym in (future_age, future_dt, missing):
            env = await di.read("CN", "basic_info", symbol=sym, as_of=as_of)
            data = env["data"]
            assert isinstance(data, dict)
            assert data["symbol"] == sym
            assert data["name"] == sym
            assert data["market"] == "CN"
            assert data["exchange"] == "SZ"
            assert data["list_date"] == "2020-01-01"
            for hidden in (
                "industry",
                "pe_ttm",
                "total_mv",
                "list_status",
                "delist_date",
                "updated_at",
                "data_source",
            ):
                assert hidden not in data, (sym, hidden)

        env_allowed = await di.read("CN", "basic_info", symbol=allowed, as_of=as_of)
        allowed_doc = env_allowed["data"]
        assert allowed_doc["name"] == f"名称-{allowed}"
        assert allowed_doc["industry"] == "测试行业"
        assert allowed_doc["pe_ttm"] == 12.5
        assert allowed_doc["total_mv"] == 100000000.0
        assert allowed_doc["list_status"] == "L"

        env_list = await di.read("CN", "basic_info", as_of=as_of)
        assert isinstance(env_list["data"], list)
        by_symbol = {d["symbol"]: d for d in env_list["data"]}
        assert set(symbols) <= set(by_symbol)
        assert by_symbol[future_age]["name"] == future_age
        assert "industry" not in by_symbol[future_age]
        assert "delist_date" not in by_symbol[future_age]
        assert by_symbol[allowed]["industry"] == "测试行业"
    finally:
        await coll.delete_many({"symbol": {"$in": symbols}})


async def test_as_of_filters_unlisted_and_future_delist_date(real_mongo_db):
    db = real_mongo_db
    coll = db[COLL_NAME]
    unlisted, future_delist, old_delist = _unique_symbols(3)
    symbols = [unlisted, future_delist, old_delist]

    unlisted_doc = {
        **_base_doc(unlisted),
        "updated_at": "2026-01-10T00:00:00+00:00",
        "list_date": "2026-02-01",
    }
    future_delist_doc = {
        **_base_doc(future_delist),
        "updated_at": "2026-01-10T00:00:00+00:00",
        "delist_date": "2026-06-01",
    }
    old_delist_doc = {
        **_base_doc(old_delist),
        "updated_at": "2026-01-10T00:00:00+00:00",
        "list_status": "D",
        "delist_date": "2025-12-31",
    }
    await coll.insert_many([unlisted_doc, future_delist_doc, old_delist_doc])
    try:
        di = DataInterface.get_instance()
        as_of = "2026-01-15"

        env_unlisted = await di.read("CN", "basic_info", symbol=unlisted, as_of=as_of)
        assert env_unlisted["data"] is None

        env_future_delist = await di.read(
            "CN",
            "basic_info",
            symbol=future_delist,
            as_of=as_of,
        )
        data = env_future_delist["data"]
        assert data["symbol"] == future_delist
        assert data["name"] == f"名称-{future_delist}"
        assert "delist_date" not in data

        env_old_delist = await di.read(
            "CN",
            "basic_info",
            symbol=old_delist,
            as_of=as_of,
        )
        assert env_old_delist["data"]["delist_date"] == "2025-12-31"
        assert env_old_delist["data"]["list_status"] == "D"

        env_list = await di.read("CN", "basic_info", as_of=as_of)
        list_symbols = {d["symbol"] for d in env_list["data"]}
        assert unlisted not in list_symbols
        assert future_delist in list_symbols
        assert old_delist in list_symbols

        # 非历史读取保持原有行为：全量原样返回，不裁剪动态字段或退市日期
        env_plain_single = await di.read("CN", "basic_info", symbol=unlisted)
        assert env_plain_single["data"]["list_date"] == "2026-02-01"
        env_plain_future = await di.read("CN", "basic_info", symbol=future_delist)
        assert env_plain_future["data"]["delist_date"] == "2026-06-01"
        env_plain_list = await di.read("CN", "basic_info")
        plain_by_symbol = {d["symbol"]: d for d in env_plain_list["data"]}
        assert plain_by_symbol[unlisted]["list_date"] == "2026-02-01"
        assert plain_by_symbol[future_delist]["delist_date"] == "2026-06-01"
    finally:
        await coll.delete_many({"symbol": {"$in": symbols}})


def test_generic_refresh_filter_keeps_basic_info_static_exemption():
    records = [
        {
            "symbol": "FUTURE",
            "name": "未来快照",
            "list_date": "2099-01-01",
            "updated_at": "2099-01-01T00:00:00+00:00",
        }
    ]
    kept, dropped = filter_records_for_as_of("basic_info", records, "2026-01-15")
    assert kept == records
    assert dropped == 0
