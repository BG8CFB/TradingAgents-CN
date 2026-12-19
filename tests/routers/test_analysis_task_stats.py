"""工作台与历史查询按同一批真实任务核算，使用隔离库和实际应用路由。"""

from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId

pytestmark = pytest.mark.requires_db


async def test_shanghai_task_stats_match_personal_history(admin_client, isolated_mongo_db, admin_user_data):
    owner = admin_user_data["id"]
    day = datetime(2026, 11, 8, 16, tzinfo=timezone.utc)
    tick = timedelta(milliseconds=1)
    tomorrow = day + timedelta(days=1)
    tasks = [
        {"task_id": "before", "created_at": day - tick, "status": "failed"},
        {
            "task_id": "start",
            "created_at": day,
            "status": "completed",
            "started_at": day,
            "completed_at": day + timedelta(seconds=9),
            "user_id": ObjectId(owner),
        },
        {"task_id": "active", "created_at": day + tick, "status": "processing"},
        {"task_id": "cancel", "created_at": day + 2 * tick, "status": "cancelled"},
        {"task_id": "end", "created_at": tomorrow - tick, "status": "failed", "parameters": {}, "market_type": "港股"},
        {"task_id": "tomorrow", "created_at": tomorrow, "status": "completed"},
        {"task_id": "other", "created_at": day, "status": "failed", "user_id": "other"},
    ]
    db = isolated_mongo_db
    await db.analysis_tasks.insert_many(
        [
            {
                "user_id": owner,
                "parameters": {"market_type": "A股", "analysis_date": "2022-01-01"},
                "symbol": "000001",
                "stock_name": "平安银行",
                **task,
            }
            for task in tasks
        ]
    )
    await db.analysis_reports.insert_one({"user_id": owner, "created_at": day, "status": "completed"})
    params = {"start_date": "2026-11-09", "end_date": "2026-11-09"}
    stats = (await admin_client.get("/api/analysis/stats", params=params)).raise_for_status().json()["data"]
    history = (await admin_client.get("/api/analysis/user/history", params=params)).raise_for_status().json()["data"]
    assert stats["total_analyses"] == history["total"] == 4
    assert stats["successful_analyses"] == stats["failed_analyses"] == 1
    assert stats["analysis_by_date"] == [{"date": "2026-11-09", "count": 4}]
    assert stats["analysis_by_market"] == [{"market": "A股", "count": 3}, {"market": "港股", "count": 1}]
    assert stats["avg_duration"] == 9
    assert stats["popular_stocks"] == [{"symbol": "000001", "name": "平安银行", "count": 4}]
    assert datetime.fromisoformat(history["tasks"][-1]["created_at"]) == day
    assert datetime.fromisoformat(history["tasks"][-1]["completed_at"]) == day + timedelta(seconds=9)
    assert stats["total_cost"] is stats["total_tokens"] is None
    assert [task["task_id"] for task in history["tasks"]] == ["end", "cancel", "active", "start"]
    params["market_type"] = "港股"
    result = await admin_client.get("/api/analysis/stats", params=params)
    assert result.json()["data"]["total_analyses"] == 1
    result = await admin_client.get("/api/analysis/user/history", params={**params, "symbol": "000001"})
    assert [task["task_id"] for task in result.json()["data"]["tasks"]] == ["end"]


async def test_empty_and_invalid_range_have_distinct_responses(user_client):
    empty = (await user_client.get("/api/analysis/stats")).raise_for_status().json()["data"]
    assert empty["total_analyses"] == 0
    assert empty["avg_duration"] is None
    assert empty["analysis_by_date"] == empty["analysis_by_market"] == []
    for path in ("stats", "user/history"):
        for params in ({"start_date": "2026-02-30"}, {"start_date": "2026-02-02", "end_date": "2026-02-01"}):
            resp = await user_client.get(f"/api/analysis/{path}", params=params)
            assert resp.status_code == 400
