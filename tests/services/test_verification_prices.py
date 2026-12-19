"""金额解析与原始快照重评。使用真实数据库和 000001 历史窗口，按插入编号清理。"""

import math
import uuid
from datetime import datetime, timezone

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.services.verification_service import VerificationService, VerificationStateError, extract_decision

DIRTY_TARGET = "缺失（未提交 target_price，条件情景第一目标观察位 12.08）"
DIRTY_STOP = "缺失（未提交 stop_loss，条件情景参考锚 11.5460–11.5690）"
NARRATIVE = "目前观望。12.08 为观察位，11.5460–11.5690 为均线参考。"
INDICATORS = {"target_price": DIRTY_TARGET, "stop_loss": DIRTY_STOP}

# 验收库 000001 的历史截面，基准日后 7 个开市日，11.83 开盘、12.04 收盘。
_WINDOW = (
    ("2026-11-10", 11.83, 11.88, 11.73, 11.86, 11.89, 74888996.0, 884993250.0),
    ("2026-11-11", 11.83, 11.86, 11.7, 11.71, 11.86, 105703839.0, 1245341422.0),
    ("2026-11-12", 11.69, 11.83, 11.66, 11.79, 11.71, 108272119.0, 1273354841.0),
    ("2026-11-13", 11.76, 12.1, 11.7, 12.07, 11.79, 218942998.0, 2624481927.0),
    ("2026-11-16", 12.06, 12.3, 12.05, 12.3, 12.07, 217012966.0, 2645742574.0),
    ("2026-11-17", 12.25, 12.32, 12.11, 12.25, 12.3, 172041221.0, 2104476094.0),
    ("2026-11-18", 12.24, 12.31, 12.03, 12.2, 12.25, 136249816.0, 1660573146.0),
    ("2026-11-19", 12.2, 12.26, 11.95, 12.04, 12.2, 155505520.0, 1879247328.0),
)


class TestPriceParsing:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            (12.08, 12.08),
            ("12.08", 12.08),
            (" 12.08 ", 12.08),
            ("120", 120.0),
            ("1,234.50", 1234.5),
            ("1,234,567.89", 1234567.89),
            ("¥12.08", 12.08),
            ("￥1,234.50", 1234.5),
            ("12.08元", 12.08),
            ("¥12.08元", 12.08),
        ],
    )
    def test_accepts_positive_numbers_and_complete_amounts(self, raw, expected):
        dec = extract_decision({"structured_summary": {"final_signal": "Buy", "key_indicators": {"target_price": raw}}})
        assert dec["target_price"] == pytest.approx(expected)

    @pytest.mark.parametrize(
        "raw",
        [
            True,
            False,
            None,
            "",
            0,
            "0",
            "0.00",
            -1,
            "-12.08",
            math.nan,
            math.inf,
            -math.inf,
            10**400,
            "1e309",
            "inf",
            "NaN",
            "12.08%",
            "12%",
            "2026-01-01",
            "10.00-12.00",
            "10.00~12.00",
            "约12.08元",
            "12.08元附近",
            "12.08元/股",
            "目标价12.08",
            "1,23.4",
            "12,08",
            [],
            {},
        ],
    )
    def test_rejects_mixed_text_dates_ranges_percent_nonfinite_and_overflow(self, raw):
        dec = extract_decision({"structured_summary": {"final_signal": "Buy", "key_indicators": {"target_price": raw}}})
        assert dec["target_price"] is None
        assert (
            extract_decision({"structured_summary": {"final_signal": "Sell", "key_indicators": {"stop_loss": raw}}})[
                "stop_loss"
            ]
            is None
        )

    def test_hold_sample_missing_prices_keeps_narrative_verbatim(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Hold",
                    "model_confidence": 50.0,
                    "key_indicators": dict(INDICATORS),
                    "analysis_summary": NARRATIVE,
                }
            }
        )
        assert dec["signal"] == "Hold"
        assert dec["target_price"] is None
        assert dec["stop_loss"] is None
        assert dec["summary"] == NARRATIVE
        assert "12.08" in dec["summary"] and "11.5460–11.5690" in dec["summary"]

    def test_container_priority_aliases_and_summary_fallback_isolation(self):
        dec = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Buy",
                    "key_indicators": {"目标价": DIRTY_TARGET, "止损价": "¥1,234.50元"},
                    "target_price": "10.00",
                    "analysis_summary": "叙述",
                },
                "decision": {"action": "Buy", "target_price": "11.00", "stop_loss": "9.80"},
            }
        )
        # key_indicators 中混入文字的目标价无效，按顺序回退到 decision，再到 summary
        assert dec["target_price"] == pytest.approx(11.0)
        # key_indicators 中合法中文别名与人民币符号+元优先于 decision
        assert dec["stop_loss"] == pytest.approx(1234.5)

        fallback = extract_decision(
            {
                "structured_summary": {
                    "final_signal": "Hold",
                    "model_confidence": 0,
                    "key_indicators": {"target_price": "12.08", "stop_loss": "11.5"},
                    "analysis_summary": "系统错误：无法生成分析摘要",
                    "summary_fallback": True,
                },
                "decision": {
                    "action": "Buy",
                    "confidence": 70,
                    "target_price": "11.0",
                    "stop_loss": "9.8",
                },
            }
        )
        assert fallback["signal"] == "Buy"
        assert fallback["target_price"] is None
        assert fallback["stop_loss"] is None


@pytest.fixture
async def price_window(real_mongo_db):
    """只补本库缺失的日期与行情，记录本次插入的 _id，以便精确清理。"""
    db = real_mongo_db
    created = []
    task_id = uuid.uuid4().hex

    async def ensure(domain, key, values):
        coll = db[get_collection_name(domain, "CN")]
        result = await coll.update_one(key, {"$setOnInsert": values}, upsert=True)
        if result.upserted_id is not None:
            created.append((coll, result.upserted_id))

    try:
        for day, opening, high, low, closing, prev, volume, amount in _WINDOW:
            await ensure("trade_calendar", {"exchange": "SSE", "cal_date": day}, {"is_open": True})
            await ensure(
                "daily_quotes",
                {"symbol": "000001", "trade_date": day, "period": "daily"},
                {
                    "open": opening,
                    "high": high,
                    "low": low,
                    "close": closing,
                    "pre_close": prev,
                    "volume": volume,
                    "amount": amount,
                    "data_source": "akshare",
                },
            )
        for day, opening, closing in (("2026-11-11", 4049.429, 4075.709), ("2026-11-19", 3972.435, 3984.840)):
            await ensure(
                "index_quotes",
                {"symbol": "000300.SH", "trade_date": day},
                {"open": opening, "close": closing, "data_source": "akshare"},
            )
        yield db, task_id
    finally:
        await db.decision_settlements.delete_one({"task_id": task_id})
        await db.verification_tasks.delete_one({"task_id": task_id})
        await db.analysis_reports.delete_one({"analysis_id": "price-" + task_id})
        for coll, inserted_id in created:
            await coll.delete_one({"_id": inserted_id})


def _task(task_id, signal="Buy", mode="target_based"):
    """从业务提取函数构造未审核的验证任务，来自不同测试的用户与报告均不共享。"""
    now = datetime.now(timezone.utc)
    summary = {"final_signal": signal, "key_indicators": INDICATORS, "model_confidence": 45.0}
    return {
        "task_id": task_id,
        "analysis_task_id": "analysis-" + task_id,
        "report_id": "price-" + task_id,
        "user_id": task_id,
        "market": "CN",
        "symbol": "000001",
        "as_of_date": "2026-11-10",
        "horizon": "short",
        "horizon_days": 7,
        "status": "analyzed",
        "parameters": {"range_mode": mode, "return_band_pct": 5.0},
        "decision": extract_decision({"structured_summary": summary}),
        "created_at": now,
        "updated_at": now,
    }


@pytest.mark.requires_db
@pytest.mark.parametrize(
    ("signal", "mode", "hit"),
    [
        ("Hold", "target_based", None),
        ("Buy", "target_based", None),
        ("Sell", "target_based", None),
        ("Buy", "return_band", True),
    ],
)
async def test_missing_price_does_not_enter_target_denominator(price_window, signal, mode, hit):
    db, tid = price_window
    await db.verification_tasks.insert_one(_task(tid, signal, mode))
    service = VerificationService()
    result = await service.score_task(tid, owner_id=tid)
    out = result["task"]
    assert result["scored"] and out["outcome"]["return_pct"] == pytest.approx(1.78)
    assert out["prelim_score"]["range_hit"] is hit
    stats = await service.get_statistics(user_id=tid)
    assert stats.range_n == int(hit is not None)
    assert stats.hit_n == int(signal != "Hold")


@pytest.mark.requires_db
@pytest.mark.parametrize(
    "case", ["matching", "user_id", "task_id", "analysis_id", "missing", "other_text", "pending", "reviewed"]
)
async def test_only_unreviewed_prices_verified_by_original_report_can_change(price_window, case):
    db, tid = price_window
    doc = _task(tid)
    doc.update(status="scored", scored_at=doc["created_at"], prelim_score={"range_hit": True})
    doc["decision"].update(target_price=12.08, stop_loss=11.546)
    if case in ("pending", "reviewed"):
        doc["review"] = {"verdict": "partial", "review_status": case, "reason": "已有人工作出判断"}
        if case == "reviewed":
            doc["status"] = "reviewed"
    await db.verification_tasks.insert_one(doc)
    before = await db.verification_tasks.find_one({"task_id": tid})
    service = VerificationService()
    assert (await service.get_task(tid, owner_id=tid))["decision"]["target_price"] == 12.08
    report = {
        "task_id": doc["analysis_task_id"],
        "user_id": tid,
        "analysis_id": doc["report_id"],
        "structured_summary": {"final_signal": "Buy", "key_indicators": dict(INDICATORS)},
        "decision": {"target_price": "12.20元"},
    }
    if case in ("user_id", "task_id", "analysis_id"):
        report[case] += "-other"
    if case == "other_text":
        report["structured_summary"]["key_indicators"]["target_price"] = "其他说明"
    if case not in ("pending", "reviewed", "missing"):
        await db.analysis_reports.insert_one(report)
    try:
        if case == "matching":
            result = await service.score_task(tid, owner_id=tid)
            saved = await db.verification_tasks.find_one({"task_id": tid})
            assert result["scored"] and saved["scored_at"] != before["scored_at"]
            assert saved["decision"] == dict(before["decision"], target_price=12.20, stop_loss=None)
            assert saved["prelim_score"]["range_hit"] is True
            assert await db.analysis_reports.find_one({"_id": report["_id"]}) == report
        else:
            if case in ("pending", "reviewed"):
                result = await service.score_task(tid, owner_id=tid)
                assert result["reason"] == "already_reviewed"
            else:
                with pytest.raises(VerificationStateError):
                    await service.score_task(tid, owner_id=tid)
            assert await db.verification_tasks.find_one({"task_id": tid}) == before
    finally:
        if "_id" in report:
            await db.analysis_reports.delete_one({"_id": report["_id"]})
