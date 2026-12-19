"""freshness_patrol 新契约覆盖测试：巡检名单、就绪窗与真实 MongoDB 实际交易日对照。"""

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app.data.core.market import get_market_timezone
from app.data.scheduler.checkpoint import latest_stored_day
from app.data.storage.mongo.collections import get_collection_name
from app.data.scheduler.freshness_patrol import (
    _MARKET_CLOSE_LOCAL,
    _PATROL_MARKET_DOMAINS,
    _judge_actual_trade_date,
    _ready_after_close,
)

_ROOT = Path(__file__).resolve().parents[2]
_CN_SCHEDULE = _ROOT / "app" / "data" / "scheduler" / "jobs" / "cn" / "schedule.yaml"


def _load_cn_schedule() -> dict:
    return yaml.safe_load(_CN_SCHEDULE.read_text(encoding="utf-8"))


def test_cn_patrol_covers_scheduled_market_domains():
    schedule = _load_cn_schedule()
    excluded = {"factor_scores", "market_quotes", "news"}
    scheduled = {domain for domain, cfg in schedule.items() if isinstance(cfg, dict) and cfg.get("cron")}
    patrol = set(_PATROL_MARKET_DOMAINS["CN"])

    assert {"index_quotes", "sector_quotes"} <= patrol
    assert not (patrol & excluded)
    assert scheduled - excluded <= patrol


def test_new_market_patrol_ready_windows_not_before_schedule():
    schedule = _load_cn_schedule()
    close_minutes = _MARKET_CLOSE_LOCAL["CN"] * 60

    for domain in ("index_quotes", "sector_quotes"):
        assert domain in _PATROL_MARKET_DOMAINS["CN"]
        cfg = schedule[domain]
        assert cfg["trading_day_only"] is True
        assert cfg["phase"] == "post_market"
        minute, hour = map(int, cfg["cron"].split()[:2])
        planned_minutes = hour * 60 + minute
        ready_minutes = close_minutes + _ready_after_close("CN", domain)
        assert ready_minutes >= planned_minutes


def test_actual_trade_date_verdict_pure():
    expected = date(2026, 12, 18)
    assert _judge_actual_trade_date(None, expected) == (
        True,
        "actual_trade_date_missing",
    )
    assert _judge_actual_trade_date(expected - timedelta(days=1), expected) == (
        True,
        "actual_trade_date_behind",
    )
    assert _judge_actual_trade_date(expected, expected) == (
        False,
        "actual_trade_date_ok",
    )


@pytest.mark.asyncio
@pytest.mark.requires_db
async def test_latest_trade_date_old_empty_future_on_real_mongo(patrol_db):
    today = datetime.now(get_market_timezone("CN")).date()
    coll = patrol_db[get_collection_name("index_quotes", "CN")]
    empty = await latest_stored_day("CN", "index_quotes", "trade_date")
    assert empty is None
    assert _judge_actual_trade_date(empty, today) == (True, "actual_trade_date_missing")

    old = date(2024, 2, 20)
    await coll.insert_many(
        [
            {"symbol": "000300.SH", "trade_date": old.isoformat()},
            {"symbol": "000300.SH", "trade_date": (today + timedelta(days=5)).isoformat()},
            {"symbol": "000300.SH", "trade_date": "2024-02-31"},
            {"symbol": "  ", "trade_date": today.isoformat()},
            {"trade_date": today.isoformat()},
        ]
    )
    actual = await latest_stored_day("CN", "index_quotes", "trade_date")
    assert actual == old
    assert _judge_actual_trade_date(actual, today) == (True, "actual_trade_date_behind")

    await coll.insert_one({"symbol": "000300.SH", "trade_date": today.isoformat()})
    actual = await latest_stored_day("CN", "index_quotes", "trade_date")
    assert actual == today
    assert _judge_actual_trade_date(actual, today) == (False, "actual_trade_date_ok")
