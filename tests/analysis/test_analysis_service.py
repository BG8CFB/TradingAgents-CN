"""
分析服务测试

业务逻辑测试：测试 AnalysisService 的纯逻辑方法
数据依赖测试：每例在应用和数据层共用的独立 MongoDB 库中读写
"""

import pytest

from app.services.analysis import AnalysisService, get_analysis_service


class TestHelperFunctions:
    """辅助函数测试 — 纯逻辑，无外部依赖"""

    def test_get_default_provider_by_model(self):
        from app.services.analysis.providers import _get_default_provider_by_model

        assert _get_default_provider_by_model("qwen-turbo") == "dashscope"
        assert _get_default_provider_by_model("gpt-4o") == "openai"
        assert _get_default_provider_by_model("deepseek-chat") == "deepseek"
        assert _get_default_provider_by_model("unknown-model") == "dashscope"

    def test_get_default_backend_url(self):
        from app.services.analysis.providers import _get_default_backend_url

        assert "openai.com" in _get_default_backend_url("openai")
        assert "deepseek.com" in _get_default_backend_url("deepseek")
        assert "dashscope" in _get_default_backend_url("dashscope")

    def test_serialize_for_response_converts_objectid(self):
        from bson import ObjectId

        svc = get_analysis_service()
        oid = ObjectId()
        result = svc._serialize_for_response({"_id": oid, "name": "test"})
        assert result["_id"] == str(oid)
        assert result["name"] == "test"


class TestAnalysisServiceWithMongoDB:
    """搜索和任务状态变更使用应用实际绑定的独立库。"""

    @pytest.mark.asyncio
    async def test_search_returns_list(self, isolated_mongo_db):
        svc = get_analysis_service()
        result = await svc.search_stock_basic_info("平安")
        assert isinstance(result, list)
        assert result == []
        await isolated_mongo_db.stock_basic_info.insert_one(
            {"symbol": "000001", "name": "平安银行", "market": "A股"}
        )
        matches = await svc.search_stock_basic_info("平安")
        assert [row["symbol"] for row in matches] == ["000001"]

    @pytest.mark.asyncio
    async def test_search_with_market_filter(self, isolated_mongo_db):
        await isolated_mongo_db.stock_basic_info.insert_one(
            {"symbol": "000001", "name": "平安银行", "market": "A股"}
        )
        svc = get_analysis_service()
        result = await svc.search_stock_basic_info("000001", market="A股")
        assert isinstance(result, list)
        assert result == [{"symbol": "000001", "name": "平安银行", "market": "A股", "type": "stock"}]
        assert await svc.search_stock_basic_info("000001", market="B股") == []

    @pytest.mark.asyncio
    async def test_mark_task_failed_returns_false_for_missing(self, isolated_mongo_db):
        """不存在的任务不能被标记为失败，也不应新增任务。"""
        svc = get_analysis_service()
        result = await svc.mark_task_failed("nonexistent-task", "测试错误")
        assert result is False
        assert await isolated_mongo_db.analysis_tasks.count_documents({}) == 0


class TestGetAnalysisServiceSingleton:

    def test_get_analysis_service_returns_instance(self):
        svc = get_analysis_service()
        assert isinstance(svc, AnalysisService)
        assert get_analysis_service() is svc
