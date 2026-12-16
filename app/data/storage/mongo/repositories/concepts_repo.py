"""概念题材仓储 — concepts 集合（唯一键 concept_code + symbol）。"""

from typing import Dict, List, Optional

from app.data.core.as_of import is_record_visible, mongo_as_of_filter
from app.data.storage.mongo.repositories.base import MongoBaseRepo


class ConceptsRepo(MongoBaseRepo):
    """stock_concepts 集合仓储：按成分股/概念读取，as_of 按快照日期 trade_date。"""

    domain = "concepts"
    range_sort_direction = -1  # 降序（最新快照优先）

    async def _find_visible(
        self, market: str, query: Dict, sort, limit: int, as_of: Optional[str]
    ) -> List[Dict]:
        conditions = [query] if query else []
        as_of_filter = mongo_as_of_filter(self.domain, as_of)
        if as_of_filter:
            conditions.append(as_of_filter)
        mongo_query = (
            conditions[0] if len(conditions) == 1
            else {"$and": conditions} if conditions else {}
        )
        cursor = self._coll(market).find(mongo_query, {"_id": 0}).sort(sort)
        if limit and not as_of:
            cursor = cursor.limit(limit)
        rows = await cursor.to_list(length=None)
        if as_of:
            rows = [r for r in rows if is_record_visible(self.domain, r, as_of)]
            if limit:
                rows = rows[:limit]
        return rows

    async def get_by_symbol(
        self,
        symbol: str,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        concept_code: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按成分股读取所属概念；start/end 过滤 trade_date，as_of 按快照日。"""
        query: Dict = {"symbol": symbol}
        td: Dict = {}
        if start_date:
            td["$gte"] = start_date
        if end_date:
            td["$lte"] = end_date
        if td:
            query["trade_date"] = td
        if concept_code:
            query["concept_code"] = concept_code
        return await self._find_visible(
            market, query,
            [("trade_date", -1), ("concept_code", 1)],
            limit, as_of,
        )

    async def get_by_concept(
        self,
        concept_code: str,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按概念代码读取成分股；start/end 过滤 trade_date，as_of 按快照日。"""
        query: Dict = {"concept_code": concept_code}
        td: Dict = {}
        if start_date:
            td["$gte"] = start_date
        if end_date:
            td["$lte"] = end_date
        if td:
            query["trade_date"] = td
        return await self._find_visible(
            market, query,
            [("trade_date", -1), ("symbol", 1)],
            limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        concept_code: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全市场按快照日区间读取（可按概念过滤）。"""
        query: Dict = {}
        td: Dict = {}
        if start_date:
            td["$gte"] = start_date
        if end_date:
            td["$lte"] = end_date
        if td:
            query["trade_date"] = td
        if concept_code:
            query["concept_code"] = concept_code
        return await self._find_visible(
            market, query,
            [("trade_date", -1), ("concept_code", 1), ("symbol", 1)],
            limit, as_of,
        )

    async def get_latest_snapshot(
        self,
        market: str,
        on_or_before: Optional[str] = None,
        concept_code: Optional[str] = None,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """取不晚于 on_or_before 的最近一个快照日的概念成分（as_of 时 <= 截止日）。"""
        query: Dict = {"trade_date": {"$exists": True, "$nin": [None, ""]}}
        if on_or_before:
            query["trade_date"] = {"$lte": on_or_before}
        if concept_code:
            query["concept_code"] = concept_code
        coll = self._coll(market)
        latest = await coll.find_one(
            query, {"trade_date": 1}, sort=[("trade_date", -1)]
        )
        if not latest or not latest.get("trade_date"):
            return []
        snap_query = dict(query)
        snap_query["trade_date"] = latest["trade_date"]
        rows = await self._find_visible(
            market, snap_query,
            [("concept_code", 1), ("symbol", 1)],
            0, as_of,
        )
        return rows
