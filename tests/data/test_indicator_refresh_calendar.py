"""真实库中的旧休市日估值不能推进巡检、补采与调度水位。"""

from datetime import date

import pytest

from app.data.core.refresh_service import DataRefreshService
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.scheduler.checkpoint import latest_stored_day
from app.data.scheduler.jobs.cn import CNDailyIndicatorsJob
from app.data.storage.mongo.collections import get_collection_name

pytestmark = pytest.mark.requires_db
DOMAIN = "daily_indicators"
SYMBOL = "300750"
FRIDAY, SATURDAY, SUNDAY = "2024-01-05", "2024-01-06", "2024-01-07"


async def _seed_legacy(db):
    await db.trade_calendar.insert_many([
        {"exchange": "SSE", "cal_date": day, "is_open": state}
        for day, state in ((FRIDAY, True), (SATURDAY, 0), (SUNDAY, False))
    ])
    rows = [
        {"symbol": SYMBOL, "trade_date": day, "data_source": "akshare", "pb": 3.0}
        for day in (FRIDAY, SATURDAY, SUNDAY)
    ]
    await db[get_collection_name(DOMAIN, "CN")].insert_many([dict(row) for row in rows])
    return rows


async def test_patrol_and_incremental_dates_exclude_closed_history(patrol_db):
    await _seed_legacy(patrol_db)
    assert await latest_stored_day("CN", DOMAIN, "trade_date") == date.fromisoformat(FRIDAY)
    svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
    _, end, latest = await svc._get_incremental_date_range("CN", SYMBOL, DOMAIN, as_of=SUNDAY)
    assert (end, latest) == (FRIDAY, FRIDAY)
    # 日历截至周日，下一天是否开市尚不明确，不能因缺记录而跳过补采。
    _, end, latest = await svc._get_incremental_date_range("CN", SYMBOL, DOMAIN, as_of="2024-01-08")
    assert (end, latest) == ("2024-01-08", FRIDAY)


async def test_job_tracks_accepted_rows_even_if_all_rows_already_exist(patrol_db):
    rows = await _seed_legacy(patrol_db)
    job = CNDailyIndicatorsJob()
    assert await job._write_records(rows) == 0
    assert await job._resolve_checkpoint_date(None) == FRIDAY
    closed_job = CNDailyIndicatorsJob()
    assert await closed_job._write_records(rows[1:]) == 0
    with pytest.raises(ValueError, match="没有有效"):
        await closed_job._resolve_checkpoint_date(None)
    # 保留落地过的原始行供稽核。
    assert await patrol_db[get_collection_name(DOMAIN, "CN")].count_documents({}) == 3
