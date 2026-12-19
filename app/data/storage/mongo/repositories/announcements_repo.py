"""公告元数据仓储 — announcements 集合（唯一键 symbol + announcement_id）。"""

from typing import Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo


class AnnouncementsRepo(MongoBaseRepo):
    """stock_announcements 集合仓储：按标的/公告日区间读取，as_of 按公告日隔离。"""

    domain = "announcements"
    range_sort_direction = -1  # 降序（最新公告优先）

    async def get_by_symbol(
        self,
        symbol: str,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        announce_type: Optional[str] = None,
        limit: int = 0,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 读取公告元数据；start/end 过滤 announce_date，as_of 按公告日。"""
        query: Dict = {"symbol": symbol}
        date_cond: Dict = {}
        if start_date:
            date_cond["$gte"] = start_date
        if end_date:
            date_cond["$lte"] = end_date
        if date_cond:
            query["announce_date"] = date_cond
        if announce_type:
            query["announce_type"] = announce_type
        return await self._find_visible(
            market, query,
            [("announce_date", -1), ("announcement_id", 1)],
            limit, as_of,
        )

    async def get_all(
        self,
        market: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        announce_type: Optional[str] = None,
        limit: int = 100,
        as_of: Optional[str] = None,
    ) -> List[Dict]:
        """全市场按公告日区间读取（as_of 按公告日隔离）。"""
        query: Dict = {}
        date_cond: Dict = {}
        if start_date:
            date_cond["$gte"] = start_date
        if end_date:
            date_cond["$lte"] = end_date
        if date_cond:
            query["announce_date"] = date_cond
        if announce_type:
            query["announce_type"] = announce_type
        return await self._find_visible(
            market, query,
            [("announce_date", -1), ("announcement_id", 1)],
            limit, as_of,
        )
