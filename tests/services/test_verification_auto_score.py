"""自动评分在真实 MongoDB 中的入队、到期、轮转、失败与幂等回归。"""

import uuid
from datetime import timedelta

import pytest

from app.core.config import settings
from app.core.horizons import horizon_days_of
from app.data.core.interface import database_reads_only
from app.data.storage.mongo.collections import get_collection_name
from app.services.analysis import lifecycle
from app.services.verification_service import VerificationService, extract_decision
from app.utils.time_utils import now_config_tz
from app.worker.scheduler_setup import _run_verification_auto_score
from tests.services.test_verification_prices import price_window as price_window

pytestmark = pytest.mark.requires_db

# 与 price_window 的 000001 历史行情相同。11 月 10 日之后的七个实际开市日。
_AS_OF = "2026-11-10"
_DAYS = ("2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19")


def _task_uid() -> str:
    return f"vt-{uuid.uuid4().hex}"


@pytest.fixture(autouse=True)
def _local_quotes():
    """历史回放只读已落库行情，缺数据时不触发网络补采。"""
    with database_reads_only():
        yield


@pytest.fixture
async def queue_user(real_mongo_db):
    """仅清理由本用例生成的唯一归属，保留其他任务、行情、日历和基准。"""
    db = real_mongo_db
    owner = f"auto-score-{uuid.uuid4().hex}"
    try:
        yield owner
    finally:
        for name in ("decision_settlements", "analysis_tasks", "analysis_reports", "verification_tasks"):
            await db[name].delete_many({"user_id": owner})


@pytest.fixture
async def known_window(price_window):
    """保留原有 10.00 至 10.80 的定值校准用例，独立于真实标的和基准行情。"""
    db, _ = price_window
    collection = db[get_collection_name("daily_quotes", "CN")]
    opens = [10.00, 10.10, 10.20, 10.05, 10.30, 10.50, 10.60]
    closes = [10.10, 10.20, 10.05, 10.25, 10.45, 10.65, 10.80]
    symbol = "999741"
    previous = 9.95
    created = []
    try:
        for index, (day, opening, closing) in enumerate(zip(_DAYS, opens, closes, strict=True)):
            result = await collection.insert_one({
                "symbol": symbol, "trade_date": day, "period": "daily",
                "open": opening, "close": closing, "pre_close": previous,
                "high": 10.90 if index == 4 else round(max(opening, closing) + 0.05, 2),
                "low": round(min(opening, closing) - 0.05, 2),
                "volume": 1_000_000.0, "amount": 10_000_000.0,
            })
            created.append(result.inserted_id)
            previous = closing
        yield symbol
    finally:
        if created:
            await collection.delete_many({"_id": {"$in": created}})


async def _analyzed(db, owner, *, symbol="000001", as_of=_AS_OF, horizon="short", task_id=None,
                    created_at=None, queue_at=None, signal="Hold", confidence=45.0):
    """从已分析快照起测。通过真实结算登记写入 pending，不发起模型调用。

    默认信号与置信度来自 000001 截至 2026-11-10 的历史报告，行情由 price_window 按主键补入。
    """
    task_id = task_id or _task_uid()
    now = created_at or now_config_tz()
    indicators = {"target_price": "10.7", "stop_loss": "9.8"} if symbol == "999741" else {}
    decision = extract_decision({"structured_summary": {
        "final_signal": signal, "model_confidence": confidence, "key_indicators": indicators,
    }})
    doc = {
        "task_id": task_id, "user_id": owner, "market": "CN", "symbol": symbol,
        "as_of_date": as_of, "horizon": horizon, "horizon_days": horizon_days_of(horizon),
        "parameters": {"range_mode": "target_based"}, "status": "analyzed", "decision": decision,
        "created_at": now, "updated_at": now, "outcome": None, "prelim_score": None,
    }
    if queue_at is not None:
        doc["auto_score_queue_at"] = queue_at
    await db.verification_tasks.insert_one(doc)
    await VerificationService().settlement.register_backtest(
        task_id=task_id, user_id=owner, symbol=symbol, market="CN", stock_name=None,
        decision_date=as_of, signal=decision["signal"], stated_confidence=decision["confidence"],
        key_prices=decision["key_indicators"], horizon_days=doc["horizon_days"],
    )
    saved = await db.verification_tasks.find_one({"task_id": task_id})
    assert saved["status"] == "analyzed"
    return saved


class TestScoreDueTasks:
    async def test_percent_confidence_survives_scoring_and_calibration(self, price_window, queue_user):
        """真实七日窗口上涨，只有 Buy 命中。0 和 1 均为有效百分制分数，缺分不做校准。"""
        db, _ = price_window
        service = VerificationService()
        for signal, score, hit, calibrated in (
            ("Buy", 1, True, False),
            ("Sell", 0, False, True),
            ("Buy", None, True, None),
            ("Hold", 0, None, None),
        ):
            task = await _analyzed(db, queue_user, signal=signal, confidence=score)
            task_id = task["task_id"]
            assert task["decision"]["confidence"] == score
            result = await service.score_task(task_id, owner_id=queue_user)
            assert result["scored"]
            stored = await db.verification_tasks.find_one({"task_id": task_id})
            assert stored["prelim_score"]["confidence"] == score
            assert stored["prelim_score"]["direction_hit"] is hit
            assert stored["prelim_score"]["confidence_calibrated"] is calibrated
            record = await db.decision_settlements.find_one({"task_id": task_id, "channel": "backtest"})
            assert record["stated_confidence"] == score
            assert record["direction_hit"] is hit

        stats = await service.get_statistics(user_id=queue_user)
        assert stats.settled_count == 4 and stats.hold_count == 1
        assert stats.hit_n == 3 and stats.hit_rate == pytest.approx(0.6667)
        assert stats.calibration_n == 2
        bucket = next(b for b in stats.calibration if b.bucket == "<60")
        assert bucket.count == 2 and bucket.avg_confidence == 0.5 and bucket.hit_rate == 0.5
        assert stats.brier_score == pytest.approx((0.01 - 1) ** 2 / 2, abs=1e-4)
        assert stats.ece == pytest.approx(0.495)

    async def test_due_task_scored_and_second_run_idempotent(self, real_mongo_db, known_window, queue_user):
        db = real_mongo_db
        svc = VerificationService()
        task = await _analyzed(db, queue_user, symbol=known_window, signal="Buy", confidence=80.0)
        task_id = task["task_id"]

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

    async def test_not_due_task_skipped_and_stays_analyzed(self, real_mongo_db, queue_user):
        db = real_mongo_db
        svc = VerificationService()
        task = await _analyzed(db, queue_user, as_of=now_config_tz().date().isoformat(), signal="Buy", confidence=75.0)
        task_id = task["task_id"]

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

    async def test_broken_record_failed_without_blocking_other_tasks(self, real_mongo_db, known_window, queue_user):
        db = real_mongo_db
        svc = VerificationService()
        task = await _analyzed(db, queue_user, symbol=known_window, signal="Buy", confidence=70.0)

        # 损坏数据：缺少 as_of_date，score_task 读取时抛 KeyError → 记 failed
        broken_id = _task_uid()
        await db["verification_tasks"].insert_one(
            {
                "task_id": broken_id,
                "user_id": queue_user,
                "symbol": "000001",
                "market": "CN",
                "status": "analyzed",
                "created_at": now_config_tz(),
            }
        )

        stats = await svc.score_due_tasks()
        assert stats["failed"] >= 1
        assert stats["scored"] >= 1

        good = await db["verification_tasks"].find_one({"task_id": task["task_id"]})
        assert good["status"] == "scored"
        broken = await db["verification_tasks"].find_one({"task_id": broken_id})
        assert broken["status"] == "analyzed"

    async def test_publish_historical_result_enters_queue_without_exposing_queue_metadata(
        self, real_mongo_db, queue_user, price_window
    ):
        """只回放已归档的 000001 报告投影，走真实认领、发布、结算登记与查询。"""
        db = real_mongo_db
        svc = VerificationService()
        task = await svc.create_task({
            "symbol": "000001", "market": "CN", "as_of_date": _AS_OF, "horizon": "short",
            "parameters": {"analyst_model": "archived", "debate_model": "archived"},
        }, queue_user)
        task_id, linked = task["task_id"], task["analysis_task_id"]
        run_id = uuid.uuid4().hex
        assert await lifecycle.claim(linked, run_id)
        assert await lifecycle.begin_save(linked, run_id)
        claimed = await db.verification_tasks.update_one(
            {"task_id": task_id, "status": "pending"},
            {"$set": {"status": "running", "analysis_run_id": run_id}},
        )
        assert claimed.modified_count == 1
        running = await db.verification_tasks.find_one({"task_id": task_id})
        assert "auto_score_queue_at" not in running
        result = {
            "stock_symbol": "000001", "analysis_date": _AS_OF, "analysis_id": f"archive-{task_id}",
            "structured_summary": {
                "final_signal": "Hold", "model_confidence": 45.0,
                "analysis_summary": (
                    "2026-11-10 收盘 11.86，位于 MA5/10/20/60 上方，20 日相对沪深 300 强 7.5716 个百分点，"
                    "但紧贴 11.88–11.96 阻力区与布林上轨 11.9353。"
                ),
            },
        }
        before = now_config_tz() - timedelta(milliseconds=1)
        published = await svc._publish_analysis(running, result, run_id, queue_user, svc._get_analysis_service())
        assert published["status"] == "analyzed" and published["decision"]["confidence"] == 45.0
        assert published["report_id"] == result["analysis_id"]
        saved = await db.verification_tasks.find_one({"task_id": task_id})
        assert before <= saved["auto_score_queue_at"] == saved["updated_at"] <= now_config_tz()
        assert "auto_score_queue_at" not in published
        assert "auto_score_queue_at" not in await svc.get_task(task_id)
        page = await svc.list_tasks(user_id=queue_user)
        assert "auto_score_queue_at" not in page.items[0].model_dump()
        for fmt in ("json", "csv", "md"):
            content, _ = await svc.export_task(task_id, fmt, owner_id=queue_user)
            assert "auto_score_queue_at" not in content
        assert await db.decision_settlements.count_documents({"task_id": task_id, "status": "pending"}) == 1

    @pytest.mark.parametrize(("raw_hold", "fallback", "source"), [
        ("\u3000观望\xa0", True, "decision"),
        ("\tHoLd\n", False, "summary"),
        ("持有", [True], "summary"),  # 只有布尔值 true 表示占位，数组成员不构成标记。
    ])
    async def test_legacy_no_signal_cannot_displace_real_hold(
        self, price_window, queue_user, raw_hold, fallback, source,
    ):
        """旧占位、空值和未知方向不占批次，真实观望仍须结算。"""
        db, task_id = price_window
        tasks = db.verification_tasks
        hold = await _analyzed(db, queue_user, task_id=task_id, queue_at=now_config_tz())
        await tasks.update_one({"_id": hold["_id"]}, {"$set": {
            "decision.signal": raw_hold, "decision.summary_fallback": fallback, "decision.signal_source": source,
        }})
        # 旧档既有从未入队的，也有先前被反复轮转的，均排在有效记录之前。
        base = {k: v for k, v in hold.items() if k not in ("_id", "task_id", "decision", "auto_score_queue_at")}
        ignored = [
            {**base, "task_id": _task_uid(), "decision": {"signal": None}},
            {**base, "task_id": _task_uid(), "decision": {"signal": "暂不判断"}},
            {**base, "task_id": _task_uid(), "decision": {"signal": ["Hold"]}},
            {**base, "task_id": _task_uid(), "decision": {"signal": "\u017fell"}},
            {
                **base, "task_id": _task_uid(), "auto_score_queue_at": hold["auto_score_queue_at"] - timedelta(days=1),
                "decision": {"signal": "Hold", "summary_fallback": True, "signal_source": "summary"},
            },
        ]
        await tasks.insert_many(ignored)
        service = VerificationService()
        assert await service.score_due_tasks(limit=1) == {"checked": 1, "scored": 1, "skipped": 0, "failed": 0}
        assert await service.score_due_tasks(limit=1) == {"checked": 0, "scored": 0, "skipped": 0, "failed": 0}
        for doc in ignored:
            result = await service.score_task(doc["task_id"], queue_user)
            assert result["reason"] == "no_signal" and result["task"]["decision"]["signal"] is None
            assert await tasks.find_one({"_id": doc["_id"]}) == doc
        scored = await service.get_task(task_id, queue_user)
        assert scored["decision"]["signal"] == "Hold" and scored["status"] == "scored"
        assert scored["outcome"]["return_pct"] == pytest.approx((12.04 / 11.83 - 1) * 100, abs=0.01)
        assert (await tasks.find_one({"_id": hold["_id"]}))["decision"]["signal"] == raw_hold
        assert await db.decision_settlements.count_documents({"user_id": queue_user}) == 1
        settlement = await db.decision_settlements.find_one({"task_id": task_id, "channel": "backtest"})
        assert settlement["signal"] == "Hold" and settlement["status"] == "settled"
        stats = await service.get_statistics(user_id=queue_user)
        assert stats.total == len(ignored) + 1 and stats.no_signal_count == len(ignored)
        assert stats.settled_count == stats.hold_count == 1
        assert stats.not_due_count == stats.hit_n == stats.calibration_n == 0

    async def test_legacy_long_task_yields_to_ready_short_task_after_restart(self, price_window, queue_user):
        db, task_id = price_window
        now = now_config_tz()
        waiting = await _analyzed(
            db, queue_user, as_of=now.date().isoformat(), horizon="long", created_at=now - timedelta(seconds=2)
        )
        ready = await _analyzed(db, queue_user, task_id=task_id, created_at=now, queue_at=now)
        first = await VerificationService().score_due_tasks(limit=1)
        assert first == {"checked": 1, "scored": 0, "skipped": 1, "failed": 0}
        second = await VerificationService().score_due_tasks(limit=1)
        assert second == {"checked": 1, "scored": 1, "skipped": 0, "failed": 0}
        after = await db.verification_tasks.find_one({"task_id": waiting["task_id"]})
        assert after.pop("auto_score_queue_at") > ready["auto_score_queue_at"]
        assert after == waiting
        scored = await db.verification_tasks.find_one({"task_id": task_id})
        assert scored["status"] == "scored"
        assert scored["auto_score_queue_at"] == ready["auto_score_queue_at"]
        assert scored["outcome"]["entry_date"] == "2026-11-11"
        assert scored["outcome"]["exit_date"] == "2026-11-19"
        assert scored["outcome"]["return_pct"] == pytest.approx((12.04 / 11.83 - 1) * 100, abs=0.01)
        assert await VerificationService().score_due_tasks(limit=1) == first
        assert await db.verification_tasks.find_one({"task_id": task_id}) == scored
        indexes = await db.verification_tasks.index_information()
        assert any(index["key"] == [
            ("status", 1), ("auto_score_queue_at", 1), ("created_at", 1), ("task_id", 1),
        ] for index in indexes.values())

    async def test_legacy_records_precede_queued_records_and_reviewed_result_is_untouched(
        self, price_window, queue_user
    ):
        db, task_id = price_window
        svc = VerificationService()
        now = now_config_tz()
        earlier = now - timedelta(minutes=1)
        queued = await _analyzed(
            db, queue_user, horizon="long", as_of=now.date().isoformat(), created_at=earlier, queue_at=earlier,
        )
        await _analyzed(db, queue_user, task_id=task_id, created_at=now)
        assert (await svc.score_due_tasks(limit=1))["scored"] == 1
        assert await db.verification_tasks.find_one({"_id": queued["_id"]}) == queued

        await svc.review_task(
            task_id,
            {"verdict": "partial", "review_status": "reviewed", "reason": "回放核对七个交易日的结算窗口"},
            reviewer=queue_user, owner_id=queue_user,
        )
        reviewed = await db.verification_tasks.find_one({"task_id": task_id})
        assert reviewed["status"] == "reviewed" and "auto_score_queue_at" not in reviewed
        assert await svc.score_due_tasks() == {"checked": 1, "scored": 0, "skipped": 1, "failed": 0}
        assert await db.verification_tasks.find_one({"task_id": task_id}) == reviewed

    async def test_tied_queue_millisecond_and_damaged_tasks_cannot_block_followers(self, price_window, queue_user):
        db, _ = price_window
        stamp = now_config_tz()
        # 同一毫秒或时钟回拨时，检查时间不能覆盖为与原队列相同甚至更早的时间。
        tied = stamp + timedelta(seconds=30)
        suffix = _task_uid()
        good = await _analyzed(db, queue_user, task_id=f"c-{suffix}", created_at=stamp, queue_at=tied)
        bad = {
            "task_id": f"b-{suffix}", "user_id": queue_user, "status": "analyzed", "market": "CN",
            "symbol": "000001", "created_at": stamp, "updated_at": stamp, "auto_score_queue_at": tied,
        }
        await db.verification_tasks.insert_one(bad)
        pending = await _analyzed(
            db, queue_user, task_id=f"a-{suffix}", as_of=stamp.date().isoformat(),
            horizon="long", created_at=stamp, queue_at=tied,
        )
        svc = VerificationService()
        assert await svc.score_due_tasks(limit=1) == {"checked": 1, "scored": 0, "skipped": 1, "failed": 0}
        assert await svc.score_due_tasks(limit=1) == {"checked": 1, "scored": 0, "skipped": 0, "failed": 1}
        assert await svc.score_due_tasks(limit=1) == {"checked": 1, "scored": 1, "skipped": 0, "failed": 0}
        latest = await db.verification_tasks.find_one({"_id": pending["_id"]})
        failed = await db.verification_tasks.find_one({"_id": bad["_id"]})
        assert good["auto_score_queue_at"] < latest["auto_score_queue_at"] < failed["auto_score_queue_at"]
        assert failed["status"] == "analyzed" and failed["updated_at"] == pending["updated_at"]
        # 两条剩余任务只会各尝试一次，即使批上限更大。
        assert await svc.score_due_tasks(limit=5) == {"checked": 2, "scored": 0, "skipped": 1, "failed": 1}

    async def test_missing_task_id_requeues_by_document_id(self, price_window, queue_user):
        db, task_id = price_window
        stamp = now_config_tz()
        broken = await db.verification_tasks.insert_one({
            "user_id": queue_user, "status": "analyzed", "created_at": stamp - timedelta(hours=1),
        })
        await _analyzed(db, queue_user, task_id=task_id, created_at=stamp)
        svc = VerificationService()
        assert (await svc.score_due_tasks(limit=1))["failed"] == 1
        assert (await svc.score_due_tasks(limit=1))["scored"] == 1
        retained = await db.verification_tasks.find_one({"_id": broken.inserted_id})
        assert retained["status"] == "analyzed" and "auto_score_queue_at" in retained

    async def test_scheduler_entry_runs_without_error(self, real_mongo_db):
        """调度 job 体可被安全调用（无到期任务时只记统计、不抛异常）。"""
        assert settings.VERIFICATION_AUTO_SCORE_ENABLED is True
        await _run_verification_auto_score()
