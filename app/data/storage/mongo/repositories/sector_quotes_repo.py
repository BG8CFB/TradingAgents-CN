"""板块行情仓储 — sector_quotes 集合（唯一键 sector_code + trade_date）。"""

from typing import Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo


class SectorQuotesRepo(MongoBaseRepo):
    """sector_quotes 集合仓储：按交易日区间/最新快照读取。"""

    domain = "sector_quotes"
    range_sort_direction = -1  # 降序（最新交易日优先）

    async def get_by_date_range(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        sector_type: Optional[str] = None,
        limit: int = 0,
    ) -> List[Dict]:
        """按 trade_date 闭区间读取（可按行业/概念过滤），最新交易日优先。"""
        query: Dict = {}
        td: Dict = {}
        if start_date:
            td["$gte"] = start_date
        if end_date:
            td["$lte"] = end_date
        if td:
            query["trade_date"] = td
        if sector_type:
            query["sector_type"] = sector_type
        cursor = self._coll(market).find(query, {"_id": 0}).sort(
            [("trade_date", -1), ("pct_chg", -1)]
        )
        if limit and limit > 0:
            cursor = cursor.limit(limit)
        return await cursor.to_list(length=None)

    async def get_latest_snapshot(
        self,
        market: str,
        on_or_before: Optional[str] = None,
        sector_type: Optional[str] = None,
    ) -> List[Dict]:
        """取不晚于 on_or_before 的最近一个交易日的全部板块快照。"""
        base_query: Dict = {}
        if on_or_before:
            base_query["trade_date"] = {"$lte": on_or_before}
        if sector_type:
            base_query["sector_type"] = sector_type
        coll = self._coll(market)
        latest = await coll.find_one(
            base_query, {"trade_date": 1}, sort=[("trade_date", -1)]
        )
        if not latest or not latest.get("trade_date"):
            return []
        query = dict(base_query)
        query["trade_date"] = latest["trade_date"]
        cursor = coll.find(query, {"_id": 0}).sort("pct_chg", -1)
        return await cursor.to_list(length=None)
