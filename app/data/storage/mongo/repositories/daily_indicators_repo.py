"""每日指标仓储。"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from app.data.core.as_of import normalize_day
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.base import MongoBaseRepo

logger = logging.getLogger(__name__)


class DailyIndicatorsRepo(MongoBaseRepo):
    """写入与读取每日估值，保留日历覆盖范围之外的未知日期。"""

    domain = "daily_indicators"
    range_sort_direction = -1  # 降序（最新优先），指标展示类消费方依赖此序

    @staticmethod
    async def known_closed_dates(
        market: str, start: Optional[str] = None, end: Optional[str] = None,
    ) -> set[str]:
        """返回标准 SSE 日历中明示休市（is_open 为布尔 false 或数值 0）的 ISO 日期集合。

        仅 CN 适用；其它市场返回空集。日历读取失败时记录告警并返回空集，让调用方
        保留未知日期而不是伪造交易日。
        """
        if market != "CN":
            return set()
        cond: Dict[str, Any] = {"exchange": "SSE", "is_open": {"$in": [False, 0]}}
        if start or end:
            date_cond: Dict[str, str] = {}
            if start:
                date_cond["$gte"] = start
            if end:
                date_cond["$lte"] = end
            cond["cal_date"] = date_cond
        try:
            coll = get_motor_db()[get_collection_name("trade_calendar", market)]
            # 仅传输日期，长历史窗口不构建逐行 BSON 文档。
            days = await coll.distinct("cal_date", cond)
        except Exception as exc:  # noqa: BLE001 - 日历异常降级，保留未知日期
            logger.warning(
                "daily_indicators：交易日历读取失败（market=%s，error=%s），保留未知日期",
                market, type(exc).__name__,
            )
            return set()
        return {day for day in days if isinstance(day, str) and day}

    @staticmethod
    async def trading_query(
        market: str, query: Dict, *, start: Optional[str] = None,
        end: Optional[str] = None,
    ) -> Dict:
        """在 CN 日指标查询上叠加休市日排除条件；不就地改写原查询。

        以 ``$and`` 组合，保留 query 中已有的时间条件、筛选与 ``$or`` 等逻辑。
        """
        composed = dict(query)
        if market != "CN":
            return composed
        closed = await DailyIndicatorsRepo.known_closed_dates(
            market, start=start, end=end,
        )
        if not closed:
            return composed
        return {"$and": [composed, {"trade_date": {"$nin": sorted(closed)}}]}

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        """按唯一键覆盖写入，跳过 CN 已知休市日的行；返回实际写入行数。"""
        count, _ = await self.upsert_accepted(records, market)
        return count

    async def upsert_accepted(
        self, records: List[Dict], market: str,
    ) -> Tuple[int, List[Dict]]:
        """返回实际写入行数与通过休市日检查的记录，供调度识别补采结果。"""
        if not records:
            return 0, []
        accepted = records
        if market == "CN":
            dated = [(row, normalize_day(row.get("trade_date"))) for row in records]
            days = {day for _, day in dated if day}
            closed = await self.known_closed_dates(market, start=min(days), end=max(days)) if days else set()
            accepted = [
                {**row, "trade_date": day}
                for row, day in dated if day and row.get("symbol") and day not in closed
            ]
            if len(accepted) < len(records):
                logger.info("CN 每日估值跳过 %d 条休市或无效记录", len(records) - len(accepted))
        if not accepted:
            return 0, []
        written = await super().upsert_many(accepted, market)
        return written, accepted

    async def get_by_symbol_and_range(
        self, symbol: str, market: str, start_date: str, end_date: str,
        *, extra_query: Optional[Dict] = None,
    ) -> List[Dict]:
        """按 symbol + trade_date 闭区间读取，排除 CN 已知休市日。"""
        extra = await self.trading_query(
            market, extra_query or {}, start=start_date, end=end_date,
        )
        return await super().get_by_symbol_and_range(
            symbol, market, start_date, end_date, extra_query=extra,
        )

    async def get_latest_date(self, symbol: str, market: str) -> Optional[str]:
        """该 symbol 在库中的最新可用 trade_date（排除 CN 已知休市日）；无数据返回 None。"""
        query = await self.trading_query(market, {"symbol": symbol})
        doc = await self._coll(market).find_one(
            query, {"trade_date": 1}, sort=[("trade_date", -1)]
        )
        return doc["trade_date"] if doc else None
