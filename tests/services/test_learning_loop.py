"""学习闭环端到端测试（真实 MongoDB + 临时目录真实 Chroma，无 mock 库）。

闭环：验证任务（错误判定）→ 审核 → 复盘草稿 → 改进动作 → promote 入库
（pending_review）→ 审核通过 → search_entries 命中 → 注入记录 → eval 统计
（命中任务 vs 未命中任务的方向命中率/平均收益/样本数对比）。
另含分析工具 `get_knowledge_base_brief` 注入历史经验段落与台账的集成验证。
"""

import asyncio
import json
import uuid
from datetime import datetime, timezone

import pytest

from app.data.knowledge import entries as kb_entries
from app.engine.tools.datasources.knowledge import (
    get_knowledge_base_brief,
    validate_citations,
)
from app.models.review import PromoteRequest, ReviewRecordCreate
from app.models.verification import today_shanghai
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.services.review_service import (
    ReviewService,
    ReviewStateError,
    ReviewValidationError,
)

pytestmark = pytest.mark.requires_db

SYMBOL = "888801"
TOOL_SYMBOL = "888802"
CLEANUP_COLLECTIONS = (
    "knowledge_entries",
    "knowledge_entry_revisions",
    "knowledge_injection_logs",
    "review_records",
    "improvement_actions",
)


@pytest.fixture
async def loop_env(real_mongo_db, tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "KB_CHROMA_DIR", str(tmp_path / "kb_chroma"))
    kb_entries.reset_client()
    db = real_mongo_db
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": {"$in": [SYMBOL, TOOL_SYMBOL]}})
    entry_svc = KnowledgeEntryService()
    review_svc = ReviewService(entry_service=entry_svc)
    yield {"db": db, "entry_svc": entry_svc, "review_svc": review_svc}
    try:
        kb_entries.clear_index()
    finally:
        kb_entries.reset_client()
    for coll in CLEANUP_COLLECTIONS:
        await db[coll].delete_many({})
    await db["verification_tasks"].delete_many({"symbol": {"$in": [SYMBOL, TOOL_SYMBOL]}})


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


async def _seed_verification(
    db,
    *,
    task_id: str,
    analysis_task_id: str,
    symbol: str = SYMBOL,
    as_of_date: str = "2024-05-01",
    direction_hit: bool = False,
    return_pct: float = -3.2,
    verdict: str = "inaccurate",
    review_reason: str = "",
    controllable_factors=None,
    uncontrollable_factors=None,
) -> None:
    doc = {
        "task_id": task_id,
        "user_id": "user-v1",
        "symbol": symbol,
        "market": "CN",
        "as_of_date": as_of_date,
        "horizon": "short",
        "horizon_days": 7,
        "parameters": {},
        "status": "scored",
        "analysis_task_id": analysis_task_id,
        "report_id": None,
        "decision": {
            "signal": "Buy",
            "confidence": 78.0,
            "summary": "当时判断：盈利改善将驱动股价上行",
            "key_indicators": {"target_price": 12.5},
        },
        "outcome": {
            "settlement_status": "settled",
            "return_pct": return_pct,
            "benchmark_return_pct": -1.0,
            "alpha_pct": return_pct + 1.0,
            "actual_direction": "down" if not direction_hit else "up",
            "failure_reason": "数据缺失导致误判" if not direction_hit else None,
            "events": [],
        },
        "prelim_score": {
            "direction_hit": direction_hit,
            "range_hit": direction_hit,
            "confidence_calibrated": direction_hit,
        },
        "review": {
            "verdict": verdict,
            "reason": review_reason,
            "controllable_factors": list(controllable_factors or []),
            "uncontrollable_factors": list(uncontrollable_factors or []),
            "review_status": "reviewed" if review_reason else "pending",
            "reviewer": "analyst-a" if review_reason else None,
            "reviewed_at": _now_utc().isoformat() if review_reason else None,
        },
        "channel": "backtest",
        "error": None,
        "created_at": _now_utc(),
        "updated_at": _now_utc(),
    }
    await db["verification_tasks"].insert_one(doc)


class TestLearningLoop:
    async def test_full_loop_verification_to_eval(self, loop_env):
        db = loop_env["db"]
        entry_svc: KnowledgeEntryService = loop_env["entry_svc"]
        review_svc: ReviewService = loop_env["review_svc"]
        uid = uuid.uuid4().hex[:8]
        vt1 = f"vt-loop-{uid}"
        at1 = f"at-inj-{uid}"
        vt3 = f"vt-inj2-{uid}"
        at3 = f"at-inj3-{uid}"
        vt2 = f"vt-other-{uid}"
        at2 = f"at-other-{uid}"

        await _seed_verification(
            db, task_id=vt1, analysis_task_id=at1, return_pct=-3.2,
            direction_hit=False, verdict="inaccurate",
            review_reason="方向误判，数据缺失且规则未拦截",
            controllable_factors=["data_missing", "rule_defect"],
            uncontrollable_factors=["大盘系统性下跌"],
        )
        await _seed_verification(
            db, task_id=vt3, analysis_task_id=at3, as_of_date="2024-05-15",
            return_pct=4.0, direction_hit=True, verdict="accurate",
        )
        await _seed_verification(
            db, task_id=vt2, analysis_task_id=at2, as_of_date="2024-06-01",
            return_pct=-1.0, direction_hit=False, verdict="partial",
        )

        # 1) 从验证任务生成复盘草稿（幂等）
        record = await review_svc.create_from_verification(vt1, actor="analyst-a")
        rid = record["record_id"]
        assert record["status"] == "draft"
        assert record["verdict"] == "inaccurate"
        assert record["verification_id"] == vt1
        assert record["task_id"] == at1
        assert record["symbol"] == SYMBOL
        assert record["market"] == "CN"
        assert record["as_of_date"] == "2024-05-01"
        assert record["horizon"] == "short"
        assert "方向判断偏离" in record["why_wrong"]
        for fact in ("人工审核意见", "方向误判，数据缺失且规则未拦截", "标的涨跌 -3.20%"):
            assert record["summary"].count(fact) == 1
            assert fact not in record["why_right"] + record["why_wrong"]
        assert "判定 inaccurate" in record["summary"]
        # 验证任务因素 → 复盘因素枚举映射
        assert record["controllable_factors"] == ["data", "rule"]
        assert record["uncontrollable_factors"] == ["market_regime"]
        assert record["created_by"] == "analyst-a"
        again = await review_svc.create_from_verification(vt1, actor="analyst-b")
        assert again["record_id"] == rid
        assert await db["review_records"].count_documents({"verification_id": vt1}) == 1

        # 2) 编辑复盘记录
        updated = await review_svc.update_review_record(
            rid,
            {"why_wrong": record["why_wrong"] + "补充：应先完成数据完整性校验。"},
            actor="analyst-a",
        )
        assert "应先完成数据完整性校验" in updated["why_wrong"]

        # 3) 改进动作 + 状态流转 / 关联落点
        action = await review_svc.create_improvement_action(
            rid,
            {
                "type": "rule",
                "target": "app/engine/rules/data_check.py",
                "description": "分析前补齐数据完整性校验规则",
                "acceptance": "pytest tests/services/test_learning_loop.py -q",
            },
            actor="analyst-a",
        )
        aid = action["action_id"]
        assert action["status"] == "open"
        assert action["review_record_id"] == rid
        rec_after_action = await review_svc.get_review_record(rid)
        assert rec_after_action["improvement_action_ids"] == [aid]
        in_progress = await review_svc.update_improvement_action(
            aid, {"status": "in_progress"}
        )
        assert in_progress["status"] == "in_progress"
        done = await review_svc.update_improvement_action(
            aid,
            {
                "status": "done",
                "linked_commit": "abc1234",
                "linked_file": "app/engine/tools/datasources/knowledge.py",
                "verified_at": "2026-12-17T10:00:00+08:00",
            },
        )
        assert done["status"] == "done"
        assert done["linked_commit"] == "abc1234"
        assert done["linked_file"] == "app/engine/tools/datasources/knowledge.py"
        assert done["verified_at"] == "2026-12-17T10:00:00+08:00"
        fetched_action = await review_svc.get_improvement_action(aid)
        assert fetched_action["status"] == "done"

        # 4) 提交 → 审核通过
        with pytest.raises(ReviewStateError):
            await review_svc.approve_review_record(rid, actor="admin")  # draft 不可直接通过
        submitted = await review_svc.submit_review_record(rid, actor="analyst-a")
        assert submitted["status"] == "submitted"
        with pytest.raises(ReviewStateError):
            await review_svc.submit_review_record(rid, actor="analyst-a")  # 重复提交非法
        approved = await review_svc.approve_review_record(rid, actor="admin")
        assert approved["status"] == "approved"
        with pytest.raises(ReviewStateError):
            await review_svc.update_review_record(rid, {"summary": "改"}, actor="analyst-a")

        # 5) promote → 生成知识条目（pending_review）+ 回填 knowledge_entry_ids
        lesson = "复盘经验：数据缺失与规则缺陷导致方向误判，应先校验数据完整性并检验规则"
        promoted = await review_svc.promote(
            rid,
            {"lesson": lesson, "tags": ["数据缺失", "规则缺陷"], "confidence": 0.8},
            actor="analyst-a",
        )
        entry = promoted["entry"]
        eid = entry["entry_id"]
        assert entry["review_status"] == "pending_review"
        assert entry["origin"] == "auto_draft"
        assert entry["lesson"] == lesson
        assert entry["confidence"] == 0.8
        assert entry["version"] == 1
        assert entry["source"]["type"] == "review"
        assert entry["source"]["verification_id"] == vt1
        assert entry["source"]["task_id"] == at1
        assert entry["source"]["review_record_id"] == rid
        assert entry["source"]["symbol"] == SYMBOL
        assert entry["source"]["market"] == "CN"
        assert entry["source"]["as_of_date"] == "2024-05-01"
        assert entry["attribution"]["category"] == "data_missing"  # 由 controllable=data 推导
        assert entry["valid_from"] == "2024-05-02"  # as_of_date 次日
        assert entry["scene"]["horizon"] == "short"
        assert entry["applicability"]["markets"] == ["CN"]
        assert entry["applicability"]["horizons"] == ["short"]
        rec_promoted = await review_svc.get_review_record(rid)
        assert rec_promoted["knowledge_entry_ids"] == [eid]

        # 待审条目不参与检索
        pending_search = await entry_svc.search_entries("数据缺失 规则缺陷 方向误判", as_of=today_shanghai().isoformat())
        assert pending_search["entries"] == []

        # 6) 审核通过 → search_entries 命中
        approved_entry = await entry_svc.approve_entry(eid, actor="admin")
        assert approved_entry["review_status"] == "approved"
        as_of_today = today_shanghai().isoformat()
        hit_result = await entry_svc.search_entries(
            "数据缺失 规则缺陷 方向误判", as_of=as_of_today
        )
        assert hit_result["semantic"] is False
        assert [e["entry_id"] for e in hit_result["entries"]] == [eid]
        assert "数据缺失" in hit_result["injected_text"]

        # as-of 防前视：历史时点（条目之后创建/之后生效）检索不到
        old_result = await entry_svc.search_entries(
            "数据缺失 规则缺陷 方向误判", as_of="2024-05-01"
        )
        assert old_result["entries"] == []

        # 7) 注入记录（两个注入任务 vt1/vt3；未命中任务 vt2）
        for task_id in (at1, at3):
            log = await entry_svc.record_injection(
                task_id=task_id,
                entry_ids=[eid],
                scores=[0.85],
                injected_chars=hit_result["injected_chars"],
                symbol=SYMBOL,
                as_of="2024-05-02",
                agent_key="market-analyst",
            )
            assert log is not None
        assert (await entry_svc.get_entry(eid))["citation_count"] == 2

        # 8) eval 统计：注入任务 vs 未注入任务
        ev = await entry_svc.get_eval()
        assert ev["has_data"] is True
        assert ev["log_count"] == 2
        assert ev["injected"]["n"] == 2
        assert ev["injected"]["hit_n"] == 1
        assert ev["injected"]["hit_rate"] == pytest.approx(0.5)
        assert ev["injected"]["avg_return_pct"] == pytest.approx(0.4)
        assert ev["not_injected"]["n"] == 1
        assert ev["not_injected"]["hit_n"] == 0
        assert ev["not_injected"]["hit_rate"] == pytest.approx(0.0)
        assert ev["not_injected"]["avg_return_pct"] == pytest.approx(-1.0)
        assert ev["lift"]["hit_rate_diff"] == pytest.approx(0.5)
        assert ev["lift"]["avg_return_diff"] == pytest.approx(1.4)
        entry_stats = ev["entries"]
        assert len(entry_stats) == 1
        st = entry_stats[0]
        assert st["entry_id"] == eid
        assert st["injection_count"] == 2
        assert st["cited_count"] == 2
        assert st["task_n"] == 2
        assert st["hit_n"] == 1
        assert st["hit_rate"] == pytest.approx(0.5)
        assert st["avg_return_pct"] == pytest.approx(0.4)

    async def test_promote_overrides_and_validation(self, loop_env):
        review_svc: ReviewService = loop_env["review_svc"]
        # 手动创建复盘记录（无验证任务）
        record = await review_svc.create_review_record(
            ReviewRecordCreate(
                symbol="600519", market="CN", as_of_date="2024-08-01", horizon="mid",
                verdict="partial",
                why_right="行业景气判断正确", why_wrong="估值切换节奏偏慢",
                controllable_factors=["prompt"], uncontrollable_factors=["market_regime"],
                summary="估值节奏把握不足",
            ),
            actor="analyst-b",
        )
        rid = record["record_id"]
        assert record["status"] == "draft"
        result = await review_svc.promote(
            rid,
            PromoteRequest(
                lesson="主观判断需结合估值节奏，避免线性外推",
                origin="human",
                category="reasoning_bias",
                sub_category="锚定效应",
                detail="过度锚定历史估值",
                tags=["估值", "节奏"],
                confidence=0.9,
                valid_from="2025-01-01",
                valid_until="2025-12-31",
                industry="白酒",
                market_regime="牛市",
                strategy="价值",
            ),
            actor="analyst-b",
        )
        entry = result["entry"]
        assert entry["origin"] == "human"
        assert entry["review_status"] == "pending_review"
        assert entry["attribution"]["category"] == "reasoning_bias"
        assert entry["attribution"]["sub_category"] == "锚定效应"
        assert entry["attribution"]["detail"] == "过度锚定历史估值"
        assert entry["scene"]["industry"] == "白酒"
        assert entry["scene"]["market_regime"] == "牛市"
        assert entry["scene"]["strategy"] == "价值"
        assert entry["valid_from"] == "2025-01-01"
        assert entry["valid_until"] == "2025-12-31"
        assert entry["confidence"] == 0.9
        assert entry["tags"] == ["估值", "节奏"]
        assert entry["applicability"]["industries"] == ["白酒"]
        assert entry["applicability"]["strategies"] == ["价值"]

        # 无内容可沉淀的复盘记录 → promote 校验失败
        empty = await review_svc.create_review_record(
            ReviewRecordCreate(symbol="600519", market="CN", as_of_date="2024-08-01"),
            actor="analyst-b",
        )
        with pytest.raises(ReviewValidationError):
            await review_svc.promote(empty["record_id"], None, actor="analyst-b")
        assert await review_svc.get_review_record(empty["record_id"]) is not None

    async def test_create_from_verification_missing_raises(self, loop_env):
        review_svc: ReviewService = loop_env["review_svc"]
        from app.services.review_service import ReviewNotFoundError

        with pytest.raises(ReviewNotFoundError):
            await review_svc.create_from_verification("vt-not-exist-xyz", actor="u")


class TestAgentToolExperienceInjection:
    async def test_tool_injects_approved_experience_and_logs(self, loop_env):
        db = loop_env["db"]
        entry_svc: KnowledgeEntryService = loop_env["entry_svc"]

        lesson = "复盘经验：数据缺失与规则缺陷导致预测偏差，应校验数据风险与归因教训"
        approved = await entry_svc.create_entry(
            {
                "source": {"type": "review", "symbol": TOOL_SYMBOL, "market": "CN", "as_of_date": "2024-01-05"},
                "scene": {"horizon": "short"},
                "attribution": {"category": "data_missing"},
                "lesson": lesson,
                "tags": ["复盘"],
                "confidence": 0.8,
                "origin": "human",
                "review_status": "approved",
            },
            actor="admin",
        )
        # 草稿条目不得被注入
        draft = await entry_svc.create_entry(
            {
                "source": {"type": "review", "symbol": TOOL_SYMBOL, "market": "CN"},
                "attribution": {"category": "data_missing"},
                "lesson": lesson,
                "tags": ["复盘"],
            },
            actor="admin",
        )

        tool_day = today_shanghai().isoformat()
        raw = await asyncio.to_thread(
            get_knowledge_base_brief, TOOL_SYMBOL, tool_day, None, f"task-tool-{TOOL_SYMBOL}::market"
        )
        outer = json.loads(raw)
        assert outer["status"] == "success", outer
        payload = json.loads(outer["data"])
        experiences = payload["experiences"]
        entry_ids = [e["entry_id"] for e in experiences]
        assert approved["entry_id"] in entry_ids
        assert draft["entry_id"] not in entry_ids
        assert payload["experience_section"] == "历史经验参考（只读）"
        assert payload["experience_semantic"] is False
        assert payload["experience_injected_chars"] == len(payload["experience_injected_text"])
        assert approved["entry_id"] in payload["experience_injected_text"]
        assert payload["experience_rule"]
        # 新闻语料引用体系不受影响：references 为空，经验文本不含 [序号]
        assert payload["references"] == []
        cleaned, stats = validate_citations("结论 [1] 与经验参考", [])
        assert "[1]" not in cleaned and stats["invalid_count"] == 1

        logs = await db["knowledge_injection_logs"].find(
            {"task_id": f"task-tool-{TOOL_SYMBOL}"}, {"_id": 0}
        ).to_list(length=None)
        assert len(logs) == 1
        assert logs[0]["agent_key"] == "market"
        assert logs[0]["symbol"] == TOOL_SYMBOL
        assert logs[0]["as_of"] == tool_day
        assert approved["entry_id"] in logs[0]["entry_ids"]
        assert logs[0]["injected_chars"] == payload["experience_injected_chars"]
        # 注入后 citation_count 递增
        assert (await entry_svc.get_entry(approved["entry_id"]))["citation_count"] == 1
        assert (await entry_svc.get_entry(draft["entry_id"]))["citation_count"] == 0

    async def test_tool_as_of_history_excludes_future_entries(self, loop_env):
        """分析日期早于条目 valid_from / created_at 时，工具不注入该条经验。"""
        entry_svc: KnowledgeEntryService = loop_env["entry_svc"]
        await entry_svc.create_entry(
            {
                "source": {"type": "review", "symbol": TOOL_SYMBOL, "market": "CN", "as_of_date": "2024-01-05"},
                "attribution": {"category": "data_missing"},
                "lesson": "复盘经验：数据缺失与规则缺陷导致预测偏差，应校验数据风险与归因教训",
                "valid_from": "2024-01-06",
                "confidence": 0.8,
                "review_status": "approved",
            },
            actor="admin",
        )
        raw = await asyncio.to_thread(
            get_knowledge_base_brief, TOOL_SYMBOL, "2024-01-01", None, "task-old::market"
        )
        # 无新闻语料且无经验 → no_data（与既有缺口行为一致）
        outer = json.loads(raw)
        assert outer["status"] == "no_data"
