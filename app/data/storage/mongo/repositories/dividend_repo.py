"""分红送配仓储 — dividend 集合（唯一键 symbol + report_period + plan_id）。"""

from typing import Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo


class DividendRepo(MongoBaseRepo):
    """stock_dividend 集合仓储：按标的/报告期区间读取，as_of 按公告日隔离。"""

    domain = "dividend"
    range_sort_direction = -1  # 降序（最新报告期优先）

    async def get_by_symbol(
        self,
        symbol: str,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 读取分红方案；start/end 过滤 report_period，as_of 按公告日。"""
        query: Dict = {"symbol": symbol}
        rp: Dict = {}
        if start_date:
            rp["$gte"] = start_date
        if end_date:
            rp["$lte"] = end_date
        if rp:
            query["report_period"] = rp
        return await self._find_visible(
            market, query,
            [("report_period", -1), ("ex_date", -1), ("plan_id", 1)],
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
        """全市场按报告期区间读取（as_of 按公告日隔离）。"""
        query: Dict = {}
        rp: Dict = {}
        if start_date:
            rp["$gte"] = start_date
        if end_date:
            rp["$lte"] = end_date
        if rp:
            query["report_period"] = rp
        return await self._find_visible(
            market, query,
            [("report_period", -1), ("ex_date", -1), ("plan_id", 1)],
            limit, as_of,
        )
