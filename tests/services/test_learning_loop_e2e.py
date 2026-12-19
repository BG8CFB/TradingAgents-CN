"""学习闭环端到端验收测试（真实 MongoDB + 临时目录真实 Chroma，无 mock 库）。

闭环链路全部走真实服务入口（仅注入确定性分析执行器替代 LLM，不联网）：
验证任务创建/隔离分析 → 真实行情结算评分（发现方向错误）→ 人工审核/复核 →
由验证记录生成复盘草稿 → 编辑 + 改进动作到 done（带 linked_commit）→
提交/审核通过 → promote 生成知识条目（pending_review）→ 审核通过（approved）→
后续验证检索命中并经分析工具 `get_knowledge_base_brief` 注入记录 →
效果评估（验证任务 + 在线结算路径）→ as_of 防未来泄漏（创建时间 + 生效时间）。

行情种在假标的（999731/999732/999733，未上市代码）上，清理只按假标的与
测试窗口日期过滤，不触碰其他记录。
"""

import asyncio
import json
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.data.knowledge import entries as kb_entries
from app.data.knowledge.util import parse_publish_ts
from app.data.storage.mongo.collections import get_collection_name
from app.engine.tools.datasources.knowledge import get_knowledge_base_brief
from app.models.verification import CreateVerificationRequest, today_shanghai
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.services.review_service import ReviewService, ReviewStateError
from app.services.settlement_service import get_settlement_service
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db

SYMBOL_WRONG = "999731"   # 首次验证：方向错误（Buy 但下跌）→ 复盘 → 沉淀
SYMBOL_RIGHT = "999732"   # 后续验证：同场景使用经验后命中
SYMBOL_ONLINE = "999733"  # 在线结算路径（channel=online）效果评估
SYMBOLS = [SYMBOL_WRONG, SYMBOL_RIGHT, SYMBOL_ONLINE]
INDEX_HS300 = "000300.SH"
LOOP_TAG = "loop-e2e"


async def _seed_quote(db, symbol: str, trade_date: str, open_, high, low, close, pre_close):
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


async def _seed_index(db, symbol: str, trade_date: str, open_, close):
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


async def _seed_wrong_window(db, symbol: str, days: list) -> dict:
    """Buy 后连续下跌：7 个交易日收益 -7%，基准 +1%，alpha -8%，目标价未触及。"""
    opens = [10.00, 9.90, 9.80, 9.70, 9.60, 9.50, 9.40]
    closes = [9.90, 9.80, 9.70, 9.60, 9.50, 9.40, 9.30]
    prev_close = 10.10
    for i, d in enumerate(days[:7]):
        o, c = opens[i], closes[i]
        await _seed_quote(
            db, symbol, d, o,
            round(max(o, c) + 0.05, 2), round(min(o, c) - 0.05, 2), c, prev_close,
        )
        prev_close = c
    entry_day, exit_day = days[0], days[6]
    await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
    await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)
    return {"entry_day": entry_day, "exit_day": exit_day}


async def _seed_known_window(db, symbol: str, days: list) -> dict:
    """已知可核算样本：7 个交易日收益 8%，基准 1%，alpha 7%，第 5 日触及目标价 10.70。"""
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
    entry_day, exit_day = days[0], days[6]
    await _seed_index(db, INDEX_HS300, entry_day, 4000.0, 4000.0)
    await _seed_index(db, INDEX_HS300, exit_day, 4040.0, 4040.0)
    return {"entry_day": entry_day, "exit_day": exit_day}


def _make_runner(decision: dict, captured: list):
    """确定性分析执行器（注入替代 LLM；落库仍走真实分析/验证链路）。"""

    async def runner(request, analysis_task_id, user_id):
        captured.append(
            {
                "request": request,
                "analysis_task_id": analysis_task_id,
                "user_id": user_id,
            }
        )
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

    return runner


async def _set_created(db, entry_id: str, date_str: str) -> None:
    """回填条目创建时间（模拟条目在历史 as_of 当日已入库）。"""
    iso = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=ZoneInfo("Asia/Shanghai")).isoformat()
    ts = parse_publish_ts(iso)
    await db["knowledge_entries"].update_one(
        {"entry_id": entry_id},
        {"$set": {"created_at": iso, "created_ts": ts}},
    )


async def _set_reviewed_at(db, entry_id: str, date_str: str) -> None:
    """回填条目审批时刻（模拟审批发生在历史 as_of 当日）。"""
    iso = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=ZoneInfo("Asia/Shanghai")).isoformat()
    await db["knowledge_entries"].update_one(
        {"entry_id": entry_id},
        {"$set": {"reviewed_at": iso}},
    )


async def _cleanup_loop_data(db, index_dates=None) -> None:
    """只清理本测试假标的/假标的产物（按 symbol 与派生的 id 链）。"""
    vdocs = await db["verification_tasks"].find(
        {"symbol": {"$in": SYMBOLS}}, {"task_id": 1, "analysis_task_id": 1}
    ).to_list(length=None)
    vt_ids = [d["task_id"] for d in vdocs if d.get("task_id")]
    at_ids = [d["analysis_task_id"] for d in vdocs if d.get("analysis_task_id")]

    rdocs = await db["review_records"].find(
        {"$or": [{"symbol": {"$in": SYMBOLS}}, {"verification_id": {"$in": vt_ids}}]},
        {"record_id": 1},
    ).to_list(length=None)
    rids = [d["record_id"] for d in rdocs if d.get("record_id")]

    edocs = await db["knowledge_entries"].find(
        {"$or": [{"source.symbol": {"$in": SYMBOLS}}, {"source.verification_id": {"$in": vt_ids}}]},
        {"entry_id": 1},
    ).to_list(length=None)
    eids = [d["entry_id"] for d in edocs if d.get("entry_id")]

    if eids:
        await db["knowledge_entry_revisions"].delete_many({"entry_id": {"$in": eids}})
        await db["knowledge_injection_logs"].delete_many(
            {"$or": [{"symbol": {"$in": SYMBOLS}}, {"entry_ids": {"$in": eids}}]}
        )
        await db["knowledge_entries"].delete_many({"entry_id": {"$in": eids}})
    else:
        await db["knowledge_injection_logs"].delete_many({"symbol": {"$in": SYMBOLS}})

    if rids:
        await db["improvement_actions"].delete_many({"review_record_id": {"$in": rids}})
    await db["review_records"].delete_many({"record_id": {"$in": rids}})
    await db["verification_tasks"].delete_many({"symbol": {"$in": SYMBOLS}})
    if at_ids:
        await db["analysis_tasks"].delete_many({"task_id": {"$in": at_ids}})
        await db["analysis_reports"].delete_many({"task_id": {"$in": at_ids}})
    await db["decision_settlements"].delete_many(
        {"$or": [{"symbol": {"$in": SYMBOLS}}, {"task_id": {"$in": vt_ids + at_ids}}]}
    )
    for domain in ("daily_quotes", "adj_factors", "financial_data", "news", "corporate_actions"):
        await db[get_collection_name(domain, "CN")].delete_many({"symbol": {"$in": SYMBOLS}})
    if index_dates:
        await db[get_collection_name("index_quotes", "CN")].delete_many(
            {"symbol": INDEX_HS300, "trade_date": {"$in": list(index_dates)}}
        )


@pytest.fixture
async def trade_days(real_mongo_db):
    """最近交易日序列（升序）：测试库日历为空时补种合成 SSE 工作日。"""
    from app.data.storage.mongo.repositories.trade_calendar_repo import TradeCalendarRepo

    db = real_mongo_db
    end = today_shanghai()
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


@pytest.fixture
async def loop_e2e_env(real_mongo_db, trade_days, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    window = trade_days[-14:]
    index_dates = [window[0], window[6]]
    await _cleanup_loop_data(db, index_dates)
    entry_svc = KnowledgeEntryService()
    review_svc = ReviewService(entry_service=entry_svc)
    yield {
        "db": db,
        "entry_svc": entry_svc,
        "review_svc": review_svc,
        "trade_days": trade_days,
        "window": window,
    }
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    await _cleanup_loop_data(db, index_dates)


class TestLearningLoopE2E:
    async def test_full_loop_verification_review_knowledge_eval_as_of(self, loop_e2e_env):
        db = loop_e2e_env["db"]
        entry_svc: KnowledgeEntryService = loop_e2e_env["entry_svc"]
        review_svc: ReviewService = loop_e2e_env["review_svc"]
        days = loop_e2e_env["trade_days"]
        window = loop_e2e_env["window"]
        as_of = days[-15]
        after = window

        # 行情：首次验证（下跌，错误）、后续验证（上涨，命中）、在线结算（上涨，命中）
        await _seed_wrong_window(db, SYMBOL_WRONG, after)
        await _seed_known_window(db, SYMBOL_RIGHT, after)
        await _seed_known_window(db, SYMBOL_ONLINE, after)

        # ── 1. 创建历史时点验证任务并走真实隔离分析链路（analysis_date=as_of）──
        calls1: list = []
        vsvc1 = VerificationService(
            analysis_runner=_make_runner(
                {
                    "signal": "Buy",
                    "confidence": 80.0,
                    "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
                    "summary": "当时判断：盈利改善将驱动股价上行",
                },
                calls1,
            )
        )
        task1 = await vsvc1.create_task(
            CreateVerificationRequest.model_validate(
                {
                    "symbol": SYMBOL_WRONG,
                    "market": "CN",
                    "as_of_date": as_of,
                    "horizon": "short",
                    "parameters": {"range_mode": "target_based"},
                }
            ),
            "user-loop",
        )
        vt1 = task1["task_id"]
        at1 = task1["analysis_task_id"]
        assert task1["status"] == "pending"
        assert task1["channel"] == "backtest"
        assert task1["horizon_days"] == 7
        assert task1["parameters"]["prefetch_data"] is False
        assert at1
        analysis_doc = await db["analysis_tasks"].find_one({"task_id": at1})
        assert analysis_doc is not None
        ad = analysis_doc["parameters"]["analysis_date"]
        ad_str = ad.strftime("%Y-%m-%d") if isinstance(ad, datetime) else str(ad)[:10]
        assert ad_str == as_of
        assert analysis_doc["parameters"]["prefetch_data"] is False
        assert len(calls1) == 0  # create 只登记，不执行分析

        analyzed1 = await vsvc1.run_analysis_task(vt1)
        assert analyzed1["status"] == "analyzed"
        assert len(calls1) == 1
        assert calls1[0]["request"].parameters.prefetch_data is False
        assert calls1[0]["request"].parameters.analysis_date.strftime("%Y-%m-%d") == as_of
        assert analyzed1["decision"]["signal"] == "Buy"
        assert analyzed1["decision"]["confidence"] == pytest.approx(80.0)
        assert analyzed1["decision"]["target_price"] == pytest.approx(10.7)
        assert analyzed1["decision"]["stop_loss"] == pytest.approx(9.8)
        assert analyzed1["data_cutoff"] == as_of
        assert analyzed1["report_id"]
        report1 = await db["analysis_reports"].find_one({"task_id": at1})
        assert report1 is not None
        assert report1["analysis_date"] == as_of
        assert report1["structured_summary"]["final_signal"] == "Buy"
        pending_settle = await db["decision_settlements"].find_one(
            {"task_id": vt1, "channel": "backtest"}
        )
        assert pending_settle is not None
        assert pending_settle["status"] == "pending"

        # ── 2. 走真实结算规则对照行情评分（发现方向错误）──
        scored1 = await vsvc1.score_task(vt1)
        assert scored1["scored"] is True
        assert scored1["task_status"] == "scored"
        out1 = scored1["task"]
        outcome1 = out1["outcome"]
        prelim1 = out1["prelim_score"]
        assert outcome1["settlement_status"] == "settled"
        assert outcome1["entry_date"] == after[0]
        assert outcome1["entry_price"] == pytest.approx(10.0)
        assert outcome1["exit_date"] == after[6]
        assert outcome1["exit_price"] == pytest.approx(9.3)
        assert outcome1["return_pct"] == pytest.approx(-7.0)
        assert outcome1["benchmark_symbol"] == INDEX_HS300
        assert outcome1["benchmark_return_pct"] == pytest.approx(1.0)
        assert outcome1["alpha_pct"] == pytest.approx(-8.0)
        assert outcome1["max_drawdown_pct"] == pytest.approx(-7.0)
        assert outcome1["actual_direction"] == "down"
        assert prelim1["direction_hit"] is False
        assert prelim1["direction_hit_vs_benchmark"] is False
        assert prelim1["range_hit"] is False
        assert prelim1["confidence_calibrated"] is False
        assert prelim1["confidence"] == pytest.approx(80.0)
        settle1 = await db["decision_settlements"].find_one(
            {"task_id": vt1, "channel": "backtest"}
        )
        assert settle1["status"] == "settled"
        assert settle1["return_pct"] == pytest.approx(-7.0)
        assert settle1["direction_hit"] is False
        scored_task_doc = await db["verification_tasks"].find_one({"task_id": vt1})
        assert scored_task_doc is not None
        assert scored_task_doc.get("scored_at") is not None
        assert scored_task_doc["scored_at"] == scored_task_doc["updated_at"]

        # ── 3. 人工审核：提交（pending）→ 复核确认（reviewed）──
        reviewed_pending = await vsvc1.review_task(
            vt1,
            {
                "verdict": "inaccurate",
                "reason": "方向误判，数据缺失且规则未拦截",
                "controllable_factors": ["data_missing", "rule_defect"],
                "uncontrollable_factors": ["大盘系统性下跌"],
                "review_status": "pending",
            },
            reviewer="analyst-a",
        )
        assert reviewed_pending["status"] == "scored"
        assert reviewed_pending["review"]["verdict"] == "inaccurate"
        assert reviewed_pending["review"]["review_status"] == "pending"
        confirmed1 = await vsvc1.confirm_review(vt1, reviewer="admin")
        assert confirmed1["status"] == "reviewed"
        assert confirmed1["review"]["review_status"] == "reviewed"
        assert confirmed1["review"]["verdict"] == "inaccurate"
        assert confirmed1["review"]["controllable_factors"] == ["data_missing", "rule_defect"]
        assert confirmed1["review"]["uncontrollable_factors"] == ["大盘系统性下跌"]
        assert confirmed1["review"]["reviewer"] == "analyst-a"
        assert confirmed1["review"]["reviewed_at"]
        confirmed_task_doc = await db["verification_tasks"].find_one({"task_id": vt1})
        assert confirmed_task_doc is not None
        assert confirmed_task_doc.get("scored_at") == scored_task_doc["scored_at"]

        # ── 4. 由验证记录生成复盘草稿（幂等）+ 编辑 + 改进动作到 done ──
        record = await review_svc.create_from_verification(vt1, actor="analyst-a")
        rid = record["record_id"]
        assert record["status"] == "draft"
        assert record["verdict"] == "inaccurate"
        assert record["verification_id"] == vt1
        assert record["task_id"] == at1
        assert record["symbol"] == SYMBOL_WRONG
        assert record["market"] == "CN"
        assert record["as_of_date"] == as_of
        assert record["horizon"] == "short"
        assert record["controllable_factors"] == ["data", "rule"]
        assert record["uncontrollable_factors"] == ["market_regime"]
        assert "方向判断偏离" in record["why_wrong"]
        for fact in ("标的涨跌 -7.00%", "人工审核意见", confirmed1["review"]["reason"]):
            assert record["summary"].count(fact) == 1
            assert fact not in record["why_right"] + record["why_wrong"]
        assert "持有期收益" not in record["why_right"] + record["why_wrong"]
        assert "判定 inaccurate" in record["summary"]
        again = await review_svc.create_from_verification(vt1, actor="analyst-b")
        assert again["record_id"] == rid
        assert await db["review_records"].count_documents({"verification_id": vt1}) == 1

        updated = await review_svc.update_review_record(
            rid,
            {
                "why_wrong": record["why_wrong"]
                + "补充：分析前未校验数据完整性，规则未拦截方向误判。",
                "summary": "数据缺失与规则缺陷导致方向误判，需先校验数据完整性并增加规则拦截。",
                "controllable_factors": ["data", "rule"],
                "uncontrollable_factors": ["market_regime"],
            },
            actor="analyst-a",
        )
        assert "分析前未校验数据完整性" in updated["why_wrong"]
        assert updated["summary"].startswith("数据缺失与规则缺陷")

        action = await review_svc.create_improvement_action(
            rid,
            {
                "type": "rule",
                "target": "app/services/verification_service.py::extract_decision",
                "description": "分析前补齐数据完整性校验规则并拦截缺失场景",
                "acceptance": "pytest tests/services/test_learning_loop_e2e.py -q",
            },
            actor="analyst-a",
        )
        aid = action["action_id"]
        assert action["status"] == "open"
        assert action["review_record_id"] == rid
        assert (await review_svc.get_review_record(rid))["improvement_action_ids"] == [aid]
        in_progress = await review_svc.update_improvement_action(
            aid, {"status": "in_progress"}
        )
        assert in_progress["status"] == "in_progress"
        done = await review_svc.update_improvement_action(
            aid,
            {
                "status": "done",
                "linked_commit": "d496f108",
                "linked_file": "app/services/verification_service.py",
                "verified_at": "2026-12-17T10:00:00+08:00",
            },
        )
        assert done["status"] == "done"
        assert done["linked_commit"] == "d496f108"
        assert done["linked_file"] == "app/services/verification_service.py"
        assert done["verified_at"] == "2026-12-17T10:00:00+08:00"
        assert (await review_svc.get_improvement_action(aid))["status"] == "done"

        # ── 5. 提交复盘 → 审核通过 → promote 知识条目（pending_review）→ 审核通过 ──
        with pytest.raises(ReviewStateError):
            await review_svc.approve_review_record(rid, actor="admin")  # draft 不可直接通过
        submitted = await review_svc.submit_review_record(rid, actor="analyst-a")
        assert submitted["status"] == "submitted"
        approved_record = await review_svc.approve_review_record(rid, actor="admin")
        assert approved_record["status"] == "approved"

        lesson = (
            f"复盘经验教训（{SYMBOL_RIGHT}同型场景）：数据缺失与规则缺陷导致方向误判偏差，"
            "预测前须校验数据完整性与规则适用性，控制风险"
        )
        promoted = await review_svc.promote(
            rid,
            {
                "lesson": lesson,
                "tags": ["复盘", "数据缺失", "规则缺陷", LOOP_TAG],
                "confidence": 0.8,
            },
            actor="analyst-a",
        )
        entry = promoted["entry"]
        eid = entry["entry_id"]
        assert entry["review_status"] == "pending_review"
        assert entry["origin"] == "auto_draft"
        assert entry["lesson"] == lesson
        assert entry["confidence"] == pytest.approx(0.8)
        assert entry["version"] == 1
        assert entry["source"]["type"] == "review"
        assert entry["source"]["verification_id"] == vt1
        assert entry["source"]["task_id"] == at1
        assert entry["source"]["review_record_id"] == rid
        assert entry["source"]["symbol"] == SYMBOL_WRONG
        assert entry["source"]["market"] == "CN"
        assert entry["source"]["as_of_date"] == as_of
        assert entry["attribution"]["category"] == "data_missing"
        valid_from = entry["valid_from"]
        assert valid_from == (date.fromisoformat(as_of) + timedelta(days=1)).isoformat()
        assert entry["scene"]["horizon"] == "short"
        assert entry["applicability"]["markets"] == ["CN"]
        assert entry["applicability"]["horizons"] == ["short"]
        assert (await review_svc.get_review_record(rid))["knowledge_entry_ids"] == [eid]

        # 待审条目不参与检索
        pending_hit = await entry_svc.search_entries(
            "数据缺失 规则缺陷 方向误判", as_of=today_shanghai().isoformat(), tag=LOOP_TAG
        )
        assert pending_hit["entries"] == []

        approved_entry = await entry_svc.approve_entry(eid, actor="admin")
        assert approved_entry["review_status"] == "approved"
        assert approved_entry["reviewed_by"] == "admin"
        assert approved_entry["reviewed_at"]

        # ── 6. 后续同场景检索命中（关键词降级 + 真实 Chroma 语义路径）──
        query = "数据缺失 规则缺陷 方向误判"
        filters = {"market": "CN", "horizon": "short", "attribution_category": "data_missing", "tag": LOOP_TAG}
        search_day = today_shanghai().isoformat()
        hit = await entry_svc.search_entries(query, as_of=search_day, **filters)
        assert hit["semantic"] is False
        assert [e["entry_id"] for e in hit["entries"]] == [eid]
        assert eid in hit["injected_text"]
        assert hit["injected_chars"] == len(hit["injected_text"])

        # ── 7. as_of 防未来泄漏：创建时间门槛 + 生效日门槛（关键词与 Chroma）──
        # 7a) 条目今天才创建：历史 as_of（即使已到 valid_from 当天）不返回
        hist_created_gate = await entry_svc.search_entries(query, as_of=valid_from, **filters)
        assert hist_created_gate["entries"] == []

        # 7b) 模拟条目在 as_of 当日入库：created_at <= as_of，但 valid_from=次日 仍未生效
        await _set_created(db, eid, as_of)
        # 创建时间已回拨，但审批时刻仍是之后：历史时点下后来审批的知识不应命中
        hist_reviewed_later = await entry_svc.search_entries(query, as_of=valid_from, **filters)
        assert hist_reviewed_later["entries"] == []
        hist_reviewed_later_at_as_of = await entry_svc.search_entries(query, as_of=as_of, **filters)
        assert hist_reviewed_later_at_as_of["entries"] == []

        # 将本条测试记录的审批时刻置为模拟历史当日，再重跑原检索、注入、效果与全部原断言
        await _set_reviewed_at(db, eid, as_of)
        hist_valid_from_gate = await entry_svc.search_entries(query, as_of=as_of, **filters)
        assert hist_valid_from_gate["entries"] == []
        hist_on_effective = await entry_svc.search_entries(query, as_of=valid_from, **filters)
        assert [e["entry_id"] for e in hist_on_effective["entries"]] == [eid]
        hist_still_today = await entry_svc.search_entries(query, as_of=search_day, **filters)
        assert [e["entry_id"] for e in hist_still_today["entries"]] == [eid]

        # 真实 Chroma 语义路径（手工确定性向量写入 kb_entries，非 mock）
        doc_for_index = await entry_svc.get_entry(eid)
        assert kb_entries.index_entries([doc_for_index], embeddings=[[1.0, 0.0]]) == 1
        assert kb_entries.index_count() == 1
        sem_today = kb_entries.search_entries(
            "语义查询", as_of=search_day, query_embedding=[1.0, 0.0], min_score=0.35
        )
        assert sem_today["semantic"] is True
        assert [e["entry_id"] for e in sem_today["entries"]] == [eid]
        assert sem_today["entries"][0]["score"] == pytest.approx(1.0, abs=1e-6)
        sem_before_effective = kb_entries.search_entries(
            "语义查询", as_of=as_of, query_embedding=[1.0, 0.0], min_score=0.35
        )
        assert sem_before_effective["entries"] == []
        sem_on_effective = kb_entries.search_entries(
            "语义查询", as_of=valid_from, query_embedding=[1.0, 0.0], min_score=0.35
        )
        assert [e["entry_id"] for e in sem_on_effective["entries"]] == [eid]

        # ── 8. 后续验证任务：同场景分析命中经验并经真实工具注入并记录 ──
        calls2: list = []
        vsvc2 = VerificationService(
            analysis_runner=_make_runner(
                {
                    "signal": "Buy",
                    "confidence": 72.0,
                    "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
                    "summary": "复盘后再次验证：已校验数据完整性，短线看多",
                },
                calls2,
            )
        )
        task2 = await vsvc2.create_task(
            CreateVerificationRequest.model_validate(
                {
                    "symbol": SYMBOL_RIGHT,
                    "market": "CN",
                    "as_of_date": as_of,
                    "horizon": "short",
                    "parameters": {"range_mode": "target_based"},
                }
            ),
            "user-loop",
        )
        vt2 = task2["task_id"]
        at2 = task2["analysis_task_id"]
        analyzed2 = await vsvc2.run_analysis_task(vt2)
        assert analyzed2["status"] == "analyzed"
        scored2 = await vsvc2.score_task(vt2)
        assert scored2["scored"] is True
        out2 = scored2["task"]
        assert out2["outcome"]["return_pct"] == pytest.approx(8.0)
        assert out2["outcome"]["alpha_pct"] == pytest.approx(7.0)
        assert out2["prelim_score"]["direction_hit"] is True
        assert out2["prelim_score"]["range_hit"] is True
        assert out2["prelim_score"]["confidence_calibrated"] is True

        tool_day = today_shanghai().isoformat()
        raw_tool = await asyncio.to_thread(
            get_knowledge_base_brief,
            SYMBOL_RIGHT,
            tool_day,
            None,
            f"{at2}::market-analyst",
        )
        outer = json.loads(raw_tool)
        assert outer["status"] == "success", outer
        payload = json.loads(outer["data"])
        exp_ids = [e["entry_id"] for e in payload["experiences"]]
        assert eid in exp_ids
        assert payload["experience_section"] == "历史经验参考（只读）"
        assert payload["experience_semantic"] is False
        assert payload["experience_injected_chars"] == len(payload["experience_injected_text"])
        assert eid in payload["experience_injected_text"]
        assert payload["references"] == []

        logs = await entry_svc.list_injection_logs(task_id=at2)
        assert len(logs) == 1
        assert logs[0]["symbol"] == SYMBOL_RIGHT
        assert logs[0]["as_of"] == tool_day
        assert logs[0]["agent_key"] == "market-analyst"
        assert eid in logs[0]["entry_ids"]
        assert logs[0]["injected_chars"] == payload["experience_injected_chars"]
        assert (await entry_svc.get_entry(eid))["citation_count"] == 1

        # ── 9. 在线结算路径：register_from_result → settle_due 真实结算 ──
        online_task_id = f"online-loop-{uuid.uuid4().hex[:8]}"
        settle_svc = get_settlement_service()
        online_result = {
            "stock_symbol": SYMBOL_ONLINE,
            "market_type": "A股",
            "analysis_date": as_of,
            "horizon": "short",
            "structured_summary": {
                "final_signal": "Buy",
                "model_confidence": 68.0,
                "key_indicators": {"target_price": "10.7", "stop_loss": "9.8"},
                "analysis_summary": "在线分析：数据校验通过，短线看多。",
            },
        }
        registered = await settle_svc.register_from_result(
            online_task_id, "user-loop", online_result
        )
        assert registered == online_task_id
        online_pending = await db["decision_settlements"].find_one({"task_id": online_task_id})
        assert online_pending["channel"] == "online"
        assert online_pending["status"] == "pending"
        settle_stats = await settle_svc.settle_due()
        assert settle_stats["settled"] >= 1
        online_doc = await db["decision_settlements"].find_one(
            {"task_id": online_task_id, "channel": "online"}
        )
        assert online_doc["status"] == "settled"
        assert online_doc["entry_date"] == after[0]
        assert online_doc["exit_date"] == after[6]
        assert online_doc["return_pct"] == pytest.approx(8.0)
        assert online_doc["direction_hit"] is True

        # ── 10. 效果评估：注入前（在线结算在未注入组）→ 注入在线任务后对比 ──
        ev_before = await entry_svc.get_eval(as_of=today_shanghai().isoformat())
        assert ev_before["has_data"] is True
        assert ev_before["log_count"] == 1  # 仅 at2 工具注入
        assert ev_before["injected"]["n"] == 1  # vt2（via analysis_task_id 别名）
        assert ev_before["injected"]["hit_n"] == 1
        assert ev_before["injected"]["hit_rate"] == pytest.approx(1.0)
        assert ev_before["injected"]["avg_return_pct"] == pytest.approx(8.0)
        assert ev_before["not_injected"]["n"] == 2  # vt1 + 在线结算（channel=online）
        assert ev_before["not_injected"]["hit_n"] == 1
        assert ev_before["not_injected"]["hit_rate"] == pytest.approx(0.5)
        assert ev_before["not_injected"]["avg_return_pct"] == pytest.approx(0.5)

        injection_day = today_shanghai().isoformat()
        online_log = await entry_svc.record_injection(
            task_id=online_task_id,
            entry_ids=[eid],
            scores=[0.9],
            injected_chars=payload["experience_injected_chars"],
            symbol=SYMBOL_ONLINE,
            as_of=injection_day,
            agent_key="market-analyst",
        )
        assert online_log is not None
        assert online_log["as_of"] == injection_day
        assert (await entry_svc.get_entry(eid))["citation_count"] == 2

        # 日志写入可能跨零点，效果窗口须在写入完成后取值。
        ev = await entry_svc.get_eval(as_of=today_shanghai().isoformat())
        assert ev["has_data"] is True
        assert ev["log_count"] == 2
        assert ev["injected"]["n"] == 2  # vt2 + 在线结算
        assert ev["injected"]["hit_n"] == 2
        assert ev["injected"]["hit_rate"] == pytest.approx(1.0)
        assert ev["injected"]["avg_return_pct"] == pytest.approx(8.0)
        assert ev["not_injected"]["n"] == 1  # vt1
        assert ev["not_injected"]["hit_n"] == 0
        assert ev["not_injected"]["hit_rate"] == pytest.approx(0.0)
        assert ev["not_injected"]["avg_return_pct"] == pytest.approx(-7.0)
        assert ev["lift"]["hit_rate_diff"] == pytest.approx(1.0)
        assert ev["lift"]["avg_return_diff"] == pytest.approx(15.0)
        st = {s["entry_id"]: s for s in ev["entries"]}[eid]
        assert st["review_status"] == "approved"
        assert st["injection_count"] == 2
        assert st["cited_count"] == 2
        assert st["task_n"] == 2
        assert st["hit_n"] == 2
        assert st["hit_rate"] == pytest.approx(1.0)
        assert st["avg_return_pct"] == pytest.approx(8.0)
        assert st["lesson_preview"].startswith("复盘经验教训")

        # 追溯链：验证任务 → 报告 → 结算 → 审核 → 复盘 → 改进动作 → 知识条目
        assert (await db["verification_tasks"].find_one({"task_id": vt1}))["review"]["verdict"] == "inaccurate"
        assert (await db["review_records"].find_one({"record_id": rid}))["improvement_action_ids"] == [aid]
        assert (await db["knowledge_entries"].find_one({"entry_id": eid}))["source"]["review_record_id"] == rid
        # 今日日期上界校验仍有效
        assert date.fromisoformat(as_of) <= today_shanghai()
