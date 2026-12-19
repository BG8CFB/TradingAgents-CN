"""同步基类检查点水位与跳过留痕（真实 MongoDB/Redis，无 mock）。

覆盖配置驱动六域的合法旧日期/空批/幂等重复/无效日期/主键回读、
既有检查点不回退、混源拒收、无配置域合法空批，以及锁/非交易日跳过事件。
"""

from datetime import datetime, timedelta

import pytest

from app.data.config.update_strategy import get_update_strategy
from app.data.core.market import get_market_timezone
from app.data.scheduler.jobs.cn import (
    CNAdjFactorsJob,
    CNDailyIndicatorsJob,
    CNDailyQuotesJob,
    CNIndexQuotesJob,
    CNMoneyFlowJob,
    CNNewsJob,
    CNSectorQuotesJob,
)
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db

DOMAINS = (
    "daily_quotes",
    "index_quotes",
    "sector_quotes",
    "daily_indicators",
    "adj_factors",
    "money_flow",
)


def _today_cn():
    return datetime.now(get_market_timezone("CN")).date()


def _day(days_ago: int) -> str:
    return (_today_cn() - timedelta(days=days_ago)).isoformat()


def _quote(symbol: str, day: str, close: float = 10.0):
    return {
        "symbol": symbol,
        "trade_date": day,
        "period": "daily",
        "close": close,
        "data_source": "test",
    }


@pytest.fixture
async def real_redis_for_lock(real_app_redis):
    from app.data.storage.redis import client as redis_client_module

    redis_client_module.reset_client()
    try:
        yield real_app_redis
    finally:
        redis_client_module.reset_client()


def _assert_utc_iso(value: str) -> None:
    ts = datetime.fromisoformat(value)
    assert ts.tzinfo is not None
    assert ts.utcoffset() == timedelta(0)


def test_checkpoint_field_config_scoped_to_six_cn_domains():
    for domain in DOMAINS:
        assert get_update_strategy("CN", domain).get("checkpoint_field") == "trade_date"
    for domain in ("news", "announcements", "margin_trading", "factor_scores"):
        assert "checkpoint_field" not in get_update_strategy("CN", domain)
    assert "checkpoint_field" not in get_update_strategy("HK", "daily_quotes")
    assert "checkpoint_field" not in get_update_strategy("US", "daily_quotes")


async def test_real_batch_latest_key_is_not_the_global_latest(patrol_db):
    coll = patrol_db[get_collection_name("daily_quotes", "CN")]
    await coll.insert_one(_quote("609903", _day(1)))
    job = CNDailyQuotesJob()
    assert await job._write_records([_quote("609901", _day(7)), _quote("609901", _day(9))]) == 2
    assert await job._write_records([_quote("609902", _day(8))]) == 1
    assert await job._resolve_checkpoint_date(None) == _day(7)
    assert await job._resolve_checkpoint_date(_day(2)) == _day(2)


async def test_idempotent_replay_zero_count_succeeds_via_readback(patrol_db):
    record = _quote("609901", _day(5))
    assert await CNDailyQuotesJob()._write_records([record]) == 1
    replay = CNDailyQuotesJob()
    assert await replay._write_records([record]) == 0
    assert await replay._resolve_checkpoint_date(None) == _day(5)
    await patrol_db[get_collection_name("daily_quotes", "CN")].delete_one({"symbol": "609901", "trade_date": _day(5)})
    with pytest.raises(ValueError, match="回读"):
        await replay._resolve_checkpoint_date(None)


async def test_empty_or_invalid_batch_is_not_proof_of_success(patrol_db):
    for records in (
        [],
        [
            _quote("609901", _day(-2)),
            _quote("609901", "2025-02-30"),
            _quote("609901", "2024-12-10invalid"),
            _quote("  ", _day(1)),
            {"symbol": "609901", "trade_date": _day(1)},
        ],
    ):
        job = CNDailyQuotesJob()
        await job._write_records(records)
        with pytest.raises(ValueError, match="没有有效"):
            await job._resolve_checkpoint_date(None)
        assert await job._checkpoint.get_checkpoint("CN", job.domain, "scheduled") is None


async def test_mixed_adjustment_sources_only_accepted_rows_count(patrol_db):
    prior = {"symbol": "609901", "trade_date": _day(7), "data_source": "akshare", "adj_factor": 1.0}
    assert await CNAdjFactorsJob()._write_records([prior]) == 1
    rejected = {**prior, "trade_date": _day(1), "data_source": "tushare"}
    mixed = CNAdjFactorsJob()
    assert await mixed._write_records([rejected, {**prior, "symbol": "609902", "trade_date": _day(4)}]) == 1
    assert await mixed._resolve_checkpoint_date(None) == _day(4)
    refused = CNAdjFactorsJob()
    assert await refused._write_records([rejected]) == 0
    with pytest.raises(ValueError, match="没有有效"):
        await refused._resolve_checkpoint_date(None)


async def test_overstated_legacy_checkpoint_uses_earlier_real_date(patrol_db):
    job = CNDailyQuotesJob()
    await job._checkpoint.update_checkpoint("CN", job.domain, "scheduled", _day(1), 0)
    saved = await job._checkpoint.get_checkpoint("CN", job.domain, "scheduled")
    assert await job._start_date(saved) == "1970-01-01"
    await job._write_records([_quote("609901", _day(7)), _quote("609901", _day(-2))])
    assert await job._start_date(saved) == _day(7)
    assert await job._start_date(_day(9)) == _day(9)
    assert await job._resolve_checkpoint_date(saved) == _day(1)
    job.sync_mode = "full"
    assert await job._start_date(saved) == "1970-01-01"


async def test_event_domain_allows_a_day_without_new_records(patrol_db):
    job = CNNewsJob()
    assert await job._write_records([]) == 0
    assert await job._resolve_checkpoint_date(None) == _day(0)
    assert await job._start_date(_day(7)) == _day(7)


async def test_all_six_configured_domains_advance_with_old_date(patrol_db):
    day = _day(6)
    cases = [
        ("daily_quotes", _quote("609901", day)),
        ("index_quotes", {"symbol": "609901", "trade_date": day, "close": 1.0, "data_source": "test"}),
        ("sector_quotes", {"sector_code": "T_IND_A", "trade_date": day, "data_source": "test"}),
        ("daily_indicators", {"symbol": "609901", "trade_date": day, "data_source": "test"}),
        ("adj_factors", {"symbol": "609901", "trade_date": day, "adj_factor": 1.0, "data_source": "test"}),
        ("money_flow", {"symbol": "609901", "trade_date": day, "main_net_inflow": 1.0, "data_source": "test"}),
    ]
    jobs = [
        CNDailyQuotesJob,
        CNIndexQuotesJob,
        CNSectorQuotesJob,
        CNDailyIndicatorsJob,
        CNAdjFactorsJob,
        CNMoneyFlowJob,
    ]
    for cls, (domain, record) in zip(jobs, cases, strict=True):
        job = cls()
        assert job.domain == domain
        assert await job._write_records([record]) == 1, domain
        assert await job._resolve_checkpoint_date(None) == day, domain


async def test_non_trading_day_skip_writes_event_with_utc_time(patrol_db):
    await patrol_db[get_collection_name("trade_calendar", "CN")].insert_one(
        {"exchange": "SSE", "cal_date": _day(0), "is_open": False}
    )
    job = CNDailyQuotesJob()
    result = await job._execute_once()
    assert result == {"status": "skipped", "reason": "non_trading_day"}
    event = await patrol_db["sync_events"].find_one(
        {"market": "CN", "domain": "daily_quotes", "event_type": "SYNC_SKIPPED"}
    )
    assert event is not None
    assert event["reason"] == "non_trading_day"
    assert event["market"] == "CN" and event["domain"] == "daily_quotes"
    _assert_utc_iso(event["created_at"])


async def test_locked_skip_writes_event_with_utc_time(patrol_db, real_redis_for_lock):
    from app.data.storage.redis.locks import DistributedLock

    lock_key = "lock:sync:CN:sector_quotes"
    holder = DistributedLock(lock_key, ttl=60)
    assert await holder.acquire() is True
    try:
        job = CNSectorQuotesJob()
        result = await job.execute()
        assert result == {"status": "skipped", "reason": "locked"}
    finally:
        await holder.release()

    events = (
        await patrol_db["sync_events"]
        .find({"market": "CN", "domain": "sector_quotes", "event_type": "SYNC_SKIPPED"})
        .to_list(None)
    )
    assert len(events) == 1
    event = events[0]
    assert event["reason"] == "locked"
    assert event["market"] == "CN" and event["domain"] == "sector_quotes"
    _assert_utc_iso(event["created_at"])
