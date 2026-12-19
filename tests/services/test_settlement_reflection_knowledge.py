"""结算教训的审核、来源和幂等性。成功生成链路只使用真实配置的模型。"""

import asyncio

import pytest

from app.engine.agents.utils.memory import ChromaDBManager
from app.services.knowledge_entry_service import KnowledgeEntryService
from app.services.settlement_service import get_settlement_service
from tests.llm.test_usage_recording_hooks import ledger as ledger
from tests.services.test_settlement_reflection import register_and_settle
from tests.utils.environment import env_vars

pytestmark = pytest.mark.requires_db


async def _check_pending_draft(db, record, lesson=None):
    entries = await db.knowledge_entries.find({"source.task_id": record["task_id"]}).to_list(length=2)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["entry_id"].startswith("kb-")
    assert entry["lesson"].strip()
    if lesson is not None:
        assert entry["lesson"] == lesson
    assert entry["origin"] == "auto_draft"
    assert entry["review_status"] == "pending_review"
    assert entry["tags"] == ["settlement-reflection"]
    assert entry["source"]["type"] == "analysis"
    assert entry["source"]["task_id"] == record["task_id"]
    assert entry["source"]["symbol"] == record["symbol"]
    assert entry["source"]["market"] == "CN"
    assert entry["source"]["as_of_date"] == record["decision_date"]
    assert entry["scene"]["horizon"] == "short"
    assert "settlement-reflection" in entry["scene"]["tags"]
    assert entry["attribution"]["category"] == "other"
    assert f"收益 {record['return_pct']}%" in entry["attribution"]["detail"]
    assert entry["applicability"]["markets"] == ["CN"]
    assert entry["applicability"]["horizons"] == ["short"]
    revs = await db.knowledge_entry_revisions.find({"entry_id": entry["entry_id"]}).to_list(length=2)
    assert len(revs) == 1
    assert revs[0]["snapshot"]["lesson"] == entry["lesson"]
    assert revs[0]["actor"] == "settlement_reflector"

    found = await KnowledgeEntryService().search_entries("", tag="settlement-reflection")
    assert found["entries"] == []
    return entry


async def test_concurrent_draft_writes_preserve_review_edits(threaded_mongo_db):
    """独立验证入库契约，使用真实结算数据生成复核说明，不调用模型。"""
    db = threaded_mongo_db
    record = await register_and_settle(db)
    svc = get_settlement_service()
    note = f"复核 {record['signal']} 信号的 {record['horizon_days']} 日收益 {record['return_pct']}%。"
    ids = await asyncio.gather(*(svc._create_reflection_knowledge_draft(record, note) for _ in range(3)))
    entry = await _check_pending_draft(db, record, note)
    assert ids == [entry["entry_id"]] * 3

    revised = await KnowledgeEntryService().update_entry(
        entry["entry_id"], {"lesson": f"{note} 单次样本不足以调整置信度。"}, actor="reviewer"
    )
    assert await svc._create_reflection_knowledge_draft(record, note) == entry["entry_id"]
    assert await KnowledgeEntryService().get_entry(entry["entry_id"]) == revised
    assert await db.knowledge_entry_revisions.count_documents({"entry_id": entry["entry_id"]}) == 2


@pytest.mark.ai
async def test_reflection_requires_review(threaded_mongo_db, ledger, require_model_config):
    """不同用户的结算分开记账。模型草稿必须经复核才能进入经验检索。"""
    db = threaded_mongo_db
    svc = get_settlement_service()
    original = await register_and_settle(db)
    task_id = original["task_id"]
    other_task = f"{task_id}-sell"
    assert await svc.register_from_result(
        other_task, "u-sell", {
            "stock_symbol": original["symbol"],
            "market_type": "A股",
            "analysis_date": original["decision_date"],
            "structured_summary": {"final_signal": "Sell", "analysis_summary": "短线动能转弱，预计出现回落。"},
        }
    ) == other_task
    assert (await svc.settle_due())["settled"] == 1
    memory = ChromaDBManager().get_or_create_collection("trader_memory")
    knowledge = KnowledgeEntryService()
    with require_model_config(), env_vars({"TOKEN_USAGE_RECORDING_ENABLED": "true"}):
        stats = await svc.reflect_on_settlements()
    assert stats == {"reflected": 2, "failed": 0, "knowledge_drafts": 2}
    for task, owner, signal in [(task_id, original["user_id"], "Buy"), (other_task, "u-sell", "Sell")]:
        doc = await db.decision_settlements.find_one({"task_id": task})
        assert doc["reflection_status"] == "done" and doc["reflected_at"] is not None
        assert doc["reflection_retry_count"] == 0 and doc["status"] == "settled"
        assert memory.get(where={"task_id": task})["ids"] == []
        entry = await _check_pending_draft(db, doc)
        assert doc["reflection_entry_id"] == entry["entry_id"]
        assert signal in entry["attribution"]["detail"]
        assert ("置信度" in entry["attribution"]["detail"]) == (task == task_id)
        async with asyncio.timeout(5):
            while not (usage := await ledger.find_one({"task_id": task, "agent_key": "reflection_outcome"})):
                await asyncio.sleep(0.05)
        assert usage["phase"] == "reflection" and usage["user_id"] == owner

    assert await svc.reflect_on_settlements() == {"reflected": 0, "failed": 0}
    entry_id = entry["entry_id"]
    approved = await knowledge.approve_entry(entry_id, actor="reviewer")
    filters = {"tag": "settlement-reflection", "symbol": original["symbol"]}
    try:
        past = await knowledge.search_entries("", as_of=original["exit_date"], **filters)
        assert past["entries"] == []
        visible = await knowledge.search_entries("", **filters)
        assert [item["entry_id"] for item in visible["entries"]] == [entry_id]
        assert entry["lesson"] in visible["injected_text"]
        await db.decision_settlements.update_one({"task_id": other_task}, {"$set": {"reflection_status": None}})
        assert (await svc.reflect_on_settlements())["reflected"] == 1
        assert await knowledge.get_entry(entry_id) == approved
        assert memory.get(where={"task_id": other_task})["ids"] == []
    finally:
        await knowledge.expire_entry(entry_id, actor="reviewer")
    assert (await knowledge.search_entries("", **filters))["entries"] == []


@pytest.mark.ai
async def test_invalid_reflection_source_is_retryable(threaded_mongo_db, require_model_config, caplog):
    """来源不符合知识库日期约束时，不能把未写入的草稿报为完成。"""
    db = threaded_mongo_db
    record = await register_and_settle(db)
    task_id = record["task_id"]
    await db.decision_settlements.update_one({"task_id": task_id}, {"$set": {"decision_date": "bad-date"}})
    with require_model_config():
        assert await get_settlement_service().reflect_on_settlements() == {"reflected": 0, "failed": 1}
    assert any("草稿创建失败" in line and task_id in line for line in caplog.messages)
    assert await db.knowledge_entries.count_documents({"source.task_id": task_id}) == 0
    updated = await db.decision_settlements.find_one({"_id": record["_id"]})
    assert updated == {**record, "decision_date": "bad-date", "reflection_status": "failed", "reflection_retry_count": 1}
    assert ChromaDBManager().get_or_create_collection("trader_memory").get(where={"task_id": task_id})["ids"] == []
