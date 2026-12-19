"""/api/verification 路由契约，使用真实用户、应用、MongoDB 与结算服务。

离线验证创建排队和已知预测样本发布，评分、复核、统计及导出均走 HTTP。
完整的 HTTP 创建和模型分析由独立 ai 用例覆盖。
"""

import csv
import io
import json
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import BackgroundTasks

from app.data.storage.mongo.collections import get_collection_name
from app.models.verification import CreateVerificationRequest
from app.routers.verification import create_verification_task
from app.services.analysis import get_analysis_service, lifecycle
from app.services.verification_service import get_verification_service

pytestmark = pytest.mark.requires_db

FAKE_API = "999720"
FAKE_NOT_DUE = "999721"
INDEX_HS300 = "000300.SH"


async def _seed_quote(db, symbol, trade_date, open_, high, low, close, pre_close):
    await db[get_collection_name("daily_quotes", "CN")].update_one(
        {"symbol": symbol, "trade_date": trade_date},
        {
            "$set": {
                "symbol": symbol,
                "trade_date": trade_date,
                "period": "daily",
                "open": open_,
                "high": high,
                "low": low,
                "close": close,
                "pre_close": pre_close,
                "change": round(close - pre_close, 2),
                "pct_chg": round((close - pre_close) / pre_close * 100, 2),
                "volume": 1_000_000.0,
                "amount": 10_000_000.0,
            }
        },
        upsert=True,
    )


async def _seed_index(db, symbol, trade_date, open_, close):
    await db[get_collection_name("index_quotes", "CN")].update_one(
        {"symbol": symbol, "trade_date": trade_date},
        {
            "$set": {
                "symbol": symbol,
                "trade_date": trade_date,
                "open": open_,
                "high": max(open_, close) + 1.0,
                "low": min(open_, close) - 1.0,
                "close": close,
                "pre_close": open_,
                "change": round(close - open_, 4),
                "pct_chg": round((close - open_) / open_ * 100, 4),
                "volume": 1000.0,
                "amount": 10000.0,
                "data_source": "test",
            }
        },
        upsert=True,
    )


@pytest.fixture
async def trade_days(isolated_mongo_db):
    from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

    end = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    start = end - timedelta(days=60)
    await isolated_mongo_db[get_collection_name("trade_calendar", "CN")].insert_many([
        {"exchange": "SSE", "cal_date": d.isoformat(), "is_open": True}
        for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if d.weekday() < 5
    ])
    rows = await TradeCalendarRepo().get_range("SSE", "CN", start.isoformat(), end.isoformat())
    days = sorted(r["cal_date"] for r in rows if r.get("is_open"))
    assert len(days) >= 15
    return days


@pytest.fixture
async def seeded_flow(isolated_mongo_db, trade_days):
    """已知可核算样本（7 日收益 8%、基准 1%、alpha 7%）。"""
    db = isolated_mongo_db
    as_of = trade_days[-15]
    days = trade_days[-14:]
    entry_day, exit_day = days[0], days[6]
    opens = [10.00, 10.10, 10.20, 10.05, 10.30, 10.50, 10.60]
    closes = [10.10, 10.20, 10.05, 10.25, 10.45, 10.65, 10.80]
    prev = 9.95
    for i in range(7):
        o, c = opens[i], closes[i]
        hi = round(max(o, c) + 0.05, 2)
        if i == 4:
            hi = 10.90
        await _seed_quote(db, FAKE_API, days[i], o, hi, round(min(o, c) - 0.05, 2), c, prev)
        prev = c
    await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
    await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)
    return {"as_of": as_of, "entry_day": entry_day, "exit_day": exit_day}


@pytest.fixture
async def verification_db(isolated_mongo_db):
    """关联分析会在进程内留下任务，只移除本次临时库拥有的任务。"""
    yield isolated_mongo_db
    manager = get_analysis_service().memory_manager
    async for row in isolated_mongo_db.analysis_tasks.find({}, {"task_id": 1}):
        await manager.remove_task(row["task_id"])


async def _publish_prediction(client, db, symbol: str, as_of: str, confidence: float) -> str:
    """离线分段验证真实创建入队和样本发布，模型推理由 ai 集成用例验证。"""
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    user = me.json()["data"]
    svc = get_verification_service()
    queue = BackgroundTasks()
    request = CreateVerificationRequest(
        symbol=symbol, market="CN", as_of_date=as_of, horizon="short",
        parameters={"range_mode": "target_based", "analyst_model": "archived", "debate_model": "archived"},
    )
    body = await create_verification_task(request, queue, user, svc)
    assert body["success"] is True
    task = body["data"]
    task_id, linked = task["task_id"], task["analysis_task_id"]
    assert task["channel"] == "backtest" and task["status"] == "pending"
    assert len(queue.tasks) == 1
    assert queue.tasks[0].func == svc.run_analysis_task and queue.tasks[0].args == (task_id,)
    analysis = await db.analysis_tasks.find_one({"task_id": linked, "user_id": user["id"]})
    assert analysis["parameters"]["analysis_date"].date().isoformat() == as_of
    assert analysis["parameters"]["prefetch_data"] is False
    assert analysis["parameters"]["historical_mode"] is True

    run_id = uuid4().hex
    claimed = await db.verification_tasks.update_one(
        {"task_id": task_id, "user_id": user["id"], "status": "pending"},
        {"$set": {"status": "running", "analysis_run_id": run_id}},
    )
    assert claimed.modified_count == 1
    assert await lifecycle.claim(linked, run_id)
    assert await lifecycle.begin_save(linked, run_id)
    running = await db.verification_tasks.find_one({"task_id": task_id})
    sample = {
        "stock_symbol": symbol, "analysis_date": as_of,
        "structured_summary": {
            "final_signal": "Buy", "model_confidence": confidence,
            "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
            "analysis_summary": "验算样本以 10.7 为目标价，9.8 为止损位。",
        },
    }
    published = await svc._publish_analysis(running, sample, run_id, user["id"], get_analysis_service())
    assert published["status"] == "analyzed"
    report = await db.analysis_reports.find_one({"task_id": linked, "user_id": user["id"]})
    assert report["analysis_id"] == published["report_id"]
    assert await db.decision_settlements.count_documents({"task_id": task_id, "channel": "backtest"}) == 1
    return task_id


@pytest.mark.asyncio
async def test_endpoints_require_auth(client):
    resp = await client.get("/api/verification/tasks")
    assert resp.status_code == 401
    resp2 = await client.get("/api/verification/statistics")
    assert resp2.status_code == 401


@pytest.mark.asyncio
async def test_create_validation_rejects_future_and_invalid_enums(admin_client):
    tomorrow = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()

    bad_payloads = [
        {"symbol": FAKE_API, "market": "CN", "as_of_date": tomorrow, "horizon": "short"},
        {"symbol": FAKE_API, "market": "CN", "as_of_date": "2026-01-15", "horizon": "week"},
        {"symbol": FAKE_API, "market": "JP", "as_of_date": "2026-01-15", "horizon": "short"},
        {"symbol": FAKE_API, "market": "CN", "as_of_date": "2026/01/15", "horizon": "short"},
    ]
    for payload in bad_payloads:
        resp = await admin_client.post("/api/verification/tasks", json=payload)
        assert resp.status_code == 422, (payload, resp.text)

    with pytest.raises(Exception):
        CreateVerificationRequest.model_validate(bad_payloads[0])


@pytest.mark.asyncio
async def test_full_flow_score_review_statistics_export(admin_client, seeded_flow, verification_db):
    task_id = await _publish_prediction(admin_client, verification_db, FAKE_API, seeded_flow["as_of"], 78.0)

    detail = await admin_client.get(f"/api/verification/tasks/{task_id}")
    assert detail.status_code == 200
    d = detail.json()["data"]
    assert d["status"] == "analyzed"
    assert d["decision"]["signal"] == "Buy"
    assert d["decision"]["confidence"] == pytest.approx(78.0)
    assert d["analysis_task_id"]
    assert d["report_id"]
    assert d["data_cutoff"] == seeded_flow["as_of"]

    # 列表筛选
    listed = await admin_client.get("/api/verification/tasks", params={"symbol": FAKE_API})
    assert listed.status_code == 200
    ldata = listed.json()["data"]
    assert ldata["total"] == 1
    assert ldata["items"][0]["task_id"] == task_id

    listed_analyzed = await admin_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "status": "analyzed"}
    )
    assert listed_analyzed.json()["data"]["total"] == 1
    listed_scored = await admin_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "status": "scored"}
    )
    assert listed_scored.json()["data"]["total"] == 0

    # 到期评分
    scored = await admin_client.post(f"/api/verification/tasks/{task_id}/score")
    assert scored.status_code == 200, scored.text
    sdata = scored.json()["data"]
    assert sdata["scored"] is True
    assert sdata["task_status"] == "scored"
    outcome = sdata["task"]["outcome"]
    assert outcome["settlement_status"] == "settled"
    assert outcome["entry_date"] == seeded_flow["entry_day"]
    assert outcome["exit_date"] == seeded_flow["exit_day"]
    assert outcome["return_pct"] == pytest.approx(8.0)
    assert outcome["benchmark_return_pct"] == pytest.approx(1.0)
    assert outcome["alpha_pct"] == pytest.approx(7.0)
    assert outcome["max_drawdown_pct"] == pytest.approx(-1.47)
    prelim = sdata["task"]["prelim_score"]
    assert prelim["direction_hit"] is True
    assert prelim["direction_hit_vs_benchmark"] is True
    assert prelim["range_hit"] is True

    # 非法审核 verdict → 422
    bad_review = await admin_client.post(
        f"/api/verification/tasks/{task_id}/review",
        json={"verdict": "great", "reason": "ok"},
    )
    assert bad_review.status_code == 422

    # 提交审核
    review = await admin_client.post(
        f"/api/verification/tasks/{task_id}/review",
        json={
            "verdict": "accurate",
            "reason": "方向与目标价均命中",
            "controllable_factors": ["推理偏差"],
            "uncontrollable_factors": ["外部环境"],
            "review_status": "reviewed",
        },
    )
    assert review.status_code == 200, review.text
    rdata = review.json()["data"]
    assert rdata["status"] == "reviewed"
    assert rdata["review"]["verdict"] == "accurate"
    assert rdata["review"]["controllable_factors"] == ["reasoning_bias"]
    assert rdata["review"]["uncontrollable_factors"] == ["外部环境"]
    assert rdata["review"]["review_status"] == "reviewed"
    assert rdata["review"]["reviewer"] == "test_admin"
    assert rdata["review"]["reviewed_at"]

    # 重新提交 pending → 状态回 scored，再复核确认
    reopen = await admin_client.post(
        f"/api/verification/tasks/{task_id}/review",
        json={
            "verdict": "partial",
            "reason": "部分准确，待复核",
            "controllable_factors": ["信息滞后"],
            "review_status": "pending",
        },
    )
    assert reopen.status_code == 200
    assert reopen.json()["data"]["status"] == "scored"
    assert reopen.json()["data"]["review"]["review_status"] == "pending"

    confirm = await admin_client.post(f"/api/verification/tasks/{task_id}/review/confirm")
    assert confirm.status_code == 200
    cdata = confirm.json()["data"]
    assert cdata["status"] == "reviewed"
    assert cdata["review"]["verdict"] == "partial"
    assert cdata["review"]["review_status"] == "reviewed"
    assert cdata["review"]["reviewed_at"]

    # 统计看板：按 symbol 过滤
    stats_resp = await admin_client.get(
        "/api/verification/statistics", params={"symbol": FAKE_API}
    )
    assert stats_resp.status_code == 200, stats_resp.text
    stats = stats_resp.json()["data"]
    assert stats["total"] == 1
    assert stats["settled_count"] == 1
    assert stats["reviewed_count"] == 1
    assert stats["hit_n"] == 1
    assert stats["hit_rate"] == 1.0
    assert stats["hit_ci"]["low"] < 1.0 <= stats["hit_ci"]["high"]
    assert stats["benchmark_hit_rate"] == 1.0
    assert stats["range_hit_rate"] == 1.0
    assert stats["avg_return_pct"] == pytest.approx(8.0)
    assert stats["avg_alpha_pct"] == pytest.approx(7.0)
    assert stats["brier_score"] == pytest.approx(round((1 - 0.78) ** 2, 4))
    assert stats["ece"] == pytest.approx(round(abs(0.78 - 1.0), 4))
    assert stats["calibration_n"] == 1
    buckets = {b["bucket"]: b for b in stats["calibration"]}
    assert buckets["70-80"]["count"] == 1
    assert buckets["70-80"]["avg_confidence"] == pytest.approx(78.0)
    by_v = {v["verdict"]: v for v in stats["by_verdict"]}
    assert by_v["partial"]["count"] == 1
    assert by_v["accurate"]["count"] == 0

    # 导出三格式
    md_resp = await admin_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "md"}
    )
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert f"# 预测验证任务 {task_id}" in md_resp.text
    assert "方向与目标价均命中" not in md_resp.text  # 已被 partial 重提覆盖
    assert "部分准确，待复核" in md_resp.text
    assert "8.0%" in md_resp.text

    csv_resp = await admin_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "csv"}
    )
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(csv_resp.text)))
    assert len(rows) == 1
    assert rows[0]["task_id"] == task_id
    assert rows[0]["return_pct"] == "8.0"
    assert rows[0]["verdict"] == "partial"
    assert rows[0]["controllable_factors"] == "info_lag"

    json_resp = await admin_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "json"}
    )
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    exported = json.loads(json_resp.text)
    assert exported["task_id"] == task_id
    assert exported["outcome"]["alpha_pct"] == pytest.approx(7.0)
    assert exported["review"]["verdict"] == "partial"

    # 不支持的导出格式 → 400；不存在的任务 → 404
    bad_fmt = await admin_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "pdf"}
    )
    assert bad_fmt.status_code == 400
    missing = await admin_client.get("/api/verification/tasks/no-such-task")
    assert missing.status_code == 404
    missing_score = await admin_client.post("/api/verification/tasks/no-such-task/score")
    assert missing_score.status_code == 404


@pytest.mark.asyncio
async def test_not_due_score_flow(admin_client, trade_days, verification_db):
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    task_id = await _publish_prediction(admin_client, verification_db, FAKE_NOT_DUE, today, 80.0)

    scored = await admin_client.post(f"/api/verification/tasks/{task_id}/score")
    assert scored.status_code == 200, scored.text
    data = scored.json()["data"]
    assert data["scored"] is False
    assert data["reason"] == "not_due"
    assert data["task_status"] == "analyzed"
    assert data["task"]["outcome"] is None

    detail = await admin_client.get(f"/api/verification/tasks/{task_id}")
    assert detail.json()["data"]["status"] == "analyzed"

    # 统计口径：未到期计数
    stats = await admin_client.get(
        "/api/verification/statistics", params={"symbol": FAKE_NOT_DUE}
    )
    sdata = stats.json()["data"]
    assert sdata["total"] == 1
    assert sdata["not_due_count"] == 1
    assert sdata["settled_count"] == 0
    assert sdata["hit_rate"] is None


@pytest.mark.asyncio
async def test_list_pagination_and_date_range(admin_client, seeded_flow, verification_db):
    task_id = await _publish_prediction(admin_client, verification_db, FAKE_API, seeded_flow["as_of"], 70.0)
    listed = await admin_client.get(
        "/api/verification/tasks",
        params={
            "symbol": FAKE_API,
            "start_date": seeded_flow["as_of"],
            "end_date": seeded_flow["as_of"],
            "page": 1,
            "page_size": 10,
        },
    )
    assert listed.status_code == 200
    data = listed.json()["data"]
    assert data["total"] == 1
    assert data["items"][0]["task_id"] == task_id
    assert data["page"] == 1
    assert data["page_size"] == 10
    outside = await admin_client.get(
        "/api/verification/tasks",
        params={"symbol": FAKE_API, "start_date": "2020-01-01", "end_date": "2020-01-31"},
    )
    assert outside.json()["data"]["total"] == 0
    bad_range = await admin_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "start_date": "2026/01/01"}
    )
    assert bad_range.status_code == 400


@pytest.mark.ai
@pytest.mark.asyncio
async def test_http_create_analysis_and_report(
    admin_client, verification_db, threaded_mongo_db, seeded_flow, require_model_config,
):
    """真实模型从 HTTP 创建走到可读报告，只允许客户端工厂判定本地缺配。"""
    from app.engine.report_integrity import classify_summary_input
    from app.llm.providers import get_engine_clients

    assert threaded_mongo_db is verification_db
    with require_model_config():
        clients = await get_engine_clients()
        assert clients["analyst"] and clients["debate"]

    # 使用样本最后一根已收盘日线作为截止点，历史分析只能读到该日及以前的数据。
    as_of = seeded_flow["exit_day"]
    created = await admin_client.post("/api/verification/tasks", json={
        "symbol": FAKE_API, "market": "CN", "as_of_date": as_of, "horizon": "short",
        "parameters": {
            "workflow_slug": "default-4stage",
            "selected_nodes": ["market-analyst"],
            "stage_overrides": {"research_debate": {"enabled": False}, "risk_debate": {"enabled": False}},
        },
    })
    assert created.status_code == 200 and created.json()["success"] is True
    queued = created.json()["data"]
    assert queued["channel"] == "backtest" and queued["status"] == "pending"
    detail = await admin_client.get(f"/api/verification/tasks/{queued['task_id']}")
    assert detail.status_code == 200
    task = detail.json()["data"]
    assert task["status"] == "analyzed", task.get("error")
    assert task["analysis_task_id"] == queued["analysis_task_id"]
    assert task["decision"]["signal"] in {"Buy", "Sell", "Hold"}
    assert task["data_cutoff"] == as_of
    analysis = await verification_db.analysis_tasks.find_one({"task_id": task["analysis_task_id"]})
    assert analysis["status"] == "completed"
    assert analysis["parameters"]["analysis_date"].date().isoformat() == as_of
    assert analysis["parameters"]["prefetch_data"] is False
    response = await admin_client.get(f"/api/reports/{task['report_id']}/detail")
    assert response.status_code == 200
    report = response.json()["data"]
    assert report["task_id"] == task["analysis_task_id"]
    assert report["analysis_id"] == task["report_id"]
    assert classify_summary_input(report["reports"]["market_report"]) == "valid"
