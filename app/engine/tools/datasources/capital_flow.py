"""
资金流向工具 - 资金流向数据、融资融券数据
"""

import logging
from typing import Optional
from app.engine.tools.common.tool_result import (
    success_result,
    no_data_result,
    error_result,
    format_tool_result,
    ErrorCodes,
)
from app.engine.tools.common.format import format_result
from app.engine.tools.common.date_window import normalize_day, resolve_window
import pandas as pd

logger = logging.getLogger(__name__)


def get_money_flow(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    query_type: Optional[str] = None,
    symbol: Optional[str] = None,
    content_type: Optional[str] = None,
    trade_date: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取资金流向数据。

    Args:
        start_date: 开始日期，格式 YYYYMMDD，默认基准日 30 天前
        end_date: 结束日期，格式 YYYYMMDD，默认基准日（不得晚于基准日）
        query_type: 查询类型，支持 stock(个股)、market(大盘)、sector(板块)
        symbol: 股票或板块代码
        content_type: 板块类型，支持 industry(行业)、concept(概念)、area(地域)
        trade_date: 指定交易日期，格式 YYYYMMDD
        current_date: 分析基准日（注入 trade_date）；窗口上界与 as_of 过滤锚定该日

    Returns:
        JSON 格式的 ToolResult，包含 status、data、error_code、suggestion 字段
    """
    try:
        trade_day = normalize_day(trade_date)
        if trade_day:
            start_date, end_date, as_of = trade_day, trade_day, normalize_day(current_date)
        else:
            start_date, end_date, as_of = resolve_window(
                start_date, end_date, current_date, 30,
            )
        if as_of and end_date > as_of:
            end_date = as_of

        from app.engine.tools.common.data_access import read_with_refresh

        # 市场级查询不传 symbol：无 symbol 不触发按股补数（"market" 不是合法
        # 股票代码，按股补数只会得到数据源报错，市场级数据靠整库同步）
        result = read_with_refresh(
            "CN", "money_flow", symbol=symbol, start_date=start_date, end_date=end_date,
            as_of=as_of,
        )
        data = result.get("data") if result else None
        if data:
            df = pd.DataFrame(data) if isinstance(data, list) else data
            return format_tool_result(success_result(format_result(df, f"Money Flow: {symbol or query_type}")))

        if symbol:
            # 个股路径经补数确认上游无记录，属正常无记录
            return format_tool_result(
                no_data_result(
                    message=f"{symbol} 在 {start_date}~{end_date} 无资金流向数据",
                    suggestion="这是正常状态，不要因无数据重试；如需该数据请先完成 money_flow 同步",
                )
            )
        return format_tool_result(
            no_data_result(
                message=f"{query_type or '市场'}资金流向在 {start_date}~{end_date} 库中无记录",
                suggestion="库中没有记录，可能尚未同步；市场级数据请先完成 money_flow 同步，不要重试",
            )
        )
    except Exception as e:
        logger.error(f"get_money_flow failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))


def get_margin_trade(
    data_type: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    symbol: Optional[str] = None,
    exchange: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取融资融券数据。

    Args:
        data_type: 数据类型，支持 margin_secs、margin、margin_detail、slb_len_mm
        start_date: 开始日期，格式 YYYYMMDD，默认基准日 30 天前
        end_date: 结束日期，格式 YYYYMMDD，默认基准日（不得晚于基准日）
        symbol: 股票代码
        exchange: 交易所，支持 SSE、SZSE、BSE
        current_date: 分析基准日（注入 trade_date）；窗口上界与 as_of 过滤锚定该日

    Returns:
        JSON 格式的 ToolResult，包含 status、data、error_code、suggestion 字段
    """
    try:
        start_date, end_date, as_of = resolve_window(
            start_date, end_date, current_date, 30,
        )

        from app.engine.tools.common.data_access import read_with_refresh

        # 同 get_money_flow：市场级查询不传 symbol，避免按股补数必然失败
        result = read_with_refresh(
            "CN", "margin_trading", symbol=symbol, start_date=start_date, end_date=end_date,
            as_of=as_of,
        )
        data = result.get("data") if result else None
        if data:
            df = pd.DataFrame(data) if isinstance(data, list) else data
            return format_tool_result(success_result(format_result(df, f"Margin Trade: {data_type}")))

        if symbol:
            return format_tool_result(
                no_data_result(
                    message=f"{symbol} 在 {start_date}~{end_date} 无融资融券数据",
                    suggestion="这是正常状态，不要因无数据重试；如需该数据请先完成 margin_trading 同步",
                )
            )
        return format_tool_result(
            no_data_result(
                message=f"{data_type or '市场'}融资融券在 {start_date}~{end_date} 库中无记录",
                suggestion="库中没有记录，可能尚未同步；市场级数据请先完成 margin_trading 同步，不要重试",
            )
        )
    except Exception as e:
        logger.error(f"get_margin_trade failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))
