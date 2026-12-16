"""AKShare 资金流向 API"""
import asyncio
import logging

import pandas as pd

from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import (
    DataSourceError,
    DataFormatError,
    DataSourceUnavailableError,
    EmptyResultError,
)
from app.data.sources.base.mappers import is_empty_result, map_network_exception
from app.data.sources.cn.akshare.api.compat import call_akshare

logger = logging.getLogger(__name__)

_DOMAIN = "money_flow"


async def fetch_money_flow_by_symbol(
    symbol: str,
) -> pd.DataFrame:
    """获取个股资金流向。

    Args:
        symbol: 6位股票代码（不带后缀）

    Raises:
        NetworkError: 网络/超时异常（可重试）
        DataFormatError: AKShare 返回结构异常（不可重试）
        EmptyResultError: 返回空数据（不可重试）
        DataSourceUnavailableError: 其他未知异常
    """
    try:
        def _fetch():
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
            wait_rate_limit()
            # 旧名 stock_individual_fund_flow(stock=...)，1.20.78 更名
            # stock_fund_flow_individual_hist_em(symbol=...)；两者首个位置参数
            # 都是代码、第二个是市场，位置传参兼容两个版本
            market = "sh" if symbol.startswith("6") else "sz"
            return call_akshare("stock_individual_fund_flow", symbol, market)

        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        # 网络异常：可重试
        raise map_network_exception(exc, "akshare", _DOMAIN)
    except (KeyError, IndexError, AttributeError, ValueError) as exc:
        # 数据格式异常：AKShare 返回结构不符合预期，不可重试
        raise DataFormatError("akshare", _DOMAIN, f"symbol={symbol}: {exc}")
    except Exception as exc:
        # 其他未知异常
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"symbol={symbol}: {exc}")

    # 空结果：业务正确但无数据，不可重试
    if is_empty_result(df):
        logger.warning(f"AKShare 资金流向返回空: symbol={symbol}")
        raise EmptyResultError("akshare", _DOMAIN, f"symbol={symbol} 无资金流向数据")

    # 逐股资金流接口返回列不含代码（日期/收盘价/各单净额…），adapter 按
    # symbol / 股票代码 / 代码 取唯一键，这里与 daily_quotes 一致注入 symbol 列
    df = df.copy()
    df["symbol"] = str(symbol).zfill(6)

    logger.debug(f"AKShare 资金流向: {symbol} {len(df)} 条")
    return df


async def fetch_money_flow_rank(trade_date: str) -> pd.DataFrame:
    """全市场资金流排名（东财 stock_individual_fund_flow_rank /
    stock_fund_flow_individual_rank_em）。

    该接口只提供「今日」快照且不含日期列，历史日期不可查：调用方传入
    trade_date，非当日直接抛 NOT_SUPPORTED（本地能力判断、请求未发出，
    由回退路由按不支持豁免）；
    当日则把日期注入为「日期」列以满足 adapt_money_flow 的 trade_date 契约。
    单位与逐股接口一致（元），adapter 直接映射。
    """
    from datetime import datetime

    from app.data.core.market import get_market_timezone

    date_str = str(trade_date).replace("-", "")
    today = datetime.now(get_market_timezone("CN")).strftime("%Y%m%d")
    if date_str != today:
        raise DataSourceError(
            DataErrorCode.NOT_SUPPORTED,
            "akshare", _DOMAIN, f"排名接口仅支持当日数据: {trade_date}",
        )

    try:
        def _fetch():
            from app.data.sources.cn.akshare.api.anti_scraping import wait_rate_limit
            wait_rate_limit()
            return call_akshare("stock_individual_fund_flow_rank", indicator="今日")

        df = await asyncio.to_thread(_fetch)
    except (asyncio.TimeoutError, ConnectionError, TimeoutError) as exc:
        raise map_network_exception(exc, "akshare", _DOMAIN)
    except (KeyError, IndexError, AttributeError, ValueError) as exc:
        raise DataFormatError("akshare", _DOMAIN, f"rank: {exc}")
    except Exception as exc:
        raise DataSourceUnavailableError("akshare", _DOMAIN, f"rank: {exc}")

    if is_empty_result(df):
        logger.warning("AKShare 资金流排名返回空")
        raise EmptyResultError("akshare", _DOMAIN, "资金流排名无数据")

    df["日期"] = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}"
    logger.info(f"AKShare 资金流排名: {len(df)} 条")
    return df
