"""
市场行情工具 - 股票行情、分钟级数据、指数数据

所有数据通过 DataInterface 统一获取，走 FallbackRouter 自动降级。
"""

import json
import logging
from typing import Optional
from datetime import date as calendar_date, datetime, timedelta

from app.utils.time_utils import now_utc, get_current_date
from app.core.async_utils import run_async
from app.data.core.index_universe import index_quote_window, resolve_index_target
from app.engine.tools.common.tool_result import (
    success_result,
    no_data_result,
    error_result,
    format_tool_result,
    ErrorCodes,
)
from app.engine.tools.common.format import format_result
from app.engine.tools.common.data_access import read_with_refresh
from app.engine.tools.common.date_window import normalize_day
from app.engine.tools.common.index_snapshot import index_daily_row
from app.engine.tools.common.param_validators import MCPToolValidators

logger = logging.getLogger(__name__)


def _d8(date_str: str) -> str:
    """YYYYMMDD → YYYY-MM-DD（已是 dashed 或其他形态原样返回），供统一校验。"""
    s = str(date_str).strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _validate_window(start_date: Optional[str], end_date: Optional[str], as_of: Optional[str]) -> Optional[str]:
    """校验取数窗口；不合法返回回传给模型的错误文本，合法返回 None。"""
    v = MCPToolValidators.validate_date_window(
        _d8(start_date or ""), _d8(end_date or ""), as_of=_d8(as_of) if as_of else None
    )
    if not v:
        return v.error_message
    return None


def _to_json_str(data) -> str:
    """将 DataFrame 或其他类型转为 JSON 字符串。

    NaN 先转 null 再序列化：json.dumps 的 allow_nan 默认产出 `NaN` 字面量，
    那不是合法 JSON，严格解析器（多数 LLM 网关）会拒收。
    """
    import pandas as pd

    if isinstance(data, pd.DataFrame):
        cleaned = data.astype(object).where(pd.notna(data), None)
        return json.dumps(cleaned.to_dict(orient="records"), ensure_ascii=False, default=str)
    return str(data)


def _project_columns(df, columns: Optional[list]) -> "object":
    """按需投影列（只保留请求且存在的列）；columns 为空时原样返回。"""
    if not columns or not hasattr(df, "loc"):
        return df
    present = [c for c in columns if c in df.columns]
    return df.loc[:, present] if present else df


def _read_daily_quotes(
    market: str, symbol: str, start_date: str, end_date: str, as_of: Optional[str] = None,
):
    """统一读取日 K 线数据（CN/HK/US 共用），库空时按需刷新后重读"""
    result = read_with_refresh(
        market, "daily_quotes", symbol=symbol, start_date=start_date, end_date=end_date,
        as_of=as_of,
    )
    raw = result.get("data") if result else None
    if not raw:
        return None
    import pandas as pd

    return pd.DataFrame(raw) if isinstance(raw, list) and raw else raw


_MARKET_MAP = {
    "is_china": ("CN", "A股"),
    "is_hk": ("HK", "港股"),
    "is_us": ("US", "美股"),
}


def get_stock_data(
    symbol: str,
    market_type: str = "cn",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_date: Optional[str] = None,
    columns: Optional[list] = None,
) -> str:
    """
    获取股票行情数据。

    返回开盘价、最高价、最低价、收盘价、成交量等行情数据。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"AAPL"(美股)、"00700.HK"(港股)
        market_type: 市场类型: "cn"(A股)、"us"(美股)、"hk"(港股)，默认自动推断
        start_date: 开始日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认基准日 120 个自然日前
        end_date: 结束日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认基准日
        current_date: 分析基准日（注入 trade_date）；窗口锚定并截止到该日，防止历史分析前视
        columns: 列投影（如 ["trade_date","open","high","low","close","volume"]）；
            预注入场景用窄列集控制上下文体量，缺省返回全部列

    Returns:
        JSON 格式的 ToolResult（status 三态：success / no_data / error）
    """
    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)

        market_key = None
        for attr, (mkt, name) in _MARKET_MAP.items():
            if market_info.get(attr):
                market_key = mkt
                break

        if not market_key:
            if market_type == "hk":
                market_key = "HK"
            elif market_type == "us":
                market_key = "US"
            else:
                market_key = "CN"

        if not start_date:
            # 默认窗口按「自然日」计：30 天只折算约 15 个交易日，不足以计算
            # MA60 / 60 日新高新低等中期指标（市场分析师只能标注"数据不足60日"）。
            # 120 自然日 ≈ 79 个交易日，可覆盖 MA60。
            if current_date:
                start_date = (datetime.strptime(_d8(current_date), "%Y-%m-%d") - timedelta(days=120)).strftime("%Y-%m-%d")
            else:
                start_date = (now_utc() - timedelta(days=120)).strftime("%Y-%m-%d")
        if not end_date:
            end_date = current_date or get_current_date()
        elif current_date and _d8(end_date) > _d8(current_date):
            end_date = current_date

        err = _validate_window(start_date, end_date, current_date)
        if err:
            return format_tool_result(
                error_result(ErrorCodes.INVALID_PARAM, err, suggestion="请修正日期窗口后重试")
            )

        data = _read_daily_quotes(
            market_key, symbol, start_date, end_date,
            as_of=normalize_day(current_date) if current_date else None,
        )

        if data is not None:
            data = _project_columns(data, columns)
            return format_tool_result(success_result(_to_json_str(data)))
        else:
            # 读取成功但无记录：正常状态（区间无交易或未同步），不是接口故障
            return format_tool_result(
                no_data_result(
                    message=f"{symbol} 在 {start_date}~{end_date} 无日线行情数据",
                    suggestion="这是正常状态，不要因无数据重试；如需更长历史可扩大日期窗口",
                )
            )

    except Exception as e:
        logger.error(f"get_stock_data failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, f"获取股票数据失败: {str(e)}"))


def get_stock_data_minutes(
    market_type: str,
    symbol: str,
    start_datetime: Optional[str] = None,
    end_datetime: Optional[str] = None,
    freq: str = "30min",
    current_date: Optional[str] = None,
) -> str:
    """
    获取分钟级 K 线数据。

    Args:
        market_type: 市场类型，目前仅支持 "cn"
        symbol: 股票代码，如 "600519.SH"
        start_datetime: 开始时间，格式 YYYY-MM-DD HH:mm:ss，默认基准日 1 天前
        end_datetime: 结束时间，格式 YYYY-MM-DD HH:mm:ss，默认基准日收盘
        freq: 频率，支持 "1min"、"5min"、"15min"、"30min"、"60min"，默认 "30min"
        current_date: 分析基准日（注入 trade_date），窗口截止到该日，防止历史分析前视

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        if not end_datetime:
            end_datetime = (
                f"{_d8(current_date)} 23:59:59" if current_date else now_utc().strftime("%Y-%m-%d %H:%M:%S")
            )
        elif current_date and end_datetime[:10] > _d8(current_date):
            end_datetime = f"{_d8(current_date)} 23:59:59"
        if not start_datetime:
            if current_date:
                prev = (datetime.strptime(_d8(current_date), "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
                start_datetime = f"{prev} 00:00:00"
            else:
                start_datetime = (now_utc() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")

        freq_map = {"1min": "1", "5min": "5", "15min": "15", "30min": "30", "60min": "60"}
        freq_short = freq_map.get(freq, "30")

        result = read_with_refresh(
            "CN",
            "intraday_quotes",
            symbol=symbol,
            start_date=start_datetime,
            end_date=end_datetime,
            filters={"freq": freq_short},
            as_of=normalize_day(current_date) if current_date else None,
        )
        intraday_data = result.get("data") if result else None
        if intraday_data:
            import pandas as pd

            data = pd.DataFrame(intraday_data) if isinstance(intraday_data, list) else intraday_data
            return format_tool_result(success_result(format_result(data, f"{symbol} {freq} Data")))

        return format_tool_result(
            no_data_result(
                message=f"{symbol} 在 {start_datetime[:10]}~{end_datetime[:10]} 无 {freq} 分钟线数据",
                suggestion="这是正常状态，不要因无数据重试；如需分钟线请先确认已完成 intraday_quotes 同步",
            )
        )
    except Exception as e:
        logger.error(f"get_stock_data_minutes failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))


_INDEX_DEFAULT_LOOKBACK_DAYS = 90


def _index_param_error(message: str) -> str:
    """指数工具入参错误载荷。"""
    return format_tool_result(
        error_result(ErrorCodes.INVALID_PARAM, message, suggestion="请修正参数后重试")
    )


def get_index_data(
    symbol: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取已登记指数的日线行情（标准 index_quotes 域）。

    支持指数规范码（如 000001.SH、000300.SH、HSI、SPX）以及按板块映射到
    基准指数的 A 股股票代码（如 000001 → 000300.SH）。成功载荷的 data 为
    按 trade_date 升序的白名单字段记录数组，顶层 index_symbol 标明实际指数。

    Args:
        symbol: 指数代码或可映射到指数的 A 股股票代码
        start_date: 开始日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认截止日前 90 个自然日
        end_date: 结束日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认分析基准日或当日
        current_date: 分析基准日（注入 trade_date），窗口截止到该日，防止历史分析前视

    Returns:
        JSON 格式的 ToolResult
    """
    target = resolve_index_target(symbol)
    if not target:
        return _index_param_error("未登记或无效的指数代码或股票代码")
    market, index_symbol = target
    days = []
    for label, value in (("分析基准日", current_date), ("开始日期", start_date), ("结束日期", end_date)):
        day = normalize_day(value)
        # 通用 normalize_day 兼容带时间的历史字段，工具入参只接受两种完整日期。
        if value is not None and (not day or len(day) != 10 or str(value).strip() not in (day, day.replace("-", ""))):
            return _index_param_error(f"{label}无效")
        days.append(day)
    anchor, start_day, end = days
    end = end or anchor or get_current_date()
    truncated = anchor and end > anchor
    end_day = anchor if truncated else end
    note = f"（end_date 晚于分析基准日，已截断至 {end_day}）" if truncated else ""
    cutoff = calendar_date.fromisoformat(end_day)
    lookback = min(_INDEX_DEFAULT_LOOKBACK_DAYS, cutoff.toordinal() - 1)
    start_day = start_day or (cutoff - timedelta(days=lookback)).isoformat()
    if error := _validate_window(start_day, end_day, anchor):
        return _index_param_error(error)

    window = index_quote_window(market, index_symbol, end_day, start_day, end_day)
    query_start, query_end = window or (start_day, end_day)
    if query_start > query_end:
        return format_tool_result(no_data_result(
            message=f"指数 {index_symbol} 截至 {end_day} 尚未发布{note}",
            suggestion="请将日期调整到该指数发布日之后",
        ))

    try:
        query = dict(symbol=index_symbol, start_date=query_start, end_date=query_end, as_of=end_day)
        if market == "CN":
            result = read_with_refresh(market, "index_quotes", **query)
        else:
            # 境外市场仅保留读库接口，不因缺少基准触发采集。
            from app.data.core.interface import DataInterface

            result = run_async(DataInterface.get_instance().read(market, "index_quotes", **query))

        rows = []
        for raw in (result or {}).get("data") or []:
            row = index_daily_row(raw, cutoff, index_symbol)
            if row and query_start <= row["trade_date"] <= query_end:
                rows.append(row)
        if not rows:
            return format_tool_result(no_data_result(
                message=f"指数 {index_symbol} 在 {query_start}~{query_end} 无日线行情记录{note}",
                suggestion="仅代表该指数和区间，必要时先同步 index_quotes",
            ))
        payload = success_result(sorted(rows, key=lambda row: row["trade_date"]))
        payload["index_symbol"] = index_symbol
        if note:
            payload["suggestion"] = note
        return format_tool_result(payload)
    except Exception:
        logger.warning("指数 %s 日线读取失败", index_symbol, exc_info=True)
        return format_tool_result(error_result(
            ErrorCodes.DATA_FETCH_ERROR, f"指数 {index_symbol} 在 {query_start}~{query_end} 的取数失败"
        ))


def get_stock_indicators(
    symbol: str,
    market_type: str = "cn",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取股票估值指标数据。

    返回 PE、PB、PS、总市值、流通市值、换手率等每日估值指标。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"AAPL"(美股)、"00700.HK"(港股)
        market_type: 市场类型: "cn"(A股)、"us"(美股)、"hk"(港股)，默认自动推断
        start_date: 开始日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认基准日 1 个月前
        end_date: 结束日期，格式 YYYY-MM-DD 或 YYYYMMDD，默认基准日
        current_date: 分析基准日（注入 trade_date），窗口截止到该日，防止历史分析前视

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)

        market_key = None
        for attr, (mkt, name) in _MARKET_MAP.items():
            if market_info.get(attr):
                market_key = mkt
                break

        if not market_key:
            if market_type == "hk":
                market_key = "HK"
            elif market_type == "us":
                market_key = "US"
            else:
                market_key = "CN"

        if not start_date:
            if current_date:
                start_date = (datetime.strptime(_d8(current_date), "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
            else:
                start_date = (now_utc() - timedelta(days=30)).strftime("%Y-%m-%d")
        if not end_date:
            end_date = current_date or get_current_date()
        elif current_date and _d8(end_date) > _d8(current_date):
            end_date = current_date

        err = _validate_window(start_date, end_date, current_date)
        if err:
            return format_tool_result(
                error_result(ErrorCodes.INVALID_PARAM, err, suggestion="请修正日期窗口后重试")
            )

        result = read_with_refresh(
            market_key, "daily_indicators", symbol=symbol, start_date=start_date, end_date=end_date,
            as_of=normalize_day(current_date) if current_date else None,
        )
        raw = result.get("data") if result else None

        if raw:
            import pandas as pd

            data = pd.DataFrame(raw) if isinstance(raw, list) and raw else raw
            return format_tool_result(success_result(format_result(data, f"{symbol} Indicators")))

        return format_tool_result(
            no_data_result(
                message=f"{symbol} 在 {start_date}~{end_date} 无估值指标数据",
                suggestion="这是正常状态，不要因无数据重试；部分市场不含 daily_indicators 域",
            )
        )

    except Exception as e:
        logger.error(f"get_stock_indicators failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))
