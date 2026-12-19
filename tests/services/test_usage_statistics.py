"""真实 MongoDB 和登录用户下的用量查询、计费分组及访问范围。"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from app.services.usage_statistics_service import usage_statistics_service

_API = "/api/usage-statistics"
_END = datetime(2026, 8, 20, 16, 0, 0, 123456, tzinfo=UTC)
_START = _END - timedelta(days=1)


def _record(user_id, timestamp, cost=1, **fields):
    return {
        "timestamp": timestamp,
        "user_id": user_id,
        "provider": "alpha",
        "model_name": "m",
        "task_id": "stock",
        "agent_key": "trader",
        "phase": "trade",
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_input_tokens": 3,
        "cache_creation_input_tokens": 2,
        "cost": cost,
        **fields,
    }


async def _get(client, endpoint, **params):
    response = await client.get(f"{_API}/{endpoint}", params=params)
    assert response.status_code == 200
    assert response.json()["success"] is True
    return response.json()["data"]


async def test_rolling_window_and_shanghai_groups(user_client, isolated_mongo_db, normal_user_data):
    """同一瞬间的 UTC、偏移和 BSON 表示应走同一过滤与排序，边界包含到微秒。"""
    owner = normal_user_data["id"]
    await isolated_mongo_db.token_usage.insert_many(
        [
            _record(owner, _START.isoformat(), 1),
            _record(owner, "2026-08-20T23:59:59.999999+08:00", 2, currency="USD"),
            _record(owner, _END.replace(microsecond=0), 3, currency="USD"),
            _record(owner, _END.isoformat(), 4),
            _record(owner, "2026-08-20T08:00:00", 5, agent_key=""),
            _record(owner, (_START - timedelta(microseconds=1)).isoformat(), 100),
            _record(owner, (_END + timedelta(microseconds=1)).isoformat(), 100),
            _record("other", _END.isoformat(), 100),
            _record(owner, _END.isoformat(), 100, provider="other"),
            _record(owner, _END.isoformat(), 100, model_name="other"),
        ]
    )
    filters = {"provider": "alpha", "model_name": "m", "end_date": "2026-08-21T00:00:00.123456+08:00"}
    records = await _get(user_client, "records", start_date="2026-08-19T16:00:00.123456Z", **filters)
    stats = await _get(user_client, "statistics", days=1, **filters)
    assert stats["total_requests"] == records["total"] == 5
    assert [r["cost"] for r in records["records"]] == [4, 3, 2, 5, 1]
    assert all(r["user_id"] == owner for r in records["records"])
    assert [
        stats[f"total_{key}"] for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
    ] == [50, 25, 15, 10]
    assert stats["cost_by_currency"] == {"CNY": 10, "USD": 5}
    assert stats["total_cost"] == 15
    assert set(stats["by_date"]) == {"2026-08-20", "2026-08-21"}
    assert stats["by_date"]["2026-08-20"]["cost_by_currency"] == {"CNY": 6, "USD": 2}
    assert stats["by_date"]["2026-08-21"]["requests"] == 2
    assert stats["by_agent"]["(unattributed)"]["requests"] == 1
    for group in ("by_provider", "by_model", "by_task", "by_agent", "by_date"):
        buckets = stats[group].values()
        assert sum(row["cache_read_tokens"] for row in buckets) == 15
        assert sum(row["cache_creation_tokens"] for row in buckets) == 10
    for row in (stats["by_provider"]["alpha"], stats["by_model"]["alpha/m"], stats["by_task"]["stock"]):
        assert row["cost_by_currency"] == stats["cost_by_currency"]
        assert row["requests"] == 5
    assert datetime.fromisoformat(stats["by_task"]["stock"]["last_timestamp"]) == _END


@pytest.fixture
async def participant_usage(isolated_mongo_db, normal_user_data):
    """同一任务中保留本人、其他用户和无用户字段的旧账。"""
    owner = normal_user_data["id"]
    at = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    legacy = _record(owner, at, 3, currency="USD")
    del legacy["user_id"]
    await isolated_mongo_db.token_usage.insert_many(
        [
            _record(owner, at),
            _record("other", at, 2),
            legacy,
            _record("other", at, 4, task_id="private", provider="beta"),
        ]
    )
    await isolated_mongo_db.analysis_tasks.insert_many(
        [{"task_id": "stock", "user_id": owner}, {"task_id": "private", "user_id": "other"}]
    )


async def test_normal_user_scope_and_task_ownership(user_client, participant_usage):
    assert (await _get(user_client, "records"))["total"] == 1
    assert (await _get(user_client, "statistics"))["total_requests"] == 1
    assert await _get(user_client, "cost/by-provider") == {"alpha": 1}
    assert sum((await _get(user_client, "cost/daily")).values()) == 1
    assert (await _get(user_client, "records", task_id="private"))["total"] == 0
    task = await _get(user_client, "tasks/stock")
    assert task["totals"]["requests"] == 2
    assert task["totals"]["cost_by_currency"] == {"CNY": 1, "USD": 3}
    assert task["by_agent"][0]["cost_by_currency"] == task["totals"]["cost_by_currency"]
    assert task["by_phase"][0]["cache_creation_tokens"] == 4
    for key in ("private", "nonexistent"):
        assert (await user_client.get(f"{_API}/tasks/{key}")).status_code == 403


async def test_admin_scope_includes_all_participants(admin_client, participant_usage):
    assert (await _get(admin_client, "records"))["total"] == 4
    assert (await _get(admin_client, "statistics"))["total_requests"] == 4
    assert await _get(admin_client, "cost/by-provider") == {"alpha": 6, "beta": 4}
    assert sum((await _get(admin_client, "cost/daily")).values()) == 10
    task = await _get(admin_client, "tasks/stock")
    assert task["totals"]["requests"] == 3
    assert task["totals"]["cost_by_currency"] == {"CNY": 3, "USD": 3}
    assert (await _get(admin_client, "tasks/private"))["totals"]["requests"] == 1


async def test_empty_window_and_nullable_legacy_fields(user_client, isolated_mongo_db, normal_user_data):
    """空窗口是真实的零值，旧账可缺币种、任务及缓存属性。"""
    filters = {"days": 1, "end_date": _END.isoformat()}
    assert (await _get(user_client, "statistics", **filters))["total_requests"] == 0
    legacy = _record(normal_user_data["id"], "2026-08-20T10:00:00.000Z", currency=None)
    legacy.update(task_id=None, cache_read_input_tokens=None, agent_key=None)
    del legacy["cache_creation_input_tokens"]
    await isolated_mongo_db.token_usage.insert_one(legacy)
    data = await _get(user_client, "records", limit=1)
    (row,) = data["records"]
    assert row["currency"] == "CNY"
    assert row["task_id"] == ""
    assert row["cache_creation_input_tokens"] == row["cache_read_input_tokens"] == 0
    stats = await _get(user_client, "statistics", **filters)
    assert stats["total_requests"] == 1
    assert stats["cost_by_currency"] == {"CNY": 1}
    assert stats["by_task"] == {}
    assert stats["by_agent"]["(unattributed)"]["requests"] == 1


async def test_only_task_owner_inherits_unattributed_usage(user_client, isolated_mongo_db):
    await isolated_mongo_db.analysis_tasks.insert_one({"task_id": "orphan"})
    await isolated_mongo_db.token_usage.insert_one(_record("", _END, task_id="orphan"))
    assert (await user_client.get(f"{_API}/tasks/orphan")).status_code == 403
    assert (await _get(user_client, "records", task_id="orphan"))["total"] == 0


async def test_top_200_is_applied_to_distinct_tasks_after_currency_merge(isolated_mongo_db):
    rows = [_record("u", (_END - timedelta(minutes=i)).isoformat(), task_id=f"t{i}") for i in range(201)]
    rows.append(_record("u", _START.isoformat(), task_id="t0", currency="USD"))
    await isolated_mongo_db.token_usage.insert_many(rows)
    stats = await usage_statistics_service.get_usage_statistics(days=1, end_date=_END)
    assert list(stats.by_task) == [f"t{i}" for i in range(200)]
    assert stats.by_task["t0"]["cost_by_currency"] == {"CNY": 1, "USD": 1}
    assert stats.total_requests == 202


async def test_indexed_window_includes_offset_dates_before_limiting(admin_client, isolated_mongo_db):
    """本地日期跨过 UTC 两端，预筛不能漏账，明细条数上限不能截掉统计。"""
    usage = isolated_mongo_db.token_usage
    await usage.create_index("timestamp")
    rows = [_record("u", "2026-08-20T12:00:00Z") for _ in range(1000)]
    rows.extend(
        [
            _record("u", "2026-08-19T20:00:00-04:00", 2),
            _record("u", "2026-08-21T08:00:00+08:00", 3),
            _record("u", "2026-08-21T08:00:00.000001+08:00", 100),
        ]
    )
    await usage.insert_many(rows)
    end = "2026-08-21T00:00:00Z"
    records = await _get(admin_client, "records", start_date="2026-08-20", end_date=end, limit=1000)
    assert records["total"] == 1000
    assert records["records"][0]["cost"] == 3
    stats = await _get(admin_client, "statistics", days=1, end_date=end)
    assert stats["total_requests"] == 1002
    assert stats["cost_by_currency"] == {"CNY": 1005}


async def test_bad_dates_are_client_errors(user_client):
    for endpoint, params in [
        ("records", {"start_date": "bad"}),
        ("records", {"end_date": ""}),
        ("records", {"start_date": "2026-02-09", "end_date": "2026-02-08"}),
        ("statistics", {"end_date": "2026-02-30"}),
    ]:
        assert (await user_client.get(f"{_API}/{endpoint}", params=params)).status_code == 422


async def test_missing_user_id_never_expands_to_all_users():
    from app.routers.usage_statistics import _viewer_id

    for user in ({}, {"id": ""}, {"id": None}, {"id": "  "}):
        with pytest.raises(HTTPException) as exc:
            _viewer_id(user)
        assert exc.value.status_code == 403


async def test_query_failure_is_not_an_empty_success(admin_client, isolated_mongo_db):
    """真实 MongoDB 视图读取无效日期时发生转换错误，路由应返回失败。"""
    await isolated_mongo_db.imports.insert_one(
        {"value": "invalid-date", "task_id": "stock", "timestamp": datetime.now(UTC)}
    )
    await isolated_mongo_db.create_collection(
        "token_usage",
        viewOn="imports",
        pipeline=[{"$match": {"$expr": {"$ne": [{"$toDate": "$value"}, None]}}}],
    )
    for endpoint in ("records", "statistics", "cost/daily", "cost/by-provider", "tasks/stock"):
        assert (await admin_client.get(f"{_API}/{endpoint}")).status_code == 500
    # MongoDB 视图不支持写入，不应把真实错误当成零条过期。
    assert (await admin_client.delete(f"{_API}/records/old")).status_code == 500


async def test_retention_only_removes_unambiguously_expired_test_rows(admin_client, isolated_mongo_db):
    """只在本例的新库验证旧 ISO、BSON 日期与无法辨识的时间，不触碰验收库。"""
    assert isolated_mongo_db.name.startswith("tradingagents_test_case_")
    collection = isolated_mongo_db.token_usage
    now = datetime.now(UTC)
    old = now - timedelta(days=91)
    await collection.insert_many(
        [
            {"_id": "expired", "timestamp": old},
            {"_id": "expired_iso", "timestamp": old.isoformat()},
            {"_id": "fresh", "timestamp": now},
            {"_id": "bad", "timestamp": "0000-invalid"},
            {"_id": "missing"},
            {"_id": "invalid_date", "timestamp": "2000-13-45T00:00:00Z"},
        ]
    )
    response = await admin_client.delete(f"{_API}/records/old", params={"days": 90})
    assert response.raise_for_status().json()["data"]["deleted_count"] == 2
    assert set(await collection.distinct("_id")) == {"fresh", "bad", "missing", "invalid_date"}


async def test_cache_inconsistency_is_detected_per_call_not_after_summing(admin_client, isolated_mongo_db):
    """一笔超额缓存不能被另一笔大输入抵消，旧账只读。"""
    calls = isolated_mongo_db.token_usage
    await calls.insert_many(
        [
            _record("a", _END, input_tokens=100),
            _record("b", _END, input_tokens=10, cache_read_input_tokens=9, cache_creation_input_tokens=3),
        ]
    )
    stats = await _get(admin_client, "statistics", end_date=_END.isoformat())
    assert stats["total_cache_inconsistent_requests"] == 1
    assert stats["total_input_tokens"] == 110
    assert stats["total_cache_read_tokens"] == 12
    assert (await calls.find_one({"user_id": "b"}))["input_tokens"] == 10
