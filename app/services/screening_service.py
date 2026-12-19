"""
传统筛选服务（内部实现，请勿直接调用）

对外接口请使用 app.services.enhanced_screening_service.EnhancedScreeningService
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from typing import Any, Dict, List, Optional

import pandas as pd

from app.core.async_utils import run_async
from app.data.query.screening_query import ScreeningQueryService
from app.models import screening_dsl as dsl
from app.utils.indicators import IndicatorSpec, compute_many
from app.utils.timezone import now_tz

# 复合指标一次计算全部输出，筛选、交叉目标和排序共用同一组规格。
_INDICATORS = (
    *(({f"ma{n}"}, IndicatorSpec("ma", {"n": n})) for n in (5, 10, 20, 60)),
    *(({f"ema{n}"}, IndicatorSpec("ema", {"n": n})) for n in (12, 26)),
    ({"dif", "dea", "macd_hist"}, IndicatorSpec("macd")),
    ({"rsi14"}, IndicatorSpec("rsi", {"n": 14})),
    ({"boll_mid", "boll_upper", "boll_lower"}, IndicatorSpec("boll")),
    ({"atr14"}, IndicatorSpec("atr", {"n": 14})),
    ({"kdj_k", "kdj_d", "kdj_j"}, IndicatorSpec("kdj")),
)
TECH_FIELDS = set().union(*(fields for fields, _ in _INDICATORS))
_DISPLAY_FIELDS = ("ma20", "rsi14", "kdj_k", "kdj_d", "kdj_j", "dif", "dea", "macd_hist")
_PRICES = ("open", "high", "low", "close")
_BASE_FIELDS = {*_PRICES, "vol", "amount", "pct_chg"}
_BASIC_DOC_FIELDS = {"symbol", "code", "name", "industry", "area", "market", "list_date"}
_BATCH_SIZE = 200


def _numeric_values(row: pd.Series) -> dict[str, float | None]:
    """指标样本不足或除数为零时保留缺失，避免 NaN、无穷值进入匹配和快照。"""
    return {name: float(value) if isfinite(value) else None for name, value in row.items()}


def _quote_frame(rows, specs, *, adjust_prices: bool) -> pd.DataFrame:
    """交易所涨跌幅优先，缺值由相邻复权收盘价补齐；技术序列统一以前复权末日为基准。"""
    columns = [*_PRICES, "volume", "amount", "pct_chg", "close_adj", "adj_factor"]
    frame = pd.DataFrame(rows, columns=columns, dtype=float)
    frame["vol"] = frame["volume"]
    if frame["pct_chg"].isna().any():
        change = frame["close_adj"].pct_change(fill_method=None) * 100
        frame["pct_chg"] = frame["pct_chg"].fillna(change)
    if adjust_prices and frame["adj_factor"].nunique() > 1:
        # 即使末日因子为 1，较早交易日的因子仍可能不同。
        ratio = frame["adj_factor"] / frame["adj_factor"].iloc[-1]
        frame[list(_PRICES)] = frame[list(_PRICES)].mul(ratio, axis=0)
    return compute_many(frame, specs) if specs else frame


def _quote_windows(query, codes, need_base, start, end):
    """按原股票池顺序消费有界批次，缺少行情也进入排除规则和条件求值。"""
    for index in range(0, len(codes), _BATCH_SIZE):
        batch = codes[index:index + _BATCH_SIZE]
        windows = run_async(query.fetch_technical_windows(batch, start, end)) if need_base else {}
        for code in batch:
            yield code, windows.get(code)


@dataclass
class ScreeningParams:
    market: str = "CN"
    date: Optional[str] = None  # YYYY-MM-DD，None=最近交易日
    adj: str = "qfq"  # 单日价格取原价，技术序列按末日因子对齐
    limit: int = 50
    offset: int = 0
    order_by: Optional[List[Dict[str, str]]] = None  # [{field, direction}]
    exclude_st: bool = True
    exclude_suspended: bool = True
    exclude_new_days: int = 60
    universe: Optional[Dict[str, Any]] = None


class ScreeningService:
    """对 A 股的历史日线和可见的基本面数据求值，保留筛选解释与排除计数。"""

    def run(self, conditions: Optional[Dict[str, Any]], params: ScreeningParams) -> Dict[str, Any]:
        """在工作线程中按条件、排序字段和截止日筛选，返回全量命中数及当前页。"""
        tree = dsl.normalize_tree(conditions)
        cutoff = dsl.validate_screening_date(params.date)
        if params.market.upper() != "CN":
            raise dsl.ScreeningDSLError("技术指标路径仅支持 CN 市场")
        query = ScreeningQueryService()
        universe_docs = run_async(query.fetch_universe(params.universe, as_of=cutoff))
        codes = [
            code for code, doc in universe_docs.items()
            if not params.exclude_st or not dsl.is_st_name(doc.get("name"), symbol=code)
        ]
        exclusions = {"st": len(universe_docs) - len(codes), "suspended": 0, "new": 0, "missing": 0}
        end = date.fromisoformat(cutoff) if cutoff else now_tz().date()
        start = end - timedelta(days=220)

        fields = set(dsl.collect_fields(tree))
        fields.update(dsl.resolve_field(o["field"]) for o in params.order_by or [] if o.get("field"))
        need_cross = any(
            leaf["operator"] in ("cross_up", "cross_down") for leaf in dsl.leaves(tree)
        )
        need_tech = bool(fields & TECH_FIELDS) or need_cross
        need_base = bool(fields & _BASE_FIELDS) or need_tech
        specs = [spec for outputs, spec in _INDICATORS if outputs & fields]
        display_specs = [
            spec for outputs, spec in _INDICATORS
            if need_tech and not outputs.isdisjoint(_DISPLAY_FIELDS) and not outputs & fields
        ]
        extra_fields = fields - _BASE_FIELDS - TECH_FIELDS - _BASIC_DOC_FIELDS
        if need_base:
            extra_fields.discard("volume")
        elif params.exclude_suspended:
            extra_fields.update(("volume", "trade_date"))
        extra_map = run_async(query.fetch_field_values_for_symbols(
            codes, sorted(extra_fields), market="CN", date=cutoff, universe_docs=universe_docs,
        )) if extra_fields and codes else {}

        trade_dates = []
        as_of = cutoff
        if params.exclude_new_days > 0 and codes:
            as_of = cutoff or run_async(query.get_latest_trade_date("CN"))
            trade_dates = run_async(query.get_trade_dates("CN", end=as_of))

        results = []
        for code, rows in _quote_windows(query, codes, need_base, start.isoformat(), end.isoformat()):
            doc = universe_docs[code]
            quote = rows[-1] if rows else extra_map.get(code, {})
            if params.exclude_suspended and query.is_suspended_at(quote, cutoff):
                exclusions["suspended"] += 1
                continue
            if dsl.is_new_stock(doc.get("list_date"), trade_dates, as_of, params.exclude_new_days):
                exclusions["new"] += 1
                continue

            frame = _quote_frame(rows, specs, adjust_prices=need_tech) if rows else None
            values = {f: doc[f] for f in _BASIC_DOC_FIELDS if f in doc}
            values.setdefault("code", code)
            values.update(extra_map.get(code, {}))
            if frame is not None:
                values.update(_numeric_values(frame.iloc[-1]))
            previous = _numeric_values(frame.iloc[-2]) if need_cross and frame is not None and len(frame) > 1 else {}
            detail = dsl.evaluate_detail(tree, values.get, get_previous=previous.get)
            if not detail["matched"]:
                if detail["missing_fields"]:
                    exclusions["missing"] += 1
                continue

            item = {"symbol": code, "hits": detail["hits"], "missing_fields": detail["missing_fields"]}
            for field in ("name", "industry", "board", "exchange"):
                if doc.get(field) is not None:
                    item[field] = doc[field]
            if rows:
                item["trade_date"] = quote["trade_date"]
                source = quote.get("data_source")
                if isinstance(source, str) and source.strip():
                    item["data_source"] = source.strip()
                for field in ("close", "pct_chg", "amount", *_DISPLAY_FIELDS):
                    item[field] = values.get(field)
                if display_specs:
                    # 仅保存三列连续价格，不持有各股完整表，也不在分页后重读可能已经变化的行情。
                    item["_prices"] = frame[["high", "low", "close"]].to_numpy(copy=True)
            for field in fields - item.keys():
                item[field] = values.get(field)
            results.append(item)

        if params.order_by:
            results = dsl.sort_records(results, params.order_by)
        offset = params.offset or 0
        page_items = results[offset:offset + (params.limit or 50)]
        for item in page_items:
            prices = item.pop("_prices", None)
            if prices is not None:
                frame = pd.DataFrame(prices, columns=["high", "low", "close"])
                displayed = _numeric_values(compute_many(frame, display_specs).iloc[-1])
                for field in _DISPLAY_FIELDS:
                    if field in displayed:
                        item[field] = displayed[field]
        return {
            "total": len(results),
            "items": page_items,
            "exclusions": exclusions,
            "source": "api",
            "optimization_used": "traditional",
        }
