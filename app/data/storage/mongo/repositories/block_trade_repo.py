"""大宗交易仓储，A 股按相同业务键成组写入、按笔读取。"""

from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.data.storage.mongo.repositories.base import MongoBaseRepo
from app.data.storage.mongo.repositories.key_spec import build_filter, get_domain_key

_DEFAULT_DETAIL_SORT: Tuple[Tuple[str, int], ...] = (
    ("trade_date", -1),
    ("symbol", 1),
    ("buyer", 1),
    ("seller", 1),
    ("trade_seq", 1),
)
_TRADE_FIELDS = ("price", "volume", "amount")


def _dec(value: Any) -> Optional[Decimal]:
    """把数值转为 Decimal；None 保持 None。"""
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _asc_key(value: Any) -> Tuple[int, Decimal]:
    """逐笔排序键：数值升序，None 置后。"""
    dec = _dec(value)
    return (1, Decimal(0)) if dec is None else (0, dec)


def _sum_or_none(values: List[Any]) -> Optional[float]:
    """任一分项缺失则合计为空，不用零代替缺失值。"""
    total = Decimal(0)
    for value in values:
        dec = _dec(value)
        if dec is None:
            return None
        total += dec
    return float(total)


def _same_price(values: List[Any]) -> Any:
    """组内单价全部相等且非空时返回该单价，否则为 None。"""
    decs = [_dec(v) for v in values]
    if not values or any(d is None for d in decs) or len(set(decs)) != 1:
        return None
    return values[0]


class BlockTradeRepo(MongoBaseRepo):
    """stock_block_trade 集合仓储。"""

    domain = "block_trade"

    @staticmethod
    def detail_stages() -> List[Dict]:
        """CN 读取的展开阶段：逐笔展开、计算对外字段并去掉内部数组。

        新格式按 ``trades`` 展开，保留组内笔数、组内序号与分组状态；旧单条
        记录视为一笔并标记 legacy，旧 Tushare 记录的量额对外置空但库存不动。
        只含展开与字段变换，不含 match/sort/project/limit，便于调用方自由组合。
        """
        grouped = {"$eq": [{"$type": "$trades"}, "array"]}
        synthetic = [{field: f"${field}" for field in _TRADE_FIELDS}]
        return [
            {"$addFields": {"_detail_grouped": grouped}},
            {
                "$addFields": {
                    "trades": {"$cond": ["$_detail_grouped", "$trades", synthetic]},
                    "_detail_status": {"$cond": [
                        "$_detail_grouped", "grouped",
                        {"$cond": [
                            {"$eq": ["$data_source", "tushare"]},
                            "legacy_tushare_units", "legacy",
                        ]},
                    ]},
                    "_detail_count": {"$cond": [
                        "$_detail_grouped",
                        {"$ifNull": ["$trade_count", {"$size": "$trades"}]},
                        1,
                    ]},
                }
            },
            {"$unwind": {"path": "$trades", "includeArrayIndex": "_detail_idx"}},
            {
                "$addFields": {
                    "price": "$trades.price",
                    "volume": {"$cond": [
                        {"$eq": ["$_detail_status", "legacy_tushare_units"]},
                        None, "$trades.volume",
                    ]},
                    "amount": {"$cond": [
                        {"$eq": ["$_detail_status", "legacy_tushare_units"]},
                        None, "$trades.amount",
                    ]},
                    "trade_seq": {"$add": ["$_detail_idx", 1]},
                    "trade_count": "$_detail_count",
                    "detail_status": "$_detail_status",
                }
            },
            {"$unset": [
                "trades", "_detail_idx", "_detail_status",
                "_detail_count", "_detail_grouped",
            ]},
        ]

    @staticmethod
    def detail_sort(sort: Optional[Sequence[Tuple[str, int]]] = None) -> Dict[str, int]:
        """合并调用方排序与默认排序：指定键在前，缺省键按默认顺序补齐。"""
        ordered: Dict[str, int] = {}
        for field, direction in sort or ():
            ordered[field] = int(direction)
        for field, direction in _DEFAULT_DETAIL_SORT:
            ordered.setdefault(field, direction)
        return ordered

    @classmethod
    def _matching_details(cls, query: Dict) -> List[Dict]:
        # 先按组内共享的字段使用现有索引，逐笔金额、价格等必须等展开后再匹配。
        keys = set(get_domain_key(cls.domain)) | {"market", "data_source"}
        indexed = {key: value for key, value in query.items() if key in keys}
        residual = {key: value for key, value in query.items() if key not in keys}
        stages = [{"$match": indexed}] if indexed else []
        stages.extend(cls.detail_stages())
        if residual:
            stages.append({"$match": residual})
        return stages

    async def read_details(
        self, query: Dict, *, projection: Optional[Dict] = None,
        sort: Optional[Sequence[Tuple[str, int]]] = None, limit: int = 0,
        skip: int = 0, latest_per_symbol: bool = False,
    ) -> List[Dict]:
        """按 A 股单笔字段过滤，先排序和选取最新，再分页和投影，默认剔除存储 ID。"""
        pipeline = self._matching_details(query)
        pipeline.append({"$sort": self.detail_sort(sort)})
        if latest_per_symbol:
            pipeline.extend([
                {"$group": {"_id": "$symbol", "doc": {"$first": "$$ROOT"}}},
                {"$replaceRoot": {"newRoot": "$doc"}},
            ])
        if skip > 0:
            pipeline.append({"$skip": skip})
        if limit and limit > 0:
            pipeline.append({"$limit": limit})
        pipeline.append({"$project": {"_id": 0, **(projection or {})}})
        return await self._coll("CN").aggregate(pipeline).to_list(length=None)

    async def count_details(self, query: Dict) -> int:
        """计数与 A 股明细查询共享按笔过滤条件，不受分页影响。"""
        pipeline = [*self._matching_details(query), {"$count": "total"}]
        counts = await self._coll("CN").aggregate(pipeline).to_list(length=1)
        return counts[0]["total"] if counts else 0

    async def upsert_many(self, records: List[Dict], market: str) -> int:
        """CN 按唯一键在内存分组后整组覆盖写入；非 CN 沿用基类逐条写入。"""
        if market != "CN":
            return await super().upsert_many(records, market)
        if not records:
            return 0

        key_fields = get_domain_key(self.domain)
        grouped: Dict[Tuple[Any, ...], List[Dict]] = {}
        for rec in records:
            if not isinstance(rec, dict):
                continue
            try:
                filter_doc = build_filter(self.domain, rec)
            except KeyError:
                continue
            key = tuple(filter_doc[field] for field in key_fields)
            grouped.setdefault(key, []).append(rec)

        docs: List[Dict] = []
        for key, rows in grouped.items():
            sources = {row.get("data_source") for row in rows}
            if len(sources) > 1:
                raise ValueError(f"block_trade 同键混源拒写: {key} sources={sorted(map(str, sources))}")
            docs.append(self._group_doc(rows))
        return await super().upsert_many(docs, market)

    @staticmethod
    def _group_doc(rows: List[Dict]) -> Dict:
        """把同键多笔合并为一份文档：逐笔稳定排序、重复保留、合计量额缺项为空。"""
        trades = [{field: row.get(field) for field in _TRADE_FIELDS} for row in rows]
        trades.sort(key=lambda t: tuple(_asc_key(t[f]) for f in _TRADE_FIELDS))
        doc = dict(rows[0])
        doc["trades"] = trades
        doc["trade_count"] = len(trades)
        doc["price"] = _same_price([t["price"] for t in trades])
        doc["volume"] = _sum_or_none([t["volume"] for t in trades])
        doc["amount"] = _sum_or_none([t["amount"] for t in trades])
        return doc

    async def get_by_symbol(
        self,
        symbol: str,
        market: str,
        limit: int = 50,
        *,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> List[Dict]:
        """按 symbol 取逐笔记录（CN 先匹配再展开排序限量）。"""
        coll = self._coll(market)
        if market != "CN":
            cursor = coll.find({"symbol": symbol}, {"_id": 0}).sort("trade_date", -1).limit(limit)
            return await cursor.to_list(length=None)

        query: Dict[str, Any] = {"symbol": symbol}
        date_cond: Dict[str, Any] = {}
        if start_date is not None:
            date_cond["$gte"] = start_date
        if end_date is not None:
            date_cond["$lte"] = end_date
        if date_cond:
            query["trade_date"] = date_cond
        return await self.read_details(query, limit=limit)

    async def get_by_date_range(
        self, market: str, start_date: str, end_date: str, limit: int = 100
    ) -> List[Dict]:
        """按交易日闭区间取逐笔记录（CN 先匹配再展开排序限量）。"""
        coll = self._coll(market)
        query = {"trade_date": {"$gte": start_date, "$lte": end_date}}
        if market != "CN":
            cursor = coll.find(query, {"_id": 0}).sort("trade_date", -1).limit(limit)
            return await cursor.to_list(length=None)
        return await self.read_details(query, limit=limit)
