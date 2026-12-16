"""股东股本仓储 — shareholder 集合（唯一键 symbol+report_period+holder_type+holder_name）。"""

from typing import Dict, List, Optional

from app.data.core.as_of import is_record_visible, mongo_as_of_filter
from app.data.storage.mongo.repositories.base import MongoBaseRepo


class ShareholderRepo(MongoBaseRepo):
    """stock_shareholder 集合仓储：按标的/报告期/股东类型读取，as_of 按公告日（缺省报告期）。"""

    domain = "shareholder"
    range_sort_direction = -1  # 降序（最新报告期优先）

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
        holder_type: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 读取股东股本；start/end 过滤 report_period，as_of 按公告日。"""
        query: Dict = {"symbol": symbol}
        rp: Dict = {}
        if start_date:
            rp["$gte"] = start_date
        if end_date:
            rp["$lte"] = end_date
        if rp:
            query["report_period"] = rp
        if holder_type:
            query["holder_type"] = holder_type
        return await self._find_visible(
            market, query,
            [("report_period", -1), ("holder_type", 1), ("holder_name", 1)],
            limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        holder_type: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全市场按报告期/股东类型读取（as_of 按公告日/报告期隔离）。"""
        query: Dict = {}
        rp: Dict = {}
        if start_date:
            rp["$gte"] = start_date
        if end_date:
            rp["$lte"] = end_date
        if rp:
            query["report_period"] = rp
        if holder_type:
            query["holder_type"] = holder_type
        return await self._find_visible(
            market, query,
            [("report_period", -1), ("holder_type", 1), ("holder_name", 1)],
            limit, as_of,
        )
