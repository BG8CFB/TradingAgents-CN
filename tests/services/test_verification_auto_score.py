"""验证任务到期自动评分测试（真实 MongoDB I/O，无 mock 库）。

覆盖 VerificationService.score_due_tasks 以及每日调度批次的契约：
- 到期 analyzed 任务被评分并流转为 scored（同步回测结算落库）；
- 未到期任务计入 skipped 且保持 analyzed；
- 再次运行幂等，已 scored 任务不重复评分；
- 单条损坏数据计 failed 不中断其余任务。
"""

import uuid
from datetime import date, datetime, timedelta

import pytest

from app.core.config import settings
from app.data.storage.mongo.collections import get_collection_name
from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService
from app.worker.scheduler_setup import _run_verification_auto_score

pytestmark = pytest.mark.requires_db

FAKE_DUE = "999741"
FAKE_NOT_DUE = "999742"
FAKE_OK = "999743"
FAKE_BROKEN = "999744"
ALL_FAKES = [FAKE_DUE, FAKE_NOT_DUE, FAKE_OK, FAKE_BROKEN]
INDEX_HS300 = "000300.SH"


def _task_uid() -> str:
    return f"vt-{uuid.uuid4().hex[:10]}"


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


async def _seed_known_window(db, symbol, days):
    """已知可核算样本：7 个交易日、收益 8%、基准 1%、alpha 7%。"""
    opens = [10.00, 10.10, 10.20, 10.05, 10.30, 10.50, 10.60]
    closes = [10.10, 10.20, 10.05, 10.25, 10.45, 10.65, 10.80]
    prev_close = 9.95
    for i, d in enumerate(days[:7]):
        o, c = opens[i], closes[i]
        hi = round(max(o, c) + 0.05, 2)
        lo = round(min(o, c) - 0.05, 2)
        if i == 4:
            hi = 10.90
        await _seed_quote(db, symbol, d, o, hi, lo, c, prev_close)
        prev_close = c
    entry_day, exit_day = days[0], days[6]
    await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
    await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)
    return {"entry_day": entry_day, "exit_day": exit_day}


def _make_runner(decision: dict):
    async def runner(request, analysis_task_id, user_id):
        p = request.parameters
        ad = p.analysis_date
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        summary = {
            "final_signal": decision.get("signal"),
            "model_confidence": decision.get("confidence"),
            "key_indicators": decision.get("key_indicators", {}),
            "analysis_summary": "测试摘要：自动评分样本。",
        }
        return {
            "stock_code": request.get_symbol(),
            "stock_symbol": request.get_symbol(),
            "analysis_date": ad_str,
            "market_type": p.market_type,
            "summary": summary["analysis_summary"],
            "recommendation": decision.get("signal"),
            "confidence_score": decision.get("confidence", 0.0),
            "structured_summary": summary,
            "decision": {
                "action": decision.get("signal"),
                "confidence": decision.get("confidence", 0.0),
            },
            "reports": {"market_report": "测试报告正文"},
            "analysts": p.selected_nodes or [],
            "state": {},
            "horizon": p.horizon,
        }

    return runner


async def _create_and_analyze(svc, *, symbol, as_of_date, horizon="short", params=None):
    payload = {
        "symbol": symbol,
        "market": "CN",
        "as_of_date": as_of_date,
        "horizon": horizon,
        "parameters": params or {},
    }
    task = await svc.create_task(CreateVerificationRequest.model_validate(payload), "user-auto")
    out = await svc.run_analysis_task(task["task_id"])
    return task, out


@pytest.fixture(autouse=True)
async def _cleanup(real_mongo_db):
    db = real_mongo_db
    yield
    vdocs = await db["verification_tasks"].find(
        {"symbol": {"$in": ALL_FAKES}}, {"task_id": 1, "analysis_task_id": 1}
    ).to_list(length=None)
    v_task_ids = [d["task_id"] for d in vdocs if d.get("task_id")]
    a_task_ids = [d["analysis_task_id"] for d in vdocs if d.get("analysis_task_id")]
    await db["verification_tasks"].delete_many({"symbol": {"$in": ALL_FAKES}})
    if v_task_ids:
        await db["decision_settlements"].delete_many({"task_id": {"$in": v_task_ids}})
    if a_task_ids:
        await db["analysis_tasks"].delete_many({"task_id": {"$in": a_task_ids}})
        await db["analysis_reports"].delete_many({"task_id": {"$in": a_task_ids}})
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
    assert len(days) >= 15, "trade_calendar 近 60 日数据不足"
    return days


class TestScoreDueTasks:
    async def test_due_task_scored_and_second_run_idempotent(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        await _seed_known_window(db, FAKE_DUE, trade_days[-14:])

        svc = VerificationService(
            analysis_runner=_make_runner(
                {"signal": "Buy", "confidence": 80.0, "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"}}
            )
        )
        task, analyzed = await _create_and_analyze(
            svc, symbol=FAKE_DUE, as_of_date=as_of, horizon="short",
            params={"range_mode": "target_based"},
        )
        task_id = task["task_id"]
        assert analyzed["status"] == "analyzed"

        stats = await svc.score_due_tasks()
        assert set(stats) == {"checked", "scored", "skipped", "failed"}
        assert stats["checked"] >= 1
        assert stats["scored"] >= 1
        assert stats["failed"] == 0

        doc = await db["verification_tasks"].find_one({"task_id": task_id})
        assert doc["status"] == "scored"
        assert doc["outcome"]["settlement_status"] == "settled"
        assert doc["outcome"]["return_pct"] == pytest.approx(8.0)
        assert doc["prelim_score"]["direction_hit"] is True
        assert doc["prelim_score"]["confidence"] == pytest.approx(80.0)

        settle = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle is not None and settle["status"] == "settled"
        assert await db["decision_settlements"].count_documents({"task_id": task_id}) == 1

        # 第二次运行：已 scored 的任务不在 analyzed 查询范围内，不重复评分
        stats2 = await svc.score_due_tasks()
        assert stats2["scored"] == 0
        doc2 = await db["verification_tasks"].find_one({"task_id": task_id})
        assert doc2["status"] == "scored"
        assert doc2["outcome"]["exit_date"] == doc["outcome"]["exit_date"]
        assert await db["decision_settlements"].count_documents({"task_id": task_id}) == 1

    async def test_not_due_task_skipped_and_stays_analyzed(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-1]
        if date.fromisoformat(as_of) > date.today():
            as_of = date.today().isoformat()
        svc = VerificationService(
            analysis_runner=_make_runner(
                {"signal": "Buy", "confidence": 75.0, "key_indicators": {}}
            )
        )
        task, analyzed = await _create_and_analyze(svc, symbol=FAKE_NOT_DUE, as_of_date=as_of)
        task_id = task["task_id"]
        assert analyzed["status"] == "analyzed"

        stats = await svc.score_due_tasks()
        assert stats["skipped"] >= 1
        doc = await db["verification_tasks"].find_one({"task_id": task_id})
        assert doc["status"] == "analyzed"
        assert doc.get("outcome") is None
        assert doc.get("prelim_score") is None
        settle = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle is not None and settle["status"] == "pending"

    async def test_broken_record_failed_without_blocking_other_tasks(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        await _seed_known_window(db, FAKE_OK, trade_days[-14:])
        svc = VerificationService(
            analysis_runner=_make_runner(
                {"signal": "Buy", "confidence": 70.0, "key_indicators": {"target_price": "10.7"}}
            )
        )
        task, analyzed = await _create_and_analyze(
            svc, symbol=FAKE_OK, as_of_date=trade_days[-15], horizon="short"
        )
        assert analyzed["status"] == "analyzed"

        # 损坏数据：缺少 as_of_date，score_task 读取时抛 KeyError → 记 failed
        broken_id = _task_uid()
        await db["verification_tasks"].insert_one(
            {
                "task_id": broken_id,
                "user_id": "user-auto",
                "symbol": FAKE_BROKEN,
                "market": "CN",
                "status": "analyzed",
                "created_at": datetime.now(),
            }
        )

        stats = await svc.score_due_tasks()
        assert stats["failed"] >= 1
        assert stats["scored"] >= 1

        good = await db["verification_tasks"].find_one({"task_id": task["task_id"]})
        assert good["status"] == "scored"
        broken = await db["verification_tasks"].find_one({"task_id": broken_id})
        assert broken["status"] == "analyzed"

    async def test_scheduler_entry_runs_without_error(self, real_mongo_db):
        """调度 job 体可被安全调用（无到期任务时只记统计、不抛异常）。"""
        assert settings.VERIFICATION_AUTO_SCORE_ENABLED is True
        await _run_verification_auto_score()
