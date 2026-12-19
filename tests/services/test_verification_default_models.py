"""验证任务默认模型解析：未显式传模型时写入可用的引擎默认模型（真实测试库）。"""

import uuid

import pytest

from app.models.verification import CreateVerificationRequest
from app.services.verification_service import VerificationService

pytestmark = pytest.mark.requires_db


@pytest.mark.asyncio
async def test_create_task_fills_default_models_from_engine_config(threaded_mongo_db):
    db = threaded_mongo_db
    marker = f"u-models-{uuid.uuid4().hex[:8]}"
    # 同步解析与异步创建任务共用一份空白测试库，与整套测试的运行顺序无关。
    assert not await db.system_configs.count_documents({})
    await db.system_configs.insert_one(
        {
            "is_active": True,
            "version": 1,
            "system_settings": {},
            "llm_configs": [
                {
                    "model_name": "test-verif-model",
                    "provider": "openai",
                    "enabled": True,
                    "api_key": "test-key",
                    "api_base": "http://127.0.0.1:9/v1",
                }
            ],
        }
    )
    svc = VerificationService()
    req = CreateVerificationRequest(
        symbol="999771",
        market="CN",
        as_of_date="2026-12-04",
        horizon="short",
        parameters={"horizon": "short", "range_mode": "target_based"},
    )
    try:
        out = await svc.create_task(req, marker)
        params = out["parameters"]
        assert params.get("analyst_model") == "test-verif-model"
        assert params.get("debate_model") == "test-verif-model"
        # 落库快照与返回一致，执行阶段 _build_analysis_request 会带上模型
        doc = await svc._coll().find_one({"task_id": out["task_id"]})
        assert doc["parameters"]["analyst_model"] == params["analyst_model"]
        assert doc["parameters"]["debate_model"] == params["debate_model"]
    finally:
        await db.verification_tasks.delete_many({"user_id": marker})
        await db.analysis_tasks.delete_many({"user_id": marker})
