"""筛选运行记录仓储 — screening_runs（元数据集合，无市场后缀）。"""

from typing import Any, Dict, Optional

from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name


class ScreeningRunsRepo:

    def _coll(self):
        return get_motor_db()[get_collection_name("screening_runs", "CN")]

    async def insert_run(self, doc: Dict[str, Any]) -> None:
        await self._coll().insert_one(doc)

    async def list_runs(self, user_id: str, skip: int = 0,
                        limit: int = 20) -> Dict[str, Any]:
        coll = self._coll()
        query = {"user_id": user_id}
        total = await coll.count_documents(query)
        cursor = (
            coll.find(query, {"_id": 0, "items": 0})
            .sort("created_at", -1)
            .skip(skip)
            .limit(limit)
        )
        items = await cursor.to_list(length=None)
        return {"items": items, "total": total}

    async def get_run(self, run_id: str, user_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        query: Dict[str, Any] = {"run_id": run_id}
        if user_id is not None:
            query["user_id"] = user_id
        return await self._coll().find_one(query, {"_id": 0})
