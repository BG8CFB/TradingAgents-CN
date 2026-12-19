"""单股任务创建 parameters 落库集成测试（真实 MongoDB，无 mock）

覆盖：create_analysis_task 后 analysis_tasks 文档内 parameters 完整落库
（对齐批量链路 insert_many 行为），get_task_overview 返回值与落库一致。
"""

from datetime import datetime

import pytest

from app.models.analysis import AnalysisParameters, SingleAnalysisRequest
from app.services.analysis import get_analysis_service

TEST_USER_ID = "507f1f77bcf86cd799439011"


@pytest.fixture(autouse=True)
async def _isolate_settings(threaded_mongo_db):
    """任务快照的同步与异步读取绑定同一空白库，缓存不得跨案例生效。"""
    from app.services.config_provider import provider

    provider.invalidate()
    try:
        yield
    finally:
        provider.invalidate()


@pytest.mark.requires_db
class TestTaskParametersPersist:
    async def test_parameters_persisted_in_mongodb(self):
        """创建任务后直接查 analysis_tasks 文档，parameters 完整落库"""
        from app.core.database import get_mongo_db

        svc = get_analysis_service()
        params = AnalysisParameters(
            market_type="A股",
            analysis_date=datetime(2024, 12, 31),
            selected_analysts=["market_analyst", "fundamentals_analyst"],
            language="中文",
            phase2_enabled=True,
            phase2_debate_rounds=3,
            phase3_enabled=True,
            phase3_debate_rounds=2,
        )
        req = SingleAnalysisRequest(symbol="000001", parameters=params)
        created = await svc.create_analysis_task(TEST_USER_ID, req)
        task_id = created["task_id"]
        db = get_mongo_db()
        try:
            doc = await db.analysis_tasks.find_one({"task_id": task_id})
            assert doc is not None, "任务文档必须已写入 analysis_tasks"
            persisted = doc.get("parameters")
            assert isinstance(persisted, dict), f"parameters 应为 dict，实际: {persisted!r}"
            assert persisted["market_type"] == "A股"
            assert persisted["selected_analysts"] == [
                "market_analyst",
                "fundamentals_analyst",
            ]
            assert persisted["phase2_enabled"] is True
            assert persisted["phase2_debate_rounds"] == 3
            assert persisted["phase3_enabled"] is True
            assert persisted["phase3_debate_rounds"] == 2
        finally:
            await db.analysis_tasks.delete_many({"task_id": task_id})
            await svc.memory_manager.remove_task(task_id)

    async def test_overview_parameters_match_persisted(self):
        """get_task_overview 返回的 parameters 与落库文档一致"""
        from app.core.database import get_mongo_db

        svc = get_analysis_service()
        params = AnalysisParameters(
            market_type="港股",
            selected_analysts=["news_analyst"],
            phase2_enabled=True,
            phase2_debate_rounds=1,
            phase3_enabled=False,
        )
        req = SingleAnalysisRequest(symbol="00700", parameters=params)
        created = await svc.create_analysis_task(TEST_USER_ID, req)
        task_id = created["task_id"]
        db = get_mongo_db()
        try:
            doc = await db.analysis_tasks.find_one({"task_id": task_id})
            assert doc is not None
            overview = await svc.get_task_overview(task_id, user_id=TEST_USER_ID)
            assert overview is not None
            assert overview["parameters"] == doc["parameters"]
            assert overview["parameters"]["selected_analysts"] == ["news_analyst"]
            assert overview["market_type"] == "港股"
        finally:
            await db.analysis_tasks.delete_many({"task_id": task_id})
            await svc.memory_manager.remove_task(task_id)

    async def test_overview_returns_workflow_snapshot(self):
        """get_task_overview 返回 task.workflow_snapshot（历史任务执行计划冻结快照）"""
        from app.core.database import get_mongo_db

        svc = get_analysis_service()
        params = AnalysisParameters(
            market_type="A股",
            selected_analysts=["market_analyst"],
            phase2_enabled=True,
        )
        req = SingleAnalysisRequest(symbol="000001", parameters=params)
        created = await svc.create_analysis_task(TEST_USER_ID, req)
        task_id = created["task_id"]
        db = get_mongo_db()
        snap = {"workflow_slug": "default-4stage", "spec": {"slug": "default-4stage", "stages": []}}
        try:
            await db.analysis_tasks.update_one(
                {"task_id": task_id}, {"$set": {"workflow_snapshot": snap}}
            )
            overview = await svc.get_task_overview(task_id, user_id=TEST_USER_ID)
            assert overview is not None
            assert overview["workflow_snapshot"] == snap
        finally:
            await db.analysis_tasks.delete_many({"task_id": task_id})
            await svc.memory_manager.remove_task(task_id)

    @pytest.mark.parametrize("configured", [False, True], ids=["empty", "role-defaults"])
    async def test_omitted_parameters_only_freeze_configured_models(self, threaded_mongo_db, configured):
        """省略参数时，空环境仍保存空字典，有模型时只冻结解析出的两项。"""
        from tests.utils.environment import env_vars

        db = threaded_mongo_db
        expected = {}
        if configured:
            expected = {"analyst_model": "analysis-only", "debate_model": "debate-only"}
            await db.system_configs.insert_one({
                "is_active": True, "version": 1,
                "llm_configs": [
                    {"model_name": "analysis-only", "suitable_roles": ["analyst"]},
                    {"model_name": "debate-only", "suitable_roles": ["debate"]},
                ],
            })
        svc = get_analysis_service()
        req = SingleAnalysisRequest(symbol="000002")
        with env_vars({"ARK_API_KEY": "", "ANALYST_MODEL": None, "DEBATE_MODEL": None}):
            created = await svc.create_analysis_task(TEST_USER_ID, req)
        task_id = created["task_id"]
        try:
            doc = await db.analysis_tasks.find_one({"task_id": task_id})
            assert doc is not None
            assert doc["parameters"] == expected
            assert (await svc.memory_manager.get_task(task_id)).parameters == expected
            assert (await svc.get_task_overview(task_id, user_id=TEST_USER_ID))["parameters"] == expected
            assert req.parameters is None
        finally:
            await svc.memory_manager.remove_task(task_id)
