"""A 股已实施公司行动 v1 调度与单股刷新契约测试。

覆盖任务注册、每日 20:00 含非交易日排期、首轮/全量/重叠回看窗口与检查点
推进边界、双源配置及其余市场兼容、单股事件复核与稀疏窗口口径，以及真实仓储
幂等写入、更正审计与批量超时上界。不发起外部网络请求；数据库用例使用独立
真实测试库（patrol_db）与唯一 symbol，finally 只清理本用例自身数据。
"""

import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from app.core.config import settings
from app.data.config.update_strategy import get_update_strategy
from app.data.core.interface import DataInterface
from app.data.core.market import get_market_timezone
from app.data.core.refresh_service import (
    DataRefreshService,
    _INCREMENTAL_DOMAINS,
    _SUPPORTED_ON_DEMAND_DOMAINS,
    _cooldown_cache,
    _event_empty_windows,
    _history_backfill_required,
    _validate_single_event_rows,
)
from app.data.core.registry.capability import CapabilityRegistry
from app.data.core.registry.priority import PriorityConfig
from app.data.monitoring.source_health import SourceHealthMonitor
from app.data.processor.fallback_router import FallbackRouter
from app.data.schema.base.enums import SupportLevel
from app.data.scheduler.job_registry import JobRegistry
from app.data.scheduler.jobs.base.sync_job import BaseSyncJob
from app.data.scheduler.jobs.cn import CNCorporateActionsJob, register_cn_jobs
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.corporate_actions_repo import (
    CorporateActionsRepo,
)
from app.data.storage.mongo.revisions import REVISION_COLLECTION, list_revisions

ROOT = Path(__file__).resolve().parents[2]
JOBS_DIR = ROOT / "app" / "data" / "scheduler" / "jobs"
CONFIG_DIR = ROOT / "app" / "data" / "config"

INITIAL_DAYS = 14
OVERLAP_DAYS = 7
AS_OF = "2025-12-31"
SYMBOL = "000001"
START = "2024-02-01"
END = "2024-03-01"


def _load_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _unique_symbol() -> str:
    return str(900000 + uuid.uuid4().int % 100000)


def _marker() -> str:
    return f"test-ca-sync-{uuid.uuid4().hex[:12]}"


def _cn_today():
    return datetime.now(get_market_timezone("CN")).date()


async def _start_window(job: CNCorporateActionsJob, checkpoint):
    before = _cn_today()
    got = await job._start_date(checkpoint)
    after = _cn_today()
    if before != after:
        pytest.skip("用例运行跨过上海午夜，无法校对相对日期窗口")
    return got, after


def _event_row(
    symbol: str = SYMBOL,
    ex_date: str = "2024-02-15",
    announce_date: str = "2024-01-15",
    **extra,
) -> dict:
    row = {
        "symbol": symbol,
        "ex_date": ex_date,
        "announce_date": announce_date,
        "action_type": "cash_dividend",
    }
    row.update(extra)
    return row


class TestCnActionsRegistrationAndSchedule:
    def test_job_registered_and_full_market_mode(self):
        registry = JobRegistry()
        register_cn_jobs(registry)
        entry = registry.get_job("corporate_actions", "CN")
        assert entry is not None
        job = entry["class"]()
        assert isinstance(job, CNCorporateActionsJob)
        assert isinstance(job, BaseSyncJob)
        assert (job.market, job.domain) == ("CN", "corporate_actions")
        assert job._needs_symbol_list() is False
        assert job._domain_trading_day_only() is False

    def test_schedule_runs_daily_at_shanghai_2000_without_trading_day_filter(self):
        conf = _load_yaml(JOBS_DIR / "cn" / "schedule.yaml")["corporate_actions"]
        assert conf["cron"].split() == ["0", "20", "*", "*", "*"]
        assert conf["timezone"] == "Asia/Shanghai"
        assert conf["mode"] == "incremental"
        assert conf["phase"] == "post_market"
        assert conf["trading_day_only"] is False

        job = CNCorporateActionsJob()
        assert job.get_cron() == conf["cron"]
        assert job.get_timezone() == conf["timezone"]

    def test_update_strategy_windows(self):
        strategy = get_update_strategy("CN", "corporate_actions")
        assert strategy["trading_day_only"] is False
        assert strategy["revision_audit"] is True
        assert set(strategy["modes"]) >= {
            "scheduled",
            "manual",
            "on_demand_before_analysis",
        }
        assert strategy["initial_days"] == INITIAL_DAYS
        assert strategy["overlap_days"] == OVERLAP_DAYS
        assert strategy["candidate_quarters"] == 4

    def test_cn_dual_source_configuration(self):
        capabilities = _load_yaml(CONFIG_DIR / "capability_matrix.yaml")
        priorities = _load_yaml(CONFIG_DIR / "default_priorities.yaml")
        assert capabilities["CN"]["corporate_actions"] == {
            "tushare": "full",
            "akshare": "partial",
        }
        assert priorities["CN"]["corporate_actions"] == ["tushare", "akshare"]

    def test_hk_us_configuration_preserved(self):
        capabilities = _load_yaml(CONFIG_DIR / "capability_matrix.yaml")
        priorities = _load_yaml(CONFIG_DIR / "default_priorities.yaml")
        assert capabilities["HK"]["corporate_actions"] == {
            "akshare_hk": "full",
            "yfinance_hk": "partial",
        }
        assert priorities["HK"]["corporate_actions"] == [
            "akshare_hk",
            "yfinance_hk",
        ]
        assert capabilities["US"]["corporate_actions"] == {
            "yfinance": "full",
            "alpha_vantage": "full",
            "finnhub": "partial",
        }
        assert priorities["US"]["corporate_actions"] == [
            "yfinance",
            "alpha_vantage",
            "finnhub",
        ]

        hk = _load_yaml(JOBS_DIR / "hk" / "schedule.yaml")["corporate_actions"]
        assert hk["cron"] == "0 20 * * *"
        assert hk["timezone"] == "Asia/Hong_Kong"
        assert hk["source"] == "akshare_hk"
        us = _load_yaml(JOBS_DIR / "us" / "schedule.yaml")["corporate_actions"]
        assert us["cron"] == "0 18 * * *"
        assert us["timezone"] == "America/New_York"
        assert us["source"] == "yfinance"

        for market in ("HK", "US"):
            strategy = get_update_strategy(market, "corporate_actions")
            assert strategy["trading_day_only"] is False
            assert strategy["revision_audit"] is True


class TestCnActionsCheckpointWindow:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("checkpoint", [None, ""])
    async def test_missing_checkpoint_uses_initial_window(self, checkpoint):
        job = CNCorporateActionsJob()
        got, today = await _start_window(job, checkpoint)
        expected = (today - timedelta(days=INITIAL_DAYS - 1)).isoformat()
        assert got == expected

    @pytest.mark.asyncio
    async def test_full_mode_ignores_recent_checkpoint(self):
        job = CNCorporateActionsJob()
        job.sync_mode = "full"
        checkpoint = (_cn_today() - timedelta(days=1)).isoformat()
        got, today = await _start_window(job, checkpoint)
        expected = (today - timedelta(days=INITIAL_DAYS - 1)).isoformat()
        assert got == expected

    @pytest.mark.asyncio
    async def test_future_checkpoint_rejected(self):
        job = CNCorporateActionsJob()
        checkpoint = (_cn_today() + timedelta(days=5)).isoformat()
        got, today = await _start_window(job, checkpoint)
        expected = (today - timedelta(days=INITIAL_DAYS - 1)).isoformat()
        assert got == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize("age_days", [0, 2, OVERLAP_DAYS - 1])
    async def test_recent_checkpoint_keeps_overlap_window(self, age_days):
        job = CNCorporateActionsJob()
        today = _cn_today()
        checkpoint = (today - timedelta(days=age_days)).isoformat()
        got, today_after = await _start_window(job, checkpoint)
        expected = (today_after - timedelta(days=OVERLAP_DAYS - 1)).isoformat()
        assert got == expected
        assert got <= checkpoint

    @pytest.mark.asyncio
    @pytest.mark.parametrize("age_days", [OVERLAP_DAYS, 20, 60])
    async def test_older_checkpoint_catches_up_from_checkpoint(self, age_days):
        job = CNCorporateActionsJob()
        today = _cn_today()
        checkpoint = (today - timedelta(days=age_days)).isoformat()
        got, today_after = await _start_window(job, checkpoint)
        if age_days == OVERLAP_DAYS:
            expected = checkpoint
        else:
            expected = (today_after - timedelta(days=age_days)).isoformat()
        assert got == expected

    @pytest.mark.asyncio
    async def test_checkpoint_exactly_at_overlap_boundary(self):
        job = CNCorporateActionsJob()
        today = _cn_today()
        checkpoint = (today - timedelta(days=OVERLAP_DAYS - 1)).isoformat()
        got, today_after = await _start_window(job, checkpoint)
        assert got == (today_after - timedelta(days=OVERLAP_DAYS - 1)).isoformat()


class TestCnActionsSparseEmptyResult:
    def test_cn_corporate_actions_empty_window_is_not_market_failure(self):
        for symbol in ("__all__", "300750"):
            router = FallbackRouter(CapabilityRegistry(), PriorityConfig())
            status = router._handle_empty_result(
                "CN", "tushare", "corporate_actions", symbol, time.time()
            )
            assert status == "no_data", symbol
            state = router._circuit.get_state(
                "tushare", domain="corporate_actions", market="CN"
            )
            assert state.value == "closed", symbol

    def test_empty_window_records_no_data_health_without_failure(self):
        source = f"ca-empty-{uuid.uuid4().hex[:8]}"
        router = FallbackRouter(CapabilityRegistry(), PriorityConfig())
        try:
            for symbol in ("__all__", "300750"):
                status = router._handle_empty_result(
                    "CN", source, "corporate_actions", symbol, time.time()
                )
                assert status == "no_data", symbol
            health = router._health_monitor.get_health(
                "CN", source, "corporate_actions"
            )
            assert health["no_data_count"] == 2
            assert health["failure_count"] == 0
            assert health["success_count"] == 0
            state = router._circuit.get_state(
                source, domain="corporate_actions", market="CN"
            )
            assert state.value == "closed"
        finally:
            monitor = SourceHealthMonitor()
            monitor._stats.pop(f"CN:{source}:corporate_actions", None)
            monitor._events.pop(f"CN:{source}:corporate_actions", None)

    def test_empty_window_releases_half_open_probe_token(self):
        source = f"ca-probe-{uuid.uuid4().hex[:8]}"
        router = FallbackRouter(CapabilityRegistry(), PriorityConfig())
        try:
            for _ in range(3):
                router._circuit.record_failure(
                    source, domain="corporate_actions", market="CN"
                )
            key = (source, "corporate_actions", "CN")
            router._circuit._states[key]["opened_at"] = time.time() - 10**6
            token = router._circuit.acquire_permission(
                source, domain="corporate_actions", market="CN"
            )
            assert token and token > 0
            status = router._handle_empty_result(
                "CN", source, "corporate_actions", "__all__", time.time(),
                probe_token=token,
            )
            assert status == "no_data"
            assert key not in router._circuit._probe_granted
            assert key not in router._circuit._half_open_probing
            assert router._circuit.get_state(
                source, domain="corporate_actions", market="CN"
            ).value == "half_open"
        finally:
            monitor = SourceHealthMonitor()
            monitor._stats.pop(f"CN:{source}:corporate_actions", None)
            monitor._events.pop(f"CN:{source}:corporate_actions", None)

    @pytest.mark.asyncio
    async def test_skipped_source_is_not_counted_as_no_data(self):
        registry = CapabilityRegistry()
        for source in ("tushare", "akshare"):
            registry.remove_source("CN", "corporate_actions", source)
        skipped = f"ca-skip-{uuid.uuid4().hex[:8]}"
        registry.register("CN", "corporate_actions", skipped, SupportLevel.FULL)
        router = FallbackRouter(registry, PriorityConfig())
        result = await router.fetch(
            "CN", "corporate_actions", "000001", "2024-01-01", "2024-01-02"
        )
        assert result.success is False
        assert result.no_data is False
        assert "失败" in result.error
        assert "全部跳过" in result.error
        assert skipped not in result.error
        assert router._health_monitor.get_health(
            "CN", skipped, "corporate_actions"
        ) is None

    @pytest.mark.parametrize(
        ("market", "domain", "symbol"),
        [
            ("HK", "corporate_actions", "__all__"),
            ("US", "corporate_actions", "__all__"),
            ("CN", "daily_quotes", "__all__"),
        ],
    )
    def test_other_markets_and_batch_domains_still_record_failure(
        self, market, domain, symbol
    ):
        router = FallbackRouter(CapabilityRegistry(), PriorityConfig())
        status = router._handle_empty_result(
            market, "tushare", domain, symbol, time.time()
        )
        assert status == "failed"


class TestCnActionsSingleStockContract:
    def test_incremental_domain_contract(self):
        assert _INCREMENTAL_DOMAINS["corporate_actions"] == ("ex_date", 365)
        assert "corporate_actions" in _SUPPORTED_ON_DEMAND_DOMAINS

    def test_accepts_boundary_rows_and_cn_market(self):
        rows = [
            _event_row(ex_date=START, announce_date="2024-01-01"),
            _event_row(ex_date="2024-02-29", announce_date="2024-02-01",
                       market="CN"),
            _event_row(ex_date=END, announce_date=END),
        ]
        assert (
            _validate_single_event_rows(
                rows, SYMBOL, START, END, date_field="ex_date"
            )
            is None
        )

    @pytest.mark.parametrize(
        "rows",
        [
            pytest.param([], id="empty-list"),
            pytest.param([None], id="none-row"),
            pytest.param(["000001"], id="non-dict-row"),
            pytest.param([_event_row(symbol="600000")], id="other-symbol"),
            pytest.param([_event_row(symbol="000001.SZ")], id="symbol-with-suffix"),
            pytest.param([_event_row(symbol="00001")], id="symbol-too-short"),
            pytest.param([_event_row(symbol=1)], id="symbol-not-str"),
            pytest.param([_event_row(market="HK")], id="market-hk"),
            pytest.param([_event_row(market="US")], id="market-us"),
            pytest.param([_event_row(market="cn")], id="market-lowercase"),
            pytest.param([_event_row(ex_date="2024-02-30")], id="invalid-ex-date"),
            pytest.param([_event_row(ex_date="2024-2-29")], id="non-iso-ex-date"),
            pytest.param([_event_row(ex_date="20240229")], id="compact-ex-date"),
            pytest.param(
                [_event_row(ex_date="2024-02-29T00:00:00")],
                id="datetime-not-day",
            ),
            pytest.param([_event_row(ex_date=None)], id="ex-date-none"),
            pytest.param(
                [_event_row(ex_date="2024-01-31")], id="ex-before-start"
            ),
            pytest.param([_event_row(ex_date="2024-03-02")], id="ex-after-end"),
            pytest.param([_event_row(announce_date="")], id="announce-empty"),
            pytest.param([_event_row(announce_date=None)], id="announce-none"),
            pytest.param(
                [_event_row(announce_date="2024-02-30")],
                id="announce-invalid-date",
            ),
            pytest.param(
                [_event_row(announce_date="2024-1-15")],
                id="announce-non-iso",
            ),
            pytest.param(
                [_event_row(), _event_row(symbol="600000")],
                id="mixed-valid-and-other-symbol",
            ),
            pytest.param(
                [_event_row(), _event_row(market="HK")],
                id="mixed-valid-and-market",
            ),
            pytest.param(
                [_event_row(), _event_row(ex_date="bad")],
                id="mixed-valid-and-date",
            ),
            pytest.param(
                [_event_row(), _event_row(announce_date="bad")],
                id="mixed-valid-and-announce",
            ),
        ],
    )
    def test_rejects_invalid_batch(self, rows):
        with pytest.raises(ValueError):
            _validate_single_event_rows(
                rows, SYMBOL, START, END, date_field="ex_date"
            )

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            ("2024-03-02", "2024-03-01"),
            ("2024-02-30", "2024-03-01"),
            ("20240201", "2024-03-01"),
            ("2024-02-01", "bad"),
        ],
    )
    def test_rejects_invalid_request_range(self, start, end):
        with pytest.raises(ValueError):
            _validate_single_event_rows(
                [_event_row()], SYMBOL, start, end, date_field="ex_date"
            )

    def test_leap_day_requires_real_calendar_date(self):
        ok = [_event_row(ex_date="2024-02-29")]
        assert (
            _validate_single_event_rows(
                ok, SYMBOL, "2024-02-01", "2024-03-01", date_field="ex_date"
            )
            is None
        )
        with pytest.raises(ValueError):
            _validate_single_event_rows(
                [_event_row(ex_date="2025-02-29")],
                SYMBOL,
                "2025-02-01",
                "2025-03-01",
                date_field="ex_date",
            )


class TestCnActionsSingleStockRefreshRange:
    @pytest.mark.asyncio
    @pytest.mark.requires_db
    async def test_no_events_returns_full_lookback_without_error(self, patrol_db):
        symbol = _unique_symbol()
        svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
        start, end, latest = await svc._get_incremental_date_range(
            "CN", symbol, "corporate_actions", as_of=AS_OF
        )
        assert latest is None
        assert start == "2024-12-31"
        assert end == AS_OF

    @pytest.mark.asyncio
    @pytest.mark.requires_db
    async def test_as_of_dual_cutoff_and_history_backfill(self, patrol_db):
        coll = patrol_db[get_collection_name("corporate_actions", "CN")]
        symbol_dual, symbol_backfill = _unique_symbol(), _unique_symbol()
        marker = _marker()
        docs = [
            {
                "symbol": symbol_dual,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2025-06-01",
                "announce_date": "2025-05-01",
            },
            {
                "symbol": symbol_dual,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2025-12-01",
                "announce_date": "2026-01-05",
            },
            {
                "symbol": symbol_dual,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2026-01-05",
                "announce_date": "2025-12-01",
            },
            {
                "symbol": symbol_dual,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2025-12-15",
            },
            {
                "symbol": symbol_dual,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2025-12-10",
                "announce_date": "",
            },
            {
                "symbol": symbol_dual, "market": "CN", "data_source": marker,
                "action_type": "cash_dividend", "ex_date": "2025-12-29",
                "announce_date": "2025-02-30",
            },
            {
                "symbol": symbol_backfill,
                "market": "CN",
                "data_source": marker,
                "action_type": "cash_dividend",
                "ex_date": "2025-12-20",
                "announce_date": "2025-12-01",
            },
        ]
        await coll.insert_many(docs)
        try:
            svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
            start, end, latest = await svc._get_incremental_date_range(
                "CN", symbol_dual, "corporate_actions", as_of=AS_OF
            )
            assert latest == "2025-06-01"
            assert start == "2025-05-25"
            assert end == AS_OF
            # 公司行动按自然日检查。无成交的周末仍是合法窗口的终点。
            _, end, latest = await svc._get_incremental_date_range(
                "CN", symbol_dual, "corporate_actions", as_of="2025-12-28"
            )
            assert end == "2025-12-28"
            assert latest == "2025-06-01"

            start, end, latest = await svc._get_incremental_date_range(
                "CN",
                symbol_backfill,
                "corporate_actions",
                history_days=30,
                as_of=AS_OF,
            )
            assert latest == "2025-12-20"
            assert start == "2025-12-01"
            assert end == AS_OF
            assert _history_backfill_required(start, latest) is True
        finally:
            await coll.delete_many({"data_source": marker})

    @pytest.mark.asyncio
    @pytest.mark.requires_db
    async def test_empty_window_returns_no_data_without_checkpoint(
        self, patrol_db, real_app_redis
    ):
        symbol = "999998"
        domain = "corporate_actions"
        key = f"cooldown:CN:{symbol}:{domain}:as_of={AS_OF}:history_days="
        _cooldown_cache.invalidate(key)
        _event_empty_windows.invalidate(key)
        try:
            coll = patrol_db[get_collection_name(domain, "CN")]
            assert await coll.count_documents({"symbol": symbol}) == 0

            svc = DataRefreshService(CapabilityRegistry(), PriorityConfig())
            start, end, latest = await svc._get_incremental_date_range(
                "CN", symbol, domain, as_of=AS_OF
            )
            assert latest is None
            _event_empty_windows.set(key, (start, end))

            di = DataInterface()
            result = await di.refresh(
                "CN",
                symbol,
                domains=[domain],
                force=False,
                timeout=10,
                as_of=AS_OF,
            )

            dr = result.domains[domain]
            assert dr.status == "no_data"
            assert result.status == "no_data"
            checkpoints = await di.get_sync_status("CN", domain)
            assert [
                cp for cp in checkpoints if cp.get("symbol") == symbol
            ] == []
            assert await coll.count_documents({"symbol": symbol}) == 0
        finally:
            _event_empty_windows.invalidate(key)
            _cooldown_cache.invalidate(key)


class TestCnActionsBatchTimeout:
    def test_default_batch_timeout_and_retry_budget(self):
        strategy = get_update_strategy("CN", "corporate_actions")
        assert strategy["batch_timeout_seconds"] == 2700
        assert strategy["retry"] == {"max_attempts": 2, "backoff_seconds": [60]}
        job = CNCorporateActionsJob()
        lease = int(getattr(settings, "SYNC_LOCK_TTL_SECONDS", 3600))
        assert job._batch_timeout() == min(2700, lease * 0.75)
        assert job._batch_timeout() < lease

    @pytest.mark.parametrize(("lease", "expected"), [(1200, 900.0), (8000, 2700)])
    def test_batch_timeout_capped_by_lock_lease_upper_bound(self, lease, expected):
        job = CNCorporateActionsJob()
        job.lock_ttl_seconds = lease
        assert job._batch_timeout() == expected
        assert job._batch_timeout() < job.lock_ttl_seconds


class TestCnActionsRepositoryAudit:
    @pytest.mark.asyncio
    @pytest.mark.requires_db
    async def test_idempotent_rewrite_correction_audit_and_history_limit(
        self, patrol_db
    ):
        repo = CorporateActionsRepo()
        symbol, marker = _unique_symbol(), _marker()
        ex_date, announce_date = "2024-06-20", "2024-06-10"
        natural_key = {
            "symbol": symbol,
            "ex_date": ex_date,
            "action_type": "cash_dividend",
        }
        business = patrol_db[get_collection_name("corporate_actions", "CN")]
        revisions = patrol_db[REVISION_COLLECTION]
        component = {
            "report_period": "2023-12-31",
            "distribution": "年度分红",
            "announce_date": announce_date,
            "per_share": 0.5,
        }
        record = {
            "symbol": symbol,
            "market": "CN",
            "data_source": marker,
            "action_type": "cash_dividend",
            "ex_date": ex_date,
            "announce_date": announce_date,
            "record_date": "2024-06-19",
            "pay_date": "2024-06-20",
            "amount": 0.5,
            "currency": "CNY",
            "components": [dict(component)],
            "updated_at": "2026-12-19T00:00:00+00:00",
        }
        try:
            await repo.upsert_many([record], "CN")
            same = {
                **record,
                "components": [dict(component)],
                "updated_at": "2026-12-19T00:05:00+00:00",
            }
            await repo.upsert_many([same], "CN")
            assert await business.count_documents({"symbol": symbol}) == 1
            assert await list_revisions(
                "corporate_actions", "CN", natural_key=natural_key
            ) == []

            corrected = {
                **record,
                "components": [{**component, "per_share": 0.75}],
                "amount": 0.75,
                "updated_at": "2026-12-19T00:10:00+00:00",
            }
            await repo.upsert_many([corrected], "CN")
            assert await business.count_documents({"symbol": symbol}) == 1
            stored = await business.find_one(
                natural_key, {"_id": 0}
            )
            assert stored["amount"] == 0.75
            assert stored["components"][0]["per_share"] == 0.75
            versions = stored["_ca_versions"]
            assert len(versions) == 1
            assert isinstance(versions[0]["until"], datetime)
            old_doc = versions[0]["doc"]
            assert old_doc["amount"] == 0.5
            assert old_doc["components"][0]["per_share"] == 0.5
            assert "_id" not in old_doc and "_ca_versions" not in old_doc

            by_field = {
                r["field"]: r
                for r in await list_revisions(
                    "corporate_actions", "CN", natural_key=natural_key, limit=50
                )
            }
            assert set(by_field) == {"amount", "components"}
            amount_rev = by_field["amount"]
            assert (amount_rev["old_value"], amount_rev["new_value"]) == (
                0.5,
                0.75,
            )
            assert by_field["components"]["old_value"][0]["per_share"] == 0.5
            assert by_field["components"]["new_value"][0]["per_share"] == 0.75
            assert all(
                r["field"] not in {"updated_at", "_id", "_ca_versions"}
                for r in by_field.values()
            )

            # as_of 早于更正观察时刻，恢复更正前版本；当前读取为更正后值。
            env = await DataInterface().read(
                "CN",
                "corporate_actions",
                symbol=symbol,
                start_date="2024-01-01",
                end_date="2024-12-31",
                as_of="2025-01-01",
            )
            assert [row["amount"] for row in env["data"]] == [0.5]
            assert "_ca_versions" not in env["data"][0]
            rows = await repo.get_by_symbol_and_range(
                symbol, "CN", "2024-01-01", "2024-12-31", as_of="2025-01-01"
            )
            assert [row["amount"] for row in rows] == [0.5]
            assert "_ca_versions" not in rows[0]
            current_env = await DataInterface().read(
                "CN",
                "corporate_actions",
                symbol=symbol,
                start_date="2024-01-01",
                end_date="2024-12-31",
            )
            assert [row["amount"] for row in current_env["data"]] == [0.75]
            assert "_ca_versions" not in current_env["data"][0]
            current_rows = await repo.get_by_symbol_and_range(
                symbol, "CN", "2024-01-01", "2024-12-31"
            )
            assert [row["amount"] for row in current_rows] == [0.75]
            assert "_ca_versions" not in current_rows[0]
        finally:
            await business.delete_many({"symbol": symbol})
            await revisions.delete_many({"natural_key.symbol": symbol})
