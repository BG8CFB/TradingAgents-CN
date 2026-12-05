"""带复权价的日线读取 — 跨日收益与技术指标的正确口径。

daily_quotes 存不复权价（冻结约定），跨除权除息日的涨跌幅 / 收益率 / 技术
指标不能直接用原始 OHLC 计算（除权日价格「真实跳水」但股东并未亏损）。
本模块把 adj_factors 域的累计复权因子（后复权基准：首个除权事件之前为 1，
只在除权日变动，历史值不随取数日期改变）对齐到每一根日线，产出复权价列。

- apply_adj_factors(quote_rows, factor_rows)：纯函数，阶跃语义对齐因子并追加
  adj_factor 与 open_adj / high_adj / low_adj / close_adj / pre_close_adj。
- read_factor_rows(di, market, symbol, quote_rows, end_date)：取对齐这批日线
  所需的因子行（窗口内的行 + 窗口首日之前最近的一行），不读全历史。
- read_daily_quotes_adjusted(market, symbol, start_date, end_date)：经
  DataInterface 读 daily_quotes，再用上两者返回按 trade_date 升序、带上述
  追加字段的行。

降级行为：库里没有任何因子行时全为 1.0（复权价 = 不复权价，无法复权只能按
1.0 处理）。港股 / 美股当前未接入复权因子数据，恒走该降级路径。因子读取
失败（存储故障等）直接抛出、不降级：静默按 1.0 返回等于交出一份「没除过权」
的假复权价，跨除权日的收益会算错，而调用方无从察觉。

消费方用法：
- 跨日收益率 = 两个日期的 ``*_adj`` 比值（如 exit close_adj / entry open_adj - 1）；
- 技术指标（MA / EMA / MACD / RSI / BOLL / ATR / KDJ）在复权价序列上计算；
  需要「最新价等于不复权原价」的前复权口径时，把各日 ``*_adj`` 除以最后一行
  的 ``adj_factor``；
- 展示给用户的价格、涨跌停判定（一字板按交易所公布的不复权价）用原始
  open / high / low / close / pre_close，不用 ``*_adj``。
"""

from bisect import bisect_right
from typing import Any, Dict, List, Optional

from app.data.core.interface import DataInterface

# 参与复权换算的价格字段（原字段为空时对应 _adj 也为 None）
_ADJ_PRICE_FIELDS = ("open", "high", "low", "close", "pre_close")


def _is_valid_factor_row(row: Any) -> bool:
    """因子行能否参与对齐：有业务日期，且 adj_factor 是数值。"""
    return (
        isinstance(row, dict)
        and bool(row.get("trade_date"))
        and isinstance(row.get("adj_factor"), (int, float))
    )


def apply_adj_factors(
    quote_rows: List[Dict[str, Any]],
    factor_rows: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """把累计复权因子按阶跃语义对齐到每根日线，返回追加了复权字段的新行列表。

    输入均为 ``trade_date`` 为 ``YYYY-MM-DD`` 字符串的 dict 列表（不修改入参）。
    每个输出行在原字段之外追加：

    - ``adj_factor``：≤ 该日的最近一行因子（阶跃语义，与因子引擎一致）；
      首个因子行之前为 1.0；没有任何有效因子行时全为 1.0
    - ``open_adj`` / ``high_adj`` / ``low_adj`` / ``close_adj`` / ``pre_close_adj``：
      原字段非空时 = 原值 × ``adj_factor``，原字段为空时为 None
    """
    valid_factors: List[tuple] = []
    for row in factor_rows or []:
        if not _is_valid_factor_row(row):
            continue
        valid_factors.append((str(row["trade_date"]), float(row["adj_factor"])))
    valid_factors.sort(key=lambda t: t[0])
    factor_dates = [t[0] for t in valid_factors]

    out: List[Dict[str, Any]] = []
    for row in quote_rows or []:
        if not isinstance(row, dict):
            out.append(row)
            continue
        new_row = dict(row)
        d = str(new_row.get("trade_date") or "")
        idx = bisect_right(factor_dates, d) - 1 if d else -1
        factor = valid_factors[idx][1] if idx >= 0 else 1.0
        new_row["adj_factor"] = factor
        for field in _ADJ_PRICE_FIELDS:
            v = new_row.get(field)
            new_row[f"{field}_adj"] = None if v is None else v * factor
        out.append(new_row)
    return out


async def read_factor_rows(
    di: DataInterface,
    market: str,
    symbol: str,
    quote_rows: List[Dict[str, Any]],
    end_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """取对齐这批日线所需的全部复权因子行；日线为空时返回空列表，不读因子。

    只读两段，不读全历史：[窗口首日, end_date] 的因子行，加窗口首日当天及之前
    最近的一行（``di.read_latest(as_of_date=…)`` 按主键点查）。阶跃语义下更早
    的行用不到——它们只决定窗口首日之前的因子。因子序列可能是逐日的（长历史
    股数千行），全历史读取会让逐股调用的消费方（选股）为每个标的反复读几十年
    的因子。

    ``di`` 由调用方传入（``DataInterface.get_instance()``），读取范围因此可以
    不连库测试。期初行不是有效因子行（缺日期或因子非数值）时退回全历史读取：
    该用的是更早的最近一行有效因子，点查拿不到。

    Args:
        di: 数据读取入口
        market: 市场（CN/HK/US）
        symbol: 股票代码
        quote_rows: 待对齐的日线行（ ``trade_date`` 为 ``YYYY-MM-DD``）
        end_date: 因子读取的上界；None 不设上界

    Returns:
        因子行列表（期初行在前）；没有任何可用因子行时为空列表
    """
    dates = [
        str(r["trade_date"])
        for r in quote_rows or []
        if isinstance(r, dict) and r.get("trade_date")
    ]
    if not dates:
        return []
    first_date = min(dates)

    in_window = (
        await di.read(market, "adj_factors", symbol, start_date=first_date, end_date=end_date)
    ).get("data") or []
    prior = await di.read_latest(market, "adj_factors", symbol, as_of_date=first_date)
    if prior is None:
        return list(in_window)
    if not _is_valid_factor_row(prior):
        return (
            await di.read(market, "adj_factors", symbol, end_date=end_date)
        ).get("data") or []

    prior_date = str(prior["trade_date"])
    return [prior] + [
        row for row in in_window if str(row.get("trade_date")) != prior_date
    ]


async def read_daily_quotes_adjusted(
    market: str,
    symbol: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """读取带复权价的日线（按 trade_date 升序）。

    经 DataInterface 读 daily_quotes，再按 read_factor_rows 取对齐所需的因子行，
    用 apply_adj_factors 合并。两个域的读取失败都沿用 DataInterface.read 的
    既有行为（抛 DataUnavailableError）。
    """
    di = DataInterface.get_instance()
    quotes_resp = await di.read(
        market, "daily_quotes", symbol, start_date=start_date, end_date=end_date
    )
    quote_rows = quotes_resp.get("data") or []
    factor_rows = await read_factor_rows(di, market, symbol, quote_rows, end_date)

    rows = apply_adj_factors(quote_rows, factor_rows)
    rows.sort(key=lambda r: str(r.get("trade_date") or ""))
    return rows
