"""复权因子仓储。"""

import logging
from typing import Any, Dict, List, Optional

from app.data.storage.mongo.repositories.base import MongoBaseRepo

logger = logging.getLogger(__name__)


def _as_day(value: Any) -> str:
    """日期值归一为 ``YYYY-MM-DD``（容忍 Date 对象与 ``YYYYMMDD``）。"""
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return text[:10]


class AdjFactorsRepo(MongoBaseRepo):

    domain = "adj_factors"
    range_sort_direction = 1  # 升序（时间自然序），前复权序列计算类消费方依赖此序

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        """按唯一键覆盖写入，且同一标的只接受库内已有来源的行；返回实际写入行数。

        各数据源的累计复权因子算法不同：同一只股票同一天，Tushare 与东方财富 /
        新浪的数值相差约一成，比值还随历史变化，换算不了。同一标的混入两个来源的
        行，接缝处就是一次假的阶跃（消费方算跨接缝的复权收益会得到离谱的涨跌）。
        所以库里已有某个来源的行的标的，别的来源的行一律跳过不写；要换来源走
        replace_symbol（整只替换，按需刷新走的就是它）。
        """
        count, _ = await self.upsert_accepted(records, market)
        return count

    async def upsert_accepted(self, records: List[Dict], market: str) -> tuple[int, List[Dict]]:
        """返回实际变更数与来源检查通过的记录，供调度识别幂等重放和拒收。"""
        if not records:
            return 0, []
        source_by_symbol: Dict[str, str] = {}
        kept: List[Dict] = []
        for rec in records:
            symbol, source = rec.get("symbol"), rec.get("data_source")
            if not symbol or not source:
                continue  # 来源或标的不明的行没法做来源判定，不写
            source_by_symbol.setdefault(symbol, source)
            kept.append(rec)
        dropped = len(records) - len(kept)
        if dropped:
            logger.warning("复权因子：%d 行缺少 symbol 或 data_source，不写入", dropped)
        records = kept
        if not records:
            return 0, []
        foreign = await self._symbols_with_other_source(set(source_by_symbol), market, source_by_symbol)
        if foreign:
            kept = [rec for rec in records if rec.get("symbol") not in foreign]
            skipped = len(records) - len(kept)
            logger.warning(
                "复权因子：%d 个标的库内已有其它来源的行，跳过 %d 行（同一标的不混用两个来源；"
                "这些标的的因子要等下一次按需刷新整只替换才会更新）",
                len(foreign), skipped,
            )
            records = kept
        return await super().upsert_many(records, market), records

    async def replace_symbol(self, symbol: str, records: List[Dict], market: str) -> int:
        """用 records 整只替换某标的的复权因子；返回写入行数。

        records 必须是**同一来源的完整序列**（按需刷新取的是全历史）。写入前校验新
        序列的日期范围覆盖库内旧序列的首末日：覆盖不了说明新序列是截断的或比库里的
        旧（数据源单次响应有行数上限、或源滞后），此时抛 ValueError、一行不写——
        否则「先写截断序列、再删完整旧序列」会丢数据。库里没有这只股票的因子时
        不校验。通过后先按键覆盖写入新来源的行，再删掉该标的其它来源的行：两步之间
        库里始终有这只股票的因子（单机版 MongoDB 没有事务，先删后写会留空窗）。
        中断时最坏留下别的来源的旧行，下次刷新即收敛。
        """
        own = [rec for rec in records if rec.get("symbol") == symbol and rec.get("trade_date")]
        if not own:
            return 0
        dates = sorted(_as_day(rec["trade_date"]) for rec in own)
        old = await self._date_bounds(symbol, market)
        if old and (dates[0] > old["min"] or dates[-1] < old["max"]):
            raise ValueError(
                f"{symbol} 的新序列 {dates[0]}~{dates[-1]} 没有覆盖库内的 "
                f"{old['min']}~{old['max']}（截断或比库里的旧），不替换"
            )

        written = await MongoBaseRepo.upsert_many(self, own, market)
        if written <= 0:
            return 0
        sources = sorted({rec["data_source"] for rec in own if rec.get("data_source")})
        if not sources:
            return written
        stale = await self._coll(market).delete_many(
            {"symbol": symbol, "data_source": {"$nin": sources}}
        )
        if stale.deleted_count:
            logger.info(
                "复权因子：%s 换来源为 %s，删除其它来源的旧行 %d 行",
                symbol, ",".join(sources), stale.deleted_count,
            )
        return written

    async def _date_bounds(self, symbol: str, market: str) -> Optional[Dict[str, str]]:
        """该标的库内因子行的最早、最晚交易日；没有行返回 None。"""
        rows = await self._coll(market).aggregate([
            {"$match": {"symbol": symbol}},
            {"$group": {"_id": None, "min": {"$min": "$trade_date"}, "max": {"$max": "$trade_date"}}},
        ]).to_list(length=1)
        if not rows:
            return None
        return {"min": _as_day(rows[0]["min"]), "max": _as_day(rows[0]["max"])}

    async def _symbols_with_other_source(
        self, symbols: set, market: str, source_by_symbol: Dict[str, str]
    ) -> set:
        """返回这批标的里，库内已有行且来源与本批不同的那些。"""
        if not symbols:
            return set()
        foreign = set()
        async for doc in self._coll(market).aggregate([
            {"$match": {"symbol": {"$in": sorted(symbols)}}},
            {"$group": {"_id": "$symbol", "sources": {"$addToSet": "$data_source"}}},
        ]):
            if source_by_symbol[doc["_id"]] not in doc["sources"]:
                foreign.add(doc["_id"])
        return foreign
