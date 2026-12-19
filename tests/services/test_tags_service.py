"""
测试标签服务

业务逻辑测试使用独立的 MongoDB 库核对实际保存和查询的标签。
"""

from datetime import datetime

import pytest
from bson import ObjectId

from app.services.tags_service import TagsService


class TestNormalizeUserId:
    def test_string_passthrough(self):
        svc = TagsService()
        assert svc._normalize_user_id("user123") == "user123"

    def test_int_to_string(self):
        svc = TagsService()
        assert svc._normalize_user_id(123) == "123"


class TestFormatDoc:
    def test_basic_formatting(self):
        svc = TagsService()
        oid = ObjectId()
        doc = {
            "_id": oid,
            "name": "关注",
            "color": "#FF0000",
            "sort_order": 1,
            "created_at": datetime(2024, 1, 1),
            "updated_at": datetime(2024, 6, 1),
        }
        result = svc._format_doc(doc)
        assert result["id"] == str(oid)
        assert result["name"] == "关注"
        assert result["color"] == "#FF0000"
        assert result["sort_order"] == 1

    def test_default_color(self):
        svc = TagsService()
        oid = ObjectId()
        doc = {"_id": oid, "name": "test"}
        result = svc._format_doc(doc)
        assert result["color"] == "#409EFF"
        assert result["sort_order"] == 0


class TestCreateTag:
    @pytest.mark.asyncio
    async def test_creates_with_correct_fields(self, isolated_mongo_db):
        svc = TagsService()
        result = await svc.create_tag("user-1", "自选", color="#FF0000")
        assert result["name"] == "自选"
        assert result["color"] == "#FF0000"
        stored = await isolated_mongo_db.user_tags.find_one({"_id": ObjectId(result["id"])})
        assert stored is not None
        assert stored["user_id"] == "user-1"
        assert stored["name"] == result["name"]
        assert stored["color"] == result["color"]


class TestListTags:
    @pytest.mark.asyncio
    async def test_returns_formatted_list(self, isolated_mongo_db):
        svc = TagsService()
        oid = ObjectId()
        await isolated_mongo_db.user_tags.insert_one(
            {
                "_id": oid,
                "user_id": "user-1",
                "name": "关注",
                "color": "#FF0000",
                "sort_order": 0,
                "created_at": datetime(2024, 1, 1),
                "updated_at": datetime(2024, 1, 1),
            }
        )
        await svc.create_tag("user-2", "关注")
        result = await svc.list_tags("user-1")
        assert len(result) == 1
        assert result[0]["id"] == str(oid)
        assert result[0]["name"] == "关注"
        assert result[0]["color"] == "#FF0000"
