"""任务结果读取契约：/result 的上游数据必须带 structured_summary（真实 Mongo I/O）。"""

import uuid

import pytest

pytestmark = pytest.mark.requires_db


@pytest.fixture
async def real_mongo_db():
    import app.core.database as db_module
    from app.data.core.interface import DataInterface
    from app.data.storage.mongo.client import reset_client

    reset_client()
    await db_module.db_manager.init_mongodb()
    db_module.mongo_client = db_module.db_manager.mongo_client
    db_module.mongo_db = db_module.db_manager.mongo_db
    await DataInterface.get_instance().ensure_indexes()
    yield db_module.get_mongo_db()
    await db_module.db_manager.close_connections()
    db_module.mongo_client = None
    db_module.mongo_db = None
    reset_client()


async def test_get_task_result_data_includes_structured_summary_from_report(real_mongo_db):
    from app.services.analysis import AnalysisService

    db = real_mongo_db
    task_id = f"test-result-{uuid.uuid4().hex[:8]}"
    summary = {
        "data_cutoff": "2026-12-17",
        "freshness": {"daily_quotes": "fresh"},
        "uncertainty": "测试不确定性",
        "non_investment_advice": True,
        "experience_refs": [],
        "data_sources": [{"domain": "daily_quotes", "source": "test", "as_of": "2026-12-16"}],
        "final_signal": "Hold",
        "model_confidence": 55,
    }
    await db.analysis_reports.insert_one(
        {
            "task_id": task_id,
            "analysis_id": f"000001_{task_id}",
            "stock_symbol": "000001",
            "analysis_date": "2026-12-17",
            "summary": "测试摘要",
            "reports": {"market_report": "content"},
            "decision": {"action": "持有"},
            "structured_summary": summary,
            "created_at": "2026-12-17",
        }
    )
    try:
        data = await AnalysisService().get_task_result_data(task_id, None)
        assert data is not None
        assert data["source"] == "mongodb"
        assert data["structured_summary"] == summary
    finally:
        await db.analysis_reports.delete_many({"task_id": task_id})
        await db.analysis_tasks.delete_many({"task_id": task_id})


def test_derive_confidence_and_risk_from_structured_summary():
    from app.services.analysis.executor import _derive_confidence_and_risk

    dec = {"action": "持有", "confidence": 0.72, "risk_score": 0.6}
    ss = {"model_confidence": 55.0, "risk_assessment": {"level": "Medium", "score": 6.5}}
    assert _derive_confidence_and_risk(dec, ss) == (55.0, "中等")
    assert _derive_confidence_and_risk({"confidence_score": 80, "risk_level": "高"}, ss) == (80.0, "高")
    assert _derive_confidence_and_risk(dec, {"model_confidence": 40, "risk_assessment": {"level": "High"}}) == (40.0, "高")
    assert _derive_confidence_and_risk(dec, {}) == (0.0, "中等")
