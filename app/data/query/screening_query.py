"""筛选查询服务 — 四阶段跨集合聚合查询（数据层内实现）。

消费方通过 DataInterface.screen() / DatabaseScreeningService 薄壳间接调用。

四阶段架构：
  阶段1: stock_daily_indicators — 指标字段 pe/pb/total_mv/turnover_rate 等
  阶段2: stock_basic_info       — name/industry/area/market 等基本信息
  阶段3: market_quotes          — close/pct_chg/amount/volume 行情
  阶段4: stock_financial_data   — roe/gross_margin/debt_ratio 财务指标（最新报告期）
  可选:  stock_factor_scores    — 因子字段（按最新交易日）

条件树支持：
- 嵌套 {logic: AND|OR|NOT, children: [...]}。整棵树只引用同一集合字段时，
  翻译为 MongoDB `$and`/`$or`/`$nor`（字段比较用 `$expr`）下推查询；
- 跨集合 / 合并优先级字段（roe/gross_margin/debt_ratio）在合并后的
  每股值上做等价 Python 求值（缺失字段不满足）。
- 排除规则（ST / 停牌 / 新股）在条件求值前统一应用并计数。
"""

import logging
import re
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from app.data.core.adjusted import apply_adj_factors
from app.data.core.as_of import (
    as_of_day,
    is_record_visible,
    mongo_as_of_filter,
    normalize_day,
    project_basic_info_for_as_of,
)
from app.data.core.domain import daily_quote_rows
from app.data.core.financial_history import financial_history_stages
from app.data.schema.domains.factor_scores import FACTOR_FIELDS
from app.data.storage.mongo.client import get_motor_db
from app.data.storage.mongo.collections import get_collection_name
from app.data.storage.mongo.repositories.block_trade_repo import BlockTradeRepo
from app.data.storage.mongo.repositories.daily_indicators_repo import DailyIndicatorsRepo
from app.data.storage.mongo.repositories.news_repo import NewsRepo
from app.models import screening_dsl as dsl

logger = logging.getLogger(__name__)

# ── 字段分类 ──

# stock_basic_info 集合中的字段（基本信息 + 字符串匹配）
_BASIC_INFO_FIELDS = {
    "symbol", "code", "name", "industry", "area", "market", "list_date",
}

# stock_daily_indicators 集合中的字段（每日指标，按 symbol + trade_date 存储）
_INDICATOR_FIELDS = {
    "total_mv", "circ_mv", "market_cap",
    "pe", "pb", "pe_ttm", "pb_mrq",
    "turnover_rate", "volume_ratio",
    "roe",
}

# market_quotes 集合中的字段（实时/准实时行情）
_QUOTE_FIELDS = {
    "pct_chg", "amount", "close", "volume",
}

# stock_financial_data 集合中的字段（最新报告期）
_FINANCIAL_FIELDS = {"roe", "gross_margin", "debt_ratio"}

# stock_factor_scores 集合中的字段（最新交易日）
_FACTOR_FIELDS = set(FACTOR_FIELDS)

# 需要合并优先级求值的字段（financial → indicator / factor、indicator → factor 回退）
_MIXED_FIELDS = {"roe", "gross_margin", "debt_ratio", "volume_ratio"}

# 对外以亿元输入输出、库内以元存储的市值字段
_MARKET_CAP_FIELDS = {"total_mv", "circ_mv", "market_cap"}

# 前端字段名 → indicators 集合字段名映射（处理别名）
_INDICATOR_FIELD_MAP = {
    "total_mv": "total_mv",
    "circ_mv": "circ_mv",
    "market_cap": "total_mv",
    "pe": "pe_ttm",          # 前端 pe → 数据库 pe_ttm
    "pb": "pb",
    "pe_ttm": "pe_ttm",
    "pb_mrq": "pb_mrq",
    "turnover_rate": "turnover_rate",
    "volume_ratio": "volume_ratio",
    "roe": "roe",
}

# 可下推到单集合 MongoDB 查询的字段 → 数据集
_PUSHDOWN_DATASET: Dict[str, str] = {}
for _f in _BASIC_INFO_FIELDS:
    _PUSHDOWN_DATASET[_f] = "basic"
for _f in _INDICATOR_FIELDS:
    if _f not in _MIXED_FIELDS:
        _PUSHDOWN_DATASET[_f] = "indicator"
for _f in _QUOTE_FIELDS:
    _PUSHDOWN_DATASET[_f] = "quote"
for _f in _FACTOR_FIELDS:
    if _f not in _MIXED_FIELDS and _f not in _PUSHDOWN_DATASET:
        _PUSHDOWN_DATASET[_f] = "factor"

# 指标集合聚合时保留的字段
_INDICATOR_GROUP_FIELDS = [
    "total_mv", "circ_mv", "pe_ttm", "pb", "pb_mrq",
    "turnover_rate", "volume_ratio", "roe",
]


def _day_window(field: str, start: Optional[str], end: Optional[str]) -> Dict:
    """按业务日闭区间读 ISO 字符串和旧 BSON 日期，保留两类索引的范围查询。"""
    if not start and not end:
        return {}
    bounds = {}
    if start:
        bounds["$gte"] = datetime.fromisoformat(start)
    if end:
        bounds["$lt"] = datetime.fromisoformat(end) + timedelta(days=1)
    iso = {op: value.date().isoformat() for op, value in bounds.items()}
    return {"$or": [{field: iso}, {field: bounds}]}


class ScreeningQueryService:
    """筛选查询服务（四阶段跨集合聚合，数据层内实现）。"""

    # 合并所有支持的字段（供 can_handle_conditions 检查）
    _ALL_SUPPORTED_FIELDS = (
        _BASIC_INFO_FIELDS | _INDICATOR_FIELDS | _QUOTE_FIELDS
        | _FINANCIAL_FIELDS | _FACTOR_FIELDS
    )

    # 支持的操作符 → MongoDB 操作符
    _OPERATORS = {
        ">": "$gt",
        "<": "$lt",
        ">=": "$gte",
        "<=": "$lte",
        "==": "$eq",
        "!=": "$ne",
        "in": "$in",
        "not_in": "$nin",
        "contains": "$regex",
    }

    # ── 对外入口 ──────────────────────────────────────────

    async def query_stocks(
        self,
        conditions: Any = None,
        limit: int = 50,
        offset: int = 0,
        order_by: Optional[List[Dict[str, str]]] = None,
        source: Optional[str] = None,
        market: str = "CN",
        date: Optional[str] = None,
        exclude_st: bool = True,
        exclude_suspended: bool = True,
        exclude_new_days: int = 60,
        universe: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """筛选主入口：返回 {items, total, exclusions, source, optimization_used}。

        传入 date 时按该日收盘时点过滤数据，只读取截至当日可见的记录；
        省略时保持当前行为。
        """
        try:
            db = get_motor_db()
            # 标准库可能由不同供应商分域补齐。用户未限定来源时不按上游优先级过滤。

            tree = dsl.normalize_tree(conditions) if conditions else None
            if tree is not None:
                dsl.validate_tree(tree)

            as_of = dsl.validate_screening_date(date)
            historical = as_of is not None

            basic_coll = db[get_collection_name("basic_info", market)]
            indicator_coll = db[get_collection_name("daily_indicators", market)]
            quotes_coll = db[get_collection_name(
                "daily_quotes" if historical else "market_quotes", market
            )]
            financial_coll = db[get_collection_name("financial_data", market)]
            factor_coll = db[get_collection_name("factor_scores", market)]

            # ── 候选池：basic_info（含 universe 过滤）──
            basic_map = await self.fetch_universe(
                universe, market=market, source=source, as_of=as_of
            )
            candidates = list(basic_map.keys())

            # ── 拉取各数据集最新值（历史模式按 as_of 截断）──
            indicators_map = await self._fetch_latest_indicators(
                indicator_coll, candidates, source, as_of=as_of, market=market
            )
            quotes_map = await self._fetch_quotes(
                quotes_coll, candidates, as_of=as_of
            )
            financial_map = await self._fetch_latest_financial(
                financial_coll, candidates, source, as_of=as_of
            )
            ref_fields = dsl.collect_fields(tree)
            order_fields = [dsl.resolve_field(o.get("field", ""))
                            for o in (order_by or []) if o.get("field")]
            need_factor = any(
                f in _FACTOR_FIELDS and f not in _BASIC_INFO_FIELDS
                for f in list(ref_fields) + order_fields
            ) or any(f in ("gross_margin", "net_profit_yoy", "debt_ratio")
                     for f in list(ref_fields) + order_fields)
            factor_map: Dict[str, Dict] = {}
            if need_factor and candidates:
                factor_map = await self._fetch_latest_factors(
                    factor_coll, candidates, as_of=as_of
                )

            # ── 排除规则（st → suspended → new 顺序，先命中先归类）──
            exclusions = {"st": 0, "suspended": 0, "new": 0, "missing": 0}
            trade_dates: Optional[List[str]] = None
            as_of_cutoff = as_of
            if exclude_new_days > 0:
                if as_of_cutoff is None:
                    as_of_cutoff = await self.get_latest_trade_date(market)
                trade_dates = await self.get_trade_dates(market, end=as_of_cutoff)
            eligible: List[str] = []
            for sym in candidates:
                bi = basic_map.get(sym, {})
                qd = quotes_map.get(sym, {})
                if exclude_st and dsl.is_st_name(bi.get("name"), symbol=sym):
                    exclusions["st"] += 1
                    continue
                if exclude_suspended and self.is_suspended_at(qd, as_of):
                    exclusions["suspended"] += 1
                    continue
                if dsl.is_new_stock(bi.get("list_date"), trade_dates or [],
                                    as_of_cutoff, exclude_new_days):
                    exclusions["new"] += 1
                    continue
                eligible.append(sym)

            # ── 合并每股值（求值与输出共用）──
            values_map: Dict[str, Dict[str, Any]] = {}
            for sym in eligible:
                values_map[sym] = self._build_values(
                    sym, basic_map, indicators_map, quotes_map,
                    financial_map, factor_map, historical=historical,
                )

            # ── 条件求值（历史模式禁用数据库下推，确保先投影再匹配）──
            push_dataset = (
                None if historical or tree is None
                else self._single_pushdown_dataset(tree)
            )
            matched_set: Optional[set] = None
            if tree is not None and eligible and push_dataset is not None:
                matched_set = await self._push_query_expression(
                    push_dataset, tree, eligible, source, date,
                    basic_coll, indicator_coll, quotes_coll,
                    financial_coll, factor_coll, market=market,
                )

            matched_symbols: List[str] = []
            detail_map: Dict[str, Dict[str, Any]] = {}
            for sym in eligible:
                values = values_map[sym]
                if tree is None:
                    matched_symbols.append(sym)
                    detail_map[sym] = {"matched": True, "hits": [], "missing_fields": []}
                    continue
                detail = dsl.evaluate_detail(tree, lambda f, _v=values: _v.get(f))
                if push_dataset is not None and matched_set is not None:
                    matched = sym in matched_set
                else:
                    matched = detail["matched"]
                if matched:
                    matched_symbols.append(sym)
                    detail_map[sym] = detail
                elif detail["missing_fields"]:
                    exclusions["missing"] += 1

            # ── 组装输出项 ──
            extra_fields = [f for f in list(ref_fields) + order_fields
                            if f not in ("symbol", "code")]
            items: List[Dict[str, Any]] = []
            for sym in matched_symbols:
                values = values_map[sym]
                item = self._build_item(sym, basic_map, indicators_map, quotes_map, values, source)
                for f in extra_fields:
                    if f not in item:
                        item[f] = values.get(f)
                detail = detail_map[sym]
                item["hits"] = detail["hits"]
                item["missing_fields"] = detail["missing_fields"]
                items.append(item)

            # ── 排序与分页 ──
            if order_by:
                items = dsl.sort_records(items, order_by)
            total_count = len(items)
            page_items = items[offset: offset + limit]

            logger.info(
                f"[database_screening] 完成: total={total_count}, "
                f"返回={len(page_items)}, 数据源={source}, "
                f"下推={push_dataset or 'python'}"
            )
            return {
                "items": page_items,
                "total": total_count,
                "exclusions": exclusions,
                "source": "mongodb",
                "data_source": source,
                "optimization_used": "database",
            }

        except dsl.ScreeningDSLError:
            raise
        except Exception as e:
            logger.error(f"[database_screening] 筛选失败: {e}", exc_info=True)
            raise RuntimeError(f"数据库筛选失败: {str(e)}") from e

    async def screen_stocks(
        self,
        conditions: List[Dict[str, Any]],
        limit: int = 50,
        offset: int = 0,
        order_by: Optional[List[Dict[str, str]]] = None,
        source: Optional[str] = None,
        date: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        """兼容入口：返回 (page_items, total_count)。"""
        result = await self.query_stocks(
            conditions=conditions, limit=limit, offset=offset,
            order_by=order_by, source=source, date=date,
        )
        return result["items"], result["total"]

    async def screen(
        self,
        market: str,
        stage: str,
        filters: Optional[Dict] = None,
        projection: Optional[Dict] = None,
        sort: Optional[List[Tuple[str, int]]] = None,
        skip: int = 0,
        limit: int = 100,
        *,
        include_total: bool = True,
    ) -> Dict:
        """单阶段查询。状态探针只需要最近一条记录，可关闭全量计数并返回 total=None。"""
        db = get_motor_db()
        coll = db[get_collection_name(stage, market)]

        proj = dict(projection) if projection else {"_id": 0}
        if "_id" not in proj:
            proj["_id"] = 0

        query = dict(filters) if filters else {}
        if stage == "news" and market == "CN" and isinstance(query.get("publish_time"), dict):
            bounds = query["publish_time"]
            if bounds and bounds.keys() <= {"$gte", "$lte"} and all(isinstance(t, datetime) for t in bounds.values()):
                return await NewsRepo().read_page(
                    market, query, projection=proj, sort=sort, skip=skip, limit=limit, include_total=include_total,
                )
        if stage == "daily_indicators":
            query = await DailyIndicatorsRepo.trading_query(market, query)
        if stage == "block_trade" and market == "CN":
            repo = BlockTradeRepo()
            items = await repo.read_details(query, projection=proj, sort=sort, skip=skip, limit=limit)
            total = await repo.count_details(query) if include_total else None
            return {"items": items, "total": total}
        cursor = coll.find(query, proj)
        if sort:
            cursor = cursor.sort(sort)
        if skip > 0:
            cursor = cursor.skip(skip)
        if limit and limit > 0:
            cursor = cursor.limit(limit)

        items = await cursor.to_list(length=None)
        total = await coll.count_documents(query) if include_total else None
        return {"items": items, "total": total}

    async def can_handle_conditions(self, conditions: Any) -> bool:
        tree = dsl.normalize_tree(conditions)
        for leaf in dsl.leaves(tree):
            for f in ([leaf.get("field")] + ([leaf.get("target_field")]
                                             if leaf.get("target_field") else [])):
                if f not in self._ALL_SUPPORTED_FIELDS:
                    logger.debug(f"字段 {f} 不支持数据库筛选")
                    return False
            if leaf.get("operator") not in self._OPERATORS and \
                    leaf.get("operator") not in ("between", "in", "not_in"):
                logger.debug(f"操作符 {leaf.get('operator')} 不支持数据库筛选")
                return False
        return True

    # ── 数据集抓取 ──────────────────────────────────────

    @staticmethod
    def is_suspended_at(quote: Dict[str, Any], as_of: Optional[str]) -> bool:
        """历史模式只认截止日当天的行情记录，未知或旧日记录不推断停牌。"""
        if as_of and dsl.normalize_date(quote.get("trade_date")) != as_of_day(as_of):
            return False
        return dsl.is_suspended_quote(quote)

    async def fetch_universe(
        self,
        universe: Optional[Dict[str, Any]],
        *,
        market: str = "CN",
        source: Optional[str] = None,
        as_of: Optional[str] = None,
    ) -> Dict[str, Dict]:
        """返回按代码索引的基础资料。历史模式先投影，板块始终按可见资料判定。"""
        query: Dict[str, Any] = {}
        if source:
            query["data_source"] = source
        symbols = dsl.universe_symbols(universe, market)
        if symbols:
            query["symbol"] = {"$in": list(symbols)}
        if not as_of and universe and universe.get("industries"):
            industries = universe["industries"]
            query["industry"] = {"$in": [industries] if isinstance(industries, str) else list(industries)}

        coll = get_motor_db()[get_collection_name("basic_info", market)]
        result_map: Dict[str, Dict] = {}
        async for row in coll.find(query, {"_id": 0}):
            doc = project_basic_info_for_as_of(row, as_of)
            if not doc or not doc.get("symbol"):
                continue
            if market == "CN":
                if doc.get("market") in ("HK", "US"):
                    continue
                if as_of and not doc.get("updated_at"):
                    # 混入旧 market 字段的板块不属于安全的市场标识。
                    doc["market"] = market
                doc["board"] = dsl.resolve_screening_board(doc, as_of=as_of)
            if dsl.matches_universe_metadata(doc, universe, as_of=as_of):
                result_map[str(doc["symbol"])] = doc
        return result_map

    async def _fetch_latest_indicators(
        self, coll, symbols: Optional[List[str]], source: Optional[str],
        as_of: Optional[str] = None, market: str = "CN",
    ) -> Dict[str, Dict]:
        if symbols is not None and not symbols:
            return {}
        match_stage: Dict[str, Any] = {"data_source": source} if source else {}
        if symbols is not None:
            match_stage["symbol"] = {"$in": symbols}
        if as_of:
            visibility = mongo_as_of_filter("daily_indicators", as_of)
            if visibility:
                match_stage = {"$and": [match_stage, visibility]}
        match_stage = await DailyIndicatorsRepo.trading_query(
            market, match_stage, end=as_of_day(as_of) if as_of else None,
        )
        group_doc: Dict[str, Any] = {"_id": "$symbol"}
        for f in _INDICATOR_GROUP_FIELDS:
            group_doc[f] = {"$first": f"${f}"}
        if as_of:
            group_doc["trade_date"] = {"$first": "$trade_date"}
        pipeline = [
            {"$match": match_stage},
            {"$sort": {"symbol": 1, "trade_date": -1}},
            {"$group": group_doc},
        ]
        result_map: Dict[str, Dict] = {}
        async for doc in coll.aggregate(pipeline):
            if as_of and not is_record_visible("daily_indicators", doc, as_of):
                continue
            s = doc.get("_id")
            if s:
                result_map[str(s)] = {f: doc.get(f) for f in _INDICATOR_GROUP_FIELDS}
        return result_map

    @staticmethod
    def _daily_quote_lookup(collection: str, symbols: List[str], as_of: str) -> List[Dict]:
        """按唯一索引逐股读最近两条，避免按全部历史记录重排周期。

        每日仅可能有 daily 和旧空周期各一条。按索引顺序取两条即可覆盖
        最近一日的全部版本，调用方按整行优先选日线，不能让前一日替代最近日。
        """
        match = {"period": {"$in": [None, "daily"]}}
        match.update(mongo_as_of_filter("daily_quotes", as_of) or {})
        return [
            {"$documents": [{"symbol": s} for s in dict.fromkeys(symbols)]},
            {"$lookup": {
                "from": collection, "localField": "symbol", "foreignField": "symbol",
                "as": "quotes",
                "pipeline": [
                    {"$match": match},
                    {"$sort": {"trade_date": -1, "period": 1}},
                    {"$limit": 2},
                ],
            }},
        ]

    async def _fetch_quotes(
        self, coll, symbols: List[str],
        as_of: Optional[str] = None,
    ) -> Dict[str, Dict]:
        if not symbols:
            return {}
        if as_of:
            cursor = coll.database.aggregate(self._daily_quote_lookup(coll.name, symbols, as_of))
        else:
            cursor = coll.find({"symbol": {"$in": symbols}}, {"_id": 0})

        quotes_map: Dict[str, Dict] = {}
        async for row in cursor:
            if as_of:
                daily = daily_quote_rows(row["quotes"])
                if not daily or not is_record_visible("daily_quotes", daily[0], as_of):
                    continue
                doc = daily[0]
            else:
                doc = row
            symbol = doc.get("symbol")
            if not symbol:
                continue
            if doc.get("close") is None:
                doc["close"] = doc.get("last_price")
            if doc.get("volume") is None:
                doc["volume"] = doc.get("last_volume")
            quotes_map[str(symbol)] = doc
        return quotes_map

    async def fetch_technical_windows(
        self, symbols: List[str], start_date: str, end_date: str,
    ) -> Dict[str, List[Dict]]:
        """读取一批 A 股在闭区间内的复权日线，各股日期升序，缺行情的股票不返回。

        调用方分批传入股票。只为有日线的股票读取窗口内因子，必要时按索引取期初值。
        库故障原样抛出，不能将读取失败当成无复权事件。
        """
        if not symbols:
            return {}
        db = get_motor_db()
        quotes = db[get_collection_name("daily_quotes", "CN")]
        factors = db[get_collection_name("adj_factors", "CN")]
        window = _day_window("trade_date", start_date, end_date)
        projection = dict.fromkeys((
            "symbol", "trade_date", "period", "data_source", "open", "high", "low", "close",
            "pre_close", "pct_chg", "volume", "vol", "amount", "status", "suspended",
        ), 1)
        by_symbol: Dict[str, List[Dict]] = {}
        # 交易日跨股票、行情与因子反复出现，只在本批次内复用日期解析结果。
        day = lru_cache(maxsize=512)(normalize_day)
        rows = quotes.find(
            {"symbol": {"$in": symbols}, "period": {"$in": [None, "daily"]}, **window},
            {"_id": 0, **projection},
        )
        async for row in rows:
            row["trade_date"] = day(row["trade_date"])
            if row["trade_date"]:
                if row.get("volume") is None and row.get("vol") is not None:
                    row["volume"] = row["vol"]
                by_symbol.setdefault(row["symbol"], []).append(row)
        if not by_symbol:
            return {}
        for symbol, group in by_symbol.items():
            by_symbol[symbol] = sorted(daily_quote_rows(group), key=lambda r: r["trade_date"])

        factor_rows = {symbol: [] for symbol in by_symbol}
        valid = {"adj_factor": {"$gt": 0, "$lt": float("inf")}}
        fields = {"_id": 0, "symbol": 1, "trade_date": 1, "adj_factor": 1}
        async for row in factors.find({"symbol": {"$in": list(by_symbol)}, **valid, **window}, fields):
            row["trade_date"] = day(row["trade_date"])
            if row["trade_date"]:
                factor_rows[row["symbol"]].append(row)

        need_prior = [
            symbol for symbol, group in by_symbol.items()
            if not any(f["trade_date"] <= group[0]["trade_date"] for f in factor_rows[symbol])
        ]
        if need_prior:
            # BSON 跨类型排序不代表时间先后，分别取最近一行，交给同一阶跃对齐函数选取。
            pipeline = [{"$documents": [{"symbol": symbol} for symbol in need_prior]}]
            for name, bound in (("iso", start_date), ("date", datetime.fromisoformat(start_date))):
                pipeline.append({"$lookup": {
                    "from": factors.name, "localField": "symbol", "foreignField": "symbol", "as": name,
                    "pipeline": [
                        {"$match": {"trade_date": {"$lt": bound}, **valid}},
                        {"$sort": {"trade_date": -1}}, {"$limit": 1}, {"$project": fields},
                    ],
                }})
            async for doc in db.aggregate(pipeline):
                for row in doc["iso"] + doc["date"]:
                    row["trade_date"] = day(row["trade_date"])
                    factor_rows[doc["symbol"]].append(row)

        return {symbol: apply_adj_factors(group, factor_rows[symbol]) for symbol, group in by_symbol.items()}

    async def _fetch_latest_financial(
        self, coll, symbols: Optional[List[str]], source: Optional[str],
        as_of: Optional[str] = None,
    ) -> Dict[str, Dict]:
        if symbols is not None and not symbols:
            return {}
        match_stage: Dict[str, Any] = {}
        if symbols is not None:
            match_stage["symbol"] = {"$in": symbols}
        if source:
            match_stage["data_source"] = source
        group_doc: Dict[str, Any] = {
            "_id": "$symbol",
            "roe": {"$first": "$roe"},
            "gross_margin": {"$first": "$gross_margin"},
            "debt_ratio": {"$first": "$debt_ratio"},
            "report_period": {"$first": "$report_period"},
        }
        pipeline = [{"$match": match_stage}]
        if as_of:
            pipeline.extend(financial_history_stages(as_of_day(as_of)))
            group_doc["announce_date"] = {"$first": "$announce_date"}
        else:
            pipeline.append({"$sort": {"symbol": 1, "report_period": -1}})
        pipeline.append({"$group": group_doc})
        result_map: Dict[str, Dict] = {}
        async for doc in coll.aggregate(pipeline):
            if as_of and not is_record_visible("financial_data", doc, as_of):
                continue
            s = doc.get("_id")
            if s:
                result_map[str(s)] = {
                    "roe": doc.get("roe"),
                    "gross_margin": doc.get("gross_margin"),
                    "debt_ratio": doc.get("debt_ratio"),
                    "report_period": doc.get("report_period"),
                }
        return result_map

    async def _fetch_latest_factors(
        self, coll, symbols: Optional[List[str]],
        as_of: Optional[str] = None,
    ) -> Dict[str, Dict]:
        if symbols is not None and not symbols:
            return {}
        if as_of:
            clauses: List[Dict[str, Any]] = []
            if symbols is not None:
                clauses.append({"symbol": {"$in": symbols}})
            visibility = mongo_as_of_filter("factor_scores", as_of)
            if visibility:
                clauses.append(visibility)
            match_stage = (
                clauses[0] if len(clauses) == 1
                else {"$and": clauses} if clauses else {}
            )
            pipeline = [
                {"$match": match_stage},
                {"$sort": {"symbol": 1, "trade_date": -1}},
                {"$group": {"_id": "$symbol", "doc": {"$first": "$$ROOT"}}},
            ]
            result_map: Dict[str, Dict] = {}
            async for group in coll.aggregate(pipeline):
                doc = group.get("doc")
                if not isinstance(doc, dict):
                    continue
                if not is_record_visible("factor_scores", doc, as_of):
                    continue
                s = group.get("_id")
                if s:
                    result_map[str(s)] = {
                        k: v for k, v in doc.items() if k != "_id"
                    }
            return result_map
        latest = await coll.find_one({}, {"trade_date": 1}, sort=[("trade_date", -1)])
        if not latest or not latest.get("trade_date"):
            return {}
        trade_date = latest["trade_date"]
        query: Dict[str, Any] = {"trade_date": trade_date}
        if symbols is not None:
            query["symbol"] = {"$in": symbols}
        result_map = {}
        async for doc in coll.find(query, {"_id": 0}):
            s = doc.get("symbol")
            if s:
                result_map[str(s)] = doc
        return result_map

    async def fetch_field_values_for_symbols(
        self, symbols: List[str], fields: List[str], market: str = "CN",
        source: Optional[str] = None,
        date: Optional[str] = None,
        *, universe_docs: Optional[Dict[str, Dict]] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """批量取指定字段的合并值（传统路径复用；不应用排除规则）。

        传入 date 时按该日收盘时点取可见数据，不读取实时快照或未来记录。
        universe_docs 可复用同次筛选中 fetch_universe 已按同一时点投影的结果。
        """
        if not symbols or not fields:
            return {}
        as_of = dsl.validate_screening_date(date)
        historical = as_of is not None
        db = get_motor_db()
        indicator_coll = db[get_collection_name("daily_indicators", market)]
        quotes_coll = db[get_collection_name(
            "daily_quotes" if historical else "market_quotes", market
        )]
        financial_coll = db[get_collection_name("financial_data", market)]
        factor_coll = db[get_collection_name("factor_scores", market)]
        basic_map = universe_docs
        if basic_map is None:
            basic_map = await self.fetch_universe({"symbols": symbols}, market=market, as_of=as_of)
        field_set = set(fields)
        # 历史财务字段只认已公告的财报，不回退指标与因子副本。
        fallback_fields = field_set - _FINANCIAL_FIELDS if historical else field_set
        indicators_map = await self._fetch_latest_indicators(
            indicator_coll, symbols, source, as_of=as_of, market=market
        ) if fallback_fields & _INDICATOR_FIELDS else {}
        quotes_map = await self._fetch_quotes(
            quotes_coll, symbols, as_of=as_of
        ) if field_set & (_QUOTE_FIELDS | {"trade_date"}) else {}
        financial_map = await self._fetch_latest_financial(
            financial_coll, symbols, source, as_of=as_of
        ) if field_set & _FINANCIAL_FIELDS else {}
        factor_map = await self._fetch_latest_factors(
            factor_coll, symbols, as_of=as_of
        ) if fallback_fields & _FACTOR_FIELDS else {}
        out: Dict[str, Dict[str, Any]] = {}
        for sym in symbols:
            if historical and sym not in basic_map:
                out[sym] = {field: None for field in fields}
                continue
            values = self._build_values(
                sym, basic_map, indicators_map, quotes_map,
                financial_map, factor_map, historical=historical,
            )
            out[sym] = {f: values.get(f) for f in fields}
        return out

    # ── 合并值 / 输出项 ──────────────────────────────────

    @staticmethod
    def _fnum(v: Any) -> Optional[float]:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        return None

    def _build_values(
        self,
        sym: str,
        basic_map: Dict[str, Dict],
        indicators_map: Dict[str, Dict],
        quotes_map: Dict[str, Dict],
        financial_map: Dict[str, Dict],
        factor_map: Dict[str, Dict],
        *,
        historical: bool = False,
    ) -> Dict[str, Any]:
        bi = basic_map.get(sym, {})
        ind = indicators_map.get(sym, {})
        qd = quotes_map.get(sym, {})
        fin = financial_map.get(sym, {})
        fac = factor_map.get(sym, {})

        raw_total = ind.get("total_mv")
        raw_circ = ind.get("circ_mv")
        total_mv = raw_total / 1e8 if isinstance(raw_total, (int, float)) else None
        circ_mv = raw_circ / 1e8 if isinstance(raw_circ, (int, float)) else None

        roe = fin.get("roe")
        gross_margin = fin.get("gross_margin")
        debt_ratio = fin.get("debt_ratio")
        # 日指标和因子记录中的财务副本缺公告时间，不能据此认定当时已披露。
        if not historical:
            if roe is None:
                roe = ind.get("roe")
            if roe is None:
                roe = fac.get("roe")
            if gross_margin is None:
                gross_margin = fac.get("gross_margin")
            if debt_ratio is None:
                debt_ratio = fac.get("debt_ratio")

        volume_ratio = ind.get("volume_ratio")
        if volume_ratio is None:
            volume_ratio = fac.get("volume_ratio")

        values: Dict[str, Any] = {
            "symbol": sym,
            "code": sym,
            "name": bi.get("name"),
            "industry": bi.get("industry"),
            "area": bi.get("area"),
            "market": bi.get("market"),
            "list_date": bi.get("list_date"),
            "total_mv": total_mv,
            "circ_mv": circ_mv,
            "market_cap": total_mv,
            "pe": ind.get("pe_ttm"),
            "pb": ind.get("pb"),
            "pe_ttm": ind.get("pe_ttm"),
            "pb_mrq": ind.get("pb_mrq"),
            "turnover_rate": ind.get("turnover_rate"),
            "volume_ratio": volume_ratio,
            "roe": roe,
            "gross_margin": gross_margin,
            "debt_ratio": debt_ratio,
            "close": qd.get("close"),
            "pct_chg": qd.get("pct_chg"),
            "amount": qd.get("amount"),
            "volume": qd.get("volume"),
            "trade_date": qd.get("trade_date"),
            "ma20": None, "rsi14": None,
            "kdj_k": None, "kdj_d": None, "kdj_j": None,
            "dif": None, "dea": None, "macd_hist": None,
        }
        for f in _FACTOR_FIELDS:
            if f in ("roe", "gross_margin", "debt_ratio", "volume_ratio", "pb_mrq"):
                continue
            values[f] = fac.get(f)
        return values

    def _build_item(
        self,
        sym: str,
        basic_map: Dict[str, Dict],
        indicators_map: Dict[str, Dict],
        quotes_map: Dict[str, Dict],
        values: Dict[str, Any],
        source: Optional[str],
    ) -> Dict[str, Any]:
        bi = basic_map.get(sym, {})
        ind = indicators_map.get(sym, {})
        qd = quotes_map.get(sym, {})
        raw_total = ind.get("total_mv")
        raw_circ = ind.get("circ_mv")
        total_mv_yi = round(raw_total / 1e8, 2) if isinstance(raw_total, (int, float)) else None
        circ_mv_yi = round(raw_circ / 1e8, 2) if isinstance(raw_circ, (int, float)) else None
        return {
            "symbol": sym,
            "name": bi.get("name"),
            "industry": bi.get("industry"),
            "area": bi.get("area"),
            "market": "A股",
            "board": bi.get("board"),
            "exchange": bi.get("exchange"),
            "list_date": bi.get("list_date"),

            "total_mv": total_mv_yi,
            "circ_mv": circ_mv_yi,
            "pe": ind.get("pe_ttm"),
            "pb": ind.get("pb"),
            "pe_ttm": ind.get("pe_ttm"),
            "pb_mrq": ind.get("pb_mrq"),
            "roe": values.get("roe"),
            "turnover_rate": ind.get("turnover_rate"),
            "volume_ratio": values.get("volume_ratio"),

            "close": qd.get("close"),
            "pct_chg": qd.get("pct_chg"),
            "amount": qd.get("amount"),
            "volume": qd.get("volume"),
            "trade_date": qd.get("trade_date"),

            "ma20": None, "rsi14": None,
            "kdj_k": None, "kdj_d": None, "kdj_j": None,
            "dif": None, "dea": None, "macd_hist": None,

            "data_source": bi.get("data_source") or source,
            "updated_at": bi.get("updated_at"),
        }

    # ── 交易日 ─────────────────────────────────────────

    async def get_latest_trade_date(self, market: str = "CN") -> Optional[str]:
        """最新交易日（daily_quotes 中最大 trade_date；无数据返回 None）。"""
        db = get_motor_db()
        quotes = db[get_collection_name("daily_quotes", market)]
        # BSON 按类型排序，直接取最大值会让旧日期排在较新的 ISO 字符串之前。
        days = []
        for kind in ("string", "date"):
            doc = await quotes.find_one(
                {"period": {"$in": [None, "daily"]}, "trade_date": {"$type": kind}},
                {"trade_date": 1},
                sort=[("trade_date", -1)],
            )
            if doc and (day := normalize_day(doc.get("trade_date"))):
                days.append(day)
        return max(days, default=None)

    async def get_trade_dates(self, market: str = "CN",
                              start: Optional[str] = None,
                              end: Optional[str] = None) -> List[str]:
        """交易日列表（优先 trade_calendar，空时回退 daily_quotes 的 distinct trade_date）。"""
        db = get_motor_db()
        for domain, field, query in (
            ("trade_calendar", "cal_date", {"is_open": True}),
            ("daily_quotes", "trade_date", {"period": {"$in": [None, "daily"]}}),
        ):
            coll = db[get_collection_name(domain, market)]
            raw = await coll.distinct(field, {**query, **_day_window(field, start, end)})
            days = {day for value in raw if (day := normalize_day(value))}
            if days:
                return sorted(days)
        return []

    # ── MongoDB 条件树翻译与下推 ─────────────────────────

    def translate_tree_to_mongo(self, node: Dict[str, Any], dataset: str) -> Dict[str, Any]:
        """把条件树翻译为指定数据集的 MongoDB 过滤文档（$and/$or/$nor + $expr）。"""
        if dsl.is_group(node):
            logic = node.get("logic", "AND")
            children = [self.translate_tree_to_mongo(c, dataset)
                        for c in node.get("children", [])]
            if logic == "AND":
                return {"$and": children}
            if logic == "OR":
                return {"$or": children}
            return {"$nor": children}
        return self._translate_leaf(node, dataset)

    def _db_field(self, field: str, dataset: str) -> str:
        if dataset == "basic":
            return "symbol" if field == "code" else field
        if dataset == "indicator":
            return _INDICATOR_FIELD_MAP.get(field, field)
        return field

    def _translate_leaf(self, leaf: Dict[str, Any], dataset: str) -> Dict[str, Any]:
        field = leaf["field"]
        operator = leaf["operator"]
        db_field = self._db_field(field, dataset)
        target = leaf.get("target_field")
        if target is not None:
            db_target = self._db_field(target, dataset)
            expr_op = self._OPERATORS.get(operator)
            if expr_op is None:
                raise ValueError(f"字段比较不支持操作符: {operator}")
            return {"$and": [
                {"$expr": {expr_op: [f"${db_field}", f"${db_target}"]}},
                {db_field: {"$exists": True, "$ne": None}},
                {db_target: {"$exists": True, "$ne": None}},
            ]}

        value = leaf.get("value")
        if dataset == "indicator" and db_field in ("total_mv", "circ_mv"):
            if isinstance(value, list):
                value = [
                    v * 1e8 if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                    for v in value
                ]
            elif isinstance(value, (int, float)) and not isinstance(value, bool):
                value = value * 1e8

        if operator == "between":
            return {db_field: {"$gte": value[0], "$lte": value[1]}}
        if operator == "contains":
            return {db_field: {"$regex": re.escape(str(value)), "$options": "i"}}
        if operator == "in":
            return {db_field: {"$in": list(value)}}
        if operator == "not_in":
            return {"$and": [
                {db_field: {"$exists": True, "$ne": None}},
                {db_field: {"$nin": list(value)}},
            ]}
        if operator == "!=":
            return {"$and": [
                {db_field: {"$exists": True, "$ne": None}},
                {db_field: {"$ne": value}},
            ]}
        mongo_op = self._OPERATORS.get(operator)
        if mongo_op is None:
            raise ValueError(f"操作符 {operator} 不能翻译为数据库查询")
        return {db_field: {mongo_op: value}}

    def _single_pushdown_dataset(self, node: Optional[Dict[str, Any]]) -> Optional[str]:
        if not node:
            return None
        datasets = set()
        for leaf in dsl.leaves(node):
            fields = [leaf.get("field")]
            target = leaf.get("target_field")
            if target:
                fields.append(target)
                # 市值字段对外为亿元、库内为元；与非市值字段比较量纲不同，禁止下推
                if (leaf.get("field") in _MARKET_CAP_FIELDS) != (target in _MARKET_CAP_FIELDS):
                    return None
            if leaf.get("operator") in ("cross_up", "cross_down"):
                return None
            for f in fields:
                ds = _PUSHDOWN_DATASET.get(f)
                if ds is None:
                    return None
                datasets.add(ds)
        if len(datasets) == 1:
            return next(iter(datasets))
        return None

    async def _push_query_expression(
        self,
        dataset: str,
        tree: Dict[str, Any],
        symbols: List[str],
        source: Optional[str],
        date: Optional[str],
        basic_coll,
        indicator_coll,
        quotes_coll,
        financial_coll,
        factor_coll,
        market: str = "CN",
    ) -> set:
        if not symbols:
            return set()
        mongo_filter = self.translate_tree_to_mongo(tree, dataset)
        sym_clause = {"symbol": {"$in": symbols}}
        base_match = {**sym_clause, "data_source": source} if source else sym_clause
        if dataset == "basic":
            clauses = [base_match, mongo_filter]
            docs = await basic_coll.find({"$and": clauses}, {"symbol": 1}).to_list(length=None)
            return {str(d.get("symbol")) for d in docs if d.get("symbol")}
        if dataset == "quote":
            clauses = [sym_clause, mongo_filter]
            docs = await quotes_coll.find({"$and": clauses}, {"symbol": 1}).to_list(length=None)
            return {str(d.get("symbol")) for d in docs if d.get("symbol")}
        if dataset == "indicator":
            base_match = await DailyIndicatorsRepo.trading_query(
                market, base_match, end=as_of_day(date) if date else None,
            )
            group_doc: Dict[str, Any] = {"_id": "$symbol"}
            for f in _INDICATOR_GROUP_FIELDS:
                group_doc[f] = {"$first": f"${f}"}
            pipeline = [
                {"$match": base_match},
                {"$sort": {"symbol": 1, "trade_date": -1}},
                {"$group": group_doc},
                {"$match": mongo_filter},
                {"$project": {"symbol": "$_id", "_id": 0}},
            ]
            return {str(d.get("symbol")) async for d in indicator_coll.aggregate(pipeline)
                    if d.get("symbol")}
        if dataset == "financial":
            pipeline = [
                {"$match": base_match},
                {"$sort": {"symbol": 1, "report_period": -1}},
                {"$group": {
                    "_id": "$symbol",
                    "roe": {"$first": "$roe"},
                    "gross_margin": {"$first": "$gross_margin"},
                    "debt_ratio": {"$first": "$debt_ratio"},
                    "report_period": {"$first": "$report_period"},
                }},
                {"$match": mongo_filter},
                {"$project": {"symbol": "$_id", "_id": 0}},
            ]
            return {str(d.get("symbol")) async for d in financial_coll.aggregate(pipeline)
                    if d.get("symbol")}
        # factor
        latest = await factor_coll.find_one({}, {"trade_date": 1}, sort=[("trade_date", -1)])
        if not latest or not latest.get("trade_date"):
            return set()
        clauses = [{"trade_date": latest["trade_date"]}, sym_clause, mongo_filter]
        docs = await factor_coll.find({"$and": clauses}, {"symbol": 1}).to_list(length=None)
        return {str(d.get("symbol")) for d in docs if d.get("symbol")}

    # ── 统计 & 枚举 ──────────────────────────────────────

    async def list_industries(self, market: str = "CN") -> Dict[str, Any]:
        """列出启用数据源中首个具有效行业数据的行业分布。

        按 PriorityConfig 的 basic_info 优先级逐个读取标准库，不触发上游查询。
        行业值须为有效字符串，去除首尾空白后合并同名；同一 symbol 只计一次。
        返回 {industries: [{value, label, count}], total, source}；
        所有来源均无有效行业时 source 为 "none"。
        """
        from app.data.core.registry.priority import PriorityConfig

        db = get_motor_db()
        collection = db[get_collection_name("basic_info", market)]
        pc = PriorityConfig()
        enabled_sources = await pc.get_priority(market, "basic_info")
        logger.debug("行业选项 market=%s sources=%s", market, enabled_sources)

        for raw_src in enabled_sources or []:
            if not isinstance(raw_src, str):
                continue
            src = raw_src.strip()
            if not src:
                continue
            counts: Dict[str, int] = {}
            # 标准基础表按 symbol 唯一。先在库内聚合，避免为一次下拉列表传输整张证券表。
            cursor = collection.aggregate([
                {"$match": {"data_source": src, "industry": {"$type": "string"}}},
                {"$group": {"_id": "$industry", "count": {"$sum": 1}}},
            ])
            async for doc in cursor:
                raw_name = doc["_id"]
                name = raw_name.strip() if isinstance(raw_name, str) else ""
                if name:
                    counts[name] = counts.get(name, 0) + doc["count"]
            if counts:
                industries = [
                    {"value": name, "label": name, "count": count}
                    for name, count in sorted(
                        counts.items(), key=lambda item: (-item[1], item[0])
                    )
                ]
                logger.debug("行业选项 source=%s count=%d", src, len(industries))
                return {
                    "industries": industries,
                    "total": len(industries),
                    "source": src,
                }
            logger.debug("数据源 %s 暂无行业数据，尝试下一来源", src)

        logger.warning(f"[list_industries] 市场={market} 所有数据源均无有效行业数据")
        return {"industries": [], "total": 0, "source": "none"}

    async def get_field_statistics(self, field: str) -> Dict[str, Any]:
        """获取字段统计信息。"""
        try:
            db = get_motor_db()

            if field in _INDICATOR_FIELDS:
                db_field = _INDICATOR_FIELD_MAP.get(field, field)
                coll = db[get_collection_name("daily_indicators", "CN")]
                match_stage = await DailyIndicatorsRepo.trading_query(
                    "CN", {db_field: {"$exists": True, "$ne": None}},
                )
                pipeline = [
                    {"$match": match_stage},
                    {"$sort": {"trade_date": -1}},
                    {"$group": {
                        "_id": "$symbol",
                        db_field: {"$first": f"${db_field}"},
                    }},
                    {"$group": {
                        "_id": None,
                        "min": {"$min": f"${db_field}"},
                        "max": {"$max": f"${db_field}"},
                        "avg": {"$avg": f"${db_field}"},
                        "count": {"$sum": 1},
                    }},
                ]
            elif field in _BASIC_INFO_FIELDS:
                coll = db[get_collection_name("basic_info", "CN")]
                db_field = field if field != "code" else "symbol"
                pipeline = [
                    {"$match": {db_field: {"$exists": True, "$ne": None}}},
                    {"$group": {
                        "_id": None,
                        "min": {"$min": f"${db_field}"},
                        "max": {"$max": f"${db_field}"},
                        "avg": {"$avg": f"${db_field}"},
                        "count": {"$sum": 1},
                    }},
                ]
            else:
                return {}

            result = await coll.aggregate(pipeline).to_list(length=1)
            if result:
                stats = result[0]
                avg_value = stats.get("avg")
                return {
                    "field": field,
                    "min": stats.get("min"),
                    "max": stats.get("max"),
                    "avg": round(avg_value, 2) if isinstance(avg_value, (int, float)) else None,
                    "count": stats.get("count", 0),
                }
            return {"field": field, "count": 0}

        except Exception as e:
            logger.error(f"获取字段统计失败: {e}", exc_info=True)
            return {"field": field, "error": str(e)}

    async def get_available_values(self, field: str, limit: int = 100) -> List[str]:
        """获取字段的可选值列表。"""
        try:
            if field in _BASIC_INFO_FIELDS:
                db = get_motor_db()
                coll = db[get_collection_name("basic_info", "CN")]
                db_field = field if field != "code" else "symbol"
                values = await coll.distinct(db_field)
                values = [v for v in values if v is not None]
                values.sort()
                return values[:limit]
            return []
        except Exception as e:
            logger.error(f"获取字段可选值失败: {e}", exc_info=True)
            return []

    # ── 通用条件构建（保留兼容）──────────────────────────

    def _apply_condition(
        self, query: Dict[str, Any], db_field: str, operator: str, value: Any
    ) -> None:
        """将单个条件应用到 query 字典。"""
        if operator == "between":
            if isinstance(value, list) and len(value) == 2:
                if db_field in query:
                    query[db_field].update({"$gte": value[0], "$lte": value[1]})
                else:
                    query[db_field] = {"$gte": value[0], "$lte": value[1]}
        elif operator == "contains":
            safe_value = re.escape(str(value))
            if db_field in query:
                query[db_field].update({"$regex": safe_value, "$options": "i"})
            else:
                query[db_field] = {"$regex": safe_value, "$options": "i"}
        elif operator in self._OPERATORS:
            mongo_op = self._OPERATORS[operator]
            if db_field in query:
                query[db_field][mongo_op] = value
            else:
                query[db_field] = {mongo_op: value}

    @staticmethod
    def _compare(field_value: Any, operator: str, value: Any) -> bool:
        """比较单个值是否满足条件。"""
        try:
            if operator == "between" and isinstance(value, list) and len(value) == 2:
                return value[0] <= field_value <= value[1]
            elif operator == ">":
                return field_value > value
            elif operator == "<":
                return field_value < value
            elif operator == ">=":
                return field_value >= value
            elif operator == "<=":
                return field_value <= value
            elif operator == "==":
                return field_value == value
            elif operator == "!=":
                return field_value != value
            elif operator == "in":
                return isinstance(value, list) and field_value in value
            elif operator == "not_in":
                return isinstance(value, list) and field_value not in value
        except (TypeError, ValueError):
            return False
        return True
