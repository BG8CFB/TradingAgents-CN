"""
基本面工具 - 股票基本面财务数据、公司业绩数据

所有数据通过 DataInterface 统一获取，走 FallbackRouter 自动降级。
"""

import json
import logging
from typing import Optional
from datetime import datetime, timedelta

from app.utils.time_utils import now_utc, get_current_date
from app.engine.tools.common.tool_result import (
    success_result,
    no_data_result,
    error_result,
    format_tool_result,
    ErrorCodes,
)
from app.engine.tools.common.format import format_result
from app.engine.tools.common.data_access import read_with_refresh
from app.engine.tools.common.date_window import normalize_day, resolve_window

logger = logging.getLogger(__name__)


def _read_basic_info(market: str, symbol: str, as_of: Optional[str] = None) -> Optional[dict]:
    """读取 basic_info；显式 as_of 走数据层时点投影（静态域不做按需补数）。"""
    if as_of:
        from app.core.async_utils import run_async
        from app.data.core.interface import DataInterface

        result = run_async(
            DataInterface.get_instance().read(market, "basic_info", symbol=symbol, as_of=as_of)
        )
    else:
        result = read_with_refresh(market, "basic_info", symbol=symbol)
    return result.get("data") if result else None


def get_stock_fundamentals(
    symbol: str, current_date: str = None, start_date: str = None, end_date: str = None
) -> str:
    """
    获取股票基本面财务数据和估值指标。

    返回包括财务报表、估值指标、盈利能力等基本面数据。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"AAPL"(美股)、"00700.HK"(港股)
        current_date: 当前日期，格式 YYYY-MM-DD，默认今天
        start_date: 开始日期，格式 YYYY-MM-DD，默认 10 天前
        end_date: 结束日期，格式 YYYY-MM-DD，默认今天

    Returns:
        JSON 格式的 ToolResult
    """
    logger.info(f"[基本面工具] 分析股票: {symbol}")
    start_time = now_utc()

    provided_day = normalize_day(current_date)
    historical_mode = bool(provided_day and provided_day < get_current_date())
    if not current_date:
        current_date = get_current_date()
    as_of = normalize_day(current_date) or current_date

    if not start_date:
        # 锚定到基准日：默认锚到今天会让历史日期分析的窗口为空（start > end）
        start_date = (datetime.strptime(as_of, "%Y-%m-%d") - timedelta(days=10)).strftime("%Y-%m-%d")

    if not end_date:
        end_date = as_of
    elif normalize_day(end_date) and normalize_day(end_date) > as_of:
        end_date = as_of  # 历史分析不得越过基准日取数（防前视）

    from app.engine.tools.common.param_validators import MCPToolValidators

    window = MCPToolValidators.validate_date_window(start_date, end_date, as_of=current_date)
    if not window:
        return format_tool_result(
            error_result(ErrorCodes.INVALID_PARAM, window.error_message, suggestion="请修正日期窗口后重试")
        )

    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)
        is_china = market_info["is_china"]
        is_hk = market_info["is_hk"]
        market_info["is_us"]

        logger.info(f"[基本面工具] 股票类型: {market_info['market_name']}")

        result_data = []
        data_cutoffs = []

        if is_china:
            logger.info("[基本面工具] 处理A股数据...")

            try:
                # 直接读标准库 financial_data 域，库空时按需刷新后重读；
                # as_of 按公告日过滤，历史基准日看不到尚未披露的报告
                fundamentals_raw = read_with_refresh(
                    "CN", "financial_data", symbol=symbol, as_of=as_of,
                )
                if fundamentals_raw and fundamentals_raw.get("data_cutoff"):
                    data_cutoffs.append(str(fundamentals_raw["data_cutoff"]))
                _d = fundamentals_raw.get("data") if fundamentals_raw else None
                if _d:
                    import pandas as pd

                    # 选取标准 schema 中的核心字段，避免把整条原始记录透传给 LLM
                    _CORE_FIELDS = [
                        "report_period",
                        "statement_type",
                        "revenue",
                        "net_profit",
                        "total_assets",
                        "total_equity",
                        "roe",
                        "roa",
                        "gross_margin",
                        "net_margin",
                        "eps",
                        "bps",
                        "debt_ratio",
                        "current_ratio",
                        "announce_date",
                        "data_source",
                    ]
                    records = _d if isinstance(_d, list) else [_d]
                    df = pd.DataFrame(records)
                    cols = [c for c in _CORE_FIELDS if c in df.columns]
                    df = df[cols]
                    result_data.append(f"## A股基本面财务数据\n{format_result(df, 'A股财务数据 (标准 financial_data 域)')}")
                else:
                    result_data.append("## A股基本面财务数据\n无记录：查询范围内无 financial_data 数据（未同步或该股无披露）")
            except Exception as e:
                logger.error(f"[基本面工具] A股基本面数据获取失败: {e}", exc_info=True)
                result_data.append(f"## A股基本面财务数据\n获取失败: {e}")

        elif is_hk:
            logger.info("[基本面工具] 处理港股数据...")

            try:
                hk_info = _read_basic_info(
                    "HK", symbol, as_of if historical_mode else None
                ) or {}

                lines = [
                    "## 港股基础信息",
                    f"**名称**: {hk_info.get('name', 'N/A')}",
                    f"**行业**: {hk_info.get('industry', 'N/A')}",
                ]
                if not historical_mode:
                    lines.extend(
                        [
                            f"**市值**: {hk_info.get('market_cap', 'N/A')}",
                            f"**市盈率(PE)**: {hk_info.get('pe', 'N/A')}",
                            f"**周息率**: {hk_info.get('dividend_yield', 'N/A')}%",
                        ]
                    )
                result_data.append("\n".join(lines) + "\n")
            except Exception as e:
                logger.error(f"[基本面工具] 港股基础信息获取失败: {e}", exc_info=True)
                result_data.append(f"## 港股基础信息\n获取失败: {e}")

        else:
            logger.info("[基本面工具] 处理美股数据...")
            try:
                _r = read_with_refresh(
                    "US", "financial_data", symbol=symbol.upper(), as_of=as_of,
                )
                if _r and _r.get("data_cutoff"):
                    data_cutoffs.append(str(_r["data_cutoff"]))
                us_info = _r.get("data") if _r else None
                if us_info:
                    import pandas as pd

                    records = us_info if isinstance(us_info, list) else [us_info]
                    result_data.append(
                        f"## 美股基本面信息\n{format_result(pd.DataFrame(records), '美股财务数据 (标准 financial_data 域)')}"
                    )
                else:
                    result_data.append("## 美股基本面信息\n无记录：查询范围内无 financial_data 数据")
            except Exception as info_err:
                logger.warning(f"美股基本面信息获取失败: {info_err}")
                result_data.append(f"## 美股基本面信息\n获取失败: {info_err}")

        execution_time = (now_utc() - start_time).total_seconds()
        data_cutoff = max(data_cutoffs) if data_cutoffs else as_of

        combined_result = f"""# {symbol} 基本面分析

**股票类型**: {market_info["market_name"]}
**分析日期**: {current_date}
**数据截止**: {data_cutoff}
**执行时间**: {execution_time:.2f}秒

{chr(10).join(result_data)}
"""
        return format_tool_result(success_result(combined_result))

    except Exception as e:
        logger.error(f"get_stock_fundamentals failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))


def get_company_performance_unified(
    symbol: str,
    data_type: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    period: Optional[str] = None,
    ind_name: Optional[str] = None,
    current_date: Optional[str] = None,
) -> str:
    """
    获取公司业绩数据（支持A股、港股、美股）

    自动识别股票市场类型，通过 DataInterface 统一获取。current_date 为分析
    基准日（注入 trade_date）：窗口上界截到基准日，财务记录按公告日
    （announce_date <= as_of）过滤，历史分析看不到基准日之后披露的报告。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"00700.HK"(港股)、"AAPL"(美股)
        data_type: 数据类型：forecast/express/indicators/income/balance/cashflow
        start_date: 开始日期，格式 YYYYMMDD 或 YYYY-MM-DD，默认基准日 360 天前
        end_date: 结束日期，格式 YYYYMMDD 或 YYYY-MM-DD，默认基准日（不得晚于基准日）
        period: 报告期，格式 YYYYMMDD，可选
        ind_name: 指标名称过滤，可选（仅港股有效）
        current_date: 分析基准日，格式 YYYY-MM-DD（防前视）

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)

        if market_info["is_china"]:
            market = "CN"
            market_name = "A股"
        elif market_info["is_hk"]:
            market = "HK"
            market_name = "港股"
        elif market_info["is_us"]:
            market = "US"
            market_name = "美股"
            if ind_name:
                logger.warning(f"ind_name 参数仅对港股有效，美股 {symbol} 将忽略此参数")
                ind_name = None
        else:
            return format_tool_result(
                error_result(
                    ErrorCodes.UNKNOWN_MARKET,
                    f"无法识别股票代码 {symbol} 的市场类型",
                    suggestion="检查股票代码格式是否正确",
                )
            )

        start_norm, end_norm, as_of = resolve_window(
            start_date, end_date, current_date, 360,
        )
        start_date, end_date = start_norm, end_norm

        logger.info(f"[{market_name}业绩] 获取数据: {symbol}, data_type: {data_type}")

        # data_type → statement_type 映射（API 层用 indicators，数据库存 indicator）
        _DT_TO_STMT = {
            "forecast": None,
            "express": None,
            "indicators": "indicator",
            "income": "income",
            "balance": "balance",
            "cashflow": "cashflow",
        }
        stmt_type = _DT_TO_STMT.get(data_type)

        result = read_with_refresh(
            market,
            "financial_data",
            symbol=symbol,
            start_date=start_date,
            end_date=end_date,
            filters={"statement_type": stmt_type} if stmt_type else None,
            as_of=as_of,
        )
        perf_data = result.get("data") if result else None
        if perf_data:
            import pandas as pd

            data = pd.DataFrame(perf_data) if isinstance(perf_data, list) else perf_data
            cutoff = (result.get("data_cutoff") if result else None) or as_of or end_date
            body = format_result(data, f"{symbol} Performance ({market})")
            return format_tool_result(success_result(
                f"**数据截止**: {cutoff}\n\n{body}"
            ))

        return format_tool_result(
            no_data_result(
                message=f"{market_name} {symbol} 在 {start_date}~{end_date} 无 {data_type} 业绩数据",
                suggestion="这是正常状态，不要重试；如需该数据请先完成对应市场 financial_data 同步",
            )
        )

    except Exception as e:
        logger.error(f"get_company_performance_unified failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))


def get_stock_basic_info(
    symbol: str,
    current_date: Optional[str] = None,
) -> str:
    """
    获取股票基本信息。

    返回公司名称、行业分类、上市日期、注册资本等基本信息。

    Args:
        symbol: 股票代码，如 "000001.SZ"(A股)、"AAPL"(美股)、"00700.HK"(港股)
        current_date: 分析基准日（YYYY-MM-DD / YYYYMMDD）；给定时按 as_of 做历史时点投影

    Returns:
        JSON 格式的 ToolResult
    """
    try:
        from app.utils.stock_utils import StockUtils

        market_info = StockUtils.get_market_info(symbol)

        if market_info["is_china"]:
            market = "CN"
            market_name = "A股"
        elif market_info["is_hk"]:
            market = "HK"
            market_name = "港股"
        elif market_info["is_us"]:
            market = "US"
            market_name = "美股"
        else:
            return format_tool_result(
                error_result(
                    ErrorCodes.UNKNOWN_MARKET,
                    f"无法识别股票代码 {symbol} 的市场类型",
                )
            )

        logger.info(f"[基本信息] 获取 {market_name} {symbol} 基本信息数据")

        as_of = normalize_day(current_date)
        if current_date and not as_of:
            return format_tool_result(error_result(ErrorCodes.INVALID_PARAM, "基本信息查询日期无效"))
        data = _read_basic_info(market, symbol, as_of)

        if data:
            return format_tool_result(success_result(json.dumps(data, ensure_ascii=False, default=str)))

        return format_tool_result(
            no_data_result(
                message=f"{symbol} 无基本信息记录（未同步 basic_info 或代码未收录）",
                suggestion="这是正常状态，不要重试",
            )
        )

    except Exception as e:
        logger.error(f"get_stock_basic_info failed: {e}", exc_info=True)
        return format_tool_result(error_result(ErrorCodes.DATA_FETCH_ERROR, str(e)))
