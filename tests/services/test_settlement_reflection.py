"""验证真实结算记录在模型配置缺失、调用失败、重试封顶和无需反思时的状态。"""

from datetime import date, timedelta
from uuid import uuid4

import pytest

from app.data.storage.mongo.collections import get_collection_name
from app.engine.agents.utils.memory import ChromaDBManager
from app.llm.core.errors import MissingModelKeyError
from app.services.analysis.providers import create_analysis_config
from app.services.settlement_service import get_settlement_service
from tests.engine.test_outcome_reflector import unavailable_debate
from tests.services.test_settlement_service import _seed_rising_quotes, _summary
from tests.utils.environment import env_vars

pytestmark = pytest.mark.requires_db


async def register_and_settle(db, signal: str = "Buy", user_id: str = "u-reflection") -> dict:
    """在用例独占的库内登记一个决策，以完整交易日与行情走真实结算。"""
    symbol = "999752"
    start = date(2025, 3, 3)
    days = [(start + timedelta(days=n)).isoformat() for n in range(19) if n % 7 < 5]
    await db[get_collection_name("trade_calendar", "CN")].insert_many(
        [{"exchange": "SSE", "cal_date": day, "is_open": True} for day in days]
    )
    await _seed_rising_quotes(db, symbol, days[1:])
    svc = get_settlement_service()
    task_id = f"reflect-{uuid4().hex}"
    result = {
        "stock_symbol": symbol,
        "market_type": "A股",
        "analysis_date": days[0],
        "structured_summary": _summary(signal, 80.0),
    }
    assert await svc.register_from_result(task_id, user_id, result) == task_id
    assert (await svc.settle_due())["settled"] == 1
    record = await db.decision_settlements.find_one({"task_id": task_id})
    assert record["status"] == "settled" and record["return_pct"] is not None
    assert record["reflection_status"] is None
    return record


async def test_missing_model_does_not_spend_retries(threaded_mongo_db):
    db = threaded_mongo_db
    record = await register_and_settle(db)
    with env_vars({"ARK_API_KEY": " ", "ANALYST_MODEL": None, "DEBATE_MODEL": None}):
        with pytest.raises(MissingModelKeyError):
            await get_settlement_service().reflect_on_settlements()
    assert await db.decision_settlements.find_one({"_id": record["_id"]}) == record
    assert await db.knowledge_entries.count_documents({}) == 0


async def test_llm_failure_preserves_settlement_and_stops_after_three_attempts(threaded_mongo_db, caplog):
    db = threaded_mongo_db
    record = await register_and_settle(db, "Sell")
    svc = get_settlement_service()
    async with unavailable_debate(db):
        for attempt in range(1, 4):
            caplog.clear()
            assert await svc.reflect_on_settlements() == {"reflected": 0, "failed": 1}
            failures = [line for line in caplog.messages if "结果反思失败" in line]
            assert len(failures) == 1 and record["task_id"] in failures[0]
            updated = await db.decision_settlements.find_one({"_id": record["_id"]})
            assert updated == {**record, "reflection_status": "failed", "reflection_retry_count": attempt}
        assert await svc.reflect_on_settlements() == {"reflected": 0, "failed": 0}
    assert await db.decision_settlements.find_one({"_id": record["_id"]}) == updated
    assert await db.knowledge_entries.count_documents({}) == 0
    memory = ChromaDBManager().get_or_create_collection("trader_memory")
    assert memory.get(where={"task_id": record["task_id"]})["ids"] == []


def test_web_analysis_leaves_manual_chroma_memories_private():
    config = create_analysis_config(
        ["market"], "analyst", "debate", "openai", role_providers={"analyst": "openai", "debate": "openai"}
    )
    assert config["memory_enabled"] is False


async def test_hold_skipped_even_without_models(threaded_mongo_db):
    db = threaded_mongo_db
    record = await register_and_settle(db, "Hold")
    with env_vars({"ARK_API_KEY": " "}):
        assert await get_settlement_service().reflect_on_settlements() == {"reflected": 0, "failed": 0}
    assert await db.decision_settlements.find_one({"_id": record["_id"]}) == record
