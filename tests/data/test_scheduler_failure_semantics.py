"""同步任务失败语义与交易日配置化测试（真实 BaseSyncJob + SimulatedMongoDB，无 mock）。

覆盖：
- 全部 symbol 失败：不更新检查点、写 SYNC_FAILED、返回 failed
- 部分失败：更新检查点、写 SYNC_PARTIAL、返回 success + partial
- 无 error 的 0 条结果：合法空数据，按成功处理
- __all__/批量路径：error 非空判失败，无 error 的 0 条按成功
- trading_day_only 从 update_strategy.yaml 读取，缺失回退 MARKET_DATA_DOMAINS
"""

import pytest

from app.data.scheduler.jobs.base.sync_job import BaseSyncJob


class _ScriptedSyncJob(BaseSyncJob):
    """按脚本返回每个 symbol 的 fetch 结果；不触达外部数据源。"""

    def __init__(self, domain: str, symbols: list[str], outcomes: dict[str, object]):
        super().__init__("CN", domain)
        self.force_sync = True
        self._symbols = list(symbols)
        self._outcomes = dict(outcomes)

    def get_cron(self) -> str:
        return "0 0 * * *"

    def get_timezone(self) -> str:
        return "Asia/Shanghai"

    async def _get_symbols(self) -> list:
        return list(self._symbols)

    async def _fetch_and_write(self, router, symbol: str, start_date: str) -> dict:
        outcome = self._outcomes[symbol]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _TradingDayJob(BaseSyncJob):
    """固定交易日判定结果的 Job，用于验证 trading_day_only 配置是否生效。"""

    def __init__(self, domain: str, is_trading: bool):
        super().__init__("CN", domain)
        self._is_trading = is_trading
        self.fetch_calls = 0

    def get_cron(self) -> str:
        return "0 0 * * *"

    def get_timezone(self) -> str:
        return "Asia/Shanghai"

    async def _is_trading_day(self) -> bool:
        return self._is_trading

    async def _fetch_and_write(self, router, symbol: str, start_date: str) -> dict:
        self.fetch_calls += 1
        return {"count": 1, "data_source": "stub"}


async def _events(db, domain: str) -> list[dict]:
    return await db["sync_events"].find(
        {"market": "CN", "domain": domain}
    ).to_list(None)


class TestAllSymbolsFailed:
    @pytest.mark.asyncio
    async def test_all_failed_does_not_advance_checkpoint(self, inject_sim_db):
        job = _ScriptedSyncJob(
            "connect_status",
            ["A", "B"],
            {
                "A": RuntimeError("connection boom"),
                "B": {"count": 0, "data_source": "src", "error": "all sources failed"},
            },
        )
        result = await job._execute_once()

        assert result["status"] == "failed"
        assert result["failed_count"] == 2
        assert "A" in result["error"] and "B" in result["error"]
        assert len(result["error"]) <= 503

        cp = await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled")
        assert cp is None

        events = await _events(inject_sim_db, "connect_status")
        types = [e["event_type"] for e in events]
        assert "SYNC_FAILED" in types
        assert "SYNC_SUCCESS" not in types
        failed_event = next(e for e in events if e["event_type"] == "SYNC_FAILED")
        assert failed_event["failed_count"] == 2
        assert failed_event["failed_symbols"] == ["A", "B"]

    @pytest.mark.asyncio
    async def test_single_symbol_failure(self, inject_sim_db):
        job = _ScriptedSyncJob(
            "connect_status",
            ["ONLY"],
            {"ONLY": {"count": 0, "data_source": "src", "error": "upstream down"}},
        )
        result = await job._execute_once()
        assert result["status"] == "failed"
        assert result["failed_count"] == 1
        assert await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled") is None


class TestPartialFailure:
    @pytest.mark.asyncio
    async def test_partial_keeps_successes_and_writes_partial_event(self, inject_sim_db):
        job = _ScriptedSyncJob(
            "connect_status",
            ["A", "B", "C"],
            {
                "A": {"count": 5, "data_source": "src"},
                "B": {"count": 0, "data_source": "src", "error": "all sources failed"},
                "C": RuntimeError("boom"),
            },
        )
        result = await job._execute_once()

        assert result["status"] == "success"
        assert result.get("partial") is True
        assert result["failed_count"] == 2
        assert result["count"] == 5

        cp = await job._checkpoint.get_checkpoint("CN", "connect_status", "scheduled")
        assert cp is not None

        events = await _events(inject_sim_db, "connect_status")
        types = [e["event_type"] for e in events]
        assert "SYNC_PARTIAL" in types
        assert "SYNC_SUCCESS" not in types
        partial = next(e for e in events if e["event_type"] == "SYNC_PARTIAL")
        assert partial["failed_count"] == 2
        assert set(partial["failed_symbols"]) == {"B", "C"}

    @pytest.mark.asyncio
    async def test_partial_failed_symbols_truncated_to_twenty(self, inject_sim_db):
        symbols = [f"S{i:02d}" for i in range(25)]
        outcomes = {
            sym: (
                {"count": 1, "data_source": "src"}
                if sym == "S00"
                else {"count": 0, "data_source": "src", "error": "down"}
            )
            for sym in symbols
        }
        job = _ScriptedSyncJob("connect_status", symbols, outcomes)
        result = await job._execute_once()
        assert result["status"] == "success" and result["failed_count"] == 24
        events = await _events(inject_sim_db, "connect_status")
        partial = next(e for e in events if e["event_type"] == "SYNC_PARTIAL")
        assert len(partial["failed_symbols"]) == 20
        assert partial["failed_symbols"][0] == "S01"


class TestLegalEmptyBatch:
    @pytest.mark.asyncio
    async def test_all_empty_without_error_is_success(self, inject_sim_db):
        job = _ScriptedSyncJob(
            "news",
            ["__all__"],
            {"__all__": {"count": 0, "data_source": "src", "error": None}},
        )
        result = await job._execute_once()
        assert result["status"] == "success"
        assert not result.get("partial")
        assert await job._checkpoint.get_checkpoint("CN", "news", "scheduled") is not None
        events = await _events(inject_sim_db, "news")
        assert [e["event_type"] for e in events if e["event_type"] != "SYNC_START"] == [
            "SYNC_SUCCESS"
        ]

    @pytest.mark.asyncio
    async def test_batch_error_non_empty_is_failed(self, inject_sim_db):
        job = _ScriptedSyncJob(
            "news",
            ["__all__"],
            {"__all__": {"count": 0, "data_source": None, "error": "所有源失败: akshare"}},
        )
        result = await job._execute_once()
        assert result["status"] == "failed"
        assert await job._checkpoint.get_checkpoint("CN", "news", "scheduled") is None
        events = await _events(inject_sim_db, "news")
        assert any(e["event_type"] == "SYNC_FAILED" for e in events)


class TestTradingDayOnlyConfig:
    def test_update_strategy_values_preserve_existing_semantics(self):
        from app.data.config.update_strategy import get_update_strategy, is_trading_day_only

        assert get_update_strategy("CN", "daily_quotes")["trading_day_only"] is True
        assert get_update_strategy("CN", "news")["trading_day_only"] is False
        for domain in ("trade_calendar", "basic_info", "financial_data", "news"):
            assert get_update_strategy("CN", domain)["trading_day_only"] is False
        for domain in ("daily_quotes", "index_quotes", "factor_scores", "sector_quotes"):
            assert get_update_strategy("CN", domain)["trading_day_only"] is True
        assert is_trading_day_only("HK", "basic_info") is False
        assert is_trading_day_only("HK", "daily_quotes") is True
        assert is_trading_day_only("US", "news") is False
        assert is_trading_day_only("US", "market_quotes") is True
        assert is_trading_day_only("CN", "dividend") is False
        assert is_trading_day_only("CN", "concepts") is True

    @pytest.mark.asyncio
    async def test_market_domain_skips_on_non_trading_day(self, inject_sim_db):
        job = _TradingDayJob("daily_quotes", is_trading=False)
        result = await job._execute_once()
        assert result == {"status": "skipped", "reason": "non_trading_day"}
        assert job.fetch_calls == 0

    @pytest.mark.asyncio
    async def test_natural_day_domain_not_skipped_on_non_trading_day(self, inject_sim_db):
        job = _TradingDayJob("news", is_trading=False)
        result = await job._execute_once()
        assert result["status"] == "success"
        assert job.fetch_calls == 1
