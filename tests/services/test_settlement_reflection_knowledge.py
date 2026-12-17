"""结算反思 → trader_memory + knowledge_entries 草稿双写测试（真实 MongoDB/Chroma，无 mock 库）。

覆盖 reflect_on_settlements：
- 教训写入 trader_memory 的链路照旧（metadata.resolution_date == exit_date）；
- 同步生成 knowledge_entries 草稿（origin=auto_draft / review_status=pending_review，
  source/scene/attribution/tags 字段正确），草稿不进入检索注入；
- 同一结算记录重复 reflect 不生成重复条目；
- 草稿创建失败不影响 reflection_status=done 与 trader_memory 写入。
"""

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.engine.agents.postprocess.reflector import Reflector
from app.engine.agents.utils.memory import FinancialSituationMemory
from app.engine.default_config import DEFAULT_CONFIG
from app.engine.prompts.parts import OUTCOME_REFLECTION_SYSTEM_PROMPT
from app.llm.core.base import BaseLLMClient, StreamEvent
from app.llm.core.types import ChatResponse, Message, Role, StopReason, TextBlock
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.services.settlement_service import get_settlement_service

pytestmark = pytest.mark.requires_db

FAKE_STOCK = "999752"
MEMORY_COLL = "trader_memory"


class ScriptedLLM(BaseLLMClient):
    """按脚本返回教训的记录型客户端（真实类，非 mock 库）。"""

    protocol = "openai"

    def __init__(self, script: list):
        self.model = "scripted-outcome-model"
        self.script = list(script)
        self.calls: list[str] = []

    async def chat(self, messages, *, system=None, tools=None, max_tokens=4096, temperature=None, **kwargs):
        if not self.script:
            raise AssertionError("ScriptedLLM 脚本耗尽")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        self.calls.append(messages[-1].content)
        assert system == OUTCOME_REFLECTION_SYSTEM_PROMPT
        return ChatResponse(
            message=Message(role=Role.ASSISTANT, content=[TextBlock(text=item)]),
            stop_reason=StopReason.END_TURN,
        )

    async def chat_stream(self, messages, **kwargs):
        resp = await self.chat(messages, **kwargs)
        yield StreamEvent("message", response=resp)

    async def count_tokens(self, messages):
        return 1


def _task_id(prefix: str) -> str:
    return f"test-reflect-kb-{prefix}-{uuid.uuid4().hex[:8]}"


def _summary(signal: str = "Buy", confidence: float = 80.0) -> dict:
    return {
        "final_signal": signal,
        "model_confidence": confidence,
        "key_indicators": {},
        "analysis_summary": "基本面与市场结构共振，短线动能占优。",
    }


async def _seed_rising(db, symbol: str, days: list, start_price: float = 10.0):
    price = start_price
    prev = round(start_price - 0.05, 2)
    closes = {}
    for d in days:
        await db[get_collection_name("daily_quotes", "CN")].update_one(
            {"symbol": symbol, "trade_date": d},
            {
                "$set": {
                    "symbol": symbol,
                    "trade_date": d,
                    "period": "daily",
                    "open": price,
                    "high": round(price + 0.08, 2),
                    "low": round(price - 0.05, 2),
                    "close": round(price + 0.04, 2),
                    "pre_close": prev,
                    "change": 0.05,
                    "pct_chg": 0.5,
                    "volume": 1_000_000.0,
                    "amount": 10_000_000.0,
                }
            },
            upsert=True,
        )
        closes[d] = round(price + 0.04, 2)
        prev = closes[d]
        price = round(price + 0.06, 2)
    return closes


async def _cleanup_rows(db):
    edocs = await db["knowledge_entries"].find(
        {"source.symbol": FAKE_STOCK}, {"entry_id": 1}
    ).to_list(length=None)
    eids = [d["entry_id"] for d in edocs if d.get("entry_id")]
    if eids:
        await db["knowledge_entry_revisions"].delete_many({"entry_id": {"$in": eids}})
        await db["knowledge_entries"].delete_many({"entry_id": {"$in": eids}})
    await db["knowledge_injection_logs"].delete_many({"symbol": FAKE_STOCK})
    await db["decision_settlements"].delete_many({"symbol": FAKE_STOCK})
    await db[get_collection_name("daily_quotes", "CN")].delete_many({"symbol": FAKE_STOCK})
    try:
        mem = FinancialSituationMemory(MEMORY_COLL, dict(DEFAULT_CONFIG))
        mem.situation_collection.delete(where={"symbol": FAKE_STOCK})
    except Exception:
        pass


@pytest.fixture(autouse=True)
async def _cleanup(real_mongo_db):
    await _cleanup_rows(real_mongo_db)
    yield
    await _cleanup_rows(real_mongo_db)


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
    return sorted(r["cal_date"] for r in rows if r.get("is_open"))


async def _register_and_settle(svc, trade_days, db) -> str:
    await _seed_rising(db, FAKE_STOCK, trade_days[-14:])
    task_id = _task_id("ok")
    await svc.register_from_result(
        task_id, "u-test",
        {
            "stock_symbol": FAKE_STOCK,
            "market_type": "A股",
            "analysis_date": trade_days[-15],
            "structured_summary": _summary("Buy", 80.0),
        },
    )
    await svc.settle_due()
    return task_id


class TestReflectionKnowledgeDraft:
    async def test_reflection_creates_pending_knowledge_draft_and_memory(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        svc = get_settlement_service()
        task_id = await _register_and_settle(svc, trade_days, db)
        settle = await db["decision_settlements"].find_one({"task_id": task_id})
        assert settle["status"] == "settled"
        assert settle["reflection_status"] is None

        lesson = "教训：高置信 Buy 在 7 日窗口跑赢，延续该路径并校准置信度。"
        llm = ScriptedLLM([lesson])
        stats = await svc.reflect_on_settlements(reflector_factory=lambda: Reflector(llm))
        assert stats["reflected"] >= 1
        assert stats["knowledge_drafts"] >= 1

        # trader_memory 写入路径照旧
        doc = await db["decision_settlements"].find_one({"task_id": task_id})
        assert doc["reflection_status"] == "done"
        assert doc["reflected_at"] is not None
        mem = FinancialSituationMemory(MEMORY_COLL, dict(DEFAULT_CONFIG))
        got = mem.situation_collection.get(where={"symbol": FAKE_STOCK}, include=["metadatas"])
        assert len(got["metadatas"]) >= 1
        assert got["metadatas"][0]["resolution_date"] == doc["exit_date"]

        # knowledge_entries 新增 1 条草稿，字段正确
        entries = await db["knowledge_entries"].find({"source.task_id": task_id}).to_list(length=None)
        assert len(entries) == 1
        entry = entries[0]
        assert entry["entry_id"].startswith("kb-")
        assert entry["lesson"] == lesson
        assert entry["origin"] == "auto_draft"
        assert entry["review_status"] == "pending_review"
        assert entry["tags"] == ["settlement-reflection"]
        assert entry["source"]["type"] == "analysis"
        assert entry["source"]["task_id"] == task_id
        assert entry["source"]["symbol"] == FAKE_STOCK
        assert entry["source"]["market"] == "CN"
        assert entry["source"]["as_of_date"] == doc["decision_date"]
        assert entry["scene"]["horizon"] == "short"
        assert "settlement-reflection" in entry["scene"]["tags"]
        assert entry["attribution"]["category"] == "other"
        assert entry["applicability"]["markets"] == ["CN"]
        assert entry["applicability"]["horizons"] == ["short"]
        # 修订快照同步落库
        revs = await db["knowledge_entry_revisions"].find(
            {"entry_id": entry["entry_id"]}
        ).to_list(length=None)
        assert len(revs) == 1
        assert revs[0]["snapshot"]["lesson"] == lesson

        # 未审核草稿不进入检索结果（approved 过滤）
        entry_svc = KnowledgeEntryService()
        res = await entry_svc.search_entries("", tag="settlement-reflection")
        assert res["entries"] == []
        assert entry["entry_id"] not in [e["entry_id"] for e in res["entries"]]

    async def test_repeated_reflect_same_settlement_no_duplicate_draft(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        svc = get_settlement_service()
        task_id = await _register_and_settle(svc, trade_days, db)

        first_lesson = "教训一：首次反思生成草稿。"
        await svc.reflect_on_settlements(
            reflector_factory=lambda: Reflector(ScriptedLLM([first_lesson]))
        )
        entries_before = await db["knowledge_entries"].find(
            {"source.task_id": task_id}
        ).to_list(length=None)
        assert len(entries_before) == 1

        # 模拟同一结算记录被再次反思（重置 reflection_status）
        await db["decision_settlements"].update_one(
            {"task_id": task_id}, {"$set": {"reflection_status": None}}
        )
        await svc.reflect_on_settlements(
            reflector_factory=lambda: Reflector(ScriptedLLM(["教训二：重复反思不应新建草稿。"]))
        )
        entries_after = await db["knowledge_entries"].find(
            {"source.task_id": task_id}
        ).to_list(length=None)
        assert len(entries_after) == 1
        assert entries_after[0]["entry_id"] == entries_before[0]["entry_id"]
        assert entries_after[0]["lesson"] == first_lesson

    async def test_draft_failure_keeps_reflection_done_and_memory_written(
        self, real_mongo_db, trade_days
    ):
        db = real_mongo_db
        svc = get_settlement_service()
        # decision_date 非 ISO 日期 → 知识草稿模型校验失败；其余链路正常
        bad_task_id = _task_id("bad-date")
        await db["decision_settlements"].insert_one(
            {
                "task_id": bad_task_id,
                "user_id": "u-test",
                "symbol": FAKE_STOCK,
                "market": "CN",
                "decision_date": "bad-date",
                "signal": "Buy",
                "stated_confidence": 70.0,
                "horizon_days": 7,
                "channel": "online",
                "status": "settled",
                "return_pct": 1.0,
                "alpha_pct": 0.5,
                "direction_hit": True,
                "exit_date": trade_days[-1],
                "decision_summary": "测试反思输入",
                "reflection_status": None,
                "reflection_retry_count": 0,
                "settled_at": datetime.now(timezone.utc),
            }
        )

        lesson = "教训：校验失败时草稿丢失，但记忆与反思状态不受影响。"
        stats = await svc.reflect_on_settlements(
            reflector_factory=lambda: Reflector(ScriptedLLM([lesson]))
        )
        assert stats["reflected"] >= 1
        doc = await db["decision_settlements"].find_one({"task_id": bad_task_id})
        assert doc["reflection_status"] == "done"
        mem = FinancialSituationMemory(MEMORY_COLL, dict(DEFAULT_CONFIG))
        got = mem.situation_collection.get(where={"symbol": FAKE_STOCK}, include=["metadatas"])
        assert len(got["metadatas"]) >= 1
        assert await db["knowledge_entries"].count_documents({"source.task_id": bad_task_id}) == 0
