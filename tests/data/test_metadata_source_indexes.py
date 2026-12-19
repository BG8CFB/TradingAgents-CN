"""MetadataRepo 双键兼容在真实唯一索引下的行为（真实 MongoDB，隔离库）。"""

import asyncio

import pytest
from pymongo.errors import DuplicateKeyError

from app.data.storage.mongo.index_definitions import (
    INDEX_DEFINITIONS,
    default_index_name,
)
from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

pytestmark = pytest.mark.requires_db

METADATA_COLLECTIONS = ("sync_checkpoints", "source_health")


def _unique_index_name(collection: str) -> str:
    fields = next(fields for fields, unique in INDEX_DEFINITIONS[collection] if unique)
    return default_index_name(fields)


@pytest.fixture
async def indexed_db(patrol_db):
    """按 INDEX_DEFINITIONS 为两个元数据集合建真实唯一索引。"""
    for name in METADATA_COLLECTIONS:
        for fields, unique in INDEX_DEFINITIONS[name]:
            await patrol_db[name].create_index(fields, unique=unique)
    yield patrol_db


async def test_real_unique_indexes_reject_same_source_duplicates(indexed_db):
    for name in METADATA_COLLECTIONS:
        info = await indexed_db[name].index_information()
        assert info[_unique_index_name(name)]["unique"] is True

        await indexed_db[name].insert_one(
            {"market": "CN", "domain": "index_quotes", "source": "akshare"}
        )
        with pytest.raises(DuplicateKeyError):
            await indexed_db[name].insert_one(
                {"market": "CN", "domain": "index_quotes", "source": "akshare"}
            )
        await indexed_db[name].delete_many({})


async def test_existing_single_key_docs_upgrade_in_place(indexed_db):
    repo = MetadataRepo()
    checkpoints = indexed_db["sync_checkpoints"]
    health = indexed_db["source_health"]

    await checkpoints.insert_many([
        {"market": "CN", "domain": "daily_quotes", "source": "akshare",
         "last_sync_date": "2026-01-01"},
        {"market": "CN", "domain": "basic_info", "data_source": "akshare",
         "last_sync_date": "2026-01-01"},
    ])
    await repo.update_checkpoint("CN", "daily_quotes", "akshare", "2026-12-18", 10)
    await repo.update_checkpoint("CN", "basic_info", "akshare", "2026-12-18", 20)

    assert await checkpoints.count_documents({}) == 2
    for domain in ("daily_quotes", "basic_info"):
        raw = await checkpoints.find_one({"domain": domain})
        assert raw["data_source"] == "akshare"
        assert raw["source"] == "akshare"
        assert raw["last_sync_date"] == "2026-12-18"

    await health.insert_many([
        {"market": "CN", "domain": "daily_quotes", "source": "akshare",
         "circuit_state": "open"},
        {"market": "CN", "domain": "basic_info", "data_source": "akshare",
         "circuit_state": "open"},
    ])
    await repo.upsert_health("CN", "akshare", "daily_quotes", {"circuit_state": "closed"})
    await repo.upsert_health("CN", "akshare", "basic_info", {"circuit_state": "closed"})

    assert await health.count_documents({}) == 2
    for domain in ("daily_quotes", "basic_info"):
        raw = await health.find_one({"domain": domain})
        assert raw["data_source"] == "akshare"
        assert raw["source"] == "akshare"
        assert raw["circuit_state"] == "closed"


async def test_concurrent_sources_and_repeated_writes(indexed_db):
    repo = MetadataRepo()
    checkpoints = indexed_db["sync_checkpoints"]
    health = indexed_db["source_health"]

    await asyncio.gather(
        repo.update_checkpoint("CN", "index_quotes", "akshare", "2026-12-18", 30),
        repo.update_checkpoint("CN", "index_quotes", "scheduled", "2026-12-18", 30),
    )
    await asyncio.gather(
        repo.update_checkpoint("CN", "index_quotes", "akshare", "2026-12-19", 31),
        repo.update_checkpoint("CN", "index_quotes", "akshare", "2026-12-19", 32),
    )
    assert await checkpoints.count_documents({"domain": "index_quotes"}) == 2

    await asyncio.gather(
        repo.upsert_health("CN", "akshare", "index_quotes", {"circuit_state": "closed"}),
        repo.upsert_health("CN", "scheduled", "index_quotes", {"circuit_state": "open"}),
    )
    await asyncio.gather(
        repo.upsert_health("CN", "akshare", "index_quotes", {"circuit_state": "open"}),
        repo.upsert_health("CN", "akshare", "index_quotes", {"circuit_state": "closed"}),
    )
    assert await health.count_documents({"domain": "index_quotes"}) == 2
    for source in ("akshare", "scheduled"):
        doc = await repo.get_health("CN", source, "index_quotes")
        assert doc is not None
        assert doc["data_source"] == doc["source"] == source


async def test_health_payload_cannot_override_identity(indexed_db):
    repo = MetadataRepo()
    await repo.upsert_health(
        "CN", "akshare", "daily_quotes",
        {"source": "evil", "data_source": "evil", "market": "HK",
         "domain": "other", "circuit_state": "closed"},
    )
    raw = await indexed_db["source_health"].find_one({})
    assert raw["market"] == "CN"
    assert raw["domain"] == "daily_quotes"
    assert raw["data_source"] == "akshare"
    assert raw["source"] == "akshare"
    assert raw["circuit_state"] == "closed"


async def test_conflicting_dual_keys_are_rejected_without_cross_source_write(indexed_db):
    repo = MetadataRepo()
    checkpoints = indexed_db["sync_checkpoints"]
    health = indexed_db["source_health"]

    conflict_cp = {
        "market": "CN", "domain": "daily_quotes",
        "data_source": "scheduled", "source": "akshare",
        "last_sync_date": "2026-01-01",
    }
    await checkpoints.insert_one(dict(conflict_cp))
    with pytest.raises(DuplicateKeyError):
        await repo.update_checkpoint("CN", "daily_quotes", "akshare", "2026-12-18", 1)
    unchanged = await checkpoints.find_one({"source": "akshare"})
    assert unchanged["data_source"] == "scheduled"
    assert unchanged["last_sync_date"] == "2026-01-01"
    assert await repo.get_checkpoint("CN", "daily_quotes", "akshare") is None

    with pytest.raises(ValueError, match="来源字段冲突"):
        await repo.update_checkpoint("CN", "daily_quotes", "scheduled", "2026-12-18", 2)
    assert await checkpoints.count_documents({"data_source": "scheduled"}) == 1
    old = await checkpoints.find_one({"source": "akshare"})
    assert old["data_source"] == "scheduled"
    assert old["last_sync_date"] == "2026-01-01"

    conflict_health = {
        "market": "HK", "domain": "daily_quotes",
        "data_source": "scheduled", "source": "yfinance",
        "circuit_state": "open",
    }
    await health.insert_one(dict(conflict_health))
    with pytest.raises(DuplicateKeyError):
        await repo.upsert_health("HK", "yfinance", "daily_quotes", {"circuit_state": "closed"})
    stored = await health.find_one({})
    assert stored["circuit_state"] == "open"
    assert stored["source"] == "yfinance"
    assert stored["data_source"] == "scheduled"
    assert await repo.get_health("HK", "yfinance", "daily_quotes") is None
