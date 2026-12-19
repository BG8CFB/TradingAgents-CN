"""指数基准宇宙与基准映射 — 单一事实源。

宇宙固定（<10 只基准指数），与各市场源 adapter 的能力耦合（改宇宙必伴随
改接入代码），因此用 Python 常量而非 yaml 配置。symbol 为指数规范码：
CN 带交易所后缀（与 tushare ts_code 一致、与 6 位股票码天然区分），
HK/US 用公认缩写（HSI / SPX），源方言（如 yfinance 的 ^HSI / ^GSPC）
一律在 adapter 内转换。
"""

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from app.data.core.as_of import as_of_day, normalize_day
from app.data.core.symbols import normalize_symbol
from app.utils.stock_utils import StockMarket, StockUtils

INDEX_UNIVERSE: Dict[str, Dict[str, Dict[str, Any]]] = {
    "CN": {
        "000300.SH": {"published_from": "2005-04-08", "name": "沪深300", "boards": ["主板"], "default": True},
        "000001.SH": {"published_from": "1991-07-15", "name": "上证指数", "overview": True},
        "399001.SZ": {"published_from": "1995-01-23", "name": "深证成指", "overview": True},
        "399006.SZ": {"published_from": "2010-06-01", "name": "创业板指", "boards": ["创业板"], "overview": True},
        "000688.SH": {
            "published_from": "2020-07-22",
            "first_open": "2020-07-23",
            "name": "科创50",
            "boards": ["科创板"],
        },
        "899050.BJ": {"published_from": "2022-11-21", "name": "北证50", "boards": ["北交所"]},
    },
    "HK": {
        "HSI": {"name": "恒生指数", "boards": [], "default": True},
    },
    "US": {
        "SPX": {"name": "标普500", "boards": [], "default": True},
    },
}


def is_cn_index_exchange_allowed(digits: str, exchange: str) -> bool:
    """北交所仅使用已登记代码，保留沪深市场历史上可按明确后缀查询的指数。"""
    if f"{digits}.BJ" in INDEX_UNIVERSE["CN"]:
        return exchange == "BJ"
    return exchange in ("SH", "SZ")


def index_quote_window(
    market: str,
    symbol: str,
    as_of: Optional[str],
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    """返回已发布指数在历史查询中的闭区间，起点晚于终点表示该时点无数据。

    未指定时点或缺少公开日期的指数沿用原始查询。日线只有日期，没有确切的
    当日发布时间，明确给出日内时刻时仅取已结束的自然日。非法截止日抛 ValueError。
    """
    first = INDEX_UNIVERSE.get(market, {}).get(symbol, {}).get("published_from")
    if not first or not as_of:
        return None
    day = as_of_day(as_of)
    if not day:
        return None
    if len(as_of.strip()) > 10 and day >= first:
        day = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    return max(first, normalize_day(start) or first), min(day, normalize_day(end) or day)


def get_index_symbols(market: str) -> List[str]:
    """该市场需同步的指数规范码列表。"""
    return list(INDEX_UNIVERSE.get(market, {}).keys())


def resolve_benchmark(market: str, board: Optional[str], *, entry_day: Optional[str] = None) -> Optional[str]:
    """market(+board) → 基准指数规范码。

    CN 按 board 精确匹配 boards 列表，未匹配/None → 该市场 default；
    HK/US 恒为市场 default。市场未接入或指定的开盘入场早于基准公开时返回 None，
    不使用其他板块代替缺少历史的正确基准。
    """
    universe = INDEX_UNIVERSE.get(market)
    if not universe:
        return None
    selected = next(
        (symbol for symbol, meta in universe.items() if board and board in meta.get("boards", ())),
        None,
    )
    if not selected:
        selected = next((symbol for symbol, meta in universe.items() if meta.get("default")), None)
    if selected and entry_day:
        meta = universe[selected]
        first_open = meta.get("first_open") or meta.get("published_from")
        if first_open and entry_day < first_open:
            return None
    return selected


def infer_board(symbol: str) -> str:
    """按规范股票码前缀推断 A 股板块，无法细分时兼容原结算的主板回退。"""
    code = normalize_symbol(symbol, "CN")
    if code.startswith("30"):
        return "创业板"
    if code.startswith("68"):
        return "科创板"
    if code.startswith(("4", "8", "92")):
        return "北交所"
    return "主板"


def resolve_index_target(symbol: str) -> Optional[tuple[str, str]]:
    """将已登记的指数或给定股票映射到 (市场, 指数规范码)，非法输入返回 None。

    个股 000001 与指数 000001.SH 的含义不同，必须在股票归一前先查完整指数码。
    这里只确定标的，历史可见性由 index_quote_window 限制。
    """
    raw = str(symbol or "").strip().upper()
    if not raw or not raw.isascii():
        return None
    for market, entries in INDEX_UNIVERSE.items():
        if raw in entries:
            return market, raw
    if raw[:2] in ("SH", "SZ", "BJ") and len(raw) == 8 and raw[2:].isdigit():
        raw = normalize_symbol(raw, "CN")
    market_type = StockUtils.identify_stock_market(raw)
    if market_type == StockMarket.CHINA_A:
        market = "CN"
    elif market_type == StockMarket.HONG_KONG:
        market = "HK"
    elif market_type == StockMarket.US:
        market = "US"
    else:
        return None
    benchmark = resolve_benchmark(market, infer_board(raw) if market == "CN" else None)
    return (market, benchmark) if benchmark else None
