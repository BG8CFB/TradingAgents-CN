"""研报评级仓储 — research_reports 集合（唯一键 symbol + report_id）。"""

from typing import Dict, List, Optional

from app.data.core.as_of import is_record_visible, mongo_as_of_filter
from app.data.storage.mongo.repositories.base import MongoBaseRepo


class ResearchReportsRepo(MongoBaseRepo):
    """stock_research_reports 集合仓储：按标的/发布日期区间读取，as_of 按发布日。"""

    domain = "research_reports"
    range_sort_direction = -1  # 降序（最新发布优先）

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
        institution: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 读取研报；start/end 过滤 publish_date，as_of 按发布日。"""
        query: Dict = {"symbol": symbol}
        pd_cond: Dict = {}
        if start_date:
            pd_cond["$gte"] = start_date
        if end_date:
            pd_cond["$lte"] = end_date
        if pd_cond:
            query["publish_date"] = pd_cond
        if institution:
            query["institution"] = institution
        return await self._find_visible(
            market, query,
            [("publish_date", -1), ("report_id", 1)],
            limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全市场按发布日区间读取（as_of 按发布日隔离）。"""
        query: Dict = {}
        pd_cond: Dict = {}
        if start_date:
            pd_cond["$gte"] = start_date
        if end_date:
            pd_cond["$lte"] = end_date
        if pd_cond:
            query["publish_date"] = pd_cond
        return await self._find_visible(
            market, query,
            [("publish_date", -1), ("report_id", 1)],
            limit, as_of,
        )
