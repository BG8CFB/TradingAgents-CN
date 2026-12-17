"""计算型任务基类测试：分布式锁、失败退避重试、交易日跳过配置（真实锁/真实事件写入）。"""

import pytest

from app.data.config.update_strategy import RetryPolicy
from app.data.scheduler.jobs.base.compute_job import ComputeJob
from app.data.storage.redis.locks import DistributedLock

pytestmark = pytest.mark.requires_db


class _ScriptedComputeJob(ComputeJob):
    """按脚本返回每次 compute 的结果；不触达真实计算引擎。"""

    market = "CN"

    def __init__(
        self,
        domain: str,
        outcomes: list | None = None,
        *,
        max_attempts: int = 3,
        skip_non_trading: bool = False,
    ):
        self.domain = domain
        self.outcomes = list(outcomes or [])
        self.runs = 0
        self._max_attempts = max_attempts
        self._skip_non_trading = skip_non_trading
        self.force_sync = False

    async def compute(self) -> dict:
        self.runs += 1
        outcome = self.outcomes.pop(0) if self.outcomes else {"status": "ok"}
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def _get_retry_policy(self) -> RetryPolicy:
        return RetryPolicy(max_attempts=self._max_attempts, backoff_seconds=[0.0, 0.0])

    async def _should_skip_non_trading_day(self) -> bool:
        return self._skip_non_trading


async def _events(db, domain: str) -> list[dict]:
    return await db["sync_events"].find(
        {"market": "CN", "domain": domain}
    ).to_list(None)


async def test_compute_job_skipped_when_locked(inject_sim_db):
    holder = DistributedLock("lock:sync:CN:factor_scores", ttl=60)
    assert await holder.acquire() is True
    try:
        job = _ScriptedComputeJob("factor_scores")
        result = await job.execute()
        assert result == {"status": "skipped", "reason": "locked"}
        assert job.runs == 0
    finally:
        await holder.release()

    result = await job.execute()
    assert result == {"status": "ok"}
    assert job.runs == 1
    events = await _events(inject_sim_db, "factor_scores")
    locked_events = [
        e for e in events
        if e["event_type"] == "SYNC_SKIPPED" and e.get("reason") == "locked"
    ]
    assert len(locked_events) == 1


async def test_compute_job_retries_until_success(inject_sim_db):
    job = _ScriptedComputeJob(
        "factor_scores",
        [RuntimeError("boom-1"), RuntimeError("boom-2"), {"status": "ok", "rows": 3}],
        max_attempts=3,
    )
    result = await job._execute_unlocked()

    assert result == {"status": "ok", "rows": 3}
    assert job.runs == 3
    events = await _events(inject_sim_db, "factor_scores")
    types = [e["event_type"] for e in events]
    assert types.count("SYNC_START") == 1
    assert types.count("SYNC_RETRY") == 2
    assert types.count("SYNC_SUCCESS") == 1
    assert types.count("SYNC_FAILED") == 2
    retry_events = [e for e in events if e["event_type"] == "SYNC_RETRY"]
    assert [e["attempt"] for e in retry_events] == [1, 2]
    assert retry_events[0]["error"] == "boom-1"


async def test_compute_job_retry_exhausted_returns_failed(inject_sim_db):
    job = _ScriptedComputeJob(
        "factor_scores",
        [RuntimeError("boom-1"), RuntimeError("boom-2"), RuntimeError("boom-3")],
        max_attempts=2,
    )
    result = await job._execute_unlocked()

    assert result["status"] == "failed"
    assert result["error"] == "boom-2"
    assert job.runs == 2
    events = await _events(inject_sim_db, "factor_scores")
    types = [e["event_type"] for e in events]
    assert types.count("SYNC_START") == 1
    assert types.count("SYNC_RETRY") == 1
    assert types.count("SYNC_FAILED") == 2
    assert "SYNC_SUCCESS" not in types


async def test_compute_job_skips_non_trading_day_by_config(inject_sim_db):
    job = _ScriptedComputeJob("factor_scores", skip_non_trading=True)
    result = await job._execute_once()
    assert result == {"status": "skipped", "reason": "non_trading_day"}
    assert job.runs == 0
    events = await _events(inject_sim_db, "factor_scores")
    assert [e["event_type"] for e in events] == ["SYNC_SKIPPED"]


async def test_compute_job_force_sync_bypasses_non_trading_skip(inject_sim_db):
    job = _ScriptedComputeJob("factor_scores", skip_non_trading=True)
    job.force_sync = True
    result = await job._execute_once()
    assert result == {"status": "ok"}
    assert job.runs == 1


async def test_compute_job_natural_day_domain_not_skipped(inject_sim_db):
    job = _ScriptedComputeJob("news", skip_non_trading=True)
    result = await job._execute_once()
    assert result == {"status": "ok"}
    assert job.runs == 1
