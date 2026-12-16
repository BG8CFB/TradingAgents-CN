"""自定义选股策略模板仓储 — screening_strategy_templates（元数据集合）。"""

from typing import Any, Dict, List, Optional

from pymongo import ReturnDocument

from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name


class ScreeningStrategyTemplatesRepo:

    def _coll(self):
        return get_motor_db()[get_collection_name("screening_strategy_templates", "CN")]

    async def list_all(self) -> List[Dict[str, Any]]:
        cursor = self._coll().find({}, {"_id": 0}).sort("created_at", -1)
        return await cursor.to_list(length=None)

    async def get_by_id(self, template_id: str) -> Optional[Dict[str, Any]]:
        return await self._coll().find_one({"id": template_id}, {"_id": 0})

    async def get_by_slug(self, slug: str) -> Optional[Dict[str, Any]]:
        return await self._coll().find_one({"slug": slug}, {"_id": 0})

    async def get_by_id_or_slug(self, key: str) -> Optional[Dict[str, Any]]:
        return await self._coll().find_one(
            {"$or": [{"id": key}, {"slug": key}]}, {"_id": 0}
        )

    async def insert(self, doc: Dict[str, Any]) -> None:
        await self._coll().insert_one(dict(doc))

    async def update(self, key: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return await self._coll().find_one_and_update(
            {"$or": [{"id": key}, {"slug": key}]},
            {"$set": updates},
            projection={"_id": 0},
            return_document=ReturnDocument.AFTER,
        )

    async def delete(self, key: str) -> int:
        res = await self._coll().delete_one({"$or": [{"id": key}, {"slug": key}]})
        return int(res.deleted_count)
