"""CN 指数逐只补采起点与巡检覆盖（真实 MongoDB 临时库，无 mock）。

- CNIndexQuotesJob._start_date：缺记录走首次起点、旧记录取实库与检查点较早者、
  完整时按检查点、full 模式走首次起点，其它域仍按域整体核对。
- evaluate_domain：域日期达标时逐只核对固定基准池，返回 index_coverage_behind
  与 behind_symbols；其它域判定不变。
"""

from datetime import datetime, timedelta

import pytest

from app.data.core.index_universe import get_index_symbols
from app.data.core.market import get_market_timezone
from app.data.scheduler.freshness_patrol import (
    _expected_trading_date,
    evaluate_domain,
)
from app.data.scheduler.jobs.cn import CNDailyQuotesJob, CNIndexQuotesJob
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db


def _cn_today():
    return datetime.now(get_market_timezone("CN")).date()


async def _seed_calendar(db):
    """种 CN 近 60 天交易日历（工作日开市），覆盖 40 天回看窗口。"""
    today = _cn_today()
    docs = []
    for i in range(60, -1, -1):
        d = today - timedelta(days=i)
        docs.append(
            {
                "exchange": "SSE",
                "cal_date": d.isoformat(),
                "is_open": d.weekday() < 5,
            }
        )
    await db[get_collection_name("trade_calendar", "CN")].insert_many(docs)


async def _seed_checkpoint(db, domain: str, day: str):
    await db["sync_checkpoints"].insert_one(
        {
            "market": "CN",
            "domain": domain,
            "data_source": "scheduled",
            "last_sync_date": day,
            "last_sync_time": "2026-12-19T00:00:00+00:00",
            "status": "success",
            "record_count": 1,
        }
    )


async def test_index_start_date_checks_each_symbol(patrol_db):
    symbols = get_index_symbols("CN")
    assert len(symbols) >= 3
    missing = symbols[-1]
    old = symbols[0]
    recent_symbols = symbols[1:-1]

    today = _cn_today()
    day_recent = today.isoformat()
    day_old = (today - timedelta(days=5)).isoformat()
    coll = patrol_db[get_collection_name("index_quotes", "CN")]
    await coll.insert_one({"symbol": old, "trade_date": day_old})
    for sym in recent_symbols:
        await coll.insert_one({"symbol": sym, "trade_date": day_recent})

    job = CNIndexQuotesJob()
    # 缺记录 → 首次同步起点；旧记录 → 取该只实库日期与检查点较早者
    assert await job._start_date(day_recent, missing) == "1970-01-01"
    assert await job._start_date(day_recent, old) == day_old
    # 完整记录 → 检查点；不传 symbol 仍按域整体核对
    for sym in recent_symbols:
        assert await job._start_date(day_recent, sym) == day_recent
    assert await job._start_date(day_recent) == day_recent

    # 检查点早于实库日期时保留检查点，不回退放行
    earlier = (today - timedelta(days=20)).isoformat()
    assert await job._start_date(earlier, recent_symbols[0]) == earlier

    # full 模式与无检查点走首次同步起点
    job.sync_mode = "full"
    assert await job._start_date(day_recent, old) == "1970-01-01"
    assert await job._start_date(day_recent, missing) == "1970-01-01"
    incremental = CNIndexQuotesJob()
    assert await incremental._start_date(None, recent_symbols[0]) == "1970-01-01"

    # 其它域仍按域整体最新日期判定，不因某只股票无记录而回到起点
    daily_coll = patrol_db[get_collection_name("daily_quotes", "CN")]
    await daily_coll.insert_one({"symbol": "609901", "period": "daily", "trade_date": day_recent})
    daily_job = CNDailyQuotesJob()
    assert await daily_job._start_date(day_recent, "609999") == day_recent


async def test_evaluate_domain_checks_every_configured_index(patrol_db):
    await _seed_calendar(patrol_db)
    expected = await _expected_trading_date("CN", "index_quotes")
    assert expected is not None
    expected_day = expected.isoformat()
    await _seed_checkpoint(patrol_db, "index_quotes", expected_day)

    symbols = get_index_symbols("CN")
    assert len(symbols) >= 3
    missing = symbols[-1]
    old = symbols[0]
    coll = patrol_db[get_collection_name("index_quotes", "CN")]
    for sym in symbols:
        if sym != missing:
            await coll.insert_one({"symbol": sym, "trade_date": expected_day})

    # 域最大日期达标，但一只缺失
    missing_verdict = await evaluate_domain("CN", "index_quotes")
    assert missing_verdict["behind"] is True
    assert missing_verdict["reason"] == "index_coverage_behind"
    assert missing_verdict["behind_symbols"] == [missing]
    assert missing_verdict["actual_trade_date"] == expected_day

    # 补齐缺失的一只，另有一只日期过旧
    await coll.insert_one({"symbol": missing, "trade_date": expected_day})
    old_day = (expected - timedelta(days=3)).isoformat()
    await coll.update_one({"symbol": old}, {"$set": {"trade_date": old_day}})
    old_verdict = await evaluate_domain("CN", "index_quotes")
    assert old_verdict["behind"] is True
    assert old_verdict["reason"] == "index_coverage_behind"
    assert old_verdict["behind_symbols"] == [old]
    assert old_verdict["actual_trade_date"] == expected_day

    # 补齐过旧的一只 → 全量覆盖完整
    await coll.update_one({"symbol": old}, {"$set": {"trade_date": expected_day}})
    full_verdict = await evaluate_domain("CN", "index_quotes")
    assert full_verdict["behind"] is False
    assert full_verdict["reason"] == "up_to_date"
    assert full_verdict["actual_trade_date"] == expected_day
    assert "behind_symbols" not in full_verdict

    # 其它域判定不变：域内单只达标即不落后，不做逐只计算
    await _seed_checkpoint(patrol_db, "daily_quotes", expected_day)
    daily_coll = patrol_db[get_collection_name("daily_quotes", "CN")]
    await daily_coll.insert_one({"symbol": "609901", "period": "daily", "trade_date": expected_day})
    daily_verdict = await evaluate_domain("CN", "daily_quotes")
    assert daily_verdict["behind"] is False
    assert daily_verdict["reason"] == "up_to_date"
    assert "behind_symbols" not in daily_verdict
