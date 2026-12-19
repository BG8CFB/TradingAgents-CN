"""验证服务端到端测试（真实 MongoDB I/O，无 mock 库）。

覆盖：请求模型校验、创建/状态流转（runner 为注入的确定性分析执行器，真实落库
analysis_tasks/analysis_reports/verification_tasks）、已知可核算样本的收益/alpha/
方向命中/区间命中/最大回撤与事件、未到期不结算、不可成交、人工审核字段校验与
状态流转、统计聚合（命中率/Wilson/Brier/ECE/分组）、三格式导出。

行情种在假标的（9997xx 未上市代码）上，测试后按假标的清理。
"""

import asyncio
import csv
import io
import json
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.data.storage.mongo.collections import get_collection_name
from app.models.verification import CreateVerificationRequest, ReviewRequest
from app.services.settlement_service import wilson_ci
from app.services.verification_service import (
    VerificationNotFoundError,
    VerificationPermissionError,
    VerificationService,
    VerificationStateError,
    VerificationValidationError,
    _build_window_quotes,
    extract_decision,
)

pytestmark = pytest.mark.requires_db

# 每个用例独立假标的
FAKE_CREATE = "999701"
FAKE_FAIL = "999702"
FAKE_SCORE = "999703"
FAKE_BAND = "999704"
FAKE_TARGET_MISSING = "999705"
FAKE_NOT_DUE = "999706"
FAKE_LIMIT = "999707"
FAKE_REVIEW = "999708"
FAKE_STATS = "999709"
FAKE_EXPORT = "999710"
FAKE_ISOLATION = "999711"
FAKE_TOOL = "999712"
ALL_FAKES = [
    FAKE_CREATE, FAKE_FAIL, FAKE_SCORE, FAKE_BAND, FAKE_TARGET_MISSING,
    FAKE_NOT_DUE, FAKE_LIMIT, FAKE_REVIEW, FAKE_STATS, FAKE_EXPORT,
    FAKE_ISOLATION, FAKE_TOOL,
]
INDEX_HS300 = "000300.SH"


def _task_uid() -> str:
    return f"vt-{uuid.uuid4().hex[:10]}"


def _shanghai_today() -> date:
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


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


def _make_runner(decision: dict, *, fail: Exception = None, observer=None):
    """确定性分析执行器（测试注入，替代 LLM 调用；持久化仍走真实链路）。"""
    calls = []

    async def runner(request, analysis_task_id, user_id):
        calls.append(
            {
                "request": request,
                "analysis_task_id": analysis_task_id,
                "user_id": user_id,
            }
        )
        if observer is not None:
            await observer(request, analysis_task_id, user_id)
        if fail is not None:
            raise fail
        p = request.parameters
        ad = p.analysis_date
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        summary = {
            "final_signal": decision.get("signal"),
            "model_confidence": decision.get("confidence"),
            "key_indicators": decision.get("key_indicators", {}),
            "analysis_summary": decision.get("summary", "测试摘要：均线多头排列。"),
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

    return runner, calls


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
    """最近交易日序列（升序）：测试库日历为空时补种合成 SSE 工作日。"""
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


async def _create_and_analyze(svc, *, symbol, as_of_date, horizon="short", params=None, decision=None):
    payload = {
        "symbol": symbol,
        "market": "CN",
        "as_of_date": as_of_date,
        "horizon": horizon,
        "parameters": params or {},
    }
    task = await svc.create_task(CreateVerificationRequest.model_validate(payload), "user-v1")
    out = await svc.run_analysis_task(task["task_id"])
    return task, out


async def _seed_known_window(db, symbol, days):
    """已知可核算样本：7 个交易日、收益 8%、基准 1%、alpha 7%、最大回撤 -1.47%。"""
    entry_day, exit_day = days[0], days[6]
    opens = [10.00, 10.10, 10.20, 10.05, 10.30, 10.50, 10.60]
    closes = [10.10, 10.20, 10.05, 10.25, 10.45, 10.65, 10.80]
    prev_close = 9.95
    for i, d in enumerate(days[:7]):
        o, c = opens[i], closes[i]
        hi = round(max(o, c) + 0.05, 2)
        lo = round(min(o, c) - 0.05, 2)
        if i == 4:
            hi = 10.90  # 触及目标价 10.70
        await _seed_quote(db, symbol, d, o, hi, lo, c, prev_close)
        prev_close = c
    await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
    await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)
    return {"entry_day": entry_day, "exit_day": exit_day}


# ── 请求模型校验 ────────────────────────────────────────────────────────


class TestModelValidation:
    def test_future_as_of_date_rejected(self):
        future = (_shanghai_today() + timedelta(days=1)).isoformat()
        with pytest.raises(ValidationError):
            CreateVerificationRequest.model_validate(
                {"symbol": FAKE_CREATE, "market": "CN", "as_of_date": future, "horizon": "short"}
            )

    def test_today_as_of_date_accepted(self):
        today = _shanghai_today().isoformat()
        req = CreateVerificationRequest.model_validate(
            {"symbol": FAKE_CREATE, "market": "CN", "as_of_date": today, "horizon": "short"}
        )
        assert req.as_of_date == today

    @pytest.mark.parametrize(
        "payload",
        [
            {"symbol": FAKE_CREATE, "market": "CN", "as_of_date": "2026-01-15", "horizon": "week"},
            {"symbol": FAKE_CREATE, "market": "JP", "as_of_date": "2026-01-15", "horizon": "short"},
            {"symbol": FAKE_CREATE, "market": "CN", "as_of_date": "2026/01/15", "horizon": "short"},
            {"symbol": "  ", "market": "CN", "as_of_date": "2026-01-15", "horizon": "short"},
            {
                "symbol": FAKE_CREATE,
                "market": "CN",
                "as_of_date": "2026-01-15",
                "horizon": "short",
                "parameters": {"horizon": "long"},
            },
        ],
    )
    def test_invalid_fields_rejected(self, payload):
        with pytest.raises(ValidationError):
            CreateVerificationRequest.model_validate(payload)

    def test_review_request_enums_and_factor_normalization(self):
        req = ReviewRequest.model_validate(
            {
                "verdict": "accurate",
                "reason": "  方向命中且触及目标价  ",
                "controllable_factors": ["数据缺失", "reasoning_bias", "数据缺失"],
                "uncontrollable_factors": [" 大盘系统性下跌 "],
            }
        )
        assert req.reason == "方向命中且触及目标价"
        assert req.controllable_factors == ["data_missing", "reasoning_bias"]
        assert req.uncontrollable_factors == ["大盘系统性下跌"]
        assert req.review_status == "reviewed"

        with pytest.raises(ValidationError):
            ReviewRequest.model_validate({"verdict": "great", "reason": "ok"})
        with pytest.raises(ValidationError):
            ReviewRequest.model_validate({"verdict": "accurate", "reason": "  "})
        with pytest.raises(ValidationError):
            ReviewRequest.model_validate(
                {"verdict": "accurate", "reason": "ok", "controllable_factors": ["不存在"]}
            )

    def test_extract_decision_parses_key_indicators_and_fallback(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "看多",
                    "model_confidence": 82,
                    "key_indicators": {"target_price": "12.5元", "stop_loss": "9.8"},
                    "analysis_summary": "短中期看多",
                }
            }
        )
        assert dec["signal"] == "Buy"
        assert dec["confidence"] == pytest.approx(82.0)
        assert dec["target_price"] == pytest.approx(12.5)
        assert dec["stop_loss"] == pytest.approx(9.8)
        assert dec["signal_source"] == "summary"

        dec2 = extract_decision({"structured_summary": {}, "decision": {"action": "观望", "confidence": 0.6}})
        assert dec2["signal"] == "Hold"
        assert dec2["confidence"] == pytest.approx(60.0)
        assert dec2["signal_source"] == "decision"

    @pytest.mark.parametrize(
        ("summary", "trader", "expected"),
        [
            ({"final_signal": "Buy", "model_confidence": 0.82}, {}, ("Buy", 0.82, "summary")),
            ({"final_signal": "Buy", "model_confidence": 1}, {}, ("Buy", 1, "summary")),
            ({"final_signal": "Hold", "model_confidence": 0}, {}, ("Hold", 0, "summary")),
            ({"final_signal": "Buy"}, {"action": "Sell", "confidence": 1}, ("Buy", None, "summary")),
            ({"final_signal": "Buy"}, {"action": "Buy", "confidence": 1}, ("Buy", None, "summary")),
            (
                {"final_signal": "Buy", "model_confidence": 35, "analysis_summary": "新闻数据获取失败，行情仍支持买入"},
                {"action": "Sell", "confidence": 1},
                ("Buy", 35, "summary"),
            ),
            ({"model_confidence": 35}, {"action": "Sell", "confidence": 1}, ("Sell", 100, "decision")),
            ({"model_confidence": 35}, {"action": "Sell"}, ("Sell", None, "decision")),
            ({"model_confidence": 35}, {"confidence": 1}, (None, None, None)),
            ({"summary_fallback": True}, {"confidence": 1}, (None, None, None)),
            (
                {"final_signal": "Hold", "model_confidence": 0, "analysis_summary": "系统错误：无法生成分析摘要"},
                {"action": "Buy", "confidence": 0.6},
                ("Buy", 60, "decision"),
            ),
        ],
    )
    def test_extract_confidence_follows_signal(self, summary, trader, expected):
        decision = extract_decision({"structured_summary": summary, "decision": trader})
        assert (decision["signal"], decision["confidence"], decision["signal_source"]) == expected

    def test_decision_placeholder_cannot_turn_summary_failure_into_a_prediction(self):
        for summary in ({}, {"final_signal": "Hold", "summary_fallback": True}):
            dec = extract_decision({
                "structured_summary": summary,
                "decision": {"action": "观望", "confidence": 0.5, "decision_fallback": True},
            })
            assert dec["signal"] is None
            assert dec["signal_source"] is None
            assert dec["confidence"] is None

    def test_extract_decision_keeps_partial_degraded_conclusion_and_filters_labels(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Buy",
                    "model_confidence": 80,
                    "key_indicators": {"target_price": "12.5", "stop_loss": "9.8"},
                    "analysis_summary": "部分输入失败但结论明确",
                    "degraded": True,
                    "degraded_inputs": ["技术分析报告", "", "  ", 123, None, " 技术分析报告 ", "情绪报告"],
                    "summary_fallback": False,
                },
                "decision": {"action": "Sell", "confidence": 0.2},
            }
        )
        assert dec["signal"] == "Buy"
        assert dec["confidence"] == pytest.approx(80.0)
        assert dec["target_price"] == pytest.approx(12.5)
        assert dec["stop_loss"] == pytest.approx(9.8)
        assert dec["signal_source"] == "summary"
        assert dec["degraded"] is True
        assert dec["degraded_inputs"] == ["技术分析报告", "情绪报告"]
        assert dec["summary_fallback"] is False

    def test_extract_decision_strictly_ignores_bad_integrity_types(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Buy",
                    "degraded": "true",
                    "degraded_inputs": "技术分析报告",
                    "summary_fallback": 1,
                }
            }
        )
        assert dec["signal"] == "Buy"
        assert dec["degraded"] is False
        assert dec["degraded_inputs"] == []
        assert dec["summary_fallback"] is False

        dec_bad_list = extract_decision(
            {
                "structured_summary": {
                    "degraded": True,
                    "degraded_inputs": {"市场报告": True},
                    "summary_fallback": None,
                }
            }
        )
        assert dec_bad_list["degraded"] is True
        assert dec_bad_list["degraded_inputs"] == []
        assert dec_bad_list["summary_fallback"] is False

    def test_extract_decision_summary_fallback_ignores_placeholder_and_uses_real_decision(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Hold",
                    "model_confidence": 0,
                    "key_indicators": {"target_price": "11.1", "stop_loss": "9.1"},
                    "analysis_summary": "系统错误：无法生成分析摘要",
                    "degraded": True,
                    "degraded_inputs": ["市场报告"],
                    "summary_fallback": True,
                },
                "decision": {"action": "Sell", "confidence": 0.75, "target_price": "10.5"},
            }
        )
        assert dec["signal"] == "Sell"
        assert dec["confidence"] == pytest.approx(75.0)
        assert dec["signal_source"] == "decision"
        assert dec["target_price"] is None
        assert dec["stop_loss"] is None
        assert dec["key_indicators"] == {}
        assert dec["summary"] == ""
        assert dec["summary_fallback"] is True
        assert dec["degraded"] is True
        assert dec["degraded_inputs"] == ["市场报告"]

        dec_no_signal = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Hold",
                    "model_confidence": 0,
                    "key_indicators": {"target_price": "11.1"},
                    "analysis_summary": "系统错误：无法生成分析摘要",
                    "degraded": True,
                    "summary_fallback": True,
                },
                "decision": {},
            }
        )
        assert dec_no_signal["signal"] is None
        assert dec_no_signal["confidence"] is None
        assert dec_no_signal["target_price"] is None
        assert dec_no_signal["stop_loss"] is None
        assert dec_no_signal["signal_source"] is None


# ── 创建与状态流转 ──────────────────────────────────────────────────────


class TestCreateAndLifecycle:
    async def test_create_links_isolated_analysis_and_runs_to_analyzed(self, real_mongo_db):
        db = real_mongo_db
        runner, calls = _make_runner(
            {
                "signal": "Buy",
                "confidence": 80.0,
                "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
                "summary": "时点隔离分析摘要",
            }
        )
        svc = VerificationService(analysis_runner=runner)
        req = CreateVerificationRequest.model_validate(
            {
                "symbol": FAKE_CREATE,
                "market": "CN",
                "as_of_date": "2026-01-15",
                "horizon": "short",
                "parameters": {
                    "workflow_slug": "default-4stage",
                    "stage_overrides": {"stage2": {"rounds": 1}},
                    "range_mode": "return_band",
                    "return_band_pct": 6.0,
                },
            }
        )
        task = await svc.create_task(req, "user-v1")
        task_id = task["task_id"]
        assert task["status"] == "pending"
        assert task["channel"] == "backtest"
        assert task["horizon_days"] == 7
        assert task["analysis_task_id"]
        assert task["parameters"]["selected_nodes"] == [
            "market-analyst",
            "financial-news-analyst",
            "china-market-analyst",
            "social-media-analyst",
            "short-term-capital-analyst",
        ]
        assert task["parameters"]["prefetch_data"] is False

        # 分析任务已落库且参数带 analysis_date / horizon / prefetch_data=False
        analysis_doc = await db["analysis_tasks"].find_one({"task_id": task["analysis_task_id"]})
        assert analysis_doc is not None
        ad = analysis_doc["parameters"]["analysis_date"]
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        assert ad_str == "2026-01-15"
        assert analysis_doc["parameters"]["horizon"] == "short"
        assert analysis_doc["parameters"]["prefetch_data"] is False
        assert analysis_doc["parameters"]["historical_mode"] is True
        assert analysis_doc["user_id"] == "user-v1"

        # 执行中状态：验证任务=running、关联分析任务=processing
        observed = {}

        async def observer(request, analysis_task_id, user_id):
            vdoc = await db["verification_tasks"].find_one({"task_id": task_id})
            adoc = await db["analysis_tasks"].find_one({"task_id": analysis_task_id})
            observed["vtask"] = vdoc["status"]
            observed["atask"] = adoc["status"]

        runner2, calls2 = _make_runner(
            {"signal": "Buy", "confidence": 80.0, "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"}, "summary": "时点隔离分析摘要"},
            observer=observer,
        )
        svc2 = VerificationService(analysis_runner=runner2)
        out = await svc2.run_analysis_task(task_id)
        assert observed == {"vtask": "running", "atask": "processing"}
        assert out["status"] == "analyzed"
        assert len(calls2) == 1
        captured = calls2[0]["request"]
        assert captured.get_symbol() == FAKE_CREATE
        assert captured.workflow_slug == "default-4stage"
        assert captured.parameters.analysis_date.strftime("%Y-%m-%d") == "2026-01-15"
        assert captured.parameters.horizon == "short"
        assert captured.parameters.prefetch_data is False
        assert captured.parameters.historical_mode is True
        assert captured.parameters.market_type == "A股"
        assert captured.parameters.stage_overrides == {"stage2": {"rounds": 1}}
        assert captured.parameters.selected_nodes == task["parameters"]["selected_nodes"]

        assert out["decision"]["signal"] == "Buy"
        assert out["decision"]["confidence"] == pytest.approx(80.0)
        assert out["decision"]["target_price"] == pytest.approx(10.7)
        assert out["decision"]["stop_loss"] == pytest.approx(9.8)
        assert out["decision"]["summary"] == "时点隔离分析摘要"
        assert out["data_cutoff"] == "2026-01-15"
        assert out["report_id"]

        report = await db["analysis_reports"].find_one({"task_id": task["analysis_task_id"]})
        assert report is not None
        assert report["analysis_date"] == "2026-01-15"
        assert report["structured_summary"]["final_signal"] == "Buy"
        analysis_after = await db["analysis_tasks"].find_one({"task_id": task["analysis_task_id"]})
        assert analysis_after["status"] == "completed"

        # 同步写入 decision_settlements(channel=backtest) 待结算记录
        settle = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle is not None
        assert settle["status"] == "pending"
        assert settle["signal"] == "Buy"
        assert settle["stated_confidence"] == pytest.approx(80.0)
        assert settle["decision_date"] == "2026-01-15"

        # 幂等：已 analyzed 再调用不重复执行
        again = await svc2.run_analysis_task(task_id)
        assert again["status"] == "analyzed"
        assert len(calls2) == 1

    async def test_runner_failure_marks_verification_and_analysis_failed(self, real_mongo_db):
        db = real_mongo_db
        runner, _ = _make_runner({}, fail=RuntimeError("LLM 连接超时"))
        svc = VerificationService(analysis_runner=runner)
        task = await svc.create_task(
            CreateVerificationRequest.model_validate(
                {"symbol": FAKE_FAIL, "market": "CN", "as_of_date": "2026-01-15", "horizon": "short"}
            ),
            "user-v1",
        )
        out = await svc.run_analysis_task(task["task_id"])
        assert out["status"] == "failed"
        assert "LLM 连接超时" in out["error"]
        adoc = await db["analysis_tasks"].find_one({"task_id": task["analysis_task_id"]})
        assert adoc["status"] == "failed"
        assert "LLM 连接超时" in adoc["last_error"]


# ── 对照与初步评分 ──────────────────────────────────────────────────────


class TestScore:
    async def test_score_known_sample_matches_manual_calculation(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        after = trade_days[-14:]
        seeded = await _seed_known_window(db, FAKE_SCORE, after)

        # 区间内事件（公告/新闻、除权）与区间外噪声
        await db[get_collection_name("corporate_actions", "CN")].insert_one(
            {
                "symbol": FAKE_SCORE,
                "ex_date": seeded["entry_day"],
                "announce_date": as_of,
                "action_type": "cash_dividend",
                "amount": 0.1,
                "currency": "CNY",
            }
        )
        await db[get_collection_name("corporate_actions", "CN")].insert_one(
            {
                "symbol": FAKE_SCORE,
                "ex_date": after[10],
                "announce_date": as_of,
                "action_type": "stock_split",
            }
        )
        await db[get_collection_name("news", "CN")].insert_many(
            [
                {
                    "symbol": FAKE_SCORE,
                    "title": "区间内利好公告",
                    "content": "正文",
                    "summary": "摘要",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": f"{after[1]} 09:30:00",
                    "type": "announcement",
                    "source": "测试源",
                },
                {
                    "symbol": FAKE_SCORE,
                    "title": "出场后未来消息",
                    "content": "不应进入事件摘要",
                    "summary": "未来",
                    "content_hash": f"h-{uuid.uuid4().hex}",
                    "publish_time": f"{after[9]} 09:30:00",
                    "type": "news",
                    "source": "测试源",
                },
            ]
        )
        # 出场日之后的大跌行情不应影响对照
        await _seed_quote(db, FAKE_SCORE, after[7], 1.0, 1.0, 1.0, 1.0, 10.8)

        runner, _ = _make_runner(
            {
                "signal": "Buy",
                "confidence": 80.0,
                "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
            }
        )
        svc = VerificationService(analysis_runner=runner)
        task, analyzed = await _create_and_analyze(
            svc, symbol=FAKE_SCORE, as_of_date=as_of, horizon="short",
            params={"range_mode": "target_based"},
        )
        assert analyzed["status"] == "analyzed"

        res = await svc.score_task(task["task_id"])
        assert res["scored"] is True
        assert res["task_status"] == "scored"
        out = res["task"]
        assert out["status"] == "scored"
        outcome = out["outcome"]
        assert outcome["settlement_status"] == "settled"
        assert outcome["entry_date"] == seeded["entry_day"]
        assert outcome["entry_price"] == pytest.approx(10.0)
        assert outcome["exit_date"] == seeded["exit_day"]
        assert outcome["exit_price"] == pytest.approx(10.8)
        assert outcome["return_pct"] == pytest.approx(8.0)
        assert outcome["actual_direction"] == "up"
        assert outcome["benchmark_symbol"] == INDEX_HS300
        assert outcome["benchmark_return_pct"] == pytest.approx(1.0)
        assert outcome["alpha_pct"] == pytest.approx(7.0)
        # 峰 10.20 → 谷 10.05：(10.05-10.20)/10.20*100 = -1.47
        assert outcome["max_drawdown_pct"] == pytest.approx(-1.47)

        prelim = out["prelim_score"]
        assert prelim["direction_hit"] is True
        assert prelim["direction_hit_vs_benchmark"] is True
        assert prelim["range_hit"] is True
        assert prelim["confidence_calibrated"] is True
        assert prelim["confidence"] == pytest.approx(80.0)
        assert prelim["range_mode"] == "target_based"

        event_titles = {e["title"] for e in outcome["events"]}
        assert "区间内利好公告" in event_titles
        assert "出场后未来消息" not in event_titles
        assert any(e["type"] == "corporate_action" for e in outcome["events"])
        assert not any(e.get("action_type") == "stock_split" for e in outcome["events"])

        # 同步的 backtest 结算记录已结算且与验证结果一致
        settle = await db["decision_settlements"].find_one(
            {"task_id": task["task_id"], "channel": "backtest"}
        )
        assert settle["status"] == "settled"
        assert settle["return_pct"] == pytest.approx(8.0)
        assert settle["alpha_pct"] == pytest.approx(7.0)
        assert settle["direction_hit"] is True
        assert settle["benchmark_symbol"] == INDEX_HS300

    def test_build_window_quotes_filters_invalid_rows_and_sorts(self):
        rows = [
            {"trade_date": "2026-06-05", "open": 12.0, "high": 12.5, "low": 11.5, "close": 12.2},
            {"trade_date": "2026-06-02", "open": 10.0, "high": 10.5, "low": 9.5, "close": 10.2},
            {"trade_date": "2026-06-03", "open": 10.1, "high": 10.4, "low": 9.9, "close": 10.3},
            {"trade_date": "2026-06-03", "open": 1.0, "high": 1.5, "low": 0.5, "close": 1.2},  # 重复日
            {"trade_date": "2026-06-01", "open": 9.0, "high": 9.5, "low": 8.5, "close": 9.2},  # 区间外
            {"trade_date": "2026-06-08", "open": 9.0, "high": 9.5, "low": 8.5, "close": 9.2},  # 区间外
            {"trade_date": "2026-02-30", "open": 9.0, "high": 9.5, "low": 8.5, "close": 9.2},  # 非法日
            {"trade_date": "2026-6-4", "open": 9.0, "high": 9.5, "low": 8.5, "close": 9.2},  # 非法格式
            {"trade_date": "2026-06-04", "open": None, "high": 9.5, "low": 8.5, "close": 9.2},
            {"trade_date": "2026-06-04", "open": 9.0, "high": float("inf"), "low": 8.5, "close": 9.2},
            {"trade_date": "2026-06-04", "open": 9.0, "high": 9.5, "low": float("nan"), "close": 9.2},
            {"trade_date": "2026-06-04", "open": 0.0, "high": 9.5, "low": -1.0, "close": 9.2},
            {"trade_date": "2026-06-04", "open": 9.0, "high": 8.5, "low": 9.5, "close": 9.2},
            {"trade_date": "2026-06-04", "open": 9.0, "high": 9.5, "low": 8.5, "close": 9.8},
            "not-a-dict",
        ]
        out = _build_window_quotes(rows, "2026-06-02", "2026-06-05")
        assert [q["trade_date"] for q in out] == ["2026-06-02", "2026-06-03", "2026-06-05"]
        assert out[0] == {
            "trade_date": "2026-06-02",
            "open": 10.0,
            "high": 10.5,
            "low": 9.5,
            "close": 10.2,
        }

    async def test_score_writes_filtered_window_quotes_and_list_omits_them(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        as_of = trade_days[-15]
        after = trade_days[-14:]
        seeded = await _seed_known_window(db, FAKE_SCORE, after)
        entry_day, exit_day = seeded["entry_day"], seeded["exit_day"]
        held = after[:7]
        gap_days = []
        cur = date.fromisoformat(entry_day) + timedelta(days=1)
        end = date.fromisoformat(exit_day)
        while cur < end:
            iso = cur.isoformat()
            if iso not in held:
                gap_days.append(iso)
            cur += timedelta(days=1)
        assert gap_days, "持有期内应存在非交易日用于种入坏行"
        # 区间内坏行（非正/NaN/高低界错误）应被过滤，且不得阻塞评分
        await _seed_quote(db, FAKE_SCORE, gap_days[0], 0.0, -1.0, -1.0, float("nan"), 10.0)
        # 区间外行情不进入快照
        await _seed_quote(db, FAKE_SCORE, after[7], 5.0, 5.1, 4.9, 5.0, 4.9)

        runner, _ = _make_runner(
            {"signal": "Buy", "confidence": 80.0, "key_indicators": {"target_price": "10.7"}}
        )
        svc = VerificationService(analysis_runner=runner)
        task, _ = await _create_and_analyze(
            svc,
            symbol=FAKE_SCORE,
            as_of_date=as_of,
            horizon="short",
            params={"range_mode": "target_based"},
        )
        res = await svc.score_task(task["task_id"])
        assert res["scored"] is True
        outcome = res["task"]["outcome"]
        assert outcome["settlement_status"] == "settled"
        quotes = outcome["window_quotes"]
        assert [q["trade_date"] for q in quotes] == held
        assert all(
            set(q.keys()) == {"trade_date", "open", "high", "low", "close"} for q in quotes
        )
        assert quotes[0]["open"] == pytest.approx(10.0)
        assert quotes[0]["close"] == pytest.approx(10.10)
        assert quotes[-1]["close"] == pytest.approx(10.80)

        detail = await svc.get_task(task["task_id"])
        assert detail["outcome"]["window_quotes"] == quotes
        listing = await svc.list_tasks(symbol=FAKE_SCORE, user_id="user-v1")
        assert listing.total == 1
        assert not listing.items[0].outcome.window_quotes

    async def test_range_mode_return_band_and_target_missing_excluded(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        after = trade_days[-14:]
        await _seed_known_window(db, FAKE_BAND, after)
        await _seed_known_window(db, FAKE_TARGET_MISSING, after)

        svc_band = VerificationService(
            analysis_runner=_make_runner({"signal": "Buy", "confidence": 70.0, "key_indicators": {}})[0]
        )
        task_band, _ = await _create_and_analyze(
            svc_band, symbol=FAKE_BAND, as_of_date=as_of, horizon="short",
            params={"range_mode": "return_band", "return_band_pct": 5.0},
        )
        res_band = await svc_band.score_task(task_band["task_id"])
        assert res_band["task"]["prelim_score"]["range_hit"] is False  # 8% 超出 ±5%

        svc_target = VerificationService(
            analysis_runner=_make_runner({"signal": "Buy", "confidence": 70.0, "key_indicators": {}})[0]
        )
        task_target, _ = await _create_and_analyze(
            svc_target, symbol=FAKE_TARGET_MISSING, as_of_date=as_of, horizon="short",
            params={"range_mode": "target_based"},
        )
        res_target = await svc_target.score_task(task_target["task_id"])
        assert res_target["task"]["prelim_score"]["range_hit"] is None
        # 缺目标价样本不参与区间命中分母
        stats = await svc_target.get_statistics(symbol=FAKE_TARGET_MISSING)
        assert stats.range_n == 0
        assert stats.range_hit_rate is None
        assert stats.hit_n == 1
        assert stats.hit_rate == 1.0

    async def test_not_due_returns_explicit_pending_without_settling(self, real_mongo_db, trade_days):
        svc = VerificationService(
            analysis_runner=_make_runner({"signal": "Buy", "confidence": 75.0, "key_indicators": {}})[0]
        )
        as_of = trade_days[-1]
        if date.fromisoformat(as_of) > date.today():
            as_of = date.today().isoformat()
        task, analyzed = await _create_and_analyze(svc, symbol=FAKE_NOT_DUE, as_of_date=as_of)
        assert analyzed["status"] == "analyzed"
        res = await svc.score_task(task["task_id"])
        assert res["scored"] is False
        assert res["reason"] == "not_due"
        assert res["task_status"] == "analyzed"
        assert "days_remaining" in res
        assert res["task"]["outcome"] is None
        assert res["task"]["prelim_score"] is None
        doc = await real_mongo_db["verification_tasks"].find_one({"task_id": task["task_id"]})
        assert doc["status"] == "analyzed"
        settle = await real_mongo_db["decision_settlements"].find_one(
            {"task_id": task["task_id"], "channel": "backtest"}
        )
        assert settle["status"] == "pending"

    async def test_score_before_analyzed_rejected(self, real_mongo_db):
        svc = VerificationService(analysis_runner=_make_runner({"signal": "Buy"})[0])
        task = await svc.create_task(
            CreateVerificationRequest.model_validate(
                {"symbol": FAKE_NOT_DUE, "market": "CN", "as_of_date": "2026-01-15", "horizon": "short"}
            ),
            "u",
        )
        with pytest.raises(VerificationStateError) as exc:
            await svc.score_task(task["task_id"])
        assert task["task_id"] in str(exc.value)
        assert "pending" in str(exc.value)

    async def test_unfillable_limit_up_scored_without_direction_judgement(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        after = trade_days[-14:]
        # 一字涨停：主板 +10%，昨收 10 → 11，全天 high==low==open==close
        await _seed_quote(db, FAKE_LIMIT, after[0], 11.0, 11.0, 11.0, 11.0, 10.0)
        svc = VerificationService(
            analysis_runner=_make_runner({"signal": "Buy", "confidence": 85.0, "key_indicators": {}})[0]
        )
        task, _ = await _create_and_analyze(svc, symbol=FAKE_LIMIT, as_of_date=as_of)
        res = await svc.score_task(task["task_id"])
        assert res["scored"] is True
        outcome = res["task"]["outcome"]
        assert outcome["settlement_status"] == "unfillable"
        assert outcome["failure_reason"] == "一字涨停无法买入"
        assert outcome.get("window_quotes") is None
        assert outcome["entry_date"] == after[0]
        assert res["task"]["prelim_score"]["direction_hit"] is None
        settle = await db["decision_settlements"].find_one(
            {"task_id": task["task_id"], "channel": "backtest"}
        )
        assert settle["status"] == "unfillable"
        assert settle["error_type"] == "unfillable"

    async def test_partial_input_degradation_keeps_signal_and_allows_scoring(self, real_mongo_db, trade_days):
        db = real_mongo_db
        as_of = trade_days[-15]
        await _seed_known_window(db, FAKE_SCORE, trade_days[-14:])
        decision = extract_decision({
            "structured_summary": {
                "final_signal": "Buy", "model_confidence": 80.0,
                "key_indicators": {"target_price": 10.7, "stop_loss": 9.8},
                "degraded": True, "degraded_inputs": [" 技术分析报告 ", "情绪报告", "情绪报告"],
                "summary_fallback": False,
            }
        })
        task_id = await _insert_task(
            db, symbol=FAKE_SCORE, status="analyzed", as_of_date=as_of, decision=decision,
            prelim_score=None, outcome=None, data_cutoff=as_of,
        )
        svc = VerificationService()
        stored = (await svc.get_task(task_id))["decision"]
        assert stored["confidence"] == pytest.approx(80.0)
        assert stored["target_price"] == pytest.approx(10.7)
        assert stored["stop_loss"] == pytest.approx(9.8)
        assert stored["degraded"] is True
        assert stored["degraded_inputs"] == ["技术分析报告", "情绪报告"]
        assert stored["summary_fallback"] is False
        res = await svc.score_task(task_id)
        assert res["scored"] is True
        assert res["task"]["prelim_score"]["direction_hit"] is True
        assert res["task"]["prelim_score"]["range_hit"] is True
        settle = await db["decision_settlements"].find_one({"task_id": task_id, "channel": "backtest"})
        assert settle["signal"] == "Buy"
        assert settle["status"] == "settled"

    @pytest.mark.parametrize("direction", [None, "Buy"])
    async def test_only_a_real_decision_can_replace_a_fallback_summary(self, real_mongo_db, trade_days, direction):
        db = real_mongo_db
        await _seed_known_window(db, FAKE_SCORE, trade_days[-14:])
        decision = extract_decision({
            "structured_summary": {
                "final_signal": "Hold", "model_confidence": 0,
                "key_indicators": {"target_price": 9.5, "stop_loss": 9.2},
                "summary_fallback": True, "degraded": True, "degraded_inputs": ["市场报告"],
            },
            "decision": {"action": direction, "confidence": 65} if direction else {},
        })
        task_id = await _insert_task(
            db, symbol=FAKE_SCORE, status="analyzed", as_of_date=trade_days[-15],
            decision=decision, prelim_score=None, outcome=None, data_cutoff=trade_days[-15],
        )
        svc = VerificationService()
        stored = (await svc.get_task(task_id))["decision"]
        assert stored["summary_fallback"] is True and stored["degraded"] is True
        assert stored["degraded_inputs"] == ["市场报告"]
        assert stored["target_price"] is None and stored["stop_loss"] is None
        assert stored["signal"] == direction
        assert stored["signal_source"] == ("decision" if direction else None)
        assert stored["confidence"] == (65.0 if direction else None)
        res = await svc.score_task(task_id)
        settle = await db["decision_settlements"].find_one({"task_id": task_id, "channel": "backtest"})
        if not direction:
            assert not res["scored"] and res["reason"] == "no_signal"
            assert res["task"]["status"] == "analyzed"
            assert res["task"]["prelim_score"] is None and settle is None
        else:
            assert res["scored"] and res["task"]["prelim_score"]["direction_hit"] is True
            assert settle["signal"] == direction and settle["status"] == "settled"


# ── 人工审核 ────────────────────────────────────────────────────────────


async def _insert_task(db, *, symbol, status="scored", user_id="user-review", **overrides):
    task_id = _task_uid()
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    doc = {
        "task_id": task_id,
        "user_id": user_id,
        "symbol": symbol,
        "market": "CN",
        "as_of_date": "2026-06-01",
        "horizon": "short",
        "horizon_days": 7,
        "parameters": {"range_mode": "target_based", "return_band_pct": 5.0},
        "status": status,
        "analysis_task_id": None,
        "report_id": None,
        "decision": {"signal": "Buy", "confidence": 80.0},
        "data_cutoff": "2026-06-01",
        "outcome": {"settlement_status": "settled", "return_pct": 6.0},
        "prelim_score": {"direction_hit": True},
        "review": {
            "verdict": None,
            "reason": "",
            "controllable_factors": [],
            "uncontrollable_factors": [],
            "review_status": "pending",
            "reviewer": None,
            "reviewed_at": None,
        },
        "channel": "backtest",
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    doc.update(overrides)
    await db["verification_tasks"].insert_one(doc)
    return task_id


class TestReview:
    async def test_workflow_review_pins_displayed_score_and_refuses_stale_version(self, real_mongo_db):
        from app.services.workflow_service_nodes import (
            verification_review_handler,
            verification_score_handler,
        )

        task_id = await _insert_task(real_mongo_db, symbol=FAKE_REVIEW)
        service = VerificationService()
        displayed = await service.get_task(task_id)
        params = {
            "task_id": task_id,
            "owner_id": "user-review",
            "reviewer": "test-reviewer",
            "expected_task_updated_at": displayed["updated_at"],
            "review": {"verdict": "partial", "reason": "方向符合，区间未验证"},
        }
        request = {"params": params}
        score = (await verification_score_handler(request))["data"]
        assert score["scored"] is False and score["reason"] == "previewed_score"
        current = await service.get_task(task_id)
        assert current["updated_at"] == displayed["updated_at"]
        assert current["outcome"] == displayed["outcome"]
        saved = (await verification_review_handler(request))["data"]
        assert saved["review"]["review_status"] == "pending"
        assert saved["status"] == "scored"
        confirmed = await service.confirm_review(task_id, reviewer="approver")
        assert confirmed["status"] == "reviewed"
        assert confirmed["review"]["reviewer"] == "test-reviewer"
        for handler in (verification_score_handler, verification_review_handler):
            with pytest.raises(VerificationStateError):
                await handler(request)
        assert (await service.get_task(task_id))["review"] == confirmed["review"]

    async def test_review_submit_update_and_status_transitions(self, real_mongo_db):
        db = real_mongo_db
        task_id = await _insert_task(db, symbol=FAKE_REVIEW)
        svc = VerificationService()

        out = await svc.review_task(
            task_id,
            {
                "verdict": "accurate",
                "reason": "方向与目标价均命中",
                "controllable_factors": ["推理偏差"],
                "uncontrollable_factors": ["大盘波动"],
            },
            reviewer="alice",
        )
        assert out["status"] == "reviewed"
        assert out["review"]["verdict"] == "accurate"
        assert out["review"]["reason"] == "方向与目标价均命中"
        assert out["review"]["controllable_factors"] == ["reasoning_bias"]
        assert out["review"]["uncontrollable_factors"] == ["大盘波动"]
        assert out["review"]["review_status"] == "reviewed"
        assert out["review"]["reviewer"] == "alice"
        assert out["review"]["reviewed_at"]

        # 重新提交为 pending（复核待定）
        out2 = await svc.review_task(
            task_id,
            ReviewRequest.model_validate(
                {
                    "verdict": "partial",
                    "reason": "部分准确，需要复核",
                    "controllable_factors": ["数据缺失", "信息滞后"],
                    "review_status": "pending",
                }
            ),
            reviewer="bob",
        )
        assert out2["status"] == "scored"
        assert out2["review"]["verdict"] == "partial"
        assert out2["review"]["controllable_factors"] == ["data_missing", "info_lag"]
        assert out2["review"]["review_status"] == "pending"
        assert out2["review"]["reviewed_at"] is None
        assert out2["review"]["reviewer"] == "bob"

        # 复核确认：pending → reviewed
        out3 = await svc.confirm_review(task_id, reviewer="carol")
        assert out3["status"] == "reviewed"
        assert out3["review"]["review_status"] == "reviewed"
        assert out3["review"]["reviewed_at"]
        assert out3["review"]["verdict"] == "partial"

        doc = await db["verification_tasks"].find_one({"task_id": task_id})
        assert doc["status"] == "reviewed"
        assert doc["review"]["review_status"] == "reviewed"

    async def test_review_validation_errors(self, real_mongo_db):
        db = real_mongo_db
        task_id = await _insert_task(db, symbol=FAKE_REVIEW)
        svc = VerificationService()

        with pytest.raises(VerificationValidationError) as exc:
            await svc.review_task(task_id, {"verdict": "great", "reason": "ok"}, reviewer="a")
        assert task_id in str(exc.value)

        with pytest.raises(VerificationValidationError):
            await svc.review_task(
                task_id,
                {"verdict": "accurate", "reason": "ok", "controllable_factors": ["非法因素"]},
                reviewer="a",
            )
        with pytest.raises(VerificationValidationError):
            await svc.review_task(task_id, {"verdict": "accurate", "reason": "   "}, reviewer="a")

    async def test_review_requires_scored_and_confirm_requires_content(self, real_mongo_db):
        db = real_mongo_db
        task_id = await _insert_task(db, symbol=FAKE_REVIEW, status="analyzed")
        svc = VerificationService()
        with pytest.raises(VerificationStateError) as exc:
            await svc.review_task(task_id, {"verdict": "accurate", "reason": "ok"}, reviewer="a")
        assert task_id in str(exc.value)
        assert "analyzed" in str(exc.value)

        scored_id = await _insert_task(db, symbol=FAKE_REVIEW, status="scored")
        with pytest.raises(VerificationStateError) as exc2:
            await svc.confirm_review(scored_id, reviewer="a")
        assert "尚未提交审核内容" in str(exc2.value)

    async def test_not_found_and_ownership(self, real_mongo_db):
        db = real_mongo_db
        svc = VerificationService()
        with pytest.raises(VerificationNotFoundError):
            await svc.get_task("no-such-verification-task")

        task_id = await _insert_task(db, symbol=FAKE_REVIEW, user_id="owner-a")
        with pytest.raises(VerificationPermissionError):
            await svc.get_task(task_id, owner_id="owner-b")
        with pytest.raises(VerificationPermissionError):
            await svc.review_task(
                task_id, {"verdict": "accurate", "reason": "ok"}, reviewer="x", owner_id="owner-b"
            )


class TestScoreReviewEvidence:
    async def test_score_skips_pending_human_review_and_preserves_snapshot(self, real_mongo_db):
        db = real_mongo_db
        outcome = {
            "settlement_status": "settled",
            "return_pct": 12.34,
            "window_quotes": [
                {
                    "trade_date": "2026-06-02",
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.9,
                    "close": 10.4,
                }
            ],
        }
        review = {
            "verdict": "partial",
            "reason": "人工已填待复核",
            "controllable_factors": ["data_missing"],
            "uncontrollable_factors": ["大盘波动"],
            "review_status": "pending",
            "reviewer": "alice",
            "reviewed_at": None,
        }
        task_id = await _insert_task(
            db,
            symbol=FAKE_REVIEW,
            status="scored",
            user_id="owner-score",
            outcome=outcome,
            prelim_score={"direction_hit": True, "confidence": 80.0},
            review=review,
            scored_at=datetime(2026, 6, 10, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        await db["decision_settlements"].insert_one(
            {
                "task_id": task_id,
                "channel": "backtest",
                "status": "settled",
                "return_pct": 12.34,
                "marker": "keep",
            }
        )
        before = await db["verification_tasks"].find_one({"task_id": task_id})
        settle_before = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )

        res = await VerificationService().score_task(task_id, owner_id="owner-score")
        assert res["scored"] is False
        assert res["reason"] == "already_reviewed"
        assert res["task_status"] == "scored"
        assert res["task"]["outcome"]["window_quotes"] == outcome["window_quotes"]
        after = await db["verification_tasks"].find_one({"task_id": task_id})
        assert after["status"] == before["status"] == "scored"
        assert after["outcome"] == before["outcome"]
        assert after["prelim_score"] == before["prelim_score"]
        assert after["scored_at"] == before["scored_at"]
        assert after["review"] == before["review"]
        settle_after = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle_after == settle_before

    async def test_score_skips_confirmed_review_and_preserves_snapshot(self, real_mongo_db):
        db = real_mongo_db
        outcome = {
            "settlement_status": "settled",
            "return_pct": 12.34,
            "window_quotes": [
                {
                    "trade_date": "2026-06-02",
                    "open": 10.0,
                    "high": 10.5,
                    "low": 9.9,
                    "close": 10.4,
                }
            ],
        }
        review = {
            "verdict": "accurate",
            "reason": "已确认",
            "controllable_factors": ["data_missing"],
            "uncontrollable_factors": ["大盘波动"],
            "review_status": "reviewed",
            "reviewer": "alice",
            "reviewed_at": "2026-06-11T10:00:00+08:00",
        }
        task_id = await _insert_task(
            db,
            symbol=FAKE_REVIEW,
            status="reviewed",
            user_id="owner-score",
            outcome=outcome,
            prelim_score={"direction_hit": True, "confidence": 80.0},
            review=review,
            scored_at=datetime(2026, 6, 10, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        )
        await db["decision_settlements"].insert_one(
            {
                "task_id": task_id,
                "channel": "backtest",
                "status": "settled",
                "return_pct": 12.34,
                "marker": "keep",
            }
        )
        before = await db["verification_tasks"].find_one({"task_id": task_id})
        settle_before = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )

        res = await VerificationService().score_task(task_id, owner_id="owner-score")
        assert res["scored"] is False
        assert res["task_status"] == "reviewed"
        assert res["task"]["review"]["reviewed_at"] == review["reviewed_at"]
        assert res["task"]["outcome"]["window_quotes"] == outcome["window_quotes"]
        after = await db["verification_tasks"].find_one({"task_id": task_id})
        assert after["status"] == before["status"] == "reviewed"
        assert after["outcome"] == before["outcome"]
        assert after["scored_at"] == before["scored_at"]
        assert after["review"] == before["review"]
        settle_after = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle_after == settle_before

    async def test_score_allows_retry_when_scored_without_human_judgment(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        as_of = trade_days[-15]
        await _seed_known_window(db, FAKE_SCORE, trade_days[-14:])
        task_id = await _insert_task(
            db,
            symbol=FAKE_SCORE,
            status="scored",
            user_id="owner-score",
            as_of_date=as_of,
            decision={"signal": "Buy", "confidence": 80.0},
            outcome={"settlement_status": "settled", "return_pct": 1.0},
        )

        res = await VerificationService().score_task(task_id, owner_id="owner-score")
        assert res["scored"] is True
        assert res["task_status"] == "scored"
        assert res["task"]["outcome"]["return_pct"] == pytest.approx(8.0)
        doc = await db["verification_tasks"].find_one({"task_id": task_id})
        assert doc["status"] == "scored"
        assert doc["outcome"]["return_pct"] == pytest.approx(8.0)
        assert doc.get("scored_at") is not None
        settle = await db["decision_settlements"].find_one(
            {"task_id": task_id, "channel": "backtest"}
        )
        assert settle["status"] == "settled"
        assert settle["return_pct"] == pytest.approx(8.0)

    async def test_confirm_review_idempotent_preserves_time_and_reviewer(self, real_mongo_db):
        db = real_mongo_db
        svc = VerificationService()
        task_id = await _insert_task(db, symbol=FAKE_REVIEW)
        await svc.review_task(
            task_id,
            {
                "verdict": "partial",
                "reason": "待复核",
                "controllable_factors": ["信息滞后"],
                "review_status": "pending",
            },
            reviewer="alice",
        )
        first, parallel = await asyncio.gather(
            svc.confirm_review(task_id, reviewer="bob"),
            svc.confirm_review(task_id, reviewer="dave"),
        )
        assert parallel["review"] == first["review"]
        assert first["status"] == "reviewed"
        assert first["review"]["reviewer"] == "alice"
        assert first["review"]["reviewed_at"]
        before = await db["verification_tasks"].find_one({"task_id": task_id})
        assert before["review"]["reviewed_at"] == first["review"]["reviewed_at"]

        again = await svc.confirm_review(task_id, reviewer="carol")
        after = await db["verification_tasks"].find_one({"task_id": task_id})
        assert again["status"] == "reviewed"
        assert again["review"]["review_status"] == "reviewed"
        assert again["review"]["reviewer"] == "alice"
        assert again["review"]["reviewed_at"] == before["review"]["reviewed_at"]
        assert after["review"] == before["review"]
        assert after["updated_at"] == before["updated_at"]

        explicit_id = await _insert_task(db, symbol=FAKE_REVIEW)
        await svc.review_task(
            explicit_id,
            {"verdict": "accurate", "reason": "旧版显式审核"},
            reviewer="legacy",
        )
        explicit_before = await db["verification_tasks"].find_one({"task_id": explicit_id})
        explicit_again = await svc.confirm_review(explicit_id, reviewer="new-reviewer")
        explicit_after = await db["verification_tasks"].find_one({"task_id": explicit_id})
        assert explicit_again["status"] == "reviewed"
        assert explicit_after["review"] == explicit_before["review"]
        assert explicit_after["review"]["reviewer"] == "legacy"
        assert explicit_after["updated_at"] == explicit_before["updated_at"]


# ── 统计聚合 ────────────────────────────────────────────────────────────


class TestStatistics:
    async def test_historical_confidence_and_explicit_fallback(self, real_mongo_db):
        """旧评分可仅在决策中存百分制分数，只有独立决策可以替代占位摘要。"""
        db = real_mongo_db
        service = VerificationService()
        owner = _task_uid()
        await _insert_task(db, symbol=FAKE_STATS, user_id=owner, decision={"signal": "Buy", "confidence": 1})
        independent = await _insert_task(
            db, symbol=FAKE_STATS, user_id=owner,
            decision={"signal": "Sell", "confidence": 0, "summary_fallback": True, "signal_source": "decision"},
            prelim_score={"direction_hit": False, "confidence": 0},
        )
        placeholder = await _insert_task(
            db, symbol=FAKE_STATS, user_id=owner,
            decision={"signal": "Buy", "confidence": 0, "summary_fallback": True, "signal_source": "summary"},
            prelim_score={"direction_hit": True, "confidence": 0, "confidence_calibrated": False},
            outcome={"settlement_status": "settled", "return_pct": 3.0},
        )
        original = await db.verification_tasks.find_one({"task_id": placeholder})
        stats = await service.get_statistics(user_id=owner)
        assert stats.total == stats.settled_count == 3 and stats.avg_return_pct == 5.0
        assert stats.hit_n == stats.calibration_n == 2 and stats.hit_rate == 0.5
        low = next(bucket for bucket in stats.calibration if bucket.bucket == "<60")
        assert low.count == 2 and low.avg_confidence == 0.5
        assert (await service.get_task(independent))["decision"]["confidence"] == 0
        masked = await service.get_task(placeholder)
        assert masked["outcome"]["return_pct"] == 3.0
        assert masked["decision"]["signal"] is None
        assert stats.no_signal_count == stats.not_due_count == 0
        assert masked["decision"]["confidence"] is None
        assert masked["prelim_score"]["confidence"] is None
        assert masked["prelim_score"]["confidence_calibrated"] is None
        assert await db.verification_tasks.find_one({"task_id": placeholder}) == original

    async def _seed_stats_docs(self, db):
        docs = [
            # t1: Buy 85%, 命中/超额命中/区间命中, accurate
            {
                "task_id": _task_uid(), "status": "scored", "market": "CN", "horizon": "short",
                "as_of_date": "2026-06-01",
                "decision": {"signal": "Buy", "confidence": 85.0},
                "outcome": {"settlement_status": "settled", "return_pct": 5.0, "alpha_pct": 3.0},
                "prelim_score": {
                    "direction_hit": True, "direction_hit_vs_benchmark": True,
                    "range_hit": True, "confidence": 85.0,
                },
                "review": {"verdict": "accurate", "review_status": "reviewed"},
            },
            # t2: Buy 65%, 全未命中, inaccurate
            {
                "task_id": _task_uid(), "status": "reviewed", "market": "CN", "horizon": "short",
                "as_of_date": "2026-06-02",
                "decision": {"signal": "Buy", "confidence": 65.0},
                "outcome": {"settlement_status": "settled", "return_pct": -2.0, "alpha_pct": -1.0},
                "prelim_score": {
                    "direction_hit": False, "direction_hit_vs_benchmark": False,
                    "range_hit": False, "confidence": 65.0,
                },
                "review": {"verdict": "inaccurate", "review_status": "reviewed"},
            },
            # t3: Sell 75%, 方向命中，基准不可得、区间缺目标 → 不进区间分母, partial
            {
                "task_id": _task_uid(), "status": "reviewed", "market": "CN", "horizon": "mid",
                "as_of_date": "2026-07-01",
                "decision": {"signal": "Sell", "confidence": 75.0},
                "outcome": {"settlement_status": "settled", "return_pct": -4.0, "alpha_pct": None},
                "prelim_score": {
                    "direction_hit": True, "direction_hit_vs_benchmark": None,
                    "range_hit": None, "confidence": 75.0,
                },
                "review": {"verdict": "partial", "review_status": "reviewed"},
            },
            # t4: Hold，已结算但不计方向命中率
            {
                "task_id": _task_uid(), "status": "scored", "market": "CN", "horizon": "short",
                "as_of_date": "2026-07-02",
                "decision": {"signal": "Hold", "confidence": 50.0},
                "outcome": {"settlement_status": "settled", "return_pct": 1.0, "alpha_pct": 0.5},
                "prelim_score": {
                    "direction_hit": None, "direction_hit_vs_benchmark": None,
                    "range_hit": None, "confidence": 50.0,
                },
                "review": {"verdict": None, "review_status": "pending"},
            },
            # t5: 分析完成未到期
            {
                "task_id": _task_uid(), "status": "analyzed", "market": "HK", "horizon": "short",
                "as_of_date": "2026-08-01",
                "decision": {"signal": "Buy", "confidence": 90.0},
                "outcome": None, "prelim_score": None,
                "review": {"verdict": None, "review_status": "pending"},
            },
            # t6: 失败
            {
                "task_id": _task_uid(), "status": "failed", "market": "CN", "horizon": "short",
                "as_of_date": "2026-08-02",
                "decision": None, "outcome": None, "prelim_score": None,
                "review": {"verdict": None, "review_status": "pending"},
            },
            # t7: 不可成交
            {
                "task_id": _task_uid(), "status": "scored", "market": "CN", "horizon": "short",
                "as_of_date": "2026-08-03",
                "decision": {"signal": "Buy", "confidence": 80.0},
                "outcome": {"settlement_status": "unfillable", "failure_reason": "一字涨停无法买入"},
                "prelim_score": {"direction_hit": None, "direction_hit_vs_benchmark": None, "range_hit": None},
                "review": {"verdict": None, "review_status": "pending"},
            },
            # t8: 排队中
            {
                "task_id": _task_uid(), "status": "pending", "market": "US", "horizon": "long",
                "as_of_date": "2026-08-04",
                "decision": None, "outcome": None, "prelim_score": None,
                "review": {"verdict": None, "review_status": "pending"},
            },
        ]
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        for d in docs:
            d.update(
                {
                    "user_id": "stats-user",
                    "symbol": FAKE_STATS,
                    "horizon_days": {"short": 7, "mid": 20, "long": 60}[d["horizon"]],
                    "channel": "backtest",
                    "created_at": now,
                    "updated_at": now,
                }
            )
        await db["verification_tasks"].insert_many([dict(d) for d in docs])
        return docs

    async def test_statistics_metrics_and_groups(self, real_mongo_db):
        db = real_mongo_db
        await self._seed_stats_docs(db)
        svc = VerificationService()
        stats = await svc.get_statistics(symbol=FAKE_STATS)
        assert stats.total == 8
        assert stats.settled_count == 4
        assert stats.not_due_count == 1
        assert stats.pending_count == 1
        assert stats.failed_count == 1
        assert stats.unfillable_count == 1
        assert stats.hold_count == 1
        assert stats.reviewed_count == 3

        assert stats.hit_n == 3
        assert stats.hit_rate == pytest.approx(round(2 / 3, 4))
        expected_ci = wilson_ci(2, 3)
        assert stats.hit_ci == pytest.approx(expected_ci)
        assert stats.benchmark_hit_n == 2
        assert stats.benchmark_hit_rate == pytest.approx(0.5)
        assert stats.range_n == 2
        assert stats.range_hit_rate == pytest.approx(0.5)
        assert stats.avg_return_pct == pytest.approx(0.0)
        assert stats.median_return_pct == pytest.approx(-0.5)
        assert stats.alpha_n == 3
        assert stats.avg_alpha_pct == pytest.approx(0.83)

        buckets = {b.bucket: b for b in stats.calibration}
        assert list(buckets) == ["<60", "60-70", "70-80", "80+"]
        assert buckets["<60"].count == 0
        assert buckets["60-70"].count == 1
        assert buckets["60-70"].hit_rate == pytest.approx(0.0)
        assert buckets["60-70"].avg_confidence == pytest.approx(65.0)
        assert buckets["70-80"].count == 1
        assert buckets["70-80"].hit_rate == pytest.approx(1.0)
        assert buckets["80+"].count == 1
        assert buckets["80+"].avg_confidence == pytest.approx(85.0)
        assert buckets["80+"].hit_rate == pytest.approx(1.0)
        # Brier = ((0.85-1)^2 + (0.65-0)^2 + (0.75-1)^2)/3 = 0.169166…
        assert stats.calibration_n == 3
        assert stats.brier_score == pytest.approx(0.1692, abs=1e-4)
        # ECE = (|0.65-0| + |0.75-1| + |0.85-1|)/3 = 0.35
        assert stats.ece == pytest.approx(0.35, abs=1e-4)

        by_h = {h.horizon: h for h in stats.by_horizon}
        assert by_h["short"].total == 6
        assert by_h["short"].settled == 3
        assert by_h["short"].hit_n == 2
        assert by_h["short"].hit_rate == pytest.approx(0.5)
        assert by_h["short"].range_n == 2
        assert by_h["short"].range_hit_rate == pytest.approx(0.5)
        assert by_h["short"].avg_return_pct == pytest.approx(1.33)
        assert by_h["mid"].hit_rate == pytest.approx(1.0)
        assert by_h["long"].settled == 0
        assert by_h["long"].hit_rate is None

        by_m = {m.market: m for m in stats.by_market}
        assert by_m["CN"].total == 6
        assert by_m["HK"].total == 1
        assert by_m["US"].total == 1

        by_v = {v.verdict: v for v in stats.by_verdict}
        assert by_v["accurate"].count == 1
        assert by_v["accurate"].ratio == pytest.approx(round(1 / 3, 4))
        assert by_v["accurate"].hit_rate == pytest.approx(1.0)
        assert by_v["partial"].count == 1
        assert by_v["inaccurate"].hit_rate == pytest.approx(0.0)

    async def test_statistics_filters(self, real_mongo_db):
        db = real_mongo_db
        await self._seed_stats_docs(db)
        svc = VerificationService()

        stats_h = await svc.get_statistics(symbol=FAKE_STATS, horizon="short")
        assert stats_h.total == 6
        assert stats_h.hit_n == 2

        stats_m = await svc.get_statistics(symbol=FAKE_STATS, market="HK")
        assert stats_m.total == 1
        assert stats_m.not_due_count == 1
        assert stats_m.hit_n == 0

        stats_d = await svc.get_statistics(
            symbol=FAKE_STATS, start_date="2026-07-01", end_date="2026-07-31"
        )
        assert stats_d.total == 2
        assert stats_d.hit_n == 1
        assert stats_d.range_n == 0

        with pytest.raises(VerificationValidationError):
            await svc.get_statistics(symbol=FAKE_STATS, horizon="weekly")
        with pytest.raises(VerificationValidationError):
            await svc.get_statistics(symbol=FAKE_STATS, start_date="2026/07/01")


# ── 导出 ────────────────────────────────────────────────────────────────


class TestExport:
    async def _seed_export_task(self, db):
        task_id = _task_uid()
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        await db["verification_tasks"].insert_one(
            {
                "task_id": task_id,
                "user_id": "user-export",
                "symbol": FAKE_EXPORT,
                "market": "CN",
                "as_of_date": "2026-06-01",
                "horizon": "short",
                "horizon_days": 7,
                "parameters": {"range_mode": "target_based", "return_band_pct": 5.0},
                "status": "reviewed",
                "analysis_task_id": "analysis-x",
                "report_id": "report-x",
                "decision": {
                    "signal": "Buy",
                    "confidence": 80.0,
                    "target_price": 10.7,
                    "stop_loss": 9.8,
                    "summary": "看多摘要",
                    "signal_source": "summary",
                },
                "data_cutoff": "2026-06-01",
                "outcome": {
                    "settlement_status": "settled",
                    "entry_date": "2026-06-02",
                    "entry_price": 10.0,
                    "exit_date": "2026-06-10",
                    "exit_price": 10.8,
                    "return_pct": 8.0,
                    "benchmark_symbol": "000300.SH",
                    "benchmark_return_pct": 1.0,
                    "alpha_pct": 7.0,
                    "max_drawdown_pct": -1.47,
                    "actual_direction": "up",
                    "events": [
                        {
                            "type": "announcement",
                            "date": "2026-06-03",
                            "title": "区间内利好公告",
                            "summary": "摘要",
                        }
                    ],
                },
                "prelim_score": {
                    "direction_hit": True,
                    "direction_hit_vs_benchmark": True,
                    "range_hit": True,
                    "confidence_calibrated": True,
                    "confidence": 80.0,
                    "range_mode": "target_based",
                },
                "review": {
                    "verdict": "accurate",
                    "reason": "方向与目标价均命中",
                    "controllable_factors": ["data_missing", "info_lag"],
                    "uncontrollable_factors": ["大盘波动"],
                    "review_status": "reviewed",
                    "reviewer": "alice",
                    "reviewed_at": "2026-06-11T10:00:00+08:00",
                },
                "channel": "backtest",
                "error": None,
                "created_at": now,
                "updated_at": now,
            }
        )
        return task_id

    async def test_export_md_csv_json(self, real_mongo_db):
        db = real_mongo_db
        task_id = await self._seed_export_task(db)
        svc = VerificationService()

        md, md_type = await svc.export_task(task_id, "md")
        assert md_type == "text/markdown; charset=utf-8"
        assert f"# 预测验证任务 {task_id}" in md
        assert FAKE_EXPORT in md
        assert "8.0%" in md
        assert "7.0%" in md
        assert "区间内利好公告" in md
        assert "方向与目标价均命中" in md
        assert "数据缺失" in md
        assert "输入完整性" in md
        assert "降级输入" in md

        csv_text, csv_type = await svc.export_task(task_id, "csv")
        assert csv_type == "text/csv; charset=utf-8"
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        assert len(rows) == 1
        assert rows[0]["task_id"] == task_id
        assert rows[0]["symbol"] == FAKE_EXPORT
        assert rows[0]["return_pct"] == "8.0"
        assert rows[0]["direction_hit"] == "True"
        assert rows[0]["verdict"] == "accurate"
        assert rows[0]["controllable_factors"] == "data_missing,info_lag"
        assert rows[0]["events_count"] == "1"
        assert rows[0]["degraded"] == "False"
        assert rows[0]["degraded_inputs"] == ""
        assert rows[0]["summary_fallback"] == "False"

        json_text, json_type = await svc.export_task(task_id, "json")
        assert json_type == "application/json; charset=utf-8"
        payload = json.loads(json_text)
        assert payload["task_id"] == task_id
        assert payload["outcome"]["return_pct"] == pytest.approx(8.0)
        assert payload["prelim_score"]["direction_hit"] is True
        assert payload["review"]["verdict"] == "accurate"
        assert payload["review"]["controllable_factors"] == ["data_missing", "info_lag"]
        assert payload["decision"]["degraded"] is False
        assert payload["decision"]["degraded_inputs"] == []
        assert payload["decision"]["summary_fallback"] is False

    async def test_export_degraded_integrity_fields_in_md_csv_json(self, real_mongo_db):
        db = real_mongo_db
        task_id = _task_uid()
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        await db["verification_tasks"].insert_one(
            {
                "task_id": task_id,
                "user_id": "user-export",
                "symbol": FAKE_EXPORT,
                "market": "CN",
                "as_of_date": "2026-06-01",
                "horizon": "short",
                "horizon_days": 7,
                "parameters": {},
                "status": "analyzed",
                "decision": {
                    "signal": "Buy",
                    "confidence": 80.0,
                    "summary": "降级样本",
                    "degraded": True,
                    "degraded_inputs": ["技术分析报告", "情绪报告"],
                    "summary_fallback": True,
                },
                "channel": "backtest",
                "created_at": now,
                "updated_at": now,
            }
        )
        svc = VerificationService()

        md, _ = await svc.export_task(task_id, "md")
        assert "输入完整性" in md
        assert "降级（degraded）：是" in md
        assert "汇总占位兜底（summary_fallback）：是" in md
        assert "- 置信度：—" in md
        assert "技术分析报告" in md and "情绪报告" in md
        assert "提示：" in md and "占位信号" in md

        csv_text, _ = await svc.export_task(task_id, "csv")
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        assert rows[0]["degraded"] == "True"
        assert rows[0]["degraded_inputs"] == "技术分析报告,情绪报告"
        assert rows[0]["summary_fallback"] == "True"
        assert rows[0]["confidence"] == ""

        json_text, _ = await svc.export_task(task_id, "json")
        payload = json.loads(json_text)
        assert payload["decision"]["degraded"] is True
        assert payload["decision"]["degraded_inputs"] == ["技术分析报告", "情绪报告"]
        assert payload["decision"]["summary_fallback"] is True
        assert payload["decision"]["confidence"] is None

    async def test_export_invalid_format_and_missing(self, real_mongo_db):
        db = real_mongo_db
        task_id = await self._seed_export_task(db)
        svc = VerificationService()
        with pytest.raises(VerificationValidationError) as exc:
            await svc.export_task(task_id, "pdf")
        assert task_id in str(exc.value)
        assert "pdf" in str(exc.value)
        with pytest.raises(VerificationNotFoundError):
            await svc.export_task("missing-task", "md")
