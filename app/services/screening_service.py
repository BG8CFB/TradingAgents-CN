"""
传统筛选服务（内部实现，请勿直接调用）

对外接口请使用 app.services.enhanced_screening_service.EnhancedScreeningService
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
from app.utils.timezone import now_utc

import pandas as pd

# 统一指标库
from app.utils.indicators import IndicatorSpec, compute_many
# 统一多数据源DF接口（按优先级降级）
from app.data.core.adjusted import read_daily_quotes_adjusted

from app.models import screening_dsl as dsl
from app.models.screening import BASIC_FIELDS_INFO
from app.data.schema.domains.factor_scores import FACTOR_FIELDS
from app.services.screening.eval_utils import (
    collect_fields_from_conditions as _collect_fields_from_conditions_util,
    evaluate_conditions_detail as _evaluate_conditions_detail_util,
    evaluate_fund_conditions as _evaluate_fund_conditions_util,
    safe_float as _safe_float_util,
)

# --- DSL 约束 ---
ALLOWED_FIELDS = {
    # 原始行情（统一为小写列）
    "open", "high", "low", "close", "vol", "amount",
    # 派生
    "pct_chg",  # 当日涨跌幅
    # 指标（固定参数）
    "ma5", "ma10", "ma20", "ma60",
    "ema12", "ema26",
    "dif", "dea", "macd_hist",
    "rsi14",
    "boll_mid", "boll_upper", "boll_lower",
    "atr14",
    "kdj_k", "kdj_d", "kdj_j",
    # 预留：基本面（后续实现）
    "pe", "pb", "roe", "market_cap",
    # 基础信息/行情/因子字段（由批量合并值 extra_values 提供）
    *BASIC_FIELDS_INFO.keys(),
    *FACTOR_FIELDS,
}

# 分类：基础行情字段、技术指标字段、基本面字段
BASE_FIELDS = {"open", "high", "low", "close", "vol", "amount", "pct_chg"}
TECH_FIELDS = {
    "ma5", "ma10", "ma20", "ma60",
    "ema12", "ema26",
    "dif", "dea", "macd_hist",
    "rsi14",
    "boll_mid", "boll_upper", "boll_lower",
    "atr14",
    "kdj_k", "kdj_d", "kdj_j",
}
FUND_FIELDS = {"pe", "pb", "roe", "market_cap"}

ALLOWED_OPS = {
    ">", "<", ">=", "<=", "==", "!=", "between",
    "in", "not_in", "contains", "cross_up", "cross_down",
}

# 由 basic_info 文档直接提供的字段（不需要走批量合并值）
_BASIC_DOC_FIELDS = {"symbol", "code", "name", "industry", "area", "market", "list_date"}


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


import logging  # noqa: E402 (intentional late import)
logger = logging.getLogger("agents")


class ScreeningService:
    def __init__(self):
        # 数据源通过统一DF接口获取，不直接绑定具体源
        self.provider = None

    # --- 公共入口 ---
    def run(self, conditions: Dict[str, Any], params: ScreeningParams) -> Dict[str, Any]:
        tree = dsl.normalize_tree(conditions)
        dsl.validate_screening_date(params.date)
        if params.market.upper() != "CN":
            raise dsl.ScreeningDSLError("技术指标路径仅支持 CN 市场")
        universe_docs = self._get_universe_docs(params.universe, as_of=params.date)
        codes = [d.get("symbol") for d in universe_docs if d.get("symbol")]

        if params.date:
            end_date = datetime.strptime(params.date, "%Y-%m-%d")
        else:
            end_date = now_utc()
        start_date = end_date - timedelta(days=220)
        end_s = end_date.strftime("%Y-%m-%d")
        start_s = start_date.strftime("%Y-%m-%d")

        needed_fields = dsl.collect_fields(tree)
        order_fields = [dsl.resolve_field(o.get("field")) for o in (params.order_by or [])
                        if o.get("field")]
        all_fields = set(needed_fields) | set(order_fields)
        need_tech = any(f in TECH_FIELDS for f in all_fields) or any(
            leaf.get("operator") in ("cross_up", "cross_down") for leaf in dsl.leaves(tree)
        )
        need_base = any(f in BASE_FIELDS for f in all_fields) or need_tech or any(
            dsl.resolve_field(leaf.get("target_field")) in BASE_FIELDS | TECH_FIELDS
            for leaf in dsl.leaves(tree) if leaf.get("target_field")
        )
        # 非 K 线字段：基础信息取自 universe 文档，其余走数据层批量合并值
        non_df_fields = [
            f for f in all_fields
            if f not in BASE_FIELDS and f not in TECH_FIELDS
            and f not in _BASIC_DOC_FIELDS and f != "volume"
        ]
        extra_map: Dict[str, Dict[str, Any]] = {}
        if non_df_fields and codes:
            from app.core.async_utils import run_async
            from app.data.query.screening_query import ScreeningQueryService
            try:
                extra_map = run_async(
                    ScreeningQueryService().fetch_field_values_for_symbols(
                        codes, non_df_fields, market=params.market, date=params.date
                    )
                )
            except Exception as e:
                logger.warning("传统路径批量读取非K线字段失败: %s", e)

        # 停牌判断在非 K 线路径需要行情成交量
        vol_map: Dict[str, Any] = {}
        if params.exclude_suspended and not need_base and codes:
            from app.core.async_utils import run_async
            from app.data.query.screening_query import ScreeningQueryService
            try:
                vals = run_async(
                    ScreeningQueryService().fetch_field_values_for_symbols(
                        codes, ["volume", "trade_date"], market=params.market, date=params.date
                    )
                )
                vol_map = {
                    s: v.get("volume") for s, v in vals.items()
                    if not params.date or dsl.normalize_date(v.get("trade_date")) == params.date
                }
            except Exception as e:
                logger.debug("读取成交量失败: %s", e)

        # 交易日列表（新股规则）
        trade_dates: List[str] = []
        as_of_cutoff = dsl.normalize_date(params.date) if params.date else None
        if params.exclude_new_days > 0:
            from app.core.async_utils import run_async
            from app.data.query.screening_query import ScreeningQueryService
            try:
                if as_of_cutoff is None:
                    as_of_cutoff = run_async(
                        ScreeningQueryService().get_latest_trade_date(params.market)
                    )
                trade_dates = run_async(
                    ScreeningQueryService().get_trade_dates(params.market, end=as_of_cutoff)
                )
            except Exception as e:
                logger.debug("读取交易日历失败: %s", e)

        allowed_fields = set(ALLOWED_FIELDS) | set(all_fields)
        exclusions = {"st": 0, "suspended": 0, "new": 0, "missing": 0}
        results: List[Dict[str, Any]] = []

        for doc in universe_docs:
            code = doc.get("symbol")
            if not code:
                continue
            try:
                # 规则顺序 st → suspended → new，先命中先归类
                if params.exclude_st and dsl.is_st_name(doc.get("name"), symbol=code):
                    exclusions["st"] += 1
                    continue

                dfc = None
                last = None
                if need_base:
                    from app.core.async_utils import run_async
                    rows = run_async(
                        read_daily_quotes_adjusted(
                            "CN", code, start_date=start_s, end_date=end_s
                        )
                    )
                    if not rows:
                        continue
                    df = pd.DataFrame(rows)
                    if df.empty:
                        continue
                    dfu = df.rename(columns={
                        "Open": "open", "High": "high", "Low": "low", "Close": "close",
                        "Volume": "vol", "Amount": "amount"
                    }).copy()
                    # 派生 pct_chg 用复权价（跨除权日的不复权价差是分红送股造成的
                    # 假跳空）；库里已有 pct_chg（交易所口径，除权日按除权参考价）
                    # 时保留库值，只补缺失行，保证条件引用 pct_chg 拿到正确口径
                    derived_pct = (
                        dfu["close_adj"].pct_change() * 100.0
                        if "close_adj" in dfu.columns
                        else dfu["close"].pct_change() * 100.0
                    )
                    if "pct_chg" in dfu.columns:
                        dfu["pct_chg"] = dfu["pct_chg"].where(dfu["pct_chg"].notna(), derived_pct)
                    else:
                        dfu["pct_chg"] = derived_pct

                    # 技术指标在前复权价序列上计算：各日复权价除以最后一日因子，
                    # 最后一行价格等于不复权原值——普通比较条件只取最后一行，
                    # 价格区间类条件继续命中原值；交叉类条件拿到无假跳空的序列
                    if need_tech and "adj_factor" in dfu.columns:
                        last_factor = float(dfu["adj_factor"].iloc[-1])
                        if last_factor and last_factor != 1.0:
                            for col in ("open", "high", "low", "close"):
                                dfu[col] = dfu[f"{col}_adj"] / last_factor

                    # 仅在需要技术指标时计算
                    if need_tech:
                        specs = [
                            IndicatorSpec("ma", {"n": 5}),
                            IndicatorSpec("ma", {"n": 10}),
                            IndicatorSpec("ma", {"n": 20}),
                            IndicatorSpec("ema", {"n": 12}),
                            IndicatorSpec("ema", {"n": 26}),
                            IndicatorSpec("macd"),
                            IndicatorSpec("rsi", {"n": 14}),
                            IndicatorSpec("boll", {"n": 20, "k": 2}),
                            IndicatorSpec("atr", {"n": 14}),
                            IndicatorSpec("kdj", {"n": 9, "m1": 3, "m2": 3}),
                        ]
                        dfc = compute_many(dfu, specs)
                    else:
                        dfc = dfu

                    last = dfc.iloc[-1]

                if params.exclude_suspended:
                    if last is not None and (
                        not params.date or dsl.normalize_date(last.get("trade_date")) == params.date
                    ):
                        vol = last.get("vol")
                        if vol is None:
                            vol = last.get("volume")
                        if isinstance(vol, (int, float)) and vol <= 0:
                            exclusions["suspended"] += 1
                            continue
                    elif params.exclude_suspended and not need_base:
                        vol = vol_map.get(code)
                        if isinstance(vol, (int, float)) and vol <= 0:
                            exclusions["suspended"] += 1
                            continue

                if params.exclude_new_days > 0 and dsl.is_new_stock(
                    doc.get("list_date"), trade_dates, as_of_cutoff,
                    params.exclude_new_days,
                ):
                    exclusions["new"] += 1
                    continue

                extra_values: Dict[str, Any] = {
                    f: doc.get(f) for f in _BASIC_DOC_FIELDS if f in doc
                }
                extra_values.setdefault("code", code)
                extra_values.update(extra_map.get(code, {}))

                detail = _evaluate_conditions_detail_util(
                    dfc, tree, allowed_fields, ALLOWED_OPS, extra_values
                ) if tree else {"matched": True, "hits": [], "missing_fields": []}
                if not detail["matched"]:
                    if detail["missing_fields"]:
                        exclusions["missing"] += 1
                    continue

                item: Dict[str, Any] = {"symbol": code}
                if doc.get("name") is not None:
                    item["name"] = doc.get("name")
                if doc.get("industry") is not None:
                    item["industry"] = doc.get("industry")
                if last is not None:
                    item["trade_date"] = dsl.normalize_date(last.get("trade_date"))
                    # 来源随实际使用的日线走，避免将最新基础资料的来源当作历史行情来源。
                    quote_source = last.get("data_source")
                    if isinstance(quote_source, str) and quote_source.strip():
                        item["data_source"] = quote_source.strip()
                    item.update({
                        "close": self._safe_float(last.get("close")),
                        "pct_chg": self._safe_float(last.get("pct_chg")),
                        "amount": self._safe_float(last.get("amount")),
                        "ma20": self._safe_float(last.get("ma20")) if need_tech else None,
                        "rsi14": self._safe_float(last.get("rsi14")) if need_tech else None,
                        "kdj_k": self._safe_float(last.get("kdj_k")) if need_tech else None,
                        "kdj_d": self._safe_float(last.get("kdj_d")) if need_tech else None,
                        "kdj_j": self._safe_float(last.get("kdj_j")) if need_tech else None,
                        "dif": self._safe_float(last.get("dif")) if need_tech else None,
                        "dea": self._safe_float(last.get("dea")) if need_tech else None,
                        "macd_hist": self._safe_float(last.get("macd_hist")) if need_tech else None,
                    })
                # 条件/排序涉及的额外字段（因子、指标等）
                for f in all_fields:
                    if f not in item:
                        val = extra_values.get(f)
                        if val is None and last is not None and f in dfc.columns:
                            val = self._safe_float(last.get(f))
                        item[f] = val
                item["hits"] = detail["hits"]
                item["missing_fields"] = detail["missing_fields"]
                results.append(item)
            except Exception as exc:
                logger.debug("筛选股票 %s 时出错: %s", code, exc)
                continue

        total = len(results)
        # 排序（任意字段，None 排最后）
        if params.order_by:
            results = dsl.sort_records(results, params.order_by)

        # 分页
        start = params.offset or 0
        end = start + (params.limit or 50)
        page_items = results[start:end]

        return {
            "total": total,
            "items": page_items,
            "exclusions": exclusions,
            "source": "api",
            "optimization_used": "traditional",
        }

    def _evaluate_fund_conditions(self, snap: Dict[str, Any], node: Dict[str, Any]) -> bool:
        """Delegate fundamental condition evaluation to utils to keep service slim."""
        return _evaluate_fund_conditions_util(snap, node, FUND_FIELDS)

    def _collect_fields_from_conditions(self, node: Dict[str, Any]) -> List[str]:
        """Delegate field collection to utils."""
        return _collect_fields_from_conditions_util(node, ALLOWED_FIELDS)

    # --- 内部：DSL 评估 ---
    def _evaluate_conditions(self, df: pd.DataFrame, node: Dict[str, Any]) -> bool:
        """Delegate technical/base condition evaluation to utils."""
        return _evaluate_conditions_detail_util(
            df, node, ALLOWED_FIELDS, ALLOWED_OPS
        )["matched"]

    # --- 工具 ---
    def _safe_float(self, v: Any) -> Optional[float]:
        """Delegate numeric coercion to utils."""
        return _safe_float_util(v)

    def _get_universe(self) -> List[str]:
        """获取A股代码集合（经 DataInterface 读取 basic_info 域）"""
        return [d["symbol"] for d in self._get_universe_docs(None) if d.get("symbol")]

    def _get_universe_docs(
        self, universe: Optional[Dict[str, Any]], *, as_of: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """获取 A 股基础信息文档列表（支持 universe 过滤）。"""
        try:
            from app.core.async_utils import run_async
            from app.data.core.as_of import project_basic_info_for_as_of
            from app.data.core.interface import DataInterface
            base_filter: Dict[str, Any] = {
                "$or": [
                    {"market_info.market": "CN"},
                    {"category": "stock_cn"},
                    {"market": "CN"},
                    {"market": {"$in": ["主板", "创业板", "科创板", "北交所"]}},
                ]
            }
            clauses: List[Dict[str, Any]] = [base_filter]
            if universe:
                if universe.get("symbols"):
                    syms = universe["symbols"]
                    if isinstance(syms, str):
                        syms = [syms]
                    from app.data.core.symbols import normalize_symbol
                    norm = []
                    for s in syms:
                        try:
                            norm.append(normalize_symbol(str(s), "CN"))
                        except Exception:
                            norm.append(str(s))
                    clauses.append({"symbol": {"$in": norm}})
                if not as_of and universe.get("industries"):
                    inds = universe["industries"]
                    if isinstance(inds, str):
                        inds = [inds]
                    clauses.append({"industry": {"$in": list(inds)}})
                mk = universe.get("market")
                if not as_of and mk:
                    vals = [mk] if isinstance(mk, str) else list(mk)
                    vals = [v for v in vals
                            if v and str(v).upper() not in ("CN", "A股", "ALL")]
                    if vals:
                        clauses.append({"market": {"$in": vals}})
            filters = clauses[0] if len(clauses) == 1 else {"$and": clauses}
            result = run_async(
                DataInterface.get_instance().screen(
                    "CN",
                    "basic_info",
                    filters=filters,
                    projection={
                        "symbol": 1, "name": 1, "industry": 1, "area": 1,
                        "list_date": 1, "market": 1, "updated_at": 1,
                    },
                    limit=0,
                )
            )
            items = result.get("items", []) or []
            if as_of:
                items = [
                    doc for doc in project_basic_info_for_as_of(items, as_of)
                    if dsl.matches_universe_metadata(doc, universe)
                ]
            seen = set()
            docs = []
            for doc in items:
                sym = doc.get("symbol")
                if sym and sym not in seen:
                    seen.add(sym)
                    docs.append({k: v for k, v in doc.items() if k != "_id"})
            if docs:
                logger.info(f"📊 从数据层获取到 {len(docs)} 只A股股票")
            else:
                logger.warning("⚠️ 数据库中未找到股票数据，请先执行数据同步")
            return docs

        except Exception as e:
            logger.error(f"❌ 从数据层获取股票列表失败: {e}", exc_info=True)
            return []
