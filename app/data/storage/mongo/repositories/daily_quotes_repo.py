"""日线行情仓储。"""

from typing import Dict, List, Optional

from pymongo import UpdateOne

from app.data.core.domain import daily_quote_rows
from app.data.storage.mongo.bulk_utils import batched_bulk_write
from app.data.storage.mongo.repositories.base import MongoBaseRepo
from app.data.storage.mongo.repositories.key_spec import build_filter


class DailyQuotesRepo(MongoBaseRepo):
    """stock_daily_quotes 集合仓储。"""

    domain = "daily_quotes"
    # 升序（时间自然序）：K线取尾部最新、周期聚合等消费方依赖此序，
    # 展示层的"最新优先"由查看器路由统一处理。
    range_sort_direction = 1

    async def insert_missing(self, records: List[Dict], market: str) -> int:
        """仅插入库中不存在的日线，返回批量写入影响的记录数。

        按域唯一键经 ``build_filter`` 构造条件，使用 ``$setOnInsert`` 与
        upsert，已有记录保持不变；缺少唯一键字段的记录跳过。
        """
        if not records:
            return 0
        coll = self._coll(market)
        ops = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            try:
                filter_doc = build_filter(self.domain, rec)
            except KeyError:
                continue
            ops.append(UpdateOne(filter_doc, {"$setOnInsert": rec}, upsert=True))
        if not ops:
            return 0
        return await batched_bulk_write(coll, ops)

    async def get_by_symbol_and_range(
        self, symbol: str, market: str, start_date: str, end_date: str,
        period: Optional[str] = None,
    ) -> List[Dict]:
        """按周期读取。指定日线时兼容旧记录，底层仓储未传周期时保留全部原始行。"""
        period_filter = {"$in": [None, "daily"]} if period == "daily" else period
        rows = await super().get_by_symbol_and_range(
            symbol, market, start_date, end_date,
            extra_query={"period": period_filter} if period_filter else None,
        )
        return daily_quote_rows(rows) if period == "daily" else rows
