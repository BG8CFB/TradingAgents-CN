"""更新策略配置与同步失败重试（真实配置加载 + 真实 Mongo 事件写入，无 mock）。"""


from app.data.config.update_strategy import (
    RetryPolicy,
    get_retry_policy,
    get_update_strategy,
    parse_retry_policy,
)
from app.data.scheduler.jobs.base.sync_job import BaseSyncJob


def test_strategy_merge_and_defaults():
    s = get_update_strategy("CN", "daily_quotes")
    assert s["trading_day_only"] is True
    assert "on_demand_before_analysis" in s["modes"]
    assert s["timeout_seconds"] == 1800

    news = get_update_strategy("cn", "news")
    assert news["trading_day_only"] is False
    assert news["timeout_seconds"] == 600
    assert news["retry"]["max_attempts"] == 2

    unknown = get_update_strategy("CN", "no_such_domain")
    assert unknown["retry"]["max_attempts"] == 3

    hk = get_update_strategy("HK", "daily_quotes")
    assert hk["retry"]["max_attempts"] == 2


def test_retry_policy_parse_and_delay():
    p = get_retry_policy("CN", "financial_data")
    assert p.max_attempts == 3
    assert p.backoff_seconds == [60.0, 300.0]
    assert p.delay_before(2) == 60.0
    assert p.delay_before(3) == 300.0
    assert p.delay_before(4) == 300.0

    bad = parse_retry_policy({"retry": {"max_attempts": "x", "backoff_seconds": [-1, "a"]}})
    assert bad.max_attempts == 3 and bad.backoff_seconds == [30.0, 120.0]


class _FlakyJob(BaseSyncJob):
    """前 fail_times 次返回失败，之后成功；不触达外部数据源。"""

    def __init__(self, fail_times: int, max_attempts: int = 3):
        super().__init__("CN", "market_quotes")
        self.fail_times = fail_times
        self.max_attempts = max_attempts
        self.attempts = 0

    def get_cron(self) -> str:
        return "0 0 * * *"

    def get_timezone(self) -> str:
        return "Asia/Shanghai"

    def _get_retry_policy(self) -> RetryPolicy:
        return RetryPolicy(max_attempts=self.max_attempts, backoff_seconds=[0.0, 0.0])

    async def _execute_once(self) -> dict:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            return {"status": "failed", "error": f"boom-{self.attempts}"}
        return {"status": "success", "count": 10}


async def test_retry_until_success(real_mongo_db):
    job = _FlakyJob(fail_times=2, max_attempts=3)
    result = await job._execute_unlocked()
    assert result["status"] == "success"
    assert job.attempts == 3


async def test_retry_exhausted_returns_failed(real_mongo_db):
    job = _FlakyJob(fail_times=5, max_attempts=2)
    result = await job._execute_unlocked()
    assert result["status"] == "failed"
    assert result["error"] == "boom-2"
    assert job.attempts == 2


async def test_skipped_is_not_retried(real_mongo_db):
    class _SkipJob(_FlakyJob):
        async def _execute_once(self) -> dict:
            self.attempts += 1
            return {"status": "skipped", "reason": "non_trading_day"}

    job = _SkipJob(fail_times=0, max_attempts=3)
    result = await job._execute_unlocked()
    assert result == {"status": "skipped", "reason": "non_trading_day"}
    assert job.attempts == 1
