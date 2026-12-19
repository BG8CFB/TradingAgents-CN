"""宏观指标仓储 — macro 集合（唯一键 indicator_code + period）。"""

from typing import Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo


class MacroRepo(MongoBaseRepo):
    """stock_macro 集合仓储：按指标/统计期读取，as_of 按 publish_date（缺省 period）。"""

    domain = "macro"
    range_sort_direction = -1  # 降序（最新统计期优先）

    async def get_by_indicator(
        self,
        indicator_code: str,
        market: str,
        start_period: Optional[str] = None,
        end_period: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 indicator_code 读取；start/end 过滤 period，as_of 按发布日/统计期。"""
        query: Dict = {"indicator_code": indicator_code}
        period_cond: Dict = {}
        if start_period:
            period_cond["$gte"] = start_period
        if end_period:
            period_cond["$lte"] = end_period
        if period_cond:
            query["period"] = period_cond
        return await self._find_visible(
            market, query, [("period", -1), ("indicator_code", 1)], limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        indicator_code: Optional[str] = None,
        start_period: Optional[str] = None,
        end_period: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全指标按统计期区间读取（可按 indicator_code 过滤，as_of 按发布日/统计期）。"""
        query: Dict = {}
        if indicator_code:
            query["indicator_code"] = indicator_code
        period_cond: Dict = {}
        if start_period:
            period_cond["$gte"] = start_period
        if end_period:
            period_cond["$lte"] = end_period
        if period_cond:
            query["period"] = period_cond
        return await self._find_visible(
            market, query,
            [("indicator_code", 1), ("period", -1)],
            limit, as_of,
        )
