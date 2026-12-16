"""/api/verification 路由端到端测试（真实路由 + 真实 MongoDB，无 mock 库）。

覆盖：鉴权 401、创建请求校验（未来日期/非法 horizon|market 被拒）、创建→后台执行→
详情/列表筛选、评分（已结算/未到期）、审核字段校验与状态流转、统计看板、
md/csv/json 导出。分析执行器注入确定性 runner，其余链路（鉴权、路由、服务、
MongoDB 持久化、报告落库、结算 backtest 同步）全部真实。
"""

import csv
import io
import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService, get_verification_service

pytestmark = pytest.mark.requires_db

FAKE_API = "999720"
FAKE_NOT_DUE = "999721"
ALL_FAKES = [FAKE_API, FAKE_NOT_DUE]
INDEX_HS300 = "000300.SH"


def _runner(decision: dict, captured=None):
    async def run(request, analysis_task_id, user_id):
        if captured is not None:
            captured.append(request)
        p = request.parameters
        ad = p.analysis_date
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        summary = {
            "final_signal": decision.get("signal"),
            "model_confidence": decision.get("confidence"),
            "key_indicators": decision.get("key_indicators", {}),
            "analysis_summary": "路由测试摘要",
        }
        return {
            "stock_code": request.get_symbol(),
            "stock_symbol": request.get_symbol(),
            "analysis_date": ad_str,
            "market_type": p.market_type,
            "summary": "路由测试摘要",
            "recommendation": decision.get("signal"),
            "confidence_score": decision.get("confidence", 0.0),
            "structured_summary": summary,
            "decision": {"action": decision.get("signal"), "confidence": decision.get("confidence", 0.0)},
            "reports": {"market_report": "路由测试报告"},
            "analysts": p.selected_nodes or [],
            "state": {},
            "horizon": p.horizon,
        }

    return run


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


@pytest.fixture(autouse=True)
async def _cleanup(real_mongo_db):
    from app.main import app

    db = real_mongo_db
    yield
    app.dependency_overrides.pop(get_verification_service, None)
    vdocs = await db["verification_tasks"].find(
        {"symbol": {"$in": ALL_FAKES}}, {"task_id": 1, "analysis_task_id": 1}
    ).to_list(length=None)
    vids = [d["task_id"] for d in vdocs if d.get("task_id")]
    aids = [d["analysis_task_id"] for d in vdocs if d.get("analysis_task_id")]
    await db["verification_tasks"].delete_many({"symbol": {"$in": ALL_FAKES}})
    if vids:
        await db["decision_settlements"].delete_many({"task_id": {"$in": vids}})
    if aids:
        await db["analysis_tasks"].delete_many({"task_id": {"$in": aids}})
        await db["analysis_reports"].delete_many({"task_id": {"$in": aids}})
    for domain in ("daily_quotes", "adj_factors", "financial_data", "news", "corporate_actions"):
        await db[get_collection_name(domain, "CN")].delete_many({"symbol": {"$in": ALL_FAKES}})
    await db[get_collection_name("index_quotes", "CN")].delete_many({"symbol": INDEX_HS300})


@pytest.fixture
async def trade_days(real_mongo_db):
    from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

    db = real_mongo_db
    end = date.today()
    start = end - timedelta(days=60)
    cal_coll = db[get_collection_name("trade_calendar", "CN")]
    existing = {
        r["cal_date"]
        async for r in cal_coll.find(
            {"exchange": "SSE", "cal_date": {"$gte": start.isoformat(), "$lte": end.isoformat()}},
            {"cal_date": 1},
        )
    }
    missing = [
        {"exchange": "SSE", "cal_date": d.isoformat(), "is_open": True}
        for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
        if d.weekday() < 5 and d.isoformat() not in existing
    ]
    if missing:
        await cal_coll.insert_many(missing)
    rows = await TradeCalendarRepo().get_range("SSE", "CN", start.isoformat(), end.isoformat())
    days = sorted(r["cal_date"] for r in rows if r.get("is_open"))
    assert len(days) >= 15
    return days


@pytest.fixture
async def seeded_flow(real_mongo_db, trade_days):
    """已知可核算样本（7 日收益 8%、基准 1%、alpha 7%）。"""
    db = real_mongo_db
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


def _install_runner(decision: dict, captured=None) -> VerificationService:
    from app.main import app

    svc = VerificationService(analysis_runner=_runner(decision, captured))
    app.dependency_overrides[get_verification_service] = lambda: svc
    return svc


@pytest.mark.asyncio
async def test_endpoints_require_auth(client):
    resp = await client.get("/api/verification/tasks")
    assert resp.status_code == 401
    resp2 = await client.get("/api/verification/statistics")
    assert resp2.status_code == 401


@pytest.mark.asyncio
async def test_create_validation_rejects_future_and_invalid_enums(authed_client):
    _install_runner({"signal": "Buy", "confidence": 70.0})
    tomorrow = (datetime.now(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)).isoformat()

    bad_payloads = [
        {"symbol": FAKE_API, "market": "CN", "as_of_date": tomorrow, "horizon": "short"},
        {"symbol": FAKE_API, "market": "CN", "as_of_date": "2026-01-15", "horizon": "week"},
        {"symbol": FAKE_API, "market": "JP", "as_of_date": "2026-01-15", "horizon": "short"},
        {"symbol": FAKE_API, "market": "CN", "as_of_date": "2026/01/15", "horizon": "short"},
    ]
    for payload in bad_payloads:
        resp = await authed_client.post("/api/verification/tasks", json=payload)
        assert resp.status_code == 422, (payload, resp.text)

    with pytest.raises(Exception):
        CreateVerificationRequest.model_validate(bad_payloads[0])


@pytest.mark.asyncio
async def test_full_flow_score_review_statistics_export(authed_client, seeded_flow):
    captured = []
    _install_runner(
        {
            "signal": "Buy",
            "confidence": 78.0,
            "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
        },
        captured=captured,
    )

    # 创建 → 后台执行隔离分析
    resp = await authed_client.post(
        "/api/verification/tasks",
        json={
            "symbol": FAKE_API,
            "market": "CN",
            "as_of_date": seeded_flow["as_of"],
            "horizon": "short",
            "parameters": {"range_mode": "target_based"},
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["success"] is True
    task_id = body["data"]["task_id"]
    assert body["data"]["channel"] == "backtest"
    assert len(captured) == 1
    assert captured[0].parameters.analysis_date.strftime("%Y-%m-%d") == seeded_flow["as_of"]
    assert captured[0].parameters.prefetch_data is False

    # 详情：后台执行完成后为 analyzed
    detail = await authed_client.get(f"/api/verification/tasks/{task_id}")
    assert detail.status_code == 200
    d = detail.json()["data"]
    assert d["status"] == "analyzed"
    assert d["decision"]["signal"] == "Buy"
    assert d["decision"]["confidence"] == pytest.approx(78.0)
    assert d["analysis_task_id"]
    assert d["report_id"]
    assert d["data_cutoff"] == seeded_flow["as_of"]

    # 列表筛选
    listed = await authed_client.get("/api/verification/tasks", params={"symbol": FAKE_API})
    assert listed.status_code == 200
    ldata = listed.json()["data"]
    assert ldata["total"] == 1
    assert ldata["items"][0]["task_id"] == task_id

    listed_analyzed = await authed_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "status": "analyzed"}
    )
    assert listed_analyzed.json()["data"]["total"] == 1
    listed_scored = await authed_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "status": "scored"}
    )
    assert listed_scored.json()["data"]["total"] == 0

    # 到期评分
    scored = await authed_client.post(f"/api/verification/tasks/{task_id}/score")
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
    bad_review = await authed_client.post(
        f"/api/verification/tasks/{task_id}/review",
        json={"verdict": "great", "reason": "ok"},
    )
    assert bad_review.status_code == 422

    # 提交审核
    review = await authed_client.post(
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
    reopen = await authed_client.post(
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

    confirm = await authed_client.post(f"/api/verification/tasks/{task_id}/review/confirm")
    assert confirm.status_code == 200
    cdata = confirm.json()["data"]
    assert cdata["status"] == "reviewed"
    assert cdata["review"]["verdict"] == "partial"
    assert cdata["review"]["review_status"] == "reviewed"
    assert cdata["review"]["reviewed_at"]

    # 统计看板：按 symbol 过滤
    stats_resp = await authed_client.get(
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
    md_resp = await authed_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "md"}
    )
    assert md_resp.status_code == 200
    assert md_resp.headers["content-type"].startswith("text/markdown")
    assert f"# 预测验证任务 {task_id}" in md_resp.text
    assert "方向与目标价均命中" not in md_resp.text  # 已被 partial 重提覆盖
    assert "部分准确，待复核" in md_resp.text
    assert "8.0%" in md_resp.text

    csv_resp = await authed_client.get(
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

    json_resp = await authed_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "json"}
    )
    assert json_resp.status_code == 200
    assert json_resp.headers["content-type"].startswith("application/json")
    exported = json.loads(json_resp.text)
    assert exported["task_id"] == task_id
    assert exported["outcome"]["alpha_pct"] == pytest.approx(7.0)
    assert exported["review"]["verdict"] == "partial"

    # 不支持的导出格式 → 400；不存在的任务 → 404
    bad_fmt = await authed_client.get(
        f"/api/verification/tasks/{task_id}/export", params={"format": "pdf"}
    )
    assert bad_fmt.status_code == 400
    missing = await authed_client.get("/api/verification/tasks/no-such-task")
    assert missing.status_code == 404
    missing_score = await authed_client.post("/api/verification/tasks/no-such-task/score")
    assert missing_score.status_code == 404


@pytest.mark.asyncio
async def test_not_due_score_flow(authed_client, trade_days):
    _install_runner({"signal": "Buy", "confidence": 80.0, "key_indicators": {}})
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
    resp = await authed_client.post(
        "/api/verification/tasks",
        json={"symbol": FAKE_NOT_DUE, "market": "CN", "as_of_date": today, "horizon": "short"},
    )
    assert resp.status_code == 200, resp.text
    task_id = resp.json()["data"]["task_id"]

    scored = await authed_client.post(f"/api/verification/tasks/{task_id}/score")
    assert scored.status_code == 200, scored.text
    data = scored.json()["data"]
    assert data["scored"] is False
    assert data["reason"] == "not_due"
    assert data["task_status"] == "analyzed"
    assert data["task"]["outcome"] is None

    detail = await authed_client.get(f"/api/verification/tasks/{task_id}")
    assert detail.json()["data"]["status"] == "analyzed"

    # 统计口径：未到期计数
    stats = await authed_client.get(
        "/api/verification/statistics", params={"symbol": FAKE_NOT_DUE}
    )
    sdata = stats.json()["data"]
    assert sdata["total"] == 1
    assert sdata["not_due_count"] == 1
    assert sdata["settled_count"] == 0
    assert sdata["hit_rate"] is None


@pytest.mark.asyncio
async def test_list_pagination_and_date_range(authed_client, seeded_flow):
    _install_runner({"signal": "Buy", "confidence": 70.0, "key_indicators": {}})
    resp = await authed_client.post(
        "/api/verification/tasks",
        json={
            "symbol": FAKE_API,
            "market": "CN",
            "as_of_date": seeded_flow["as_of"],
            "horizon": "short",
        },
    )
    assert resp.status_code == 200
    listed = await authed_client.get(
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
    assert data["page"] == 1
    assert data["page_size"] == 10
    outside = await authed_client.get(
        "/api/verification/tasks",
        params={"symbol": FAKE_API, "start_date": "2020-01-01", "end_date": "2020-01-31"},
    )
    assert outside.json()["data"]["total"] == 0
    bad_range = await authed_client.get(
        "/api/verification/tasks", params={"symbol": FAKE_API, "start_date": "2026/01/01"}
    )
    assert bad_range.status_code == 400
