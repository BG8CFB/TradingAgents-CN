"""停复牌仓储 — trading_suspensions 集合（唯一键 symbol + suspend_date + suspend_type）。"""

from typing import Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo


class TradingSuspensionsRepo(MongoBaseRepo):
    """stock_trading_suspensions 集合仓储：按标的/停牌日读取，as_of 按 suspend_date。"""

    domain = "trading_suspensions"
    range_sort_direction = -1  # 降序（最新停牌日优先）

    async def get_by_symbol(
        self,
        symbol: str,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        suspend_type: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 读取停复牌；start/end 过滤 suspend_date，as_of 按停牌日。"""
        query: Dict = {"symbol": symbol}
        sd: Dict = {}
        if start_date:
            sd["$gte"] = start_date
        if end_date:
            sd["$lte"] = end_date
        if sd:
            query["suspend_date"] = sd
        if suspend_type:
            query["suspend_type"] = suspend_type
        return await self._find_visible(
            market, query,
            [("suspend_date", -1), ("suspend_type", 1)],
            limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        suspend_type: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全市场按停牌日区间读取（as_of 按停牌日隔离）。"""
        query: Dict = {}
        sd: Dict = {}
        if start_date:
            sd["$gte"] = start_date
        if end_date:
            sd["$lte"] = end_date
        if sd:
            query["suspend_date"] = sd
        if suspend_type:
            query["suspend_type"] = suspend_type
        return await self._find_visible(
            market, query,
            [("suspend_date", -1), ("symbol", 1), ("suspend_type", 1)],
            limit, as_of,
        )
