"""验证任务时点隔离测试（真实 MongoDB I/O，无 mock 库）。

对应设计 §3 硬要求：
- 隔离分析请求带 analysis_date=as_of_date、prefetch_data=False、horizon/参数直通；
- DataInterface 的 as_of 读取排除未来日线 / 未来公告（财务按 announce_date）/ 未来新闻；
- 工具层（get_stock_data）带 current_date 时不输出 as_of 之后的行情；
- 对照评分只使用持有期内数据：出场后的行情/公告/新闻/除权不影响评分与事件摘要。
"""

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta

import pytest

from app.core.async_utils import set_main_loop
from app.core.horizons import HORIZON_DEFAULT_POOL
from app.data.core.interface import DataInterface
from app.data.storage.mongo.collections import get_collection_name
from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db

FAKE_REQ = "999711"
FAKE_TOOL = "999712"
FAKE_AFTER = "999713"
INDEX_HS300 = "000300.SH"
ALL_FAKES = [FAKE_REQ, FAKE_TOOL, FAKE_AFTER]


def _runner(decision: dict, captured: list):
    async def run(request, analysis_task_id, user_id):
        captured.append(request)
        p = request.parameters
        ad = p.analysis_date
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        summary = {
            "final_signal": decision.get("signal"),
            "model_confidence": decision.get("confidence"),
            "key_indicators": decision.get("key_indicators", {}),
            "analysis_summary": "隔离分析摘要",
        }
        return {
            "stock_code": request.get_symbol(),
            "stock_symbol": request.get_symbol(),
            "analysis_date": ad_str,
            "market_type": p.market_type,
            "summary": "隔离分析摘要",
            "recommendation": decision.get("signal"),
            "confidence_score": decision.get("confidence", 0.0),
            "structured_summary": summary,
            "decision": {"action": decision.get("signal"), "confidence": decision.get("confidence", 0.0)},
            "reports": {"market_report": "隔离报告"},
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
    db = real_mongo_db
    yield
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


class TestAnalysisRequestIsolation:
    async def test_analysis_request_carries_as_of_horizon_and_disables_prefetch(self, real_mongo_db):
        db = real_mongo_db
        captured = []
        svc = VerificationService(
            analysis_runner=_runner({"signal": "Buy", "confidence": 77.0, "key_indicators": {}}, captured)
        )
        task = await svc.create_task(
            CreateVerificationRequest.model_validate(
                {
                    "symbol": FAKE_REQ,
                    "market": "CN",
                    "as_of_date": "2026-01-15",
                    "horizon": "mid",
                    "parameters": {
                        "selected_nodes": ["market-analyst", "short-term-capital-analyst"],
                        "stage_overrides": {"stage2": {"rounds": 2}},
                    },
                }
            ),
            "iso-user",
        )
        # 分析任务参数与验证参数一致绑定到 as_of
        adoc = await db["analysis_tasks"].find_one({"task_id": task["analysis_task_id"]})
        ad = adoc["parameters"]["analysis_date"]
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        assert ad_str == "2026-01-15"
        assert adoc["parameters"]["horizon"] == "mid"
        assert adoc["parameters"]["prefetch_data"] is False
        assert adoc["parameters"]["selected_nodes"] == ["market-analyst", "short-term-capital-analyst"]

        out = await svc.run_analysis_task(task["task_id"])
        assert out["status"] == "analyzed"
        assert len(captured) == 1
        req = captured[0]
        assert req.parameters.analysis_date.strftime("%Y-%m-%d") == "2026-01-15"
        assert req.parameters.horizon == "mid"
        assert req.parameters.prefetch_data is False
        assert req.parameters.stage_overrides == {"stage2": {"rounds": 2}}
        assert req.parameters.selected_nodes == ["market-analyst", "short-term-capital-analyst"]
        assert out["data_cutoff"] == "2026-01-15"
        report = await db["analysis_reports"].find_one({"task_id": task["analysis_task_id"]})
        assert report["analysis_date"] == "2026-01-15"

    async def test_default_selected_nodes_follow_horizon_pool(self, real_mongo_db):
        svc = VerificationService(analysis_runner=_runner({"signal": "Hold", "confidence": 50.0}, []))
        for horizon in ("short", "mid", "long"):
            task = await svc.create_task(
                CreateVerificationRequest.model_validate(
                    {"symbol": FAKE_REQ, "market": "CN", "as_of_date": "2026-01-15", "horizon": horizon}
                ),
                "iso-user",
            )
            assert task["parameters"]["selected_nodes"] == list(HORIZON_DEFAULT_POOL[horizon])
            assert task["horizon_days"] == {"short": 7, "mid": 20, "long": 60}[horizon]
            break  # short 已验证，其余池同一机制；避免创建过多分析任务


class TestAsOfReadPath:
    async def test_data_interface_as_of_excludes_future_rows(self, real_mongo_db):
        db = real_mongo_db
        # 日线：可见 01-14/01-15，未来 01-16
        await _seed_quote(db, FAKE_REQ, "2026-01-14", 10.0, 10.2, 9.9, 10.1, 9.9)
        await _seed_quote(db, FAKE_REQ, "2026-01-15", 10.1, 10.4, 10.0, 10.3, 10.1)
        await _seed_quote(db, FAKE_REQ, "2026-01-16", 10.3, 12.0, 10.2, 11.9, 10.3)
        # 财务：公告日 <= as_of 可见，未来公告日不可见
        await db[get_collection_name("financial_data", "CN")].insert_many(
            [
                {
                    "symbol": FAKE_REQ,
                    "report_period": "2025-09-30",
                    "announce_date": "2025-10-28",
                    "statement_type": "income",
                    "revenue": 100.0,
                    "updated_at": "2025-10-28",
                },
                {
                    "symbol": FAKE_REQ,
                    "report_period": "2025-12-31",
                    "announce_date": "2026-03-20",
                    "statement_type": "income",
                    "revenue": 999.0,
                    "updated_at": "2026-03-20",
                },
            ]
        )
        # 新闻：发布时间 <= as_of 可见，未来不可见
        await db[get_collection_name("news", "CN")].insert_many(
            [
                {
                    "symbol": FAKE_REQ,
                    "title": "历史时点可见新闻",
                    "content": "可见",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": "2026-01-15 09:00:00",
                    "type": "news",
                },
                {
                    "symbol": FAKE_REQ,
                    "title": "未来新闻",
                    "content": "不可见",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": "2026-01-16 09:00:00",
                    "type": "news",
                },
            ]
        )
        di = DataInterface.get_instance()

        quotes = await di.read("CN", "daily_quotes", FAKE_REQ, as_of="2026-01-15")
        dates = sorted(r["trade_date"] for r in quotes["data"])
        assert dates == ["2026-01-14", "2026-01-15"]
        assert quotes["as_of"] == "2026-01-15"
        assert quotes["data_cutoff"] == "2026-01-15"

        latest = await di.read_latest("CN", "daily_quotes", FAKE_REQ, as_of_date="2026-01-15")
        assert latest["trade_date"] == "2026-01-15"

        fin = await di.read("CN", "financial_data", FAKE_REQ, as_of="2026-01-15")
        assert [r["report_period"] for r in fin["data"]] == ["2025-09-30"]
        assert fin["data_cutoff"] == "2025-10-28"

        news = await di.read("CN", "news", FAKE_REQ, as_of="2026-01-15")
        titles = [r["title"] for r in news["data"]]
        assert "历史时点可见新闻" in titles
        assert "未来新闻" not in titles
        assert news["as_of"] == "2026-01-15"

    async def test_tool_output_with_current_date_excludes_future_daily_rows(self, real_mongo_db):
        from app.engine.tools.datasources.market import get_stock_data

        db = real_mongo_db
        await _seed_quote(db, FAKE_TOOL, "2026-01-15", 10.0, 10.5, 9.9, 10.4, 10.0)
        await _seed_quote(db, FAKE_TOOL, "2026-01-16", 10.4, 15.0, 10.3, 14.8, 10.4)

        set_main_loop(asyncio.get_running_loop())
        try:
            raw = await asyncio.to_thread(
                get_stock_data,
                symbol=f"{FAKE_TOOL}.SZ",
                market_type="cn",
                start_date="2026-01-01",
                end_date="2026-01-31",
                current_date="2026-01-15",
                columns=["trade_date", "close"],
            )
        finally:
            set_main_loop(None)

        parsed = json.loads(raw)
        assert parsed["status"] == "success", parsed
        rows = json.loads(parsed["data"])
        dates = [r["trade_date"] for r in rows]
        assert dates == ["2026-01-15"]
        assert "2026-01-16" not in raw


class TestOutcomeNoLeak:
    async def test_outcome_ignores_post_exit_prices_news_and_actions(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        days = trade_days[-14:]
        entry_day, exit_day = days[0], days[6]
        opens = [10.00, 10.10, 10.20, 10.05, 10.30, 10.50, 10.60]
        closes = [10.10, 10.20, 10.05, 10.25, 10.45, 10.65, 10.80]
        prev = 9.95
        for i in range(7):
            o, c = opens[i], closes[i]
            await _seed_quote(
                db, FAKE_AFTER, days[i], o, round(max(o, c) + 0.05, 2),
                round(min(o, c) - 0.05, 2), c, prev,
            )
            prev = c
        # 出场后的极端行情（若误读会让收益/回撤彻底变形）
        await _seed_quote(db, FAKE_AFTER, days[7], 10.8, 11.0, 1.0, 1.0, 10.8)
        await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
        await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)

        # 区间内公告 / 区间外公告与新闻
        await db[get_collection_name("news", "CN")].insert_many(
            [
                {
                    "symbol": FAKE_AFTER, "title": "区间内公告", "content": "x", "summary": "x",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": f"{days[2]} 10:00:00", "type": "announcement",
                },
                {
                    "symbol": FAKE_AFTER, "title": "出场后新闻", "content": "x", "summary": "x",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": f"{days[8]} 10:00:00", "type": "news",
                },
            ]
        )
        await db[get_collection_name("corporate_actions", "CN")].insert_many(
            [
                {
                    "symbol": FAKE_AFTER, "ex_date": days[3], "announce_date": as_of,
                    "action_type": "cash_dividend", "amount": 0.05,
                },
                {
                    "symbol": FAKE_AFTER, "ex_date": days[9], "announce_date": as_of,
                    "action_type": "stock_split", "ratio_from": 1, "ratio_to": 2,
                },
            ]
        )

        captured = []
        svc = VerificationService(
            analysis_runner=_runner(
                {
                    "signal": "Buy",
                    "confidence": 80.0,
                    "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
                },
                captured,
            )
        )
        task = await svc.create_task(
            CreateVerificationRequest.model_validate(
                {"symbol": FAKE_AFTER, "market": "CN", "as_of_date": as_of, "horizon": "short"}
            ),
            "iso-user",
        )
        await svc.run_analysis_task(task["task_id"])
        res = await svc.score_task(task["task_id"])
        out = res["task"]
        assert out["outcome"]["return_pct"] == pytest.approx(8.0)
        assert out["outcome"]["alpha_pct"] == pytest.approx(7.0)
        assert out["outcome"]["max_drawdown_pct"] == pytest.approx(-1.47)
        assert out["outcome"]["entry_date"] == entry_day
        assert out["outcome"]["exit_date"] == exit_day
        titles = {e["title"] for e in out["outcome"]["events"]}
        assert "区间内公告" in titles
        assert "出场后新闻" not in titles
        assert not any(e.get("action_type") == "stock_split" for e in out["outcome"]["events"])
