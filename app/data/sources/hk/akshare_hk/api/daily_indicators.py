"""
AKShare HK 港股每日指标 API — 暂不支持。
"""
import logging
from typing import Optional

import pandas as pd

from app.data.sources.base.error_codes import DataErrorCode
from app.data.sources.base.exceptions import DataSourceError

logger = logging.getLogger(__name__)

_DOMAIN = "daily_indicators"


async def fetch_daily_indicators(symbol: str) -> Optional[pd.DataFrame]:
    """获取港股每日指标。

    AKShare 对港股 PE / PB / 市值等指标的支持有限，
    当前接口未实现。待后续 AKShare 提供对应接口后补充实现。

    以 NOT_SUPPORTED 抛出（本地能力判断、请求未发出），
    回退路由据此跳过该源并切换到其他数据源，不计失败、不熔断。

    Raises
    ------
    DataSourceError
        code=NOT_SUPPORTED：接口未实现。

    Parameters
    ----------
    symbol : str
        5 位港股代码（未使用）。

    Returns
    -------
    None
    """
    logger.debug(f"akshare_hk 每日指标暂不支持: {symbol}")
    raise DataSourceError(
        DataErrorCode.NOT_SUPPORTED, "akshare_hk", _DOMAIN, f"{symbol} 接口未实现"
    )
