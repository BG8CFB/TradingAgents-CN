"""三市同步事件分页（真实 MongoDB）。

覆盖乱序时间、同时间稳定翻页、跨市场隔离、超页、筛选、旧字段别名、
零值保留、白名单与安全错误文案。
"""

import json
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

pytestmark = pytest.mark.requires_db

ALLOWED_FIELDS = {
    "event_id",
    "market",
    "domain",
    "event_type",
    "data_source",
    "source",
    "created_at",
    "updated_at",
    "duration_ms",
    "latency_ms",
    "record_count",
    "trade_count",
    "failed_count",
    "attempt",
    "next_attempt",
    "backoff_seconds",
    "task_id",
    "source_from",
    "source_to",
    "fallback_from",
    "reason",
    "error_message",
}

PAGE_KEYS = {"items", "total", "page", "page_size"}


def _oid(value: int) -> ObjectId:
    return ObjectId(f"{value:024x}")


def _parse_utc(value) -> datetime:
    assert isinstance(value, str), f"时间应为 ISO 字符串: {value!r}"
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, f"时间缺少时区: {value!r}"
    assert parsed.utcoffset() == timedelta(0), f"时间不是 UTC: {value!r}"
    return parsed


def _effective_time(item: dict) -> str | None:
    return item.get("created_at") or item.get("updated_at") or None


def _assert_page_shape(result: dict, page: int, page_size: int) -> None:
    assert set(result) == PAGE_KEYS
    assert result["page"] == page
    assert result["page_size"] == page_size
    assert isinstance(result["total"], int)
    assert isinstance(result["items"], list)


async def _insert_events(db, docs: list[dict]) -> None:
    await db["sync_events"].insert_many(docs)


async def test_mixed_dates_out_of_order_and_unknown_time_last(patrol_db, data_interface):
    docs = [
        {
            "_id": _oid(1), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "n1",
            "created_at": "2026-12-18T10:00:00+08:00",  # 02:00Z
        },
        {
            "_id": _oid(5), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "n5",
        },
        {
            "_id": _oid(3), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "n3",
            "created_at": datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc),
        },
        {
            "_id": _oid(4), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "n4",
            "updated_at": "2026-12-18T13:00:00+08:00",  # 05:00Z，回退字段
        },
        {
            "_id": _oid(2), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "n2",
            "created_at": "2026-12-18T03:00:00+00:00",
        },
    ]
    await _insert_events(patrol_db, docs)

    pages = []
    for page in (1, 2, 3):
        result = await data_interface.get_sync_events_page(
            "CN", page=page, page_size=2
        )
        _assert_page_shape(result, page, 2)
        assert result["total"] == 5
        pages.append(result["items"])

    ordered = [item for items in pages for item in items]
    assert [item["task_id"] for item in ordered] == ["n4", "n3", "n2", "n1", "n5"]
    for item in ordered:
        for key in ("created_at", "updated_at"):
            if item.get(key):
                _parse_utc(item[key])

    beyond = await data_interface.get_sync_events_page(
        "CN", page=4, page_size=2
    )
    _assert_page_shape(beyond, 4, 2)
    assert beyond["items"] == []
    assert beyond["total"] == 5


async def test_same_timestamp_pagination_is_stable(patrol_db, data_interface):
    docs = [
        {
            "_id": _oid(n), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": f"t{n}",
            "created_at": "2026-12-18T06:00:00+00:00",
        }
        for n in (3, 1, 7, 2, 6, 4, 5)
    ]
    await _insert_events(patrol_db, docs)

    collected = []
    for page in (1, 2, 3):
        result = await data_interface.get_sync_events_page(
            "CN", page=page, page_size=3
        )
        _assert_page_shape(result, page, 3)
        assert result["total"] == 7
        collected.extend(item["event_id"] for item in result["items"])

    assert collected == [str(_oid(n)) for n in (7, 6, 5, 4, 3, 2, 1)]
    assert len(set(collected)) == 7

    again = await data_interface.get_sync_events_page("CN", page=1, page_size=3)
    assert [item["event_id"] for item in again["items"]] == collected[:3]


async def test_market_isolation_and_exact_filters(patrol_db, data_interface):
    rows = [
        ("CN", "daily_quotes", "SYNC_SUCCESS"),
        ("CN", "basic_info", "SYNC_FAILED"),
        ("HK", "daily_quotes", "SYNC_SUCCESS"),
        ("HK", "basic_info", "SYNC_FAILED"),
        ("US", "daily_quotes", "SYNC_FAILED"),
        ("US", "basic_info", "SYNC_SUCCESS"),
    ]
    docs = [
        {
            "_id": _oid(i), "market": market, "domain": domain,
            "event_type": event_type, "task_id": f"{market}-{i}",
            "created_at": f"2026-12-18T0{i}:00:00+00:00",
        }
        for i, (market, domain, event_type) in enumerate(rows, start=1)
    ]
    await _insert_events(patrol_db, docs)

    for market in ("CN", "HK", "US"):
        result = await data_interface.get_sync_events_page(
            market, page=1, page_size=20
        )
        assert result["total"] == 2
        assert {item["market"] for item in result["items"]} == {market}

    cn_domain = await data_interface.get_sync_events_page(
        "CN", domain="daily_quotes", page=1, page_size=20
    )
    assert cn_domain["total"] == 1
    assert cn_domain["items"][0]["domain"] == "daily_quotes"
    assert cn_domain["items"][0]["event_type"] == "SYNC_SUCCESS"

    cn_type = await data_interface.get_sync_events_page(
        "CN", event_type="SYNC_FAILED", page=1, page_size=20
    )
    assert cn_type["total"] == 1
    assert cn_type["items"][0]["domain"] == "basic_info"
    assert cn_type["items"][0]["event_type"] == "SYNC_FAILED"

    combo = await data_interface.get_sync_events_page(
        "CN", domain="basic_info", event_type="SYNC_FAILED", page=1, page_size=20
    )
    assert combo["total"] == 1
    assert combo["items"][0]["market"] == "CN"
    assert combo["items"][0]["domain"] == "basic_info"

    empty = await data_interface.get_sync_events_page(
        "CN", domain="daily_quotes", event_type="SYNC_FAILED", page=1, page_size=20
    )
    _assert_page_shape(empty, 1, 20)
    assert empty["total"] == 0
    assert empty["items"] == []


async def test_legacy_aliases_whitelist_and_zero_values(patrol_db, data_interface):
    docs = [
        {
            "_id": _oid(101), "market": "CN", "domain": "daily_quotes",
            "event_type": "SYNC_SUCCESS", "task_id": "legacy-task",
            "source": "legacy_src",
            "updated_at": "2026-12-18T01:02:03+00:00",
            "duration_ms": 0, "latency_ms": 0, "record_count": 0,
            "trade_count": 0, "failed_count": 0, "attempt": 0,
            "next_attempt": 0, "backoff_seconds": 0,
            "source_from": "src-a", "source_to": "src-b",
            "fallback_from": "fallback-a",
            "secret_field": "leak-me", "stack_trace": "secret-stack",
        },
        {
            "_id": _oid(102), "market": "CN", "domain": "basic_info",
            "event_type": "SYNC_SUCCESS", "task_id": "standard-task",
            "data_source": "standard_src",
            "created_at": "2026-12-18T02:03:04Z",
        },
    ]
    await _insert_events(patrol_db, docs)

    result = await data_interface.get_sync_events_page(
        "CN", page=1, page_size=20
    )
    assert result["total"] == 2
    by_task = {item["task_id"]: item for item in result["items"]}

    legacy = by_task["legacy-task"]
    assert set(legacy) <= ALLOWED_FIELDS
    assert isinstance(legacy["event_id"], str)
    assert legacy["event_id"] == str(_oid(101))
    assert legacy["market"] == "CN"
    assert legacy["domain"] == "daily_quotes"
    assert legacy["event_type"] == "SYNC_SUCCESS"
    assert legacy["data_source"] == legacy["source"] == "legacy_src"
    assert _parse_utc(legacy["created_at"]) == datetime(
        2026, 12, 18, 1, 2, 3, tzinfo=timezone.utc
    )
    assert _parse_utc(legacy["updated_at"]) == _parse_utc(legacy["created_at"])
    for field in (
        "duration_ms", "latency_ms", "record_count", "trade_count",
        "failed_count", "attempt", "next_attempt", "backoff_seconds",
    ):
        assert field in legacy and legacy[field] == 0, field
    assert legacy["source_from"] == "src-a"
    assert legacy["source_to"] == "src-b"
    assert legacy["fallback_from"] == "fallback-a"
    assert "secret_field" not in legacy
    assert "stack_trace" not in legacy

    standard = by_task["standard-task"]
    assert set(standard) <= ALLOWED_FIELDS
    assert standard["source"] == standard["data_source"] == "standard_src"
    assert _parse_utc(standard["created_at"]) == datetime(
        2026, 12, 18, 2, 3, 4, tzinfo=timezone.utc
    )
    assert _parse_utc(standard["updated_at"]) == _parse_utc(standard["created_at"])


async def test_error_reasons_are_sanitized_without_raw_leak(patrol_db, data_interface):
    cases = {
        "case-timeout": {
            "event_type": "SYNC_FAILED", "reason": "timeout",
            "error": "ReadTimeout: https://internal.example/api?token=secret-timeout",
            "secrets": ("internal.example", "secret-timeout", "ReadTimeout"),
        },
        "case-lock": {
            "event_type": "SYNC_SKIPPED", "reason": "locked",
            "error": "lock lock:sync:CN:secret-lock-key held 10.9.8.7",
            "secrets": ("secret-lock-key", "10.9.8.7"),
        },
        "case-non-trading": {
            "event_type": "SYNC_SKIPPED", "reason": "non_trading_day",
            "secrets": ("non_trading_day",),
        },
        "case-unknown": {
            "event_type": "SYNC_FAILED", "reason": "UNEXPECTED_BACKEND_FAILURE",
            "error": "OperationalError: host 10.2.3.4 password secret-unknown-pw",
            "secrets": ("UNEXPECTED_BACKEND_FAILURE", "10.2.3.4", "secret-unknown-pw",
                        "OperationalError"),
        },
        "case-rate": {
            "event_type": "SYNC_FAILED", "reason": "rate_limit",
            "error": "429 Too Many Requests https://secret-rate.internal secret-rate-key",
            "secrets": ("secret-rate.internal", "secret-rate-key"),
        },
        "case-permission": {
            "event_type": "SYNC_FAILED", "reason": "permission_denied",
            "error": "403 Invalid token secret-permission-token",
            "secrets": ("secret-permission-token",),
        },
        "case-connection": {
            "event_type": "SYNC_FAILED", "reason": "connection_error",
            "error": "ConnectionRefusedError 10.0.0.9 secret-connect-host",
            "secrets": ("secret-connect-host", "10.0.0.9"),
        },
        "case-format": {
            "event_type": "SYNC_FAILED", "reason": "format_error",
            "error": "JSONDecodeError secret-format-body",
            "secrets": ("secret-format-body", "JSONDecodeError"),
        },
    }
    docs = [
        {
            "_id": _oid(i), "market": "CN", "domain": "daily_quotes",
            "task_id": task_id,
            "created_at": f"2026-12-18T01:{i:02d}:00+00:00",
            **{k: v for k, v in case.items() if k != "secrets"},
        }
        for i, (task_id, case) in enumerate(cases.items(), start=1)
    ]
    await _insert_events(patrol_db, docs)

    result = await data_interface.get_sync_events_page(
        "CN", page=1, page_size=100
    )
    assert result["total"] == len(cases)
    by_task = {item["task_id"]: item for item in result["items"]}
    assert set(by_task) == set(cases)

    for task_id, case in cases.items():
        item = by_task[task_id]
        assert set(item) <= ALLOWED_FIELDS
        dumped = json.dumps(item, ensure_ascii=False, default=str)
        for secret in case["secrets"]:
            assert secret not in dumped, f"{task_id} 泄露原始错误: {secret}"

    def _text(task_id: str) -> str:
        item = by_task[task_id]
        return " ".join(
            str(item.get(key) or "") for key in ("reason", "error_message")
        )

    assert "超时" in _text("case-timeout")
    assert "占用" in _text("case-lock")
    assert "非交易日" in _text("case-non-trading")
    assert "同步失败，请查看服务端日志" in _text("case-unknown")
    for task_id in ("case-rate", "case-permission", "case-connection", "case-format"):
        assert _text(task_id).strip(), task_id


async def test_event_projection_keeps_only_business_identifiers(patrol_db, data_interface):
    """未规范的旧字段也不得把第三方地址或异常写回事件列表。"""
    location = "https://example.test/internal/info?debug=yes"
    await _insert_events(patrol_db, [{
        "market": "CN", "domain": "daily_quotes", "event_type": "SYNC_FAILED",
        "task_id": location, "source": location, "source_from": location,
        "source_to": "akshare", "duration_ms": location, "record_count": {"message": location},
        "error_message": "connection timeout " + location,
    }])
    event = (await data_interface.get_sync_events_page("CN"))["items"][0]
    assert "example.test" not in json.dumps(event, ensure_ascii=False)
    assert "超时" in event["error_message"] and event["source_to"] == "akshare"
    assert event["record_count"] is None and event["duration_ms"] is None
