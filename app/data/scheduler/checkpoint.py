"""检查点管理器。"""

import logging
from datetime import date, datetime
from typing import Optional

from app.data.config.update_strategy import get_update_strategy
from app.data.core.market import get_market_timezone
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.daily_indicators_repo import DailyIndicatorsRepo
from app.data.storage.mongo.repositories.key_spec import get_domain_key
from app.data.storage.mongo.repositories.metadata_repo import MetadataRepo

logger = logging.getLogger(__name__)


def checkpoint_field(market: str, domain: str) -> Optional[str]:
    """返回用于定时检查点的业务日期键，未配置时使用执行日。"""
    field = get_update_strategy(market, domain).get("checkpoint_field")
    if field is None:
        return None
    if not isinstance(field, str) or field not in get_domain_key(domain):
        raise ValueError(f"{market}/{domain} 检查点字段必须是业务主键的一部分")
    return field


async def latest_stored_day(
    market: str, domain: str, field: str, symbol: Optional[str] = None
) -> Optional[date]:
    """按日期索引回查主键完整、日期不晚于市场当天的最近记录，空库返回 None。

    传入 symbol 时只在该标的的行内回查（指数逐只覆盖核对用）。
    """
    collection = get_motor_db()[get_collection_name(domain, market)]
    today = datetime.now(get_market_timezone(market)).date()
    query = {k: {"$type": "string", "$regex": r"\S"} for k in get_domain_key(domain) if k != field}
    if symbol is not None:
        query["symbol"] = symbol
    query[field] = {"$lte": today.isoformat()}
    if domain == "daily_indicators":
        query = await DailyIndicatorsRepo.trading_query(market, query, end=today.isoformat())
    while True:
        row = await collection.find_one(query, {field: 1, "_id": 0}, sort=[(field, -1)])
        if not row:
            return None
        raw = row[field]
        try:
            day = date.fromisoformat(raw)
            if day.isoformat() == raw and day <= today:
                return day
        except ValueError:
            pass
        # 同一个脏日期可能包含整批股票，直接越过整天，避免逐条扫描。
        query[field] = {"$lt": raw}


class CheckpointManager:
    """同步检查点管理。"""

    def __init__(self):
        self._repo = MetadataRepo()

    async def get_checkpoint(self, market: str, domain: str, source: str) -> Optional[str]:
        """获取检查点日期。"""
        cp = await self._repo.get_checkpoint(market, domain, source)
        return cp.get("last_sync_date") if cp else None

    async def get_checkpoint_doc(self, market: str, domain: str, source: str) -> Optional[dict]:
        """获取完整检查点文档（含 last_sync_time/last_sync_date/status 等）。

        供需要时间戳等字段的调用方使用（如 SchedulerMonitor.check_stale_tasks）。
        """
        return await self._repo.get_checkpoint(market, domain, source)

    async def update_checkpoint(
        self, market: str, domain: str, source: str, date: str, count: int,
        *, trade_count: Optional[int] = None,
    ) -> None:
        """更新检查点。"""
        await self._repo.update_checkpoint(
            market, domain, source, date, count, trade_count=trade_count,
        )

    async def reset_checkpoint(self, market: str, domain: str, source: str) -> None:
        """重置检查点（强制全量同步）。"""
        await self._repo.update_checkpoint(market, domain, source, "1970-01-01", 0)
