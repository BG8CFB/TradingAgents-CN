"""域健康展示范围 v1.1：健康汇总排除单股检查点，同步明细保持原样。"""

from datetime import datetime, timedelta, timezone

import pytest

from app.data.core.health import (
    DomainHealthCalculator,
    SINGLE_ONLY_UNKNOWN_REASON,
    apply_single_only_scope,
    resolve_domain_sync_signal,
)
from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name

DOMAIN = "daily_quotes"


def _ago(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) - delta).isoformat()


# ── 纯函数 ──────────────────────────────────────────────


def test_resolve_prefers_domain_checkpoint_over_newer_single():
    recent = _ago(timedelta(minutes=15))
    old_domain = _ago(timedelta(days=10))
    checkpoints = [
        {"scope": "single", "last_sync_time": recent, "status": "success"},
        {"scope": "domain", "last_sync_time": old_domain, "status": "success"},
    ]
    stats = {"records": 1, "last_updated": recent}
    assert resolve_domain_sync_signal(checkpoints, stats) == (old_domain, True, False)


def test_resolve_single_only_ignores_single_time_and_stats():
    recent = _ago(timedelta(minutes=15))
    checkpoints = [
        {"scope": "single", "symbol": "000001", "last_sync_time": recent, "status": "success"}
    ]
    stats = {"records": 1, "last_updated": recent}
    assert resolve_domain_sync_signal(checkpoints, stats) == (None, False, True)


def test_resolve_without_checkpoint_falls_back_to_stats():
    recent = _ago(timedelta(minutes=15))
    stats = {"records": 5, "last_updated": recent}
    assert resolve_domain_sync_signal([], stats) == (recent, False, False)


def test_resolve_legacy_checkpoint_without_scope_is_domain_level():
    recent = _ago(timedelta(minutes=15))
    checkpoints = [{"last_sync_time": recent, "status": "success"}]
    assert resolve_domain_sync_signal(checkpoints, {"last_updated": None}) == (
        recent,
        True,
        False,
    )


def test_apply_single_only_scope_degrades_healthy_only():
    for status in ("no_data", "unhealthy", "stale", "degraded", "unknown"):
        health = {"status": status, "reason": "原有判定"}
        assert apply_single_only_scope(health) == health

    degraded = apply_single_only_scope(
        {"status": "healthy", "reason": "数据存在、新鲜、源运行正常"}
    )
    assert degraded["status"] == "unknown"
    assert degraded["reason"] == SINGLE_ONLY_UNKNOWN_REASON


def test_calculator_healthy_without_time_then_single_scope_degrades():
    calc = DomainHealthCalculator()
    now = datetime.now(timezone.utc)
    healthy = calc.evaluate("CN", DOMAIN, 1, None, False, [], now=now)
    assert healthy["status"] == "healthy"
    assert apply_single_only_scope(healthy)["status"] == "unknown"

    unhealthy = calc.evaluate(
        "CN",
        DOMAIN,
        1,
        None,
        False,
        [
            {
                "source": "test",
                "circuit_state": "open",
                "total_calls": 100,
                "total_calls_1h": 100,
                "success_rate_1h": 1.0,
            }
        ],
        now=now,
    )
    assert unhealthy["status"] == "unhealthy"
    assert apply_single_only_scope(unhealthy)["status"] == "unhealthy"


# ── 真实 MongoDB（独立临时库）────────────────────────────


async def _seed_domain_record(db, updated_at: str) -> None:
    await db[get_collection_name(DOMAIN, "CN")].insert_one(
        {"symbol": "TEST001", "updated_at": updated_at}
    )


async def _seed_checkpoint(
    db,
    *,
    last_sync_time: str,
    status: str = "success",
    scope: str | None = None,
    trigger: str | None = None,
    symbol: str | None = None,
) -> None:
    source = "akshare" if scope == "single" else "scheduled"
    doc = {
        "market": "CN",
        "domain": DOMAIN,
        "data_source": source,
        "source": source,
        "last_sync_date": last_sync_time[:10],
        "last_sync_time": last_sync_time,
        "status": status,
        "record_count": 1,
    }
    if scope is not None:
        doc["scope"] = scope
    if trigger is not None:
        doc["trigger"] = trigger
    if symbol is not None:
        doc["symbol"] = symbol
    await db["sync_checkpoints"].insert_one(doc)


async def _seed_source_health(
    db, *, updated_at: str, circuit_state: str = "closed", calls: int = 0
) -> None:
    await db["source_health"].insert_one(
        {
            "market": "CN",
            "domain": DOMAIN,
            "data_source": "test",
            "source": "test",
            "circuit_state": circuit_state,
            "total_calls": calls,
            "total_calls_1h": calls,
            "success_rate_1h": 1.0 if calls else None,
            "avg_latency_1h": 100.0 if calls else None,
            "consecutive_failures": 0,
            "updated_at": updated_at,
        }
    )


async def _health_for_domain() -> dict:
    result = await DataInterface().get_domain_health("CN")
    return next(d for d in result["domains"] if d["domain"] == DOMAIN)


@pytest.mark.requires_db
async def test_single_newer_checkpoint_does_not_hide_stale_domain_checkpoint(patrol_db):
    recent = _ago(timedelta(minutes=15))
    old = _ago(timedelta(days=10))
    await _seed_domain_record(patrol_db, recent)
    await _seed_checkpoint(patrol_db, last_sync_time=old, scope="domain")
    await _seed_checkpoint(
        patrol_db, last_sync_time=recent, scope="single", symbol="000001"
    )
    await _seed_source_health(patrol_db, updated_at=recent)

    health = await _health_for_domain()
    assert health["status"] == "stale"
    assert health["last_sync_time"] == old


@pytest.mark.requires_db
async def test_single_only_checkpoint_degrades_healthy_to_unknown(patrol_db):
    recent = _ago(timedelta(minutes=15))
    await _seed_domain_record(patrol_db, recent)
    await _seed_checkpoint(
        patrol_db, last_sync_time=recent, scope="single", symbol="000001"
    )
    await _seed_source_health(patrol_db, updated_at=recent)

    health = await _health_for_domain()
    assert health["status"] == "unknown"
    assert health["reason"] == SINGLE_ONLY_UNKNOWN_REASON
    assert health["last_sync_time"] is None
    assert health["freshness"]["actual_hours"] is None


@pytest.mark.requires_db
async def test_no_checkpoint_falls_back_to_domain_stats(patrol_db):
    recent = _ago(timedelta(minutes=15))
    await _seed_domain_record(patrol_db, recent)
    await _seed_source_health(patrol_db, updated_at=recent)

    health = await _health_for_domain()
    assert health["status"] == "healthy"
    assert health["last_sync_time"] == recent


@pytest.mark.requires_db
async def test_legacy_scope_missing_checkpoint_keeps_original_behavior(patrol_db):
    recent = _ago(timedelta(minutes=15))
    await _seed_domain_record(patrol_db, recent)
    await _seed_checkpoint(patrol_db, last_sync_time=recent)
    await _seed_source_health(patrol_db, updated_at=recent)

    health = await _health_for_domain()
    assert health["status"] == "healthy"
    assert health["last_sync_time"] == recent


@pytest.mark.requires_db
async def test_single_only_keeps_higher_priority_failures(patrol_db):
    recent = _ago(timedelta(minutes=15))
    stale_snapshot = _ago(timedelta(hours=3))
    await _seed_domain_record(patrol_db, recent)
    await _seed_checkpoint(
        patrol_db, last_sync_time=recent, scope="single", symbol="000001"
    )
    # 仅有超龄快照 → 热数据不可用，监控失联优先于单股降级理由
    await _seed_source_health(patrol_db, updated_at=stale_snapshot)
    health = await _health_for_domain()
    assert health["status"] == "unknown"
    assert "监控失联" in health["reason"]

    # 源故障（熔断开启）保留 unhealthy
    await _seed_source_health(
        patrol_db, updated_at=recent, circuit_state="open", calls=100
    )
    health = await _health_for_domain()
    assert health["status"] == "unhealthy"

    # 库内无记录 → no_data 保留
    await patrol_db[get_collection_name(DOMAIN, "CN")].delete_one({"symbol": "TEST001"})
    health = await _health_for_domain()
    assert health["status"] == "no_data"


@pytest.mark.requires_db
async def test_get_sync_status_keeps_filters_and_raw_order(patrol_db):
    recent = _ago(timedelta(minutes=15))
    old = _ago(timedelta(days=10))
    await _seed_checkpoint(
        patrol_db, last_sync_time=old, trigger="scheduled", scope="domain"
    )
    await _seed_checkpoint(
        patrol_db,
        last_sync_time=recent,
        trigger="manual",
        scope="single",
        symbol="000001",
    )
    di = DataInterface()

    rows = await di.get_sync_status("CN")
    assert [r["last_sync_time"] for r in rows] == [recent, old]
    assert rows[0]["scope"] == "single" and rows[0]["symbol"] == "000001"

    scheduled = await di.get_sync_status("CN", domain=DOMAIN, trigger="scheduled")
    assert len(scheduled) == 1 and scheduled[0]["scope"] == "domain"
    manual = await di.get_sync_status("CN", domain=DOMAIN, trigger="manual")
    assert len(manual) == 1 and manual[0]["symbol"] == "000001"
