"""同步任务的分布式互斥：同市场同域同时只允许一个执行者（真实锁实现，无 mock）。"""

import pytest

from app.data.scheduler.jobs.base.sync_job import BaseSyncJob
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db


class _RecordingJob(BaseSyncJob):
    """只验证锁包装层：不触达外部数据源，记录主体是否执行。"""

    def __init__(self, market: str, domain: str):
        super().__init__(market, domain)
        self.runs = 0

    def get_cron(self) -> str:
        return "0 0 * * *"

    def get_timezone(self) -> str:
        return "Asia/Shanghai"

    async def _execute_unlocked(self) -> dict:
        self.runs += 1
        return {"status": "success", "count": 0}


async def test_same_market_domain_skipped_when_locked():
    job = _RecordingJob("CN", "daily_quotes")
    holder = DistributedLock("lock:sync:CN:daily_quotes", ttl=60)
    assert await holder.acquire() is True
    try:
        result = await job.execute()
        assert result == {"status": "skipped", "reason": "locked"}
        assert job.runs == 0
    finally:
        await holder.release()

    # 锁释放后同一任务可正常执行
    result = await job.execute()
    assert result["status"] == "success"
    assert job.runs == 1


async def test_different_domain_or_market_not_blocked():
    holder = DistributedLock("lock:sync:CN:daily_quotes", ttl=60)
    assert await holder.acquire() is True
    try:
        other_domain = _RecordingJob("CN", "adj_factors")
        other_market = _RecordingJob("HK", "daily_quotes")
        assert (await other_domain.execute())["status"] == "success"
        assert (await other_market.execute())["status"] == "success"
        assert other_domain.runs == 1 and other_market.runs == 1
    finally:
        await holder.release()
